"""Read-only upgrade inventory and normalized integrity fingerprints."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import UUID
import re

from sqlalchemy import text

from contitext.db import create_database_engine, create_session_factory
from contitext.migrations import HEAD_REVISION
from contitext.namespaces import configured_workspace, validate_slug

FORMAT = "contitext-upgrade-snapshot-v1"
TABLES = ("projects", "principals", "project_acl", "scope_bindings", "context_events",
          "projection_offsets", "credentials", "credential_audit")
CHECKS = (*TABLES, "effective_project_access", "project_creation_access")
SUPPORTED = {"0001_foundation", "0002_credentials", "0003_workspaces", "0004_context_metadata", "0005_hosting_identity", "0006_hosting_policy", "0007_identity_erasure", "0008_instance_identity", "0009_collaboration_actors", "0010_authenticated_audit", "0011_authorized_sharing", "0012_project_imports", HEAD_REVISION}


def _fingerprint(rows):
    # Keep only row digests in memory, never every event payload. Sorting makes
    # results independent of database collation and physical scan order.
    digests = sorted(hashlib.sha256(json.dumps(row, sort_keys=True, separators=(",", ":"),
                                              ensure_ascii=True).encode()).hexdigest() for row in rows)
    return {"count": len(digests), "sha256": hashlib.sha256("\n".join(digests).encode()).hexdigest()}


def inspect_upgrade(database_url: str) -> dict:
    engine = create_database_engine(database_url)
    try:
        with create_session_factory(engine)() as session, session.begin():
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            session.execute(text("SET LOCAL TIME ZONE 'UTC'"))
            tables = set(session.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")))
            revision = session.scalar(text("SELECT version_num FROM alembic_version")) if "alembic_version" in tables else None
            report = {"format": FORMAT, "schema": revision, "target_schema": HEAD_REVISION,
                      "ok": False, "errors": [], "notes": [], "tables": {}, "projects": []}
            if revision not in SUPPORTED:
                report["errors"].append("unsupported or uninitialized schema; use a fresh database for initialization or the matching release's upgrade procedure")
                return report
            report["instance_id"] = str(session.scalar(text("SELECT instance_id FROM core_instance WHERE singleton=1"))) if "core_instance" in tables else None
            namespaced = revision in {"0003_workspaces", "0004_context_metadata", "0005_hosting_identity", "0006_hosting_policy", "0007_identity_erasure", "0008_instance_identity", "0009_collaboration_actors", "0010_authenticated_audit", "0011_authorized_sharing", "0012_project_imports", HEAD_REVISION}
            workspaces = dict(session.execute(text("SELECT id::text, slug FROM workspaces")).all()) if namespaced else {}
            workspace_policies = dict(session.execute(text("SELECT id::text, authorization_policy FROM workspaces")).all()) if "actor_delegations" in tables else {}
            project_rows = list(session.scalars(text("SELECT row_to_json(p) FROM projects p")))
            references = {str(p["id"]): f"{workspaces[str(p['workspace_id'])]}/{p['slug']}" if namespaced else f"legacy/{p['id']}" for p in project_rows}
            invalid = []
            for p in project_rows:
                try:
                    validate_slug(p["slug"] if namespaced else p["id"])
                except ValueError:
                    invalid.append(p["slug"] if namespaced else p["id"])
                report["projects"].append({"reference": references[str(p["id"])], "uuid": p["id"] if namespaced else None})
            report["projects"].sort(key=lambda p: p["reference"])
            if invalid:
                report["errors"].append("historical project IDs cannot be represented as valid slugs; resolve before migrating")
                report["invalid_project_ids"] = {"count": len(invalid), "sample": sorted(invalid)[:20]}

            memberships = set(session.execute(text("SELECT workspace_id::text, principal_id::text FROM workspace_members")).all()) if namespaced else set()
            project_workspaces = {str(p["id"]): str(p["workspace_id"]) for p in project_rows} if namespaced else {}

            def normalize(table, row):
                if table in ('projects', 'workspaces'):
                    row.pop('lifecycle_revision', None)
                    if row.get('lifecycle_state', 'active') == 'active':
                        row.pop('lifecycle_state', None)
                    for field in ('lifecycle_restore_state', 'lifecycle_changed_at', 'lifecycle_changed_by', 'purge_after'):
                        if row.get(field) is None:
                            row.pop(field, None)
                if table == 'principals':
                    for field in ('config_revoked_at', 'deletion_requested_at', 'deletion_execute_after', 'deletion_request_id'):
                        if row.get(field) is None:
                            row.pop(field, None)
                if table in ('credentials', 'external_grants') and row.get('purpose', 'context') == 'context':
                    row.pop('purpose', None)
                if table == 'principals' and row.get('actor_kind', 'legacy') == 'legacy':
                    row.pop('actor_kind', None)
                    row.pop('classification_revision', None)
                if table in ('credentials', 'external_grants'):
                    if row.get('authorization_policy', 'legacy-v1') == 'legacy-v1':
                        row.pop('authorization_policy', None)
                        for key in ('project_ids', 'classification_revision', 'delegation_id', 'delegation_revision'):
                            if row.get(key) is None:
                                row.pop(key, None)
                    if row.get('resource') is None:
                        row.pop('resource', None)
                if table == 'project_acl' and workspace_policies.get(project_workspaces.get(str(row['project_id']))) != 'collaboration-v1':
                    row.pop('membership_generation', None)
                if table == 'workspaces': row.pop('membership_revision', None)
                if table == 'projects': row.pop('access_revision', None)
                if table == 'workspaces' and row.get('authorization_policy', 'legacy-v1') == 'legacy-v1':
                    row.pop('authorization_policy', None)
                    row.pop('authorization_revision', None)
                if table == 'workspace_members' and workspace_policies.get(str(row['workspace_id'])) != 'collaboration-v1':
                    row.pop('generation', None)
                return row

            def normalized_rows(table):
                if table not in tables:
                    return
                result = session.execute(text(f"SELECT row_to_json(t) FROM {table} t").execution_options(yield_per=1000))
                for (row,) in result:
                    row = normalize(table, row)
                    if table == "projects":
                        row["id"] = references[str(row["id"])]
                        row.pop("slug", None)
                        row.pop("workspace_id", None)
                    elif "project_id" in row:
                        row["project_id"] = references[str(row["project_id"])]
                    if table == "context_events" and row.get("authentication") is None:
                        row.pop("authentication", None)
                    if table == "context_events" and row.get("event_metadata") is None:
                        row.pop("event_metadata", None)
                    if table == "principals" and row.get("erased_at") is None:
                        row.pop("erased_at", None)
                    if table == "credentials":
                        for key in ("workspace_ids", "operations", "resource"):
                            if row.get(key) is None:
                                row.pop(key, None)
                    yield row

            report["tables"] = {table: _fingerprint(normalized_rows(table)) for table in TABLES}
            grants = list(session.scalars(text("SELECT row_to_json(a) FROM project_acl a")))
            effective = []
            for grant in grants:
                project_id = str(grant["project_id"])
                if not namespaced or (project_workspaces[project_id], str(grant["principal_id"])) in memberships:
                    effective.append({**normalize("project_acl", grant), "project_id": references[project_id]})
            report["tables"]["effective_project_access"] = _fingerprint(effective)
            creators = ([{"workspace": workspaces[w], "principal_id": p} for w, p in memberships] if namespaced else
                        [{"workspace": "legacy", "principal_id": str(p)} for p in session.scalars(text("SELECT id FROM principals"))])
            report["tables"]["project_creation_access"] = _fingerprint(creators)
            # Additional authority evidence for new baselines, without changing
            # the legacy table manifest used by released upgrade-check clients.
            report['authorization'] = {table: _fingerprint(normalized_rows(table)) for table in (
                'workspaces', 'workspace_members', 'external_identities', 'external_grants', 'actor_delegations')}
            if not namespaced:
                report.pop('authorization')
            report['collaboration_activated'] = bool("actor_delegations" in tables and session.scalar(text("""SELECT
                EXISTS (SELECT 1 FROM workspaces WHERE authorization_policy <> 'legacy-v1') OR
                EXISTS (SELECT 1 FROM principals WHERE actor_kind <> 'legacy') OR
                EXISTS (SELECT 1 FROM credentials WHERE authorization_policy <> 'legacy-v1') OR
                EXISTS (SELECT 1 FROM external_grants WHERE authorization_policy <> 'legacy-v1') OR
                EXISTS (SELECT 1 FROM actor_delegations)""")))
            audit_policy = dict(session.execute(text("SELECT security_retention_days,security_max_records FROM audit_policy WHERE singleton=1")).mappings().one()) if 'audit_policy' in tables else {'security_retention_days':30,'security_max_records':10000}
            permission_audit = session.scalars(text("SELECT row_to_json(a) FROM operation_audit a WHERE visibility<>'security'")) if 'operation_audit' in tables else ()
            report['audit'] = {'policy': audit_policy, 'permission_history': _fingerprint(({k:v for k,v in row.items() if k not in ('import_id','import_events','import_bytes','lifecycle_operation_id') or v is not None} for row in permission_audit))}
            if 'management_operations' in tables:
                revisions = session.scalars(text("""SELECT json_build_object('kind','workspace','id',id,'revision',membership_revision) FROM workspaces
                    UNION ALL SELECT json_build_object('kind','project','id',id,'revision',access_revision) FROM projects"""))
                report['management'] = {'revisions':_fingerprint(revisions),
                    'receipts':_fingerprint(session.scalars(text('SELECT row_to_json(m) FROM management_operations m')))}
            if 'project_imports' in tables:
                report['imports'] = {table: _fingerprint(session.scalars(text(f'SELECT row_to_json(t) FROM {table} t')))
                    for table in ('project_imports', 'project_import_batches', 'context_event_origins')}
                report['imports_completed'] = session.scalar(text('SELECT imports_completed FROM core_instance WHERE singleton=1'))
            if 'lifecycle_operations' in tables:
                report['lifecycle'] = {table: _fingerprint(session.scalars(text(f'SELECT row_to_json(t) FROM {table} t')))
                    for table in ('lifecycle_operations', 'account_deletions')}
                report['lifecycle_irreversible'] = session.scalar(text('SELECT lifecycle_irreversible FROM core_instance WHERE singleton=1'))
            report['notes'].append('security-request logs and maintenance timestamps are excluded from permanent-history comparison because their configured retention/capacity prunes them; backups still include these tables')
            report["compatibility_workspace"] = configured_workspace()
            if not namespaced or any(p["reference"].startswith("legacy/") for p in report["projects"]):
                report["notes"].append("retain CONTITEXT_COMPATIBILITY_WORKSPACE=legacy in each upgraded process to preserve bare-ID clients; this never selects a conversation project")
            report["notes"].append("this read-only check is not a backup or writer fence; stop every writer and verify recovery before live migration")
            report["ok"] = not report["errors"]
            return report
    finally:
        engine.dispose()


def compare_snapshot(report: dict, path: Path) -> None:
    try:
        baseline = json.loads(path.read_text())
        valid = baseline.get("format") == FORMAT and set(baseline["tables"]) == set(CHECKS)
        for item in baseline["tables"].values():
            valid = valid and type(item["count"]) is int and item["count"] >= 0 and bool(re.fullmatch(r"[0-9a-f]{64}", item["sha256"]))
        if baseline.get("instance_id") is not None:
            UUID(baseline["instance_id"])
        if 'authorization' in baseline:
            authority = baseline['authorization']
            valid = valid and isinstance(authority, dict) and set(authority) == {
                'workspaces', 'workspace_members', 'external_identities', 'external_grants', 'actor_delegations'}
            for item in authority.values():
                valid = valid and type(item['count']) is int and item['count'] >= 0 and bool(re.fullmatch(r'[0-9a-f]{64}', item['sha256']))
        if 'management' in baseline:
            valid = valid and set(baseline['management']) == {'revisions','receipts'}
            for item in baseline['management'].values():
                valid = valid and type(item['count']) is int and item['count'] >= 0 and bool(re.fullmatch(r'[0-9a-f]{64}', item['sha256']))
        if 'audit' in baseline:
            evidence = baseline['audit']
            valid = valid and set(evidence) == {'policy','permission_history'}
            policy = evidence['policy']
            valid = valid and set(policy) == {'security_retention_days','security_max_records'}
            valid = valid and type(policy['security_retention_days']) is int and 1 <= policy['security_retention_days'] <= 3650
            valid = valid and type(policy['security_max_records']) is int and 1 <= policy['security_max_records'] <= 1000000
            item = evidence['permission_history']
            valid = valid and type(item['count']) is int and item['count'] >= 0 and bool(re.fullmatch(r'[0-9a-f]{64}', item['sha256']))
        if 'imports' in baseline:
            valid = valid and set(baseline['imports']) == {'project_imports','project_import_batches','context_event_origins'}
            valid = valid and type(baseline['imports_completed']) is bool
            for item in baseline['imports'].values():
                valid = valid and type(item['count']) is int and item['count'] >= 0 and bool(re.fullmatch(r'[0-9a-f]{64}', item['sha256']))
        if not valid:
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError("invalid upgrade snapshot") from None
    differences = [name for name in CHECKS if baseline["tables"][name] != report["tables"].get(name)]
    if baseline.get("instance_id") is not None and baseline["instance_id"] != report.get("instance_id"):
        differences.append("instance_id")
    if 'authorization' in baseline:
        if baseline['authorization'] != report.get('authorization'):
            differences.append('authorization')
    elif report.get('collaboration_activated'):
        differences.append('collaboration_policy_requires_new_baseline')
    if 'audit' in baseline:
        if baseline['audit'] != report.get('audit'):
            differences.append('audit')
    elif report.get('audit') != {'policy': {'security_retention_days':30,'security_max_records':10000},
                                 'permission_history': _fingerprint(())}:
        differences.append('audit_evidence_requires_new_baseline')
    if 'management' in baseline:
        if baseline['management'] != report.get('management'): differences.append('management')
    elif report.get('management', {}).get('receipts', {}).get('count', 0):
        differences.append('management_evidence_requires_new_baseline')
    if 'imports' in baseline:
        if baseline['imports'] != report.get('imports') or baseline['imports_completed'] != report.get('imports_completed'):
            differences.append('imports')
    elif report.get('imports_completed') or any(item['count'] for item in report.get('imports', {}).values()):
        differences.append('imports_require_new_baseline')
    if 'lifecycle' in baseline:
        if baseline['lifecycle'] != report.get('lifecycle') or baseline['lifecycle_irreversible'] != report.get('lifecycle_irreversible'):
            differences.append('lifecycle')
    elif report.get('lifecycle_irreversible') or any(item['count'] for item in report.get('lifecycle', {}).values()):
        differences.append('lifecycle_requires_new_baseline')
    report["comparison"] = {"matches": not differences, "different": differences}
    if differences:
        report["ok"] = False
        report["errors"].append("integrity comparison differs; do not cut over until every difference is explained")


def write_snapshot(report: dict, path: Path) -> None:
    if not report["ok"]:
        raise ValueError("cannot save a failed upgrade check as a baseline")
    # This is an explicitly requested local artifact, never a credential or dump.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        json.dump(report, output, indent=2, sort_keys=True)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())
