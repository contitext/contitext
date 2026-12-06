"""0.10-aware trusted management contract; separate from unchanged OperatorV1.

This object requires an authenticated, allowlisted database operator. It is not a
user endpoint. Sponsor acceptance additionally requires the authenticated human
identity from the accepting request, never an ID/label claimed in its payload.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
from typing import Literal, TypedDict
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select, text, update

from contitext.actors import grant_bounds, check_project_grants, require_human_operation
from contitext.auth import AuthenticationError, PrincipalIdentity, active_principal
from contitext.authority import DELEGATED_OPERATIONS, STRICT
from contitext.credentials import audit, digest, issue, metadata, revoke
from contitext.models import (ActorDelegation, Credential, ExternalGrant, ExternalIdentity,
    Principal, Project, ProjectACL, Workspace, WorkspaceMember, WorkspacePolicy)
from contitext.operator_v1 import (OperatorV1, Operation, ProvisionRequest, ProvisionResult,
                                 CredentialRequest, GrantRequest)


class ActorResult(TypedDict):
    principal_id: str
    actor_kind: Literal['human', 'agent', 'service_account']
    classification_revision: str


class HumanProvisionResult(TypedDict):
    identity_id: str
    principal_id: str
    workspace_id: str
    workspace_slug: str
    authorization_policy: Literal['collaboration-v1']
    classification_revision: str


class CollaborationCredentialResult(TypedDict):
    credential_id: str
    principal_id: str
    name: str
    created_at: str
    expires_at: str | None
    revoked_at: str | None
    authorization_policy: Literal['collaboration-v1']
    project_ids: list[str] | None
    delegation_id: str | None


class CollaborationGrantResult(TypedDict):
    grant_id: str
    principal_id: str
    authorization_policy: Literal['collaboration-v1']
    expires_at: str


class DelegationResult(TypedDict):
    principal_id: str
    sponsor_principal_id: str
    delegation_id: str
    delegation_revision: str


class DelegationRevocationResult(TypedDict):
    principal_id: str
    delegation_id: str
    revoked: Literal[True]


class PolicyActivationResult(TypedDict):
    workspace_id: str
    authorization_policy: Literal['collaboration-v1']
    authorization_revision: str


class PolicyPrincipal(TypedDict):
    principal_id: str
    actor_kind: Literal['legacy', 'human', 'agent', 'service_account']
    workspace_role: Literal['member', 'owner']


class PolicyProjectGrant(TypedDict):
    project_id: str
    principal_id: str
    role: Literal['reader', 'writer', 'owner']
    active_membership: bool


class PolicyExportLoss(TypedDict):
    project_id: str
    principal_id: str


class PolicyReplacement(TypedDict):
    credential_id: str
    authorization_policy: Literal['collaboration-v1']
    workspace_ids: list[str]
    project_ids: list[str] | None
    operations: list[str]
    expires_at: str | None
    revoked_at: str | None
    resource: str | None
    delegation_id: str | None


class PolicyBlocker(TypedDict, total=False):
    principal_id: str
    project_id: str
    workspace_id: str
    reason: str


class PolicyPreview(TypedDict):
    workspace_id: str
    authorization_policy: Literal['legacy-v1', 'collaboration-v1']
    target_policy: Literal['collaboration-v1']
    revision: str
    blockers: list[PolicyBlocker]
    principals: list[PolicyPrincipal]
    project_grants: list[PolicyProjectGrant]
    export_losses: list[PolicyExportLoss]
    legacy_credentials_denied: list[str]
    replacements: list[PolicyReplacement]


class ClassificationRequest(Operation):
    principal_id: UUID
    expected_revision: UUID
    actor_kind: Literal['human', 'agent', 'service_account']
    reviewed: Literal[True]


class EnrollmentRequest(Operation):
    principal_id: UUID
    principal_name: str = Field(min_length=1, max_length=256)
    actor_kind: Literal['human', 'agent', 'service_account']
    reviewed: Literal[True]


class HumanProvisionRequest(ProvisionRequest):
    actor_kind: Literal['human']
    reviewed: Literal[True]
    authorization_policy: Literal['collaboration-v1'] = STRICT


class CollaborationCredentialRequest(CredentialRequest):
    workspace_ids: frozenset[UUID] = Field(max_length=100)
    purpose: Literal['context', 'human_management'] = 'context'
    authorization_policy: Literal['collaboration-v1'] = STRICT
    project_ids: frozenset[UUID] | None = Field(default=None, min_length=1, max_length=1000)
    classification_revision: UUID
    delegation_id: UUID | None = None


class CollaborationGrantRequest(GrantRequest):
    workspace_ids: frozenset[UUID] = Field(max_length=100)
    purpose: Literal['context', 'human_management'] = 'context'
    authorization_policy: Literal['collaboration-v1'] = STRICT
    project_ids: frozenset[UUID] | None = Field(default=None, min_length=1, max_length=1000)
    classification_revision: UUID
    delegation_id: UUID | None = None
    resource: str = Field(min_length=1, max_length=2048)


class DelegationAcceptance(Operation):
    principal_id: UUID
    sponsor_principal_id: UUID
    expected_delegation_id: UUID | None
    workspace_ids: frozenset[UUID] = Field(min_length=1, max_length=100)
    project_ids: frozenset[UUID] = Field(min_length=1, max_length=1000)
    operations: frozenset[str] = Field(min_length=1)
    accepted: Literal[True]


class DelegationRevocation(Operation):
    principal_id: UUID
    delegation_id: UUID


class PolicyTarget(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    actor: str = Field(min_length=1, max_length=256)
    workspace_id: UUID


class PolicyActivation(Operation):
    workspace_id: UUID
    expected_revision: str = Field(pattern=r'^[0-9a-f]{64}$')
    accepted_losses: Literal[True]
    authorization_policy: Literal['collaboration-v1'] = STRICT


class PolicyConflictError(ValueError):
    pass


def _revoke_delegated_credentials(session, principal_id, delegation_id):
    now = datetime.now(timezone.utc)
    for credential in session.scalars(select(Credential).where(Credential.principal_id == principal_id,
            Credential.delegation_id == delegation_id, Credential.revoked_at.is_(None)).with_for_update()):
        credential.revoked_at = now
        audit(session, credential, 'revoked')
    session.execute(update(ExternalGrant).where(ExternalGrant.delegation_id == delegation_id,
        ExternalGrant.revoked_at.is_(None)).values(revoked_at=now))


class CollaborationOperatorV1(OperatorV1):
    """Explicit enrollment/policy opt-in; ordinary OperatorV1 remains legacy-v1."""
    def __init__(self, session_factory, *, allowed_actors, revision_key, erasure_key=None):
        if not isinstance(revision_key, bytes) or len(revision_key) < 32:
            raise ValueError('configure a stable private revision_key of at least 32 bytes')
        super().__init__(session_factory, allowed_actors=allowed_actors, erasure_key=erasure_key)
        self.revision_key = revision_key

    def enroll_actor(self, request: EnrollmentRequest) -> ActorResult:
        def execute(session):
            if session.get(Principal, request.principal_id) is not None:
                raise ValueError('principal ID is unavailable; use reviewed classification for an existing principal')
            principal = Principal(id=request.principal_id, name=request.principal_name, actor_kind=request.actor_kind)
            session.add(principal)
            session.flush()
            return {'principal_id': str(principal.id), 'actor_kind': principal.actor_kind,
                    'classification_revision': str(principal.classification_revision)}
        return self._run('collaboration.enroll_actor', request, execute)

    def classify(self, request: ClassificationRequest) -> ActorResult:
        def execute(session):
            # Same lock order as erasure; changing classification fences every
            # current principal transaction and invalidates old strict credentials.
            session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('contitext:provision', 0))"))
            principal = session.scalar(select(Principal).where(Principal.id == request.principal_id).with_for_update())
            if principal is None or principal.erased_at is not None:
                raise AuthenticationError('principal is unavailable')
            if principal.classification_revision != request.expected_revision:
                raise PolicyConflictError('classification changed; review the current revision')
            if session.scalar(select(ActorDelegation.id).where(ActorDelegation.revoked_at.is_(None),
                    or_(ActorDelegation.actor_principal_id == principal.id,
                        ActorDelegation.sponsor_principal_id == principal.id))) is not None:
                raise ValueError('resolve active delegation dependencies before reclassification')
            principal.actor_kind = request.actor_kind
            principal.classification_revision = uuid4()
            return {'principal_id': str(principal.id), 'actor_kind': principal.actor_kind,
                    'classification_revision': str(principal.classification_revision)}
        return self._run('collaboration.classify', request, execute)

    def provision_human(self, request: HumanProvisionRequest) -> HumanProvisionResult:
        def execute(session):
            session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('contitext:provision', 0))"))
            identity = session.scalar(select(ExternalIdentity).where(
                ExternalIdentity.issuer == request.issuer, ExternalIdentity.subject == request.subject))
            if identity is None:
                principal = Principal(id=uuid4(), name=request.principal_name, actor_kind='human')
                session.add(principal)
                session.flush()
                identity = ExternalIdentity(id=uuid4(), issuer=request.issuer, subject=request.subject, principal_id=principal.id)
                session.add(identity)
            principal = active_principal(session, identity.principal_id)
            if principal.actor_kind != 'human':
                raise ValueError('existing identity requires reviewed human classification')
            workspace = session.scalar(select(Workspace).where(Workspace.slug == request.workspace_slug))
            if workspace is None:
                workspace = Workspace(id=uuid4(), slug=request.workspace_slug,
                    display_name=request.workspace_name, authorization_policy=STRICT)
                session.add(workspace)
                session.flush()
                session.add(WorkspaceMember(workspace_id=workspace.id, principal_id=principal.id, role='owner'))
                from contitext.limits import Limits
                session.add(WorkspacePolicy(workspace_id=workspace.id, limits=Limits().model_dump(mode='json')))
            else:
                member = session.get(WorkspaceMember, (workspace.id, principal.id))
                if workspace.authorization_policy != STRICT or member is None or member.role != 'owner':
                    raise ValueError('workspace ID is unavailable or requires explicit policy migration')
            return {**ProvisionResult(identity_id=identity.id, principal_id=principal.id,
                workspace_id=workspace.id, workspace_slug=workspace.slug).model_dump(mode='json'),
                'authorization_policy': STRICT, 'classification_revision': str(principal.classification_revision)}
        return self._run('collaboration.provision_human', request, execute)

    def issue_collaboration_credential(self, request: CollaborationCredentialRequest) -> CollaborationCredentialResult:
        def execute(session):
            if request.replaces is not None:
                from contitext.credentials import locked
                old = locked(session, request.replaces)
                if old.principal_id != request.principal_id or old.revoked_at is not None:
                    raise ValueError('cannot replace this credential')
                revoke(session, old.id)
            credential, _ = issue(session, request.principal_id, request.name,
                expires_at=request.expires_at, workspace_ids=request.workspace_ids, operations=request.operations,
                resource=request.resource, token=request.token.get_secret_value(), authorization_policy=STRICT,
                project_ids=request.project_ids, delegation_id=request.delegation_id,
                classification_revision=request.classification_revision, purpose=request.purpose)
            return {**metadata(credential), 'authorization_policy': STRICT,
                    'project_ids': credential.project_ids, 'delegation_id': str(credential.delegation_id) if credential.delegation_id else None}
        fingerprint = request.model_dump(mode='json')
        fingerprint['token'] = digest(request.token.get_secret_value())
        return self._run('collaboration.issue_credential', request, execute, fingerprint=fingerprint)

    def grant_collaboration(self, request: CollaborationGrantRequest) -> CollaborationGrantResult:
        def execute(session):
            identity = session.get(ExternalIdentity, request.identity_id)
            if identity is None:
                raise ValueError('external identity is unavailable')
            bounds = grant_bounds(session, identity.principal_id, workspace_ids=request.workspace_ids,
                project_ids=request.project_ids, operations=request.operations, expires_at=request.expires_at,
                resource=request.resource, delegation_id=request.delegation_id,
                classification_revision=request.classification_revision, purpose=request.purpose)
            grant = ExternalGrant(id=uuid4(), identity_id=identity.id, expires_at=request.expires_at, **bounds)
            session.add(grant)
            return {'grant_id': str(grant.id), 'principal_id': str(identity.principal_id),
                    'authorization_policy': STRICT, 'expires_at': request.expires_at.isoformat()}
        return self._run('collaboration.grant', request, execute)

    def accept_delegation(self, request: DelegationAcceptance, *, sponsor: PrincipalIdentity) -> DelegationResult:
        def authorize(session):
            if sponsor.principal_id != request.sponsor_principal_id:
                raise AuthenticationError('acceptance must be from the new sponsor')
            require_human_operation(session, sponsor, request.workspace_ids, 'actor_manage')
            session.info['contitext_audit_identity'] = sponsor
        def execute(session):
            actor = active_principal(session, request.principal_id)
            if actor.actor_kind not in {'agent', 'service_account'} or actor.id == sponsor.principal_id:
                raise ValueError('delegation requires an independently enrolled agent or service account')
            if not request.operations <= DELEGATED_OPERATIONS:
                raise ValueError('delegation is limited to context operations')
            # Serialize concurrent first acceptance/transfer, including an absent row.
            session.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))'),
                            {'key': 'contitext:delegation:' + str(actor.id)})
            previous = session.scalar(select(ActorDelegation).where(ActorDelegation.actor_principal_id == actor.id,
                ActorDelegation.revoked_at.is_(None)).with_for_update())
            if (previous.id if previous else None) != request.expected_delegation_id:
                raise PolicyConflictError('delegation changed; review before accepting')
            check_project_grants(session, actor.id, request.workspace_ids, request.project_ids)
            check_project_grants(session, sponsor.principal_id, request.workspace_ids, request.project_ids)
            if previous:
                previous.revoked_at = datetime.now(timezone.utc)
                _revoke_delegated_credentials(session, actor.id, previous.id)
                session.flush()
            delegation = ActorDelegation(id=uuid4(), actor_principal_id=actor.id,
                sponsor_principal_id=sponsor.principal_id, workspace_ids=sorted(map(str, request.workspace_ids)),
                project_ids=sorted(map(str, request.project_ids)), operations=sorted(request.operations))
            session.add(delegation)
            session.flush()
            return {'principal_id': str(actor.id), 'sponsor_principal_id': str(sponsor.principal_id),
                    'delegation_id': str(delegation.id), 'delegation_revision': str(delegation.revision)}
        return self._run('collaboration.accept_delegation', request, execute, authorize=authorize)

    def revoke_delegation(self, request: DelegationRevocation) -> DelegationRevocationResult:
        def execute(session):
            active_principal(session, request.principal_id)
            delegation = session.scalar(select(ActorDelegation).where(ActorDelegation.id == request.delegation_id,
                ActorDelegation.actor_principal_id == request.principal_id).with_for_update())
            if delegation is None:
                raise ValueError('delegation is unavailable')
            delegation.revoked_at = delegation.revoked_at or datetime.now(timezone.utc)
            _revoke_delegated_credentials(session, request.principal_id, delegation.id)
            return {'principal_id': str(request.principal_id), 'delegation_id': str(delegation.id), 'revoked': True}
        return self._run('collaboration.revoke_delegation', request, execute)

    def preview_policy(self, request: PolicyTarget) -> PolicyPreview:
        if request.actor not in self.allowed_actors:
            raise AuthenticationError('operator actor is not authorized')
        with self.session_factory.begin() as session:
            session.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
            return self._policy_inventory(session, request.workspace_id)

    def _policy_inventory(self, session, workspace_id):
        workspace = session.get(Workspace, workspace_id)
        if workspace is None:
            raise ValueError('workspace is unavailable')
        members = list(session.scalars(select(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace_id)))
        projects = list(session.scalars(select(Project).where(Project.workspace_id == workspace_id)))
        project_ids = {p.id for p in projects}
        grants = list(session.scalars(select(ProjectACL).where(ProjectACL.project_id.in_(project_ids))))
        delegations = list(session.scalars(select(ActorDelegation).where(ActorDelegation.workspace_ids.contains([str(workspace_id)]))))
        principal_ids = {m.principal_id for m in members} | {a.principal_id for a in grants}
        principal_ids |= {d.sponsor_principal_id for d in delegations} | {d.actor_principal_id for d in delegations}
        principals = list(session.scalars(select(Principal).where(Principal.id.in_(principal_ids))))
        credentials = list(session.scalars(select(Credential).where(Credential.principal_id.in_(principal_ids))))
        identities = list(session.scalars(select(ExternalIdentity).where(ExternalIdentity.principal_id.in_(principal_ids))))
        external = list(session.scalars(select(ExternalGrant).where(ExternalGrant.identity_id.in_([i.id for i in identities]))))
        def rows(items):
            return sorted([{c.name: getattr(row, c.name) for c in row.__table__.columns} for row in items],
                          key=lambda row: json.dumps(row, sort_keys=True, default=str))
        state = {'workspace': rows([workspace]), 'memberships': rows(members), 'projects': rows(projects),
                 'grants': rows(grants), 'principals': rows(principals), 'credentials': rows(credentials),
                 'external': rows(external), 'identities': rows(identities), 'delegations': rows(delegations)}
        revision = hmac.new(self.revision_key, b'collaboration-policy-v1\0' + json.dumps(
            state, sort_keys=True, separators=(',', ':'), default=str).encode(), hashlib.sha256).hexdigest()
        kinds = {p.id: p.actor_kind for p in principals}
        classifications = {p.id: p.classification_revision for p in principals}
        identity_owners = {i.id: i.principal_id for i in identities}
        member_ids = {m.principal_id for m in members}
        now = datetime.now(timezone.utc)
        blockers = []
        generations = {m.principal_id: m.generation for m in members}
        def current_access(principal, project):
            return principal in member_ids and any(a.principal_id == principal and a.project_id == project
                and (workspace.authorization_policy != STRICT or a.membership_generation == generations[principal]) for a in grants)
        def usable_replacement(credential, principal):
            if (credential.authorization_policy != STRICT or credential.revoked_at is not None
                    or not credential.expires_at or credential.expires_at <= now
                    or credential.classification_revision != classifications[principal]
                    or str(workspace_id) not in (credential.workspace_ids or ())
                    or not credential.resource or not credential.operations):
                return False
            if kinds[principal] == 'human':
                return credential.delegation_id is None and credential.delegation_revision is None
            if kinds[principal] not in {'agent', 'service_account'} or not credential.project_ids:
                return False
            delegation = next((d for d in delegations if d.id == credential.delegation_id
                and d.revision == credential.delegation_revision and d.actor_principal_id == principal
                and d.revoked_at is None), None)
            return bool(delegation and kinds.get(delegation.sponsor_principal_id) == 'human'
                and set(credential.operations) <= set(delegation.operations) <= DELEGATED_OPERATIONS
                and set(credential.workspace_ids) <= set(delegation.workspace_ids)
                and set(credential.project_ids) <= set(delegation.project_ids)
                and any(current_access(principal, project) and current_access(delegation.sponsor_principal_id, project)
                        for project in project_ids if str(project) in credential.project_ids))
        for member in members:
            principal = member.principal_id
            if kinds[principal] == 'legacy':
                blockers.append({'principal_id': str(principal), 'reason': 'classification_required'})
            if member.role == 'owner' and kinds[principal] != 'human':
                blockers.append({'principal_id': str(principal), 'reason': 'workspace_owner_must_be_human'})
            replacements = [c for c in credentials if c.principal_id == principal]
            replacements += [g for g in external if identity_owners[g.identity_id] == principal]
            replacements = [c for c in replacements if usable_replacement(c, principal)]
            if not replacements:
                blockers.append({'principal_id': str(principal), 'reason': 'replacement_credential_required'})
            if kinds[principal] in {'agent', 'service_account'} and not any(
                    d.actor_principal_id == principal and d.revoked_at is None and kinds.get(d.sponsor_principal_id) == 'human'
                    and d.sponsor_principal_id in member_ids for d in delegations):
                blockers.append({'principal_id': str(principal), 'reason': 'current_human_sponsor_required'})
        for project in projects:
            if not any(a.project_id == project.id and a.role == 'owner' and a.principal_id in member_ids
                       and kinds[a.principal_id] == 'human' for a in grants):
                blockers.append({'project_id': str(project.id), 'reason': 'active_human_project_owner_required'})
        if not any(m.role == 'owner' and kinds[m.principal_id] == 'human' for m in members):
            blockers.append({'workspace_id': str(workspace_id), 'reason': 'active_human_workspace_owner_required'})
        return {'workspace_id': str(workspace_id), 'authorization_policy': workspace.authorization_policy,
            'target_policy': STRICT, 'revision': revision, 'blockers': blockers,
            'principals': sorted([{'principal_id': str(m.principal_id), 'actor_kind': kinds[m.principal_id], 'workspace_role': m.role} for m in members], key=lambda x: x['principal_id']),
            'project_grants': sorted([{'project_id': str(a.project_id), 'principal_id': str(a.principal_id),
                'role': a.role, 'active_membership': a.principal_id in member_ids} for a in grants], key=lambda x: (x['project_id'], x['principal_id'])),
            'export_losses': sorted([{'project_id': str(a.project_id), 'principal_id': str(a.principal_id)}
                for a in grants if a.principal_id in member_ids and (a.role == 'reader' or kinds[a.principal_id] != 'human')], key=lambda x: (x['project_id'], x['principal_id'])),
            'legacy_credentials_denied': sorted(str(c.id) for c in [*credentials, *external] if c.authorization_policy != STRICT
                and (c.workspace_ids is None or str(workspace_id) in c.workspace_ids)),
            'replacements': sorted([{'credential_id': str(c.id), 'authorization_policy': c.authorization_policy,
                'workspace_ids': c.workspace_ids, 'project_ids': c.project_ids, 'operations': c.operations,
                'expires_at': c.expires_at.isoformat() if c.expires_at else None,
                'revoked_at': c.revoked_at.isoformat() if c.revoked_at else None, 'resource': c.resource,
                'delegation_id': str(c.delegation_id) if c.delegation_id else None} for c in [*credentials, *external]
                if c.authorization_policy == STRICT], key=lambda x: x['credential_id'])}

    def activate_policy(self, request: PolicyActivation) -> PolicyActivationResult:
        def execute(session):
            # Rare, explicit operator migration. Lock all authority tables against
            # concurrent writers; reads continue. A timeout/deadlock aborts the
            # transaction, never skips the revision check or partially activates.
            session.execute(text("SET LOCAL lock_timeout = '5s'"))
            session.execute(text('LOCK TABLE principals, workspaces, workspace_members, projects, project_acl, '
                'credentials, external_identities, external_grants, actor_delegations IN SHARE ROW EXCLUSIVE MODE'))
            preview = self._policy_inventory(session, request.workspace_id)
            if not hmac.compare_digest(preview['revision'], request.expected_revision):
                raise PolicyConflictError('permissions changed; review a fresh migration preview')
            if preview['authorization_policy'] != 'legacy-v1':
                raise PolicyConflictError('workspace already uses collaboration policy; retry its original operation ID')
            if preview['blockers']:
                raise ValueError('resolve classification, sponsor and replacement credential blockers before activation')
            session.execute(text('''UPDATE project_acl a SET membership_generation=m.generation
                FROM projects p, workspace_members m WHERE a.project_id=p.id AND p.workspace_id=:workspace
                AND m.workspace_id=p.workspace_id AND m.principal_id=a.principal_id'''), {'workspace': request.workspace_id})
            workspace = session.get(Workspace, request.workspace_id)
            workspace.authorization_policy, workspace.authorization_revision = STRICT, uuid4()
            return {'workspace_id': str(workspace.id), 'authorization_policy': STRICT,
                    'authorization_revision': str(workspace.authorization_revision)}
        return self._run('collaboration.activate_policy', request, execute)
