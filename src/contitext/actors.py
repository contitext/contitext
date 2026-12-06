"""Live checks and credential bounds for explicitly classified actors."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select

from contitext.auth import GRANT_OPERATIONS, GrantDeniedError, active_principal
from contitext.authority import DELEGATED_OPERATIONS, STRICT, credential_clause
from contitext.models import (ActorDelegation, Principal, Project, ProjectACL,
                             Workspace, WorkspaceMember)
from contitext.urls import secure_url

# Legacy grant validation keeps its original vocabulary. New management rights
# require an explicitly issued collaboration credential, never an old wildcard.
LIFECYCLE_OPERATIONS = frozenset({'project_archive', 'project_delete', 'workspace_delete', 'account_delete'})
DESTRUCTIVE_OPERATIONS = LIFECYCLE_OPERATIONS - {'project_archive'}
COLLABORATION_OPERATIONS = LIFECYCLE_OPERATIONS | GRANT_OPERATIONS | {'actor_manage', 'policy_manage', 'credential_manage', 'audit_project', 'audit_workspace', 'workspace_manage', 'project_manage', 'workspace_leave', 'project_leave'}


def grant_bounds(session, principal_id, *, workspace_ids, project_ids, operations,
                 expires_at, resource, delegation_id=None, classification_revision=None, purpose="context"):
    principal = active_principal(session, principal_id)
    if principal.actor_kind == 'legacy':
        raise ValueError('review actor classification before issuing collaboration credentials')
    if classification_revision is not None and classification_revision != principal.classification_revision:
        raise ValueError('actor classification changed; review replacement credentials')
    workspaces = {UUID(str(x)) for x in (workspace_ids or ())}
    projects = {UUID(str(x)) for x in project_ids} if project_ids is not None else None
    operations = set(operations or ())
    if purpose not in ('context', 'human_management') or (purpose == 'human_management' and (principal.actor_kind != 'human' or delegation_id is not None)):
        raise ValueError('human management credentials require a classified human')
    if operations & DESTRUCTIVE_OPERATIONS and purpose != 'human_management':
        raise ValueError('destructive operations require an explicitly issued human_management credential')
    account_only = operations == {'account_delete'} and principal.actor_kind == 'human' and project_ids is None
    if ((not workspaces and not account_only) or len(workspaces) > 100 or not operations
            or not operations <= COLLABORATION_OPERATIONS
            or (projects is not None and (not projects or len(projects) > 1000))
            or expires_at is None or expires_at.tzinfo is None
            or expires_at <= datetime.now(timezone.utc)):
        raise ValueError('collaboration grants need bounded workspaces, operations and a future aware expiry')
    if purpose == 'human_management' and expires_at > datetime.now(timezone.utc) + timedelta(hours=24):
        raise ValueError('human management credentials expire within 24 hours')
    resource = secure_url(resource)
    members = dict(session.execute(select(WorkspaceMember.workspace_id, WorkspaceMember.generation)
        .where(WorkspaceMember.principal_id == principal_id, WorkspaceMember.workspace_id.in_(workspaces))
        .with_for_update(read=True)).all())
    if set(members) != workspaces:
        raise ValueError('actor must belong to every granted workspace')
    if projects is not None:
        rows = session.execute(select(Project, ProjectACL, Workspace).select_from(Project)
            .join(Workspace).join(ProjectACL, ProjectACL.project_id == Project.id)
            .where(Project.id.in_(projects), ProjectACL.principal_id == principal_id)
            .with_for_update(read=True, of=(Project, ProjectACL, Workspace))).all()
        if ({p.id for p, _, _ in rows} != projects or any(
                p.workspace_id not in workspaces or
                (w.authorization_policy == STRICT and a.membership_generation != members[w.id])
                for p, a, w in rows)):
            raise ValueError('credential projects require current independent actor access')
    delegation = None
    if principal.actor_kind in {'agent', 'service_account'}:
        if projects is None or not operations <= DELEGATED_OPERATIONS or delegation_id is None:
            raise ValueError('delegated actors require project bounds and context-only delegation')
        delegation = session.scalar(select(ActorDelegation).where(
            ActorDelegation.id == delegation_id, ActorDelegation.actor_principal_id == principal_id,
            ActorDelegation.revoked_at.is_(None)).with_for_update(read=True))
        if (delegation is None or not workspaces <= set(map(UUID, delegation.workspace_ids))
                or not projects <= set(map(UUID, delegation.project_ids))
                or not operations <= set(delegation.operations)):
            raise ValueError('credential exceeds the current delegation')
        sponsor = active_principal(session, delegation.sponsor_principal_id)
        if sponsor.actor_kind != 'human':
            raise ValueError('delegation requires a current human sponsor')
        check_project_grants(session, sponsor.id, workspaces, projects)
    elif delegation_id is not None:
        raise ValueError('human credentials cannot use a delegation')
    return {'purpose': purpose, 'authorization_policy': STRICT, 'classification_revision': principal.classification_revision,
            'workspace_ids': sorted(map(str, workspaces)),
            'project_ids': sorted(map(str, projects)) if projects is not None else None,
            'operations': sorted(operations), 'resource': resource,
            'delegation_id': delegation.id if delegation else None,
            'delegation_revision': delegation.revision if delegation else None}


def check_project_grants(session, principal_id, workspace_ids, project_ids):
    """Check independent current grants, including strict membership generations."""
    rows = session.execute(select(Project, Workspace, ProjectACL, WorkspaceMember).select_from(Project)
        .join(Workspace).join(ProjectACL, ProjectACL.project_id == Project.id)
        .join(WorkspaceMember, (WorkspaceMember.workspace_id == Workspace.id)
              & (WorkspaceMember.principal_id == principal_id))
        .where(Project.id.in_(project_ids), ProjectACL.principal_id == principal_id)
        .with_for_update(read=True, of=(Workspace, ProjectACL, WorkspaceMember))).all()
    if ({p.id for p, _, _, _ in rows} != set(project_ids)
            or {w.id for _, w, _, _ in rows} != set(workspace_ids)
            or any(w.authorization_policy == STRICT and a.membership_generation != m.generation
                   for _, w, a, m in rows)):
        raise ValueError('delegation requires current membership and project access')
    return rows


def require_human_operation(session, identity, workspace_ids, operation):
    """Management is always strict, even when preparing a legacy workspace."""
    active_principal(session, identity.principal_id)
    identity.require_operation(operation)
    rows = session.scalars(select(Workspace.id).select_from(Workspace)
        .join(Principal, Principal.id == identity.principal_id)
        .join(WorkspaceMember, (WorkspaceMember.workspace_id == Workspace.id)
              & (WorkspaceMember.principal_id == identity.principal_id))
        .where(Workspace.id.in_(workspace_ids),
               credential_clause(identity, operation, project=False, only_human=True))
        .with_for_update(read=True, of=(Workspace, WorkspaceMember)))
    if set(rows) != set(workspace_ids):
        raise GrantDeniedError('current human collaboration authority is required')
