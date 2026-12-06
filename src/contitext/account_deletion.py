"""Self-requested, delayed account erasure with operator-only cancellation."""
from datetime import datetime, timedelta, timezone
import hmac
import os
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select, update

from contitext import audit
from contitext.auth import AuthenticationError, GrantDeniedError
from contitext.erasure import (_fingerprint, _inventory, _locked_principal, erase_in_transaction,
    ErasureRequest, ExternalIdentityConfirmation)
from contitext.lifecycle import current_credential, retention_days
from contitext.management_v1 import ManagementConflictError, OwnershipDependencyError
from contitext.models import (AccountDeletion, ActorDelegation, Credential, ExternalGrant, ExternalIdentity,
    Principal, Project, ProjectACL, ScopeBinding, Workspace, WorkspaceMember)


class AccountRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    operation_id: UUID
    confirm: UUID


class CancelAccountRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    actor: str
    operation_id: str
    principal_id: UUID
    deletion_id: UUID


def erasure_key(configured=None):
    if configured is not None:
        value = configured
    else:
        path = os.environ.get('CONTITEXT_ERASURE_KEY_FILE')
        if not path:
            raise ValueError('account deletion is unavailable: configure CONTITEXT_ERASURE_KEY_FILE with a stable private erasure key')
        # Never follow a symlink or accept group/world readable operator secrets.
        import stat
        target = Path(path)
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('account deletion erasure key must be a private regular file owned by the current user')
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        descriptor = os.open(target, flags)
        try:
            current = os.fstat(descriptor)
            if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                raise ValueError('erasure key changed while opening')
            value = os.read(descriptor, 4097)
        finally:
            os.close(descriptor)
    if not isinstance(value, bytes) or not 32 <= len(value) <= 4096:
        raise ValueError('erasure key must contain 32–4096 private random bytes')
    return value


def identity_fingerprint(session, principal_id, key):
    identities = session.execute(select(ExternalIdentity.issuer, ExternalIdentity.subject)
        .where(ExternalIdentity.principal_id == principal_id).order_by(ExternalIdentity.issuer, ExternalIdentity.subject)).all()
    return _fingerprint(key, {'principal_id': str(principal_id), 'identities': [list(row) for row in identities]})


def dependencies(session, principal_id, *, lock=False):
    """Return only resources the caller owns; never silently orphan shared data."""
    owned = select(Workspace).join(WorkspaceMember).where(WorkspaceMember.principal_id == principal_id, WorkspaceMember.role == 'owner').order_by(Workspace.id)
    if lock:
        owned = owned.with_for_update(of=Workspace)
    deletable, blockers = [], []
    for workspace in session.scalars(owned):
        members = session.execute(select(WorkspaceMember.principal_id, WorkspaceMember.role).where(WorkspaceMember.workspace_id == workspace.id)).all()
        live_owners = set(session.scalars(select(Principal.id).join(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace.id,
            WorkspaceMember.role == 'owner', Principal.erased_at.is_(None), Principal.deletion_requested_at.is_(None))))
        if not any(p != principal_id and p in live_owners and role == 'owner' for p, role in members):
            if workspace.lifecycle_state != 'deleted' and any(p != principal_id for p, _ in members):
                blockers.append({'kind': 'workspace', 'reference': workspace.slug, 'action': 'transfer ownership, remove members, or permanently delete the workspace first'})
            else:
                deletable.append(workspace.id)
    rows = session.execute(select(Project, Workspace, ProjectACL, WorkspaceMember).select_from(Project)
        .join(Workspace).join(ProjectACL, ProjectACL.project_id == Project.id)
        .join(WorkspaceMember, (WorkspaceMember.workspace_id == Workspace.id) & (WorkspaceMember.principal_id == principal_id))
        .where(ProjectACL.principal_id == principal_id, ProjectACL.role == 'owner', Project.workspace_id.not_in(deletable)))
    for project, workspace, acl, member in rows:
        if workspace.authorization_policy == 'collaboration-v1' and acl.membership_generation != member.generation:
            continue
        others = select(ProjectACL.principal_id).join(WorkspaceMember,
            (WorkspaceMember.principal_id == ProjectACL.principal_id) & (WorkspaceMember.workspace_id == workspace.id))
        others = others.join(Principal, Principal.id == ProjectACL.principal_id).where(ProjectACL.project_id == project.id,
            ProjectACL.principal_id != principal_id, ProjectACL.role == 'owner', Principal.actor_kind.in_(('human', 'legacy')),
            Principal.erased_at.is_(None), Principal.deletion_requested_at.is_(None))
        if workspace.authorization_policy == 'collaboration-v1':
            others = others.where(ProjectACL.membership_generation == WorkspaceMember.generation)
        if session.scalar(others.limit(1)) is None:
            blockers.append({'kind': 'project', 'reference': f'{workspace.slug}/{project.slug}', 'action': 'transfer project ownership or permanently delete the project first'})
    return deletable, blockers


def preview(api, identity):
    erasure_key(api.erasure_key)
    with api.transaction(identity, 'account_deletion_preview') as session:
        credential = current_credential(session, identity, 'account_delete', destructive=True)
        if credential.project_ids is not None:
            raise GrantDeniedError('account deletion requires an account management credential without project bounds')
        owned, blockers = dependencies(session, identity.principal_id)
        return {'principal_id': str(identity.principal_id), 'confirm': str(identity.principal_id),
            'cancellation_days': retention_days('CONTITEXT_ACCOUNT_CANCELLATION_DAYS', 7),
            'permanently_deleted_workspaces': [str(x) for x in owned], 'blockers': blockers}


def request_deletion(api, identity, request):
    key = erasure_key(api.erasure_key)
    if request.confirm != identity.principal_id:
        raise ValueError('confirmation must equal the authenticated principal UUID')
    if api.fence and api.fence.exists():
        from contitext.service import WriterFencedError
        raise WriterFencedError('writes are fenced by the operator')
    try:
        with api.factory.begin() as session:
            # Exclusive from the outset; no competing SHARE-to-UPDATE upgrades.
            principal = _locked_principal(session, identity.principal_id)
            credential = current_credential(session, identity, 'account_delete', destructive=True)
            if credential.project_ids is not None:
                raise GrantDeniedError('account deletion requires an account management credential without project bounds')
            _, blockers = dependencies(session, principal.id, lock=True)
            if blockers:
                raise OwnershipDependencyError('resolve ownership dependencies shown by account deletion preview before deleting the account')
            if session.get(AccountDeletion, request.operation_id) is not None:
                raise ManagementConflictError('account deletion operation ID is already used')
            now = datetime.now(timezone.utc)
            deadline = now + timedelta(days=retention_days('CONTITEXT_ACCOUNT_CANCELLATION_DAYS', 7))
            principal.config_revoked_at = principal.config_revoked_at or now
            principal.deletion_requested_at, principal.deletion_execute_after, principal.deletion_request_id = now, deadline, request.operation_id
            session.add(AccountDeletion(id=request.operation_id, principal_id=principal.id, requested_at=now,
                execute_after=deadline, identity_fingerprint=identity_fingerprint(session, principal.id, key)))
            session.execute(update(Credential).where(Credential.principal_id == principal.id, Credential.revoked_at.is_(None)).values(revoked_at=now))
            identity_ids = select(ExternalIdentity.id).where(ExternalIdentity.principal_id == principal.id)
            session.execute(update(ExternalGrant).where(ExternalGrant.identity_id.in_(identity_ids), ExternalGrant.revoked_at.is_(None)).values(revoked_at=now))
            session.execute(update(ActorDelegation).where((ActorDelegation.actor_principal_id == principal.id) | (ActorDelegation.sponsor_principal_id == principal.id)).values(revoked_at=now))
            session.execute(delete(ScopeBinding).where(ScopeBinding.principal_id == principal.id))
            audit.success(session, identity, 'account_deletion_request', lifecycle_operation_id=request.operation_id)
            return {'deletion_id': str(request.operation_id), 'principal_id': str(principal.id), 'state': 'pending',
                'execute_after': deadline.isoformat(), 'credentials_revoked': True,
                'next_step': 'Contact the operator within the cancellation window to cancel. Revoked credentials stay revoked.'}
    except Exception as error:
        audit.denied(api.factory, identity, 'account_deletion_request', outcome=audit.failure_outcome(error), lifecycle_operation_id=request.operation_id)
        raise


def cancel(operator, request):
    if request.actor not in operator.allowed_actors:
        raise AuthenticationError('operator actor is not authorized')
    def execute(session):
        principal = _locked_principal(session, request.principal_id)
        row = session.scalar(select(AccountDeletion).where(AccountDeletion.id == request.deletion_id,
            AccountDeletion.principal_id == principal.id).with_for_update())
        now = datetime.now(timezone.utc)
        if row is None or row.state not in ('pending', 'blocked') or (row.state == 'pending' and row.execute_after <= now) or principal.erased_at is not None or principal.deletion_request_id != row.id:
            raise ManagementConflictError('account deletion is unavailable for cancellation')
        row.state, row.finished_at, row.last_error = 'cancelled', now, None
        principal.deletion_requested_at = principal.deletion_execute_after = principal.deletion_request_id = None
        audit.operator_success(session, 'account_deletion_cancel', actor=request.actor,
            subject_principal_id=principal.id, lifecycle_operation_id=row.id)
        return {'deletion_id': str(row.id), 'principal_id': str(principal.id), 'state': 'cancelled', 'credentials_restored': False}
    return operator._run('account_deletion_cancel', request, execute)


def execute_due(session, request_id, key):
    # Resolve the immutable principal ID before taking the global erasure lock.
    row = session.get(AccountDeletion, request_id)
    if row is None:
        return False
    principal = _locked_principal(session, row.principal_id)
    row = session.scalar(select(AccountDeletion).where(AccountDeletion.id == request_id).with_for_update().execution_options(populate_existing=True))
    now = datetime.now(timezone.utc)
    if row.state not in ('pending', 'blocked') or row.execute_after > now:
        return False
    if principal.deletion_request_id != row.id or principal.erased_at is not None:
        raise ManagementConflictError('account deletion state is inconsistent')
    if not hmac.compare_digest(row.identity_fingerprint, identity_fingerprint(session, principal.id, key)):
        row.state, row.last_error = 'blocked', 'identity confirmation changed; operator review required'
        return False
    owned, blockers = dependencies(session, principal.id, lock=True)
    if blockers:
        row.state, row.last_error = 'blocked', 'ownership dependencies changed; operator review required'
        return False
    from contitext.operator_v1 import purge_workspace
    for workspace_id in owned:
        purge_workspace(session, session.get(Workspace, workspace_id))
    session.execute(delete(ProjectACL).where(ProjectACL.principal_id == principal.id))
    session.execute(delete(WorkspaceMember).where(WorkspaceMember.principal_id == principal.id))
    session.execute(update(ActorDelegation).where((ActorDelegation.actor_principal_id == principal.id) | (ActorDelegation.sponsor_principal_id == principal.id)).values(revoked_at=now))
    session.flush()
    inventory, identities, _ = _inventory(session, principal, key)
    erasure = ErasureRequest(actor='maintenance', operation_id=str(row.id), principal_id=principal.id,
        expected_revision=inventory.revision, expected_identities=tuple(ExternalIdentityConfirmation(issuer=i.issuer,subject=i.subject) for i in identities),
        local_only=not identities, expected_dormant_project_ids=frozenset(inventory.dormant_project_ids))
    erase_in_transaction(session, key, erasure)
    row.state, row.finished_at, row.last_error = 'completed', now, None
    audit.operator_success(session, 'account_deletion_execute', actor='maintenance',
        subject_principal_id=principal.id, lifecycle_operation_id=row.id)
    return True


def inspect(operator, request):
    def execute(session):
        row = session.get(AccountDeletion, request.deletion_id)
        if row is None or row.principal_id != request.principal_id:
            raise ManagementConflictError('account deletion request not found')
        return {'deletion_id': str(row.id), 'principal_id': str(row.principal_id),
            'state': row.state, 'execute_after': row.execute_after.isoformat(),
            'last_error': row.last_error, 'credentials_restored': False}
    return operator._run('account_deletion_inspect', request, execute)


def retry(operator, request):
    # The stored identity fingerprint is immutable. Changed intent must be
    # cancelled and requested again by the account holder, never re-confirmed here.
    key = erasure_key(operator.erasure_key)
    def execute(session):
        principal = _locked_principal(session, request.principal_id)
        row = session.scalar(select(AccountDeletion).where(
            AccountDeletion.id == request.deletion_id,
            AccountDeletion.principal_id == principal.id).with_for_update())
        if row is None or row.state != 'blocked' or row.execute_after > datetime.now(timezone.utc):
            raise ManagementConflictError('only a due blocked deletion can be retried')
        execute_due(session, row.id, key)
        return {'deletion_id': str(row.id), 'principal_id': str(principal.id),
            'state': row.state, 'last_error': row.last_error, 'credentials_restored': False}
    return operator._run('account_deletion_retry', request, execute)
