"""Read-only checks and portable MCP client configuration."""
from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from contitext.auth import AuthenticationError
from contitext.config import ConfigurationError, Settings
from contitext.db import create_database_engine, create_session_factory
from contitext.models import Principal, Workspace, WorkspaceMember
from contitext.migrations import HEAD_REVISION


def doctor(*, connections_file=None) -> dict:
    checks = []
    from contitext.version_cli import local_report
    report = local_report()
    runtime = {'version': report['local']['version'], 'build_commit': report['local']['commit'],
        'built_at': report['local']['built_at'], 'install_method': report['installation']['install_method'],
        'update': report['update']}

    from contitext.connections import default_registry
    from contitext.undeliverable import all_reports
    from contitext.resolution import ResolutionError
    try: runtime['undeliverable'] = all_reports(connections_file or default_registry())
    except (OSError, ResolutionError): runtime['undeliverable'] = {'unavailable': True}

    def check(name, passed, detail):
        checks.append({"check": name, "ok": passed, "detail": detail})

    try:
        settings = Settings.from_env()
    except ConfigurationError as exc:
        return {**runtime, "ok": False, "checks": [{"check": "configuration", "ok": False, "detail": str(exc)}]}
    check("configuration", True, "PostgreSQL and token store configured")
    engine = create_database_engine(settings.database_url)
    try:
        with create_session_factory(engine)() as session:
            version = int(session.execute(text("SHOW server_version_num")).scalar_one())
            check("postgresql", version >= 160000, f"PostgreSQL {version // 10000}" if version >= 160000 else
                  f"PostgreSQL {version // 10000} found; 16 or newer is required")
            revision = session.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            check("schema", revision == HEAD_REVISION, f"{revision}, current" if revision == HEAD_REVISION else
                  f"{revision}; this release needs {HEAD_REVISION}")
            if revision != HEAD_REVISION:
                check("upgrade", False, "Rehearse the upgrade, then run contitext server upgrade (it backs up first); see docs/upgrading-to-0.8.md")
                return {**runtime, "ok": False, "checks": checks}
            from contitext.credentials import configured_token
            token = configured_token()
            if not token:
                check("mcp_identity", True, "agents sign in with their own credentials; "
                      "check one from its computer: contitext connection check")
                return {**runtime, "ok": all(item["ok"] for item in checks), "checks": checks}
            try:
                identity = settings.credential_resolver(create_session_factory(engine)).resolve(token)
                exists = session.get(Principal, identity.principal_id) is not None
                check("mcp_identity", exists, "Configured MCP credential must refer to a provisioned principal")
                if not exists:
                    return {**runtime, "ok": False, "checks": checks}
                memberships = session.execute(select(Workspace.slug, WorkspaceMember.role).join(
                    WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id,
                ).where(WorkspaceMember.principal_id == identity.principal_id).order_by(Workspace.slug)).all()
                check("workspace_membership", bool(memberships),
                      [{"workspace": slug, "role": role} for slug, role in memberships] or
                      "Ask a workspace owner to grant membership to this principal")
                compatibility = os.environ.get("CONTITEXT_COMPATIBILITY_WORKSPACE", "").strip()
                check("project_resolution", not compatibility or any(slug == compatibility for slug, _ in memberships),
                      "Use workspace/project; no short-ID alias configured" if not compatibility else
                      "Short IDs require membership in the configured compatibility workspace; qualified references remain available")
                from contitext.repository import Repository
                grants = Repository(create_session_factory(engine)).list_projects(identity).projects
                check("project_access", bool(grants), [{"project_id": p.project_id, "role": p.role.value} for p in grants] or
                      "Membership alone grants no project access. Ask for a project ACL or create your own project in an accessible workspace")
            except AuthenticationError:
                check("mcp_identity", False, "The configured credential is not valid, unexpired and non-revoked")
    except SQLAlchemyError:
        check("database", False, "Cannot check database; verify connectivity and run contitext server upgrade")
    finally:
        engine.dispose()
    return {**runtime, "ok": all(item["ok"] for item in checks), "checks": checks}


def client_config(args) -> dict:
    connection = getattr(args, 'connection', None)
    if connection is not None:
        from contitext.resolution import load_connection
        from contitext.runtime_paths import integration_python
        if not Path(connection).is_absolute() or not getattr(args, 'bridge', False):
            raise ValueError('--connection requires an absolute path and --bridge')
        if getattr(args, 'credential_file', None):
            raise ValueError('connection profiles cannot be combined with server configuration flags')
        load_connection(Path(connection))
        return {'mcpServers': {'contitext': {'command': integration_python(),
            'args': ['-I', '-m', 'contitext.cli', 'connect', '--connection', str(connection)]}}}
    if getattr(args, 'bridge', False):
        raise ValueError('--bridge requires --connection')
    # A self-run stdio server on this machine; secrets stay in the private dotenv files.
    credential_file = getattr(args, "credential_file", None)
    if credential_file and not Path(credential_file).is_absolute():
        raise ValueError("--credential-file must be an absolute path")
    config_file = getattr(args, "config_file", None)
    if not config_file or not Path(config_file).is_absolute():
        raise ValueError("provide an absolute --config-file path")
    command = [getattr(args, "executable", None) or "contitext", "--env-file", config_file]
    if credential_file:
        command += ["--env-file", credential_file]
    command += ["mcp"]
    return {"mcpServers": {"contitext": {"command": command[0], "args": command[1:]}}}
