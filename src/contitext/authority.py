"""SQL authorization intersection for explicit collaboration identities.

All predicates read current database state. Legacy policy is an explicit branch,
not an exception inferred from labels, events or caller-supplied provenance.
"""
from sqlalchemy import Text, and_, or_, case, cast, exists, false, func, select
from sqlalchemy.orm import aliased

from contitext.auth import PrincipalIdentity
from contitext.models import (ActorDelegation, Credential, ExternalGrant, ExternalIdentity,
                              Principal, Project, ProjectACL, Workspace, WorkspaceMember)

STRICT='collaboration-v1'
DELEGATED_OPERATIONS=frozenset({'project_list','project_bind','project_current',
    'context_get','context_search','context_record','context_handoff'})


def contains_identifier(column, value):
    return column.op('@>')(func.jsonb_build_array(cast(value,Text)))


def generation_matches(acl, membership):
    return or_(Workspace.authorization_policy!='collaboration-v1',
               acl.membership_generation==membership.generation)


def sponsor_role(delegation=None):
    own=delegation is None
    delegation=aliased(ActorDelegation) if own else delegation
    sponsor=aliased(Principal)
    acl=aliased(ProjectACL)
    member=aliased(WorkspaceMember)
    query=(select(acl.role).select_from(delegation)
        .join(sponsor,sponsor.id==delegation.sponsor_principal_id)
        .join(member,and_(member.principal_id==sponsor.id,member.workspace_id==Workspace.id))
        .join(acl,and_(acl.principal_id==sponsor.id,acl.project_id==Project.id))
        .where(delegation.actor_principal_id==Principal.id,delegation.revoked_at.is_(None),
            sponsor.erased_at.is_(None),sponsor.deletion_requested_at.is_(None),sponsor.actor_kind=='human',generation_matches(acl,member))
        .correlate(Principal,Project,Workspace))
    return query.scalar_subquery()


def credential_clause(identity, operation, *, project=True, only_human=False):
    if not isinstance(identity,PrincipalIdentity) or identity.credential_id is None:
        return false()
    if identity.credential_kind=='database':
        credential=aliased(Credential)
        owner=credential.principal_id==Principal.id
    elif identity.credential_kind=='external':
        credential=aliased(ExternalGrant)
        link=aliased(ExternalIdentity)
        owner=exists(select(1).select_from(link).where(link.id==credential.identity_id,
                       link.principal_id==Principal.id).correlate(Principal,credential))
    else:
        return false()
    scope=[credential.id==identity.credential_id,owner,credential.revoked_at.is_(None),
           credential.expires_at>func.clock_timestamp(),credential.authorization_policy==STRICT,
           credential.classification_revision==Principal.classification_revision,
           credential.resource==identity.resource if identity.resource else false(),
           contains_identifier(credential.workspace_ids,Workspace.id),credential.operations.contains([operation])]
    if project:
        scope.append(or_(credential.project_ids.is_(None),contains_identifier(credential.project_ids,Project.id)))
    else:
        # A credential pinned to existing project UUIDs cannot create a new one.
        scope.append(credential.project_ids.is_(None))
    human=and_(Principal.actor_kind=='human',credential.delegation_id.is_(None),credential.delegation_revision.is_(None))
    delegated=false()
    if project and not only_human and operation in DELEGATED_OPERATIONS:
        delegation=aliased(ActorDelegation)
        sponsor=sponsor_role(delegation)
        permission=exists(select(1).select_from(delegation).where(
            delegation.id==credential.delegation_id,delegation.revision==credential.delegation_revision,
            delegation.actor_principal_id==Principal.id,delegation.revoked_at.is_(None),
            contains_identifier(delegation.workspace_ids,Workspace.id),
            contains_identifier(delegation.project_ids,Project.id),delegation.operations.contains([operation]),
            sponsor.is_not(None)).correlate(Principal,Project,Workspace,credential))
        delegated=and_(Principal.actor_kind.in_(('agent','service_account')),
                       credential.project_ids.is_not(None),permission)
    return exists(select(1).select_from(credential).where(*scope,or_(human,delegated))
                  .correlate(Principal,Project,Workspace))


def strict_required(identity):
    return or_(Workspace.authorization_policy==STRICT,
               isinstance(identity,PrincipalIdentity) and identity.authorization_policy==STRICT)


def project_authority(identity, operation):
    strict=strict_required(identity)
    allowed=credential_clause(identity,operation)
    if operation=='export':
        allowed=and_(allowed,Principal.actor_kind=='human',ProjectACL.role.in_(('writer','owner')))
    allowed=and_(allowed,generation_matches(ProjectACL,WorkspaceMember))
    sponsor=sponsor_role()
    effective=case(
        (or_(ProjectACL.role=='reader',sponsor=='reader'),'reader'),
        (or_(ProjectACL.role=='writer',sponsor=='writer'),'writer'),else_='owner')
    role=case((and_(strict,Principal.actor_kind.in_(('agent','service_account'))),effective),else_=ProjectACL.role)
    return or_(~strict,allowed),role


def creation_authority(identity):
    return or_(~strict_required(identity),credential_clause(identity,'project_create',project=False,only_human=True))
