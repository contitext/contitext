"""Create-only imports. Local operators and HTTP adapters share this service.

Staging contains untrusted history, never live projects. Activation commits the
project, origins, audit and receipt together, after a destination content check.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError

from contitext import audit, limits
from contitext.auth import (GrantDeniedError, PrincipalIdentity, ProjectNotFoundError,
                            active_principal, credential_identity)
from contitext.authority import credential_clause
from contitext.models import (ContextEvent, ContextEventOrigin, Credential, ExternalGrant,
    ExternalIdentity, Principal, Project, ProjectACL, ProjectImport, ProjectImportBatch,
    Workspace, WorkspaceMember, WorkspacePolicy)
from contitext.namespaces import ProjectResolver
from contitext.packages import (EventIndex, PackageError, content_line, encoded,
    json_object, manifest_document, same_point, scan, timestamp)

BATCH_BYTES = 1048576
STAGING_ALLOWANCE = 16777216
ACTIVE = ('staging', 'verified', 'activating')
EXPIRY = timedelta(days=7)


class ImportConflict(ValueError):
    """A safe, fixed diagnostic, without package content or other owners' data."""


class ImportJobChanged(ImportConflict):
    """A newer authenticated activation request superseded this worker lease."""


def mapped_id(prefix, ordinal):
    if not 1 <= ordinal < 2**64:
        raise PackageError('event ordinal is out of range')
    return UUID(int=(int(prefix, 16) << 64) | ordinal)


def _now(session):
    return session.scalar(select(func.clock_timestamp()))


def _fragment(body):
    value = json_object(body)
    if (set(value) != {'event_id', 'offset', 'text', 'complete'} or
        type(value['offset']) is not int or value['offset'] < 0 or
        type(value['complete']) is not bool or not isinstance(value['text'], str) or not value['text']):
        raise PackageError('invalid event fragment')
    try:
        value['event_id'] = str(UUID(value['event_id']))
    except (ValueError, TypeError, AttributeError):
        raise PackageError('invalid fragment event ID') from None
    return value


def staged_lines(session, item):
    """One wire batch plus one complete event in memory, irrespective of package size."""
    pending = bytearray()
    query = select(ProjectImportBatch.content, ProjectImportBatch.encoding, ProjectImportBatch.fragment).where(
        ProjectImportBatch.import_id == item.id).order_by(ProjectImportBatch.sequence)
    for body, encoding, fragment in session.execute(query.execution_options(yield_per=1)):
        if encoding == 'jsonl':
            if pending:
                raise PackageError('incomplete staged fragment')
            yield from body.splitlines(keepends=True)
        else:
            pending.extend(body)
            if len(pending) > item.manifest['events']['max_event_bytes']:
                raise PackageError('staged event exceeds declared size')
            if fragment['complete']:
                value = json_object(pending)
                if str(UUID(value.get('event_id', ''))) != fragment['event_id']:
                    raise PackageError('fragment event ID mismatch')
                yield bytes(pending)
                pending.clear()
    if pending:
        raise PackageError('incomplete staged fragment')


def _clear(session, item, state):
    session.execute(delete(ProjectImportBatch).where(ProjectImportBatch.import_id == item.id))
    item.state, item.partial_event, item.activation_identity = state, None, None
    item.stored_bytes = 0
    item.updated_at = _now(session)


def expire_imports(session, *, workspace_id=None, limit=100):
    """Operator maintenance and create-time fallback; active workers are not expired."""
    query = select(ProjectImport).where(ProjectImport.state.in_(('staging', 'verified')),
        ProjectImport.last_progress_at < func.clock_timestamp() - EXPIRY)
    if workspace_id is not None:
        query = query.where(ProjectImport.workspace_id == workspace_id)
    rows = session.scalars(query.order_by(ProjectImport.last_progress_at).limit(limit)
                           .with_for_update(skip_locked=True))
    count = 0
    for item in rows:
        _clear(session, item, 'expired')
        count += 1
    return count


class ImportService:
    def __init__(self, factory, *, local_operator=False, writer_fence_file=None):
        self.factory, self.local_operator = factory, local_operator
        self.fence = writer_fence_file or os.environ.get('CONTITEXT_WRITER_FENCE_FILE')

    def _writable(self):
        if self.fence and Path(self.fence).exists():
            from contitext.service import WriterFencedError
            raise WriterFencedError('import writers are fenced for database maintenance')

    @contextmanager
    def _transaction(self, identity, operation, *, write=True):
        if write:
            self._writable()
        try:
            with self.factory.begin() as session:
                session.execute(text("SET LOCAL TIME ZONE 'UTC'"))
                yield session
        except (GrantDeniedError, ProjectNotFoundError):
            audit.denied(self.factory, identity, operation)
            raise
        except IntegrityError:
            raise ImportConflict('import conflicts with current destination state; read status before retrying') from None

    def _workspace(self, session, identity, workspace_id):
        principal = active_principal(session, identity.principal_id)
        if principal.actor_kind not in ('human', 'legacy'):
            raise GrantDeniedError('only a workspace owner acting for themselves may import')
        identity.require_operation('project_import')
        workspace = session.scalar(select(Workspace).where(Workspace.id == workspace_id).with_for_update(read=True))
        member = session.scalar(select(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.principal_id == identity.principal_id).with_for_update(read=True))
        if workspace is None or workspace.lifecycle_state != 'active' or member is None or member.role != 'owner':
            raise ProjectNotFoundError('workspace not found')
        if workspace.authorization_policy == 'collaboration-v1' and principal.actor_kind != 'human':
            raise GrantDeniedError('collaboration import requires a classified human owner')
        if identity.workspace_ids is not None and workspace_id not in identity.workspace_ids:
            raise GrantDeniedError('credential does not permit this workspace')
        if identity.project_ids is not None:
            raise GrantDeniedError('project-scoped credentials cannot import new projects')
        if not self.local_operator:
            if workspace.authorization_policy == 'collaboration-v1' or identity.authorization_policy == 'collaboration-v1':
                allowed = session.scalar(select(Principal.id).select_from(Principal).join(Workspace, Workspace.id == workspace_id).where(
                    Principal.id == principal.id, Workspace.id == workspace_id,
                    credential_clause(identity, 'project_import', project=False, only_human=True)))
                if allowed is None:
                    raise GrantDeniedError('credential does not permit project import')
            elif identity.credential_kind in ('database', 'external'):
                table = Credential if identity.credential_kind == 'database' else ExternalGrant
                query = select(table).where(table.id == identity.credential_id, table.revoked_at.is_(None),
                    (table.expires_at.is_(None) | (table.expires_at > func.clock_timestamp())))
                if table is Credential:
                    query = query.where(table.principal_id == principal.id)
                else:
                    query = query.join(ExternalIdentity).where(ExternalIdentity.principal_id == principal.id)
                credential = session.scalar(query)
                if (credential is None or credential.authorization_policy != 'legacy-v1' or
                    (credential.operations is not None and 'project_import' not in credential.operations) or
                    (credential.workspace_ids is not None and str(workspace_id) not in credential.workspace_ids) or
                    (identity.resource is not None and credential.resource != identity.resource) or
                    credential.project_ids is not None):
                    raise GrantDeniedError('credential no longer permits project import')
        policy = session.get(WorkspacePolicy, workspace_id)
        if policy is not None and policy.suspended_at is not None:
            raise GrantDeniedError('workspace is suspended')
        session.info['contitext_audit_workspace_policy'] = workspace.authorization_policy
        return workspace, member

    def _item(self, session, identity, import_id, *, write=True, allow_expired=False, admit_request=True):
        # Probe only caller-owned IDs; take principal/workspace locks before the import.
        workspace_id = session.scalar(select(ProjectImport.workspace_id).where(
            ProjectImport.id == import_id, ProjectImport.creator_principal_id == identity.principal_id))
        if workspace_id is None:
            raise ProjectNotFoundError('import not found')
        workspace, member = self._workspace(session, identity, workspace_id)
        query = select(ProjectImport).where(ProjectImport.id == import_id,
            ProjectImport.creator_principal_id == identity.principal_id)
        item = session.scalar(query.with_for_update() if write else query)
        if item is None:
            raise ProjectNotFoundError('import not found')
        if admit_request:
            limits.admit(session, workspace_id)
        if write and not allow_expired and item.state in ('staging', 'verified') and item.last_progress_at < _now(session) - EXPIRY:
            raise ImportConflict('import expired; create a new import')
        return item, workspace, member

    def _audit(self, session, identity, operation, item=None, *, workspace_id=None, manifest=None):
        manifest = item.manifest if item is not None else manifest
        targets = dict(workspace_id=item.workspace_id if item is not None else workspace_id,
                       import_id=item.id if item is not None else None,
                       import_events=manifest['events']['count'], import_bytes=manifest['events']['bytes'],
                       visibility='workspace')
        method = audit.operator_success if self.local_operator else audit.success
        method(session, identity=identity, operation=operation, **targets)

    @staticmethod
    def _status(item, workspace):
        return {'import_id': str(item.id), 'state': item.state, 'destination': f'{workspace.slug}/{item.slug}',
            'next_sequence': item.next_sequence, 'received_sequences': [0, item.next_sequence - 1] if item.next_sequence else None,
            'received_bytes': item.received_bytes, 'received_events': item.received_events,
            'wire_bytes': item.wire_bytes, 'stored_bytes': item.stored_bytes, 'partial_event': item.partial_event,
            'expires_at': (item.last_progress_at + EXPIRY).isoformat() if item.state in ('staging', 'verified') else None,
            'mapping_mode': item.mapping_mode, 'report': item.report, 'last_error': item.last_error}

    @staticmethod
    def _quota(session, workspace_id, manifest, *, inserted=False):
        policy = limits.policy(session, workspace_id)
        if policy is None:
            return
        counts = session.execute(text('''SELECT count(*),coalesce(sum(octet_length(row_to_json(e)::text)),0)
            FROM context_events e JOIN projects p ON e.project_id=p.id WHERE p.workspace_id=:w'''), {'w': workspace_id}).one()
        origin_bytes = session.scalar(text('''SELECT coalesce(sum(octet_length(row_to_json(o)::text)),0)
            FROM context_event_origins o JOIN context_events e ON e.event_id=o.event_id
            JOIN projects p ON p.id=e.project_id WHERE p.workspace_id=:w'''), {'w': workspace_id})
        count = session.scalar(select(func.count()).select_from(Project).where(Project.workspace_id == workspace_id))
        if count + (not inserted) > policy.max_projects:
            raise limits.ResourceLimitError('workspace_project_limit')
        if counts[0] + (0 if inserted else manifest['events']['count']) > policy.max_events:
            raise limits.ResourceLimitError('workspace_event_limit')
        if counts[1] + origin_bytes + (0 if inserted else manifest['events']['bytes']) > policy.max_storage_bytes:
            raise limits.ResourceLimitError('workspace_storage_limit')
        if not inserted and manifest['events']['max_event_bytes'] > policy.max_event_bytes:
            raise limits.ResourceLimitError('event_size_limit')

    def create(self, identity, import_id, destination, manifest, *, display_name=None, dry_run=False):
        manifest = manifest_document(manifest)
        import_id = UUID(str(import_id))
        workspace_slug, slug = ProjectResolver('').split(destination)
        name = display_name if display_name is not None else manifest['source']['display_name']
        if not isinstance(name, str) or not name.strip() or len(name) > 256:
            raise ValueError('display name must contain 1 to 256 characters')
        digest = hashlib.sha256(encoded({'destination': destination, 'name': name, 'manifest': manifest})).hexdigest()
        with self._transaction(identity, 'project_import_preview' if dry_run else 'project_import_create') as session:
            workspace_id = session.scalar(select(Workspace.id).where(Workspace.slug == workspace_slug))
            workspace, _ = self._workspace(session, identity, workspace_id)
            if not dry_run:
                limits.admit(session, workspace.id)
            # Serialize quota, reservations and same-ID first-request retries.
            limits.serialize_growth(session, workspace.id)
            existing = session.get(ProjectImport, import_id)
            if existing is not None:
                if existing.creator_principal_id != identity.principal_id or existing.workspace_id != workspace.id:
                    raise ImportConflict('import ID is unavailable')
                if existing.request_hash != digest:
                    raise ImportConflict('import ID was already used for a different request')
                return self._status(existing, workspace)
            if not dry_run:
                expire_imports(session, workspace_id=workspace.id)
                session.flush()
            if session.scalar(select(Project.id).where(Project.workspace_id == workspace.id, Project.slug == slug)):
                raise ImportConflict('destination project already exists')
            active = select(ProjectImport.id).where(ProjectImport.workspace_id == workspace.id, ProjectImport.state.in_(ACTIVE))
            # An expired staging row is ignored for preview, without mutating it.
            if dry_run:
                active = active.where((ProjectImport.state == 'activating') | (ProjectImport.last_progress_at >= _now(session) - EXPIRY))
            if session.scalar(active):
                raise ImportConflict('workspace already has an active import')
            self._quota(session, workspace.id, manifest)
            report = {'source': manifest['source'], 'high_water': manifest['high_water'], 'package': manifest['events'],
                'not_imported': ['membership', 'ACLs', 'credentials', 'delegations', 'audit', 'conversation bindings'],
                'authorship_verified': False, 'later_appends_excluded': True}
            if dry_run:
                self._audit(session, identity, 'project_import_preview', workspace_id=workspace.id, manifest=manifest)
                return {'dry_run': True, 'destination': destination, 'plan': report}
            item = ProjectImport(id=import_id, workspace_id=workspace.id, creator_principal_id=identity.principal_id,
                slug=slug, display_name=name, manifest=manifest, request_hash=digest, mapping_prefix=secrets.token_hex(8), report=report)
            session.add(item)
            session.flush()
            self._audit(session, identity, 'project_import_create', item)
            return self._status(item, workspace)

    def status(self, identity, import_id):
        with self._transaction(identity, 'project_import_status', write=False) as session:
            item, workspace, _ = self._item(session, identity, import_id, write=False)
            return self._status(item, workspace)

    def upload(self, identity, import_id, sequence, body, sha256, *, encoding='jsonl'):
        # Commit admission independently of batch validation: rejected or repeated
        # data must not roll back its rate-limit accounting.
        with self._transaction(identity, 'project_import_upload', write=False) as session:
            self._item(session, identity, import_id, write=False)
        if type(sequence) is not int or sequence < 0 or sequence >= 2**63 or not isinstance(body, bytes) or not 0 < len(body) <= BATCH_BYTES:
            raise PackageError('invalid batch size or sequence')
        if encoding not in ('jsonl', 'fragment') or hashlib.sha256(body).hexdigest() != sha256:
            raise PackageError('batch hash or encoding mismatch')
        with self._transaction(identity, 'project_import_upload') as session:
            item, workspace, _ = self._item(session, identity, import_id, admit_request=False)
            previous = session.get(ProjectImportBatch, (import_id, sequence))
            if previous is not None:
                if previous.sha256 != sha256 or previous.encoding != encoding:
                    raise ImportConflict('batch sequence already contains different data')
                return self._status(item, workspace)
            if item.state != 'staging' or sequence != item.next_sequence:
                raise ImportConflict('expected the next consecutive batch of a staging import')
            policy = limits.policy(session, workspace.id)
            maximum = item.manifest['events']['bytes'] + STAGING_ALLOWANCE
            if policy is not None:
                maximum = min(maximum, policy.max_storage_bytes)
            pending = item.partial_event
            stored, descriptor = body, None
            if encoding == 'jsonl':
                if pending or not body.endswith(b'\n'):
                    raise PackageError('batch must contain complete JSONL events')
                lines = body.splitlines(keepends=True)
                for line in lines:
                    json_object(line)
                    if not line.endswith(b'\n') or line.endswith(b'\r\n') or len(line) > item.manifest['events']['max_event_bytes']:
                        raise PackageError('invalid event line size or ending')
                added_bytes, added_events = len(body), len(lines)
            else:
                part = _fragment(body)
                pending = pending or {'event_id': part['event_id'], 'offset': 0, 'bytes': 0}
                if pending['event_id'] != part['event_id'] or pending['offset'] != part['offset']:
                    raise PackageError('fragment must continue the current event in order')
                raw = part['text'].encode('utf-8')
                stored, descriptor = raw, {key: value for key, value in part.items() if key != 'text'}
                if b'\n' in raw[:-1] or b'\r' in raw or raw.endswith(b'\n') != part['complete']:
                    raise PackageError('fragment must contain exactly one JSONL event')
                pending = {'event_id': pending['event_id'], 'offset': pending['offset'] + len(part['text']),
                           'bytes': pending['bytes'] + len(raw)}
                if pending['bytes'] > item.manifest['events']['max_event_bytes']:
                    raise PackageError('fragment exceeds declared event size')
                added_bytes, added_events = len(raw), int(part['complete'])
                if part['complete']:
                    pending = None
            if (item.received_bytes + added_bytes > item.manifest['events']['bytes'] or
                    item.received_events + added_events > item.manifest['events']['count']):
                raise PackageError('upload exceeds declared package contents')
            # Store fragment text once, without another layer of JSON escaping.
            # Charge a fixed row allowance as well as content/descriptor bytes so
            # arbitrarily tiny fragments cannot create unbounded staging rows.
            storage = len(stored) + (len(encoded(descriptor)) if descriptor else 0) + 256
            if item.stored_bytes + storage > maximum:
                raise limits.ResourceLimitError('import_staging_limit')
            session.add(ProjectImportBatch(import_id=item.id, sequence=sequence, sha256=sha256,
                                           length=len(stored), encoding=encoding, content=stored, fragment=descriptor))
            item.received_bytes += added_bytes
            item.received_events += added_events
            item.wire_bytes += len(body)
            item.stored_bytes += storage
            item.next_sequence += 1
            item.partial_event = pending
            item.last_progress_at = item.updated_at = _now(session)
            session.flush()
            return self._status(item, workspace)

    @contextmanager
    def _verified(self, session, item):
        with TemporaryDirectory(prefix='contitext-import-') as directory, closing(EventIndex(directory)) as index:
            stats, high = scan(staged_lines(session, item), index, reference=item.manifest['source']['reference'], expected=item.manifest['events'])
            wanted = item.manifest['high_water']
            if not same_point(high, wanted):
                raise PackageError('staged high-water mark mismatch')
            yield index, stats

    @staticmethod
    def _mapping_mode(session, index):
        # Fixed-size probes avoid a parameter list proportional to the package.
        cursor = index.db.execute('SELECT id FROM events ORDER BY ordinal')
        while rows := cursor.fetchmany(500):
            if session.scalar(select(ContextEvent.event_id).where(ContextEvent.event_id.in_([UUID(r[0]) for r in rows])).limit(1)):
                return 'ordinal-v1'
        return 'preserved'

    def finalize(self, identity, import_id):
        with self._transaction(identity, 'project_import_finalize') as session:
            session.execute(text("SET LOCAL statement_timeout='10min'"))
            item, workspace, _ = self._item(session, identity, import_id)
            if item.state in ('verified', 'activating', 'completed'):
                return self._status(item, workspace)
            if item.state != 'staging' or item.partial_event:
                raise ImportConflict('import is not ready to verify')
            self._quota(session, workspace.id, item.manifest)
            with self._verified(session, item) as (index, stats):
                item.mapping_mode = self._mapping_mode(session, index)
                destination_bytes = self._measure_destination(session, item)
                item.report = {**item.report, 'staged': stats, 'mapping_mode': item.mapping_mode,
                               'destination_stored_bytes': destination_bytes, 'package_context': index.context_ids(),
                               'outside_references': index.outside()}
            item.state = 'verified'
            item.last_progress_at = item.updated_at = _now(session)
            self._audit(session, identity, 'project_import_finalize', item)
            return self._status(item, workspace)

    @staticmethod
    def _measure_destination(session, item):
        """Measure the actual destination row shape before any project exists."""
        policy = limits.policy(session, item.workspace_id)
        total, oversized, oversized_count = 0, [], 0
        pending, pending_bytes = [], 0
        def measure():
            nonlocal total, oversized_count
            if not pending:
                return
            query = text('''SELECT e.event_id,octet_length(row_to_json(e)::text)+octet_length(row_to_json(o)::text)
                FROM jsonb_array_elements(CAST(:rows AS jsonb)) v,
                LATERAL jsonb_populate_record(NULL::context_events,v->'event') e,
                LATERAL jsonb_populate_record(NULL::context_event_origins,v->'origin') o''')
            for identifier, size in session.execute(query, {'rows': encoded(pending).decode()}):
                total += size
                if policy and size > policy.max_event_bytes:
                    oversized_count += 1
                    if len(oversized) < 100:
                        oversized.append(str(identifier))
            pending.clear()
        for line in staged_lines(session, item):
            event = json_object(line)
            origin = event.get('origin') or {'source_instance_id': item.manifest['source']['instance_id'],
                'source_event_id': event['event_id'], 'source_principal_id': event['principal_id'],
                'source_provenance': event['provenance'], 'source_authentication': event['authentication']}
            origin = {**origin, 'event_id': event['event_id'], 'import_id': str(item.id), 'package_event_id': event['event_id']}
            # UUID substitutions and remapped reference UUIDs retain their length.
            row = {**event, 'project_id': str(UUID(int=0)), 'principal_id': str(item.creator_principal_id), 'authentication': None}
            row.pop('origin', None)
            row.pop('provenance', None)
            value = {'event': row, 'origin': origin}
            size = len(encoded(value))
            if pending and (pending_bytes + size > BATCH_BYTES or len(pending) >= 500):
                measure()
                pending_bytes = 0
            pending.append(value)
            pending_bytes += size
        measure()
        if oversized_count:
            raise ImportConflict(f'destination per-event limit exceeded ({oversized_count} events; first 100 IDs): '+', '.join(oversized))
        if policy:
            adjusted = {**item.manifest, 'events': {**item.manifest['events'], 'bytes': total}}
            ImportService._quota(session, item.workspace_id, adjusted)
        return total

    def queue(self, identity, import_id, *, worker_id=None, expires_at=None):
        with self._transaction(identity, 'project_import_activate') as session:
            item, workspace, _ = self._item(session, identity, import_id)
            if item.state == 'completed':
                return self._status(item, workspace)
            if item.state not in ('verified', 'activating'):
                raise ImportConflict('verify the import before activation')
            # Opaque references only. External/config authorization is supplied
            # afresh in memory by the authenticated request, never persisted.
            item.activation_identity = {'principal_id': str(identity.principal_id),
                'credential_id': str(identity.credential_id) if identity.credential_id else None,
                'credential_kind': identity.credential_kind, 'resource': identity.resource,
                'worker_id': worker_id if identity.credential_kind != 'database' else None,
                'lease_expires_at': min(_now(session).timestamp()+60, expires_at) if expires_at is not None else _now(session).timestamp()+60}
            item.state, item.last_error = 'activating', None
            item.updated_at = _now(session)
            return self._status(item, workspace)

    def activate(self, identity, import_id, *, expected_identity=None):
        """Worker/local path: one transaction, with fresh authority and all-or-nothing visibility."""
        with self._transaction(identity, 'project_import_activate') as session:
            # Import workers may legitimately exceed interactive request limits.
            # These SET LOCAL values cannot affect unrelated pooled requests.
            session.execute(text("SET LOCAL statement_timeout='30min'"))
            item, workspace, member = self._item(session, identity, import_id, admit_request=False)
            if item.state == 'completed':
                return self._status(item, workspace)
            if expected_identity is not None and item.activation_identity != expected_identity:
                raise ImportJobChanged('activation authorization changed; a newer request owns this job')
            if item.state not in ('verified', 'activating'):
                raise ImportConflict('verify the import before activation')
            limits.serialize_growth(session, workspace.id)
            if session.scalar(select(Project.id).where(Project.workspace_id == workspace.id, Project.slug == item.slug)):
                raise ImportConflict('destination project already exists')
            self._quota(session, workspace.id, item.manifest)
            with self._verified(session, item) as (index, stats):
                mode = self._mapping_mode(session, index)
                if mode != item.mapping_mode:
                    raise ImportConflict('event collisions changed after verification; abort and create a new import')
                def destination_id(source):
                    source = str(source)
                    ordinal = index.ordinal(str(UUID(source)))
                    if mode == 'preserved' or ordinal is None:
                        return UUID(source)
                    return mapped_id(item.mapping_prefix, ordinal)
                project = Project(id=uuid4(), workspace_id=workspace.id, slug=item.slug, display_name=item.display_name,
                                  status=item.manifest['source']['status'], created_at=timestamp(item.manifest['source']['created_at']))
                session.add(project)
                session.flush()
                session.add(ProjectACL(project_id=project.id, principal_id=identity.principal_id,
                                       role='owner', membership_generation=member.generation))
                event_rows, origin_rows, buffered = [], [], 0
                def insert_rows():
                    if event_rows:
                        # Global event PK conflicts roll the entire activation
                        # back, including a collision racing the earlier probe.
                        session.execute(ContextEvent.__table__.insert(), event_rows)
                        session.execute(ContextEventOrigin.__table__.insert(), origin_rows)
                        event_rows.clear()
                        origin_rows.clear()
                for line in staged_lines(session, item):
                    event = json_object(line)
                    source_id = UUID(event['event_id'])
                    identifier = destination_id(source_id)
                    metadata = event.get('event_metadata')
                    if metadata:
                        metadata = dict(metadata)
                        for key in ('supersedes', 'resolves'):
                            if metadata.get(key) and index.ordinal(str(UUID(metadata[key]))) is not None:
                                metadata[key] = str(destination_id(metadata[key]))
                    values = {key: event[key] for key in ('scope_id', 'session_id', 'agent_id', 'source_kind',
                              'source_id', 'event_kind', 'payload', 'idempotency_key')}
                    row = dict(event_id=identifier, project_id=project.id, principal_id=identity.principal_id,
                        authentication=None, created_at=timestamp(event['created_at']), event_metadata=metadata, **values)
                    origin = event.get('origin') or {'source_instance_id': item.manifest['source']['instance_id'],
                        'source_event_id': event['event_id'], 'source_principal_id': event['principal_id'],
                        'source_provenance': event['provenance'], 'source_authentication': event['authentication']}
                    size = len(line) + len(encoded(origin)) + 256
                    if event_rows and (buffered + size > BATCH_BYTES or len(event_rows) >= 500):
                        insert_rows()
                        buffered = 0
                    event_rows.append(row)
                    origin_rows.append(dict(event_id=identifier, import_id=item.id, package_event_id=source_id,
                        **{k: UUID(v) if k in ('source_instance_id', 'source_event_id', 'source_principal_id') else v for k, v in origin.items()}))
                    buffered += size
                insert_rows()
                session.flush()
                # The target is read back in the order consumed by context assembly.
                digest = hashlib.sha256()
                def reverse(value):
                    if mode == 'preserved':
                        return value
                    number = UUID(value).int
                    if number >> 64 == int(item.mapping_prefix, 16):
                        return index.source_id(number & (2**64 - 1)) or value
                    return value
                query = select(ContextEvent).where(ContextEvent.project_id == project.id).order_by(ContextEvent.created_at, ContextEvent.event_id)
                for event in session.scalars(query.execution_options(yield_per=100)):
                    values = {column.name: getattr(event, column.name) for column in ContextEvent.__table__.columns}
                    values['created_at'] = event.created_at.isoformat()
                    digest.update(content_line(values, reverse=reverse))
                if digest.hexdigest() != item.manifest['events']['content_sha256']:
                    raise PackageError('activated content digest differs from the package')
                policy = limits.policy(session, workspace.id)
                if policy:
                    oversized = list(session.scalars(text('''SELECT e.event_id FROM context_events e
                        JOIN context_event_origins o ON o.event_id=e.event_id WHERE e.project_id=:p
                        AND octet_length(row_to_json(e)::text)+octet_length(row_to_json(o)::text)>:maximum
                        ORDER BY e.created_at,e.event_id LIMIT 100'''), {'p': project.id, 'maximum': policy.max_event_bytes}))
                    if oversized:
                        raise ImportConflict('destination per-event limit exceeded: ' + ', '.join(map(str, oversized)))
                self._quota(session, workspace.id, item.manifest, inserted=True)
                from contitext.assembly import event_selection
                from contitext.repository import Repository
                context = {}
                for key, kind in (('status', 'checkpoint'), ('latest_handoff', 'handoff')):
                    event = session.scalar(event_selection(project.id, kind, limit=1))
                    context[key] = Repository._event_result(event, f'{workspace.slug}/{project.slug}').model_dump(mode='json') if event else None
                if {key: reverse(value['event_id']) if value else None for key,value in context.items()} != index.context_ids():
                    raise PackageError('activated context selection differs from the package')
                actual = session.execute(text('''SELECT e.event_kind,count(*),
                    sum(octet_length(row_to_json(e)::text)+octet_length(row_to_json(o)::text))
                    FROM context_events e JOIN context_event_origins o ON o.event_id=e.event_id
                    WHERE e.project_id=:project GROUP BY e.event_kind'''), {'project': project.id}).all()
                actual_kinds = {**dict.fromkeys(stats['kinds'], 0), **{kind: count for kind,count,_ in actual}}
                if actual_kinds != stats['kinds']:
                    raise PackageError('activated event counts differ from the package')
                # The report includes selected IDs, not a second copy of event content.
                item.report = {**item.report, 'activated': {'count': sum(actual_kinds.values()), 'kinds': actual_kinds,
                    'stored_bytes': sum(int(size) for _,_,size in actual),
                    'content_sha256': digest.hexdigest(), 'first_created_at': stats['first_created_at'],
                    'last_created_at': stats['last_created_at']}, 'context': {
                        k: {'event_id': v['event_id'], 'source_event_id': reverse(v['event_id'])} if v else None for k,v in context.items()},
                    'project_id': str(project.id), 'next_steps': ['Share access explicitly.',
                        f'contitext: use --connection <destination> {workspace.slug}/{project.slug}']}
            _clear(session, item, 'completed')
            self._audit(session, identity, 'project_import_activate', item)
            session.flush()
            return self._status(item, workspace)

    def abort(self, identity, import_id):
        with self._transaction(identity, 'project_import_abort') as session:
            item, workspace, _ = self._item(session, identity, import_id, allow_expired=True)
            if item.state == 'completed':
                raise ImportConflict('completed imports cannot be aborted; the project follows its normal lifecycle')
            if item.state not in ('aborted', 'expired'):
                _clear(session, item, 'aborted')
                self._audit(session, identity, 'project_import_abort', item)
            return self._status(item, workspace)
