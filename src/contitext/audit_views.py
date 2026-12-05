"""Independent authorization for event, permission and security audit surfaces."""
from __future__ import annotations

import base64
from datetime import datetime
import json
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text, tuple_

from contitext.actors import require_human_operation
from contitext.audit import audited, audited_operator_read, operator_success, transaction
from contitext.auth import AuthenticationError, GrantDeniedError, ProjectNotFoundError, active_principal
from contitext.models import AuditPolicy, OperationAudit, Workspace, WorkspaceMember
from contitext.namespaces import ProjectResolver, validate_slug
from contitext.operator_v1 import Operation, OperatorV1


class AuditRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    correlation_id: UUID
    instance_id: UUID
    principal_id: UUID | None
    actor_kind: str
    sponsor_principal_id: UUID | None
    credential_id: UUID | None
    credential_kind: str
    credential_policy: str | None
    workspace_policy: str | None
    delegation_id: UUID | None
    operator_reference: UUID | None
    workspace_id: UUID | None
    project_id: UUID | None
    event_id: UUID | None
    import_id: UUID | None = None
    import_events: int | None = None
    import_bytes: int | None = None
    subject_principal_id: UUID | None
    subject_credential_id: UUID | None
    subject_credential_kind: str | None
    related_credential_id: UUID | None
    previous_role: str | None
    new_role: str | None
    authorization_revision: UUID | None
    operation: str
    outcome: str
    visibility: str
    created_at: datetime


class AuditPage(BaseModel):
    records: list[AuditRecord]
    next_cursor: str | None


def _page(session, statement, viewer, scope, *, limit, cursor):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('audit page size must be between 1 and 100')
    identity = [str(viewer), *map(str, scope)]
    if cursor is not None:
        try:
            if len(cursor) > 2048:
                raise ValueError
            data = json.loads(base64.b64decode(cursor + '=' * (-len(cursor) % 4), altchars=b'-_', validate=True))
            stamp, identifier = datetime.fromisoformat(data['after'][0]), UUID(data['after'][1])
            if data['viewer_scope'] != identity or stamp.tzinfo is None:
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            raise ValueError('invalid audit cursor') from None
        statement = statement.where(tuple_(OperationAudit.created_at, OperationAudit.id) < (stamp, identifier))
    rows = list(session.scalars(statement.order_by(OperationAudit.created_at.desc(), OperationAudit.id.desc()).limit(limit + 1)))
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = base64.urlsafe_b64encode(json.dumps({'viewer_scope': identity,
            'after': [last.created_at.isoformat(), str(last.id)]}).encode()).decode().rstrip('=')
    return AuditPage(records=[AuditRecord.model_validate(row) for row in rows[:limit]], next_cursor=next_cursor)


class AuditReader:
    def __init__(self, session_factory):
        self._session_factory = session_factory

    @audited('audit_project')
    def project(self, identity, reference, *, limit=100, cursor=None) -> AuditPage:
        identity.require_operation('audit_project')
        if identity.authorization_policy != 'collaboration-v1':
            raise GrantDeniedError('current human collaboration authority is required')
        with transaction(self._session_factory, identity, 'audit_project') as session:
            project = ProjectResolver().resolve(session, identity, reference, 'owner', operation='audit_project')
            return _page(session, select(OperationAudit).where(OperationAudit.visibility == 'project',
                OperationAudit.project_id == project.id), identity.principal_id, ['project', project.id], limit=limit, cursor=cursor)

    @audited('audit_workspace')
    def workspace(self, identity, slug, *, limit=100, cursor=None) -> AuditPage:
        identity.require_operation('audit_workspace')
        with transaction(self._session_factory, identity, 'audit_workspace') as session:
            active_principal(session, identity.principal_id)
            workspace = session.scalar(select(Workspace).join(WorkspaceMember).where(
                Workspace.slug == validate_slug(slug), WorkspaceMember.principal_id == identity.principal_id,
                WorkspaceMember.role == 'owner').with_for_update(read=True, of=(Workspace, WorkspaceMember)))
            if workspace is None:
                raise ProjectNotFoundError('workspace not found')
            require_human_operation(session, identity, {workspace.id}, 'audit_workspace')
            session.info['contitext_audit_target'] = {'workspace_id': workspace.id}
            session.info['contitext_audit_workspace_policy'] = workspace.authorization_policy
            return _page(session, select(OperationAudit).where(OperationAudit.visibility == 'workspace',
                OperationAudit.workspace_id == workspace.id), identity.principal_id, ['workspace', workspace.id], limit=limit, cursor=cursor)


class SecurityPolicyRequest(Operation):
    expected_updated_at: datetime
    security_retention_days: int = Field(ge=1, le=3650, strict=True)
    security_max_records: int = Field(ge=1, le=1000000, strict=True)


class SecurityPolicyResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    security_retention_days: int
    security_max_records: int
    updated_at: datetime
    last_pruned_at: datetime


class AuditOperatorV1:
    """Separate read/maintenance allowlists; no identity administration methods."""
    def __init__(self, session_factory, *, allowed_actors, management_actors=frozenset()):
        self.session_factory = session_factory
        self.allowed_actors = frozenset(allowed_actors)
        self._maintenance = OperatorV1(session_factory, allowed_actors=frozenset(management_actors)) if management_actors else None

    def _run(self, action, request, execute):
        if self._maintenance is None:
            from contitext.audit import denied
            denied(self.session_factory, None, action)
            raise AuthenticationError('audit maintenance actor is not authorized')
        return self._maintenance._run(action, request, execute)

    def _reader(self, actor):
        if actor not in self.allowed_actors:
            raise AuthenticationError('security audit reader is not authorized')

    @audited_operator_read('audit.policy')
    def policy(self, *, actor) -> SecurityPolicyResult:
        self._reader(actor)
        with self.session_factory.begin() as session:
            result = SecurityPolicyResult.model_validate(session.get(AuditPolicy, 1))
            operator_success(session, 'audit.policy', actor=actor)
            return result

    def configure(self, request: SecurityPolicyRequest) -> SecurityPolicyResult:
        def execute(session):
            session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('contitext:security-audit-capacity',0))"))
            policy = session.scalar(select(AuditPolicy).where(AuditPolicy.singleton == 1).with_for_update())
            if policy.updated_at != request.expected_updated_at:
                raise ValueError('audit policy changed; review the current revision')
            policy.security_retention_days = request.security_retention_days
            policy.security_max_records = request.security_max_records
            policy.updated_at = session.scalar(text('SELECT clock_timestamp()'))
            session.flush()
            session.execute(text('SELECT public.contitext_prune_security_audit(false)'))
            session.refresh(policy)
            return SecurityPolicyResult.model_validate(policy).model_dump(mode='json')
        return SecurityPolicyResult.model_validate(self._run('audit.configure', request, execute))

    def prune(self, request: Operation) -> dict:
        def execute(session):
            removed = session.scalar(text('SELECT public.contitext_prune_security_audit(false)'))
            return {'removed_security_records': removed}
        return self._run('audit.prune', request, execute)

    @audited_operator_read('audit.security')
    def security(self, *, actor, limit=100, cursor=None) -> AuditPage:
        self._reader(actor)
        # A read never returns expired records, even before the maintenance job's
        # next prune. Operators must schedule prune for finite at-rest retention.
        with self.session_factory.begin() as session:
            statement = select(OperationAudit).where(OperationAudit.visibility == 'security',
                OperationAudit.created_at >= text("clock_timestamp()-(SELECT make_interval(days=>security_retention_days) FROM audit_policy WHERE singleton=1)"))
            from contitext.audit import _instance
            from uuid import uuid5
            viewer = uuid5(_instance(session), 'operator:' + actor)
            result = _page(session, statement, viewer, ['security'], limit=limit, cursor=cursor)
            operator_success(session, 'audit.security', actor=actor)
            return result
