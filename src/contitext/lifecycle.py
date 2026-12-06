"""Reversible lifecycle and explicitly authorized human management operations.

No function in this module is an MCP tool. Receipts contain identifiers and
state, never context contents. Workspace trash overlays project state.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select, text

from contitext import audit
from contitext.auth import AuthenticationError, GrantDeniedError, ProjectNotFoundError, active_principal
from contitext.models import (Credential, ExternalGrant, ExternalIdentity, LifecycleOperation,
    Principal, Project, ProjectACL, Workspace, WorkspaceMember, WorkspacePolicy)
from contitext.namespaces import ProjectResolver, validate_slug
from contitext.repository import IdempotencyConflictError
from contitext.management_v1 import ManagementConflictError, OwnershipDependencyError

DESTRUCTIVE = frozenset({'project_delete', 'workspace_delete', 'account_delete'})


class LifecycleUnavailable(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def require_available(workspace, project, reference, *, write=False):
    target = workspace if workspace.lifecycle_state == 'deleted' else project
    if target.lifecycle_state == 'deleted':
        date = target.lifecycle_changed_at.date().isoformat()
        deadline = target.purge_after.date().isoformat()
        raise LifecycleUnavailable('project_deleted',
            f'{reference} was deleted on {date}. Its owner can restore it until {deadline}.')
    if write and project.lifecycle_state == 'archived':
        raise LifecycleUnavailable('project_archived',
            f'{reference} is archived and read-only. Unarchive it to write: contitext: unarchive {reference}')


class Change(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    operation_id: UUID
    expected_revision: UUID
    expected_membership_revision: UUID
    expected_access_revision: UUID | None = None
    confirm: str | None = Field(default=None, max_length=257)
    purge_confirm: str | None = Field(default=None, max_length=257)
    remove_members: bool = False


def retention_days(name, default):
    value = int(os.environ.get(name, str(default)))
    if not 1 <= value <= 365:
        raise ValueError(f'{name} must be between 1 and 365 days')
    return value


def current_credential(session, identity, operation=None, *, destructive=False):
    """Recheck live rows; cached identity fields are never grants."""
    principal = active_principal(session, identity.principal_id)
    if principal.actor_kind != 'human' or identity.authorization_policy != 'collaboration-v1':
        raise GrantDeniedError('an explicitly classified human credential is required')
    table = {'database': Credential, 'external': ExternalGrant}.get(identity.credential_kind)
    if table is None or identity.credential_id is None:
        raise GrantDeniedError('a current, explicitly scoped credential is required')
    query = select(table).where(table.id == identity.credential_id)
    if table is Credential:
        query = query.where(table.principal_id == principal.id)
    else:
        query = query.join(ExternalIdentity).where(ExternalIdentity.principal_id == principal.id)
    row = session.scalar(query.with_for_update(read=True, of=table))
    now = datetime.now(timezone.utc)
    if (row is None or row.revoked_at is not None or row.expires_at is None or row.expires_at <= now
        or row.authorization_policy != 'collaboration-v1'
        or row.classification_revision != principal.classification_revision
        or row.delegation_id is not None or row.delegation_revision is not None
        or not identity.resource or row.resource != identity.resource
        or (operation is not None and operation not in (row.operations or ()))
        or (destructive and row.purpose != 'human_management')):
        raise GrantDeniedError('this operation requires a live human management credential with an explicit grant')
    return row


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def purge_project(session, project):
    """Caller holds the workspace and project locks and has authorized purge."""
    from contitext.models import ActorDelegation
    identifier = str(project.id)
    now = datetime.now(timezone.utc)
    for table in (Credential, ExternalGrant, ActorDelegation):
        for row in session.scalars(select(table).where(table.project_ids.contains([identifier])).with_for_update()):
            row.project_ids = [v for v in row.project_ids if v != identifier]
            if not row.project_ids:
                row.revoked_at = row.revoked_at or now
    session.execute(delete(Project).where(Project.id == project.id))


class LifecycleV1:
    def __init__(self, session_factory, *, writer_fence_file=None, erasure_key=None):
        self.factory = session_factory
        fence = writer_fence_file or os.environ.get('CONTITEXT_WRITER_FENCE_FILE')
        self.fence = Path(fence) if fence else None
        self.erasure_key = erasure_key
        self.resolver = ProjectResolver(compatibility_workspace='')

    @contextmanager
    def transaction(self, identity, operation, *, write=False, operation_id=None):
        if write and self.fence and self.fence.exists():
            from contitext.service import WriterFencedError
            raise WriterFencedError('writes are fenced by the operator')
        try:
            with self.factory.begin() as session:
                active_principal(session, identity.principal_id)
                yield session
                if not write:
                    audit.success(session, identity, operation)
        except Exception as error:
            audit.denied(self.factory, identity, operation, outcome=audit.failure_outcome(error), lifecycle_operation_id=operation_id)
            raise

    def target(self, session, identity, reference, operation, *, workspace_only=False, write=False):
        credential = current_credential(session, identity, operation, destructive=operation in DESTRUCTIVE)
        slug, project_slug = (validate_slug(reference), None) if workspace_only else self.resolver.split(reference)
        workspace = session.scalar(select(Workspace).where(Workspace.slug == slug)
            .with_for_update(read=not write).execution_options(populate_existing=True))
        if workspace is None or str(workspace.id) not in (credential.workspace_ids or ()):
            raise ProjectNotFoundError('management target not found')
        member = session.scalar(select(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace.id,
            WorkspaceMember.principal_id == identity.principal_id).with_for_update(read=True))
        policy = session.get(WorkspacePolicy, workspace.id)
        if member is None or (policy and policy.suspended_at is not None):
            raise ProjectNotFoundError('management target not found')
        project = None
        if workspace_only:
            if member.role != 'owner' or credential.project_ids is not None:
                raise ProjectNotFoundError('management target not found')
        else:
            project = session.scalar(select(Project).where(Project.workspace_id == workspace.id,
                Project.slug == project_slug).with_for_update(read=not write).execution_options(populate_existing=True))
            if project is None or (credential.project_ids is not None and str(project.id) not in credential.project_ids):
                raise ProjectNotFoundError('management target not found')
            acl = session.get(ProjectACL, (project.id, identity.principal_id))
            if workspace.authorization_policy == 'collaboration-v1':
                allowed = acl and acl.role == 'owner' and acl.membership_generation == member.generation
            else:
                allowed = member.role == 'owner'
            if not allowed:
                raise ProjectNotFoundError('management target not found')
            if workspace.lifecycle_state != 'active':
                raise ManagementConflictError('workspace is in trash; restore the workspace first')
        from contitext.limits import admit
        admit(session, workspace.id)
        return workspace, project

    @staticmethod
    def state(session, workspace, project=None):
        target = project if project is not None else workspace
        members = select(WorkspaceMember.principal_id, WorkspaceMember.role).where(WorkspaceMember.workspace_id == workspace.id)
        if project is not None:
            members = select(ProjectACL.principal_id, ProjectACL.role).join(WorkspaceMember,
                (WorkspaceMember.principal_id == ProjectACL.principal_id) & (WorkspaceMember.workspace_id == workspace.id))
            members = members.where(ProjectACL.project_id == project.id)
            if workspace.authorization_policy == 'collaboration-v1':
                members = members.where(ProjectACL.membership_generation == WorkspaceMember.generation)
        rows = session.execute(members.order_by(WorkspaceMember.principal_id)).all()
        return {'reference': f'{workspace.slug}/{project.slug}' if project else workspace.slug,
            'target_id': str(target.id), 'lifecycle_state': target.lifecycle_state,
            'lifecycle_revision': str(target.lifecycle_revision),
            'membership_revision': str(workspace.membership_revision),
            'access_revision': str(project.access_revision) if project else None,
            'changed_at': target.lifecycle_changed_at.isoformat() if target.lifecycle_changed_at else None,
            'purge_after': target.purge_after.isoformat() if target.purge_after else None,
            'members': [{'principal_id': str(p), 'role': role} for p, role in rows]}

    def preview(self, identity, reference, *, workspace=False, operation='project_delete'):
        with self.transaction(identity, 'lifecycle_preview') as session:
            w, p = self.target(session, identity, reference, operation, workspace_only=workspace)
            return self.state(session, w, p)

    def change(self, identity, reference, action, request: Change, *, workspace=False):
        allowed = {'delete', 'restore', 'purge'} if workspace else {'archive', 'unarchive', 'delete', 'restore', 'purge'}
        if action not in allowed:
            raise ValueError('unsupported lifecycle action')
        operation = ('workspace_delete' if workspace else 'project_delete') if action in {'delete', 'restore', 'purge'} else 'project_archive'
        name = ('workspace_' if workspace else 'project_') + action
        fingerprint = _hash({'action': name, 'reference': reference, 'request': request.model_dump(mode='json')})
        with self.transaction(identity, name, write=True, operation_id=request.operation_id) as session:
            session.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))'),
                {'key': f'lifecycle:{identity.principal_id}:{request.operation_id}'})
            # A purge retry may have no target. Recheck live human scope before
            # exposing only the caller's historical, exact-operation receipt.
            credential = current_credential(session, identity, operation, destructive=operation in DESTRUCTIVE)
            prior = session.get(LifecycleOperation, (identity.principal_id, request.operation_id))
            if prior and prior.request_hash != fingerprint:
                raise IdempotencyConflictError('operation ID was used for a different lifecycle request')
            if prior and action == 'purge':
                if prior.result['workspace_id'] not in (credential.workspace_ids or ()):
                    raise GrantDeniedError('credential no longer permits this workspace')
                if credential.project_ids is not None and (workspace or prior.target_id not in {UUID(v) for v in credential.project_ids}):
                    raise GrantDeniedError('credential no longer permits this project')
                return prior.result
            w, p = self.target(session, identity, reference, operation, workspace_only=workspace, write=True)
            target = p if p is not None else w
            if prior:
                return prior.result
            if (target.lifecycle_revision != request.expected_revision or w.membership_revision != request.expected_membership_revision
                or (p is not None and p.access_revision != request.expected_access_revision)):
                raise ManagementConflictError('lifecycle or membership changed; review a fresh preview')
            if operation in DESTRUCTIVE and request.confirm != reference:
                raise ValueError('confirmation must equal the exact reference')
            now = datetime.now(timezone.utc)
            if action == 'archive' and target.lifecycle_state != 'active':
                raise ManagementConflictError('only an active project can be archived')
            if action == 'unarchive' and target.lifecycle_state != 'archived':
                raise ManagementConflictError('only an archived project can be unarchived')
            if action == 'delete' and target.lifecycle_state == 'deleted':
                raise ManagementConflictError('target is already in trash')
            if action in {'restore', 'purge'} and target.lifecycle_state != 'deleted':
                raise ManagementConflictError('target is not in trash')
            if action == 'restore' and target.purge_after <= now:
                raise ManagementConflictError('the restore period has expired')
            if action == 'delete' and workspace and not request.remove_members:
                if session.scalar(select(func.count()).select_from(WorkspaceMember).where(
                    WorkspaceMember.workspace_id == w.id, WorkspaceMember.principal_id != identity.principal_id)):
                    raise OwnershipDependencyError('other members remain; review them and pass --remove-members')
            result = {'operation_id': str(request.operation_id), 'workspace_id': str(w.id),
                'target_id': str(target.id), 'reference': reference, 'action': name}
            if action == 'purge':
                if request.purge_confirm != reference:
                    raise ValueError('permanent purge requires a second exact confirmation')
                if workspace:
                    from contitext.operator_v1 import purge_workspace
                    purge_workspace(session, w)
                else:
                    purge_project(session, p)
                result['lifecycle_state'] = 'purged'
            else:
                restored = target.lifecycle_restore_state or 'active'
                if action == 'delete':
                    target.lifecycle_restore_state = target.lifecycle_state
                target.lifecycle_state = {'archive': 'archived', 'unarchive': 'active', 'delete': 'deleted', 'restore': restored}[action]
                if action == 'restore':
                    target.lifecycle_restore_state = None
                target.lifecycle_changed_at, target.lifecycle_changed_by = now, identity.principal_id
                target.lifecycle_revision = uuid4()
                target.purge_after = now + timedelta(days=retention_days('CONTITEXT_TRASH_DAYS', 30)) if action == 'delete' else None
                session.flush()
                result.update(self.state(session, w, p))
            audit.success(session, identity, name, workspace_id=w.id, project_id=p.id if p else None,
                lifecycle_operation_id=request.operation_id)
            session.add(LifecycleOperation(principal_id=identity.principal_id, operation_id=request.operation_id,
                action=name, target_id=target.id, request_hash=fingerprint, result=result))
            return result

    def project_state(self, identity, reference):
        with self.transaction(identity, 'lifecycle_state') as session:
            identity.require_operation('context_get')
            resolved = self.resolver.resolve(session, identity, reference)
            target = resolved.project
            return {'project_id': resolved.reference, 'lifecycle_state': target.lifecycle_state,
                'changed_at': target.lifecycle_changed_at.isoformat() if target.lifecycle_changed_at else None,
                'read_only': target.lifecycle_state == 'archived'}

    def workspaces(self, identity, *, limit=100, after=None):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('invalid lifecycle list limit')
        with self.transaction(identity, 'workspace_trash_list') as session:
            credential = current_credential(session, identity, 'workspace_delete', destructive=True)
            if credential.project_ids is not None:
                raise GrantDeniedError('workspace management requires a credential without project bounds')
            query = select(Workspace).join(WorkspaceMember).outerjoin(WorkspacePolicy).where(
                Workspace.id.in_([UUID(v) for v in credential.workspace_ids or ()]),
                WorkspaceMember.principal_id == identity.principal_id, WorkspaceMember.role == 'owner',
                Workspace.lifecycle_state == 'deleted', WorkspacePolicy.suspended_at.is_(None))
            if after: query = query.where(Workspace.id > UUID(after))
            rows = list(session.scalars(query.order_by(Workspace.id).limit(limit+1)))
            return {'workspaces': [{'workspace': row.slug, 'changed_at': row.lifecycle_changed_at.isoformat(),
                'purge_after': row.purge_after.isoformat()} for row in rows[:limit]],
                'next_cursor': str(rows[limit-1].id) if len(rows)>limit else None}

    def projects(self, identity, *, archived=False, trash=False, limit=100, after=None):
        if type(limit) is not int or not 1 <= limit <= 100 or (archived and trash):
            raise ValueError('invalid lifecycle list arguments')
        with self.transaction(identity, 'lifecycle_list') as session:
            if trash:
                credential = current_credential(session, identity, 'project_delete', destructive=True)
                # Owner-only trash metadata, including on legacy workspaces.
                statement = select(Project, Workspace).join(Workspace).outerjoin(WorkspacePolicy, WorkspacePolicy.workspace_id == Workspace.id).join(WorkspaceMember,
                    (WorkspaceMember.workspace_id == Workspace.id) & (WorkspaceMember.principal_id == identity.principal_id))
                statement = statement.where(Workspace.id.in_([UUID(x) for x in credential.workspace_ids or ()]), Workspace.lifecycle_state == 'active', WorkspacePolicy.suspended_at.is_(None), Project.lifecycle_state == 'deleted')
                if credential.project_ids is not None:
                    statement = statement.where(Project.id.in_([UUID(x) for x in credential.project_ids]))
                acl = select(ProjectACL.project_id).where(ProjectACL.project_id == Project.id, ProjectACL.principal_id == identity.principal_id,
                    ProjectACL.role == 'owner', ProjectACL.membership_generation == WorkspaceMember.generation).correlate(Project, WorkspaceMember).exists()
                statement = statement.where(((Workspace.authorization_policy == 'legacy-v1') & (WorkspaceMember.role == 'owner')) |
                    ((Workspace.authorization_policy == 'collaboration-v1') & acl))
            else:
                identity.require_operation('project_list')
                statement = self.resolver.authorized(identity, operation='project_list').where(Workspace.lifecycle_state == 'active',
                    Project.lifecycle_state.in_(('active', 'archived') if archived else ('active',)))
            if after:
                statement = statement.where(Project.id > UUID(after))
            rows = session.execute(statement.order_by(Project.id).limit(limit + 1)).all()
            values = [{'project_id': f'{w.slug}/{p.slug}', 'display_name': p.display_name, 'status': p.status,
                'role': row[2] if len(row) > 2 else 'owner', 'lifecycle_state': p.lifecycle_state,
                'changed_at': p.lifecycle_changed_at.isoformat() if p.lifecycle_changed_at else None,
                'purge_after': p.purge_after.isoformat() if p.purge_after else None} for row in rows[:limit] for p, w in [row[:2]]]
            hidden = 0
            if not trash and not archived:
                query = self.resolver.authorized(identity, operation='project_list').where(Workspace.lifecycle_state == 'active', Project.lifecycle_state == 'archived')
                hidden = session.scalar(select(func.count()).select_from(query.subquery()))
            return {'projects': values, 'archived_hidden': hidden, 'next_cursor': str(rows[limit-1][0].id) if len(rows) > limit else None}
