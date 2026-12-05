"""Trusted, previewed identity erasure; never a tenant data endpoint."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
import secrets
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy import delete, or_, select, text

from contitext.auth import AuthenticationError
from contitext.models import (ActorDelegation, Credential, ExternalGrant, ExternalIdentity, OperatorOperation,
                             Principal, Project, ProjectACL, ScopeBinding, Workspace, WorkspaceMember)


class ErasureTarget(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    actor: str = Field(min_length=1, max_length=256)
    principal_id: UUID


class ExternalIdentityConfirmation(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    issuer: str = Field(min_length=1, max_length=2048)
    subject: SecretStr = Field(min_length=1, max_length=512)


class ErasureRequest(ErasureTarget):
    operation_id: str = Field(min_length=1, max_length=256)
    expected_revision: str = Field(pattern=r'^[0-9a-f]{64}$')
    expected_identities: tuple[ExternalIdentityConfirmation, ...] = Field(default=(), max_length=100)
    local_only: bool = Field(default=False, strict=True)
    expected_dormant_project_ids: frozenset[UUID] = frozenset()

    @model_validator(mode='after')
    def confirmations(self):
        pairs = [(x.issuer, x.subject.get_secret_value()) for x in self.expected_identities]
        if len(pairs) != len(set(pairs)):
            raise ValueError('duplicate external identity confirmation')
        if self.local_only == bool(pairs):
            raise ValueError('confirm either the exact external identity set or local_only')
        return self


class ErasureDependency(BaseModel):
    kind: str
    resource_id: UUID
    role: str


class ErasurePreview(BaseModel):
    principal_id: UUID
    erased: bool
    revision: str
    external_identity_count: int
    dependencies: list[ErasureDependency]
    dormant_project_ids: list[UUID]


class ErasureResult(BaseModel):
    principal_id: UUID
    erased: bool
    erased_at: datetime


class ErasureConflictError(ValueError):
    """Preview/confirmation changed; inspect a new preview before retrying."""


class ErasureDependencyError(ValueError):
    """Resolve separately authorized dependencies before erasing an identity."""


def _authorized(operator, actor):
    if actor not in operator.allowed_actors:
        raise AuthenticationError('operator actor is not authorized')
    if operator.erasure_key is None:
        raise ValueError('configure a stable private erasure_key before identity erasure')


def _fingerprint(key, value):
    def canonical(item):
        return item.astimezone(timezone.utc).isoformat() if isinstance(item, datetime) else str(item)
    encoded = json.dumps(value, sort_keys=True, separators=(',', ':'), default=canonical).encode()
    return hmac.new(key, encoded, hashlib.sha256).hexdigest()


def _locked_principal(session, principal_id):
    # Same global identity-provisioning lock, then principal, then dependents.
    # Other writers hold principal SHARE before credential/membership locks.
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('contitext:provision', 0))"))
    principal = session.scalar(select(Principal).where(Principal.id == principal_id).with_for_update()
                               .execution_options(populate_existing=True))
    if principal is None:
        raise ValueError('principal does not exist')
    return principal


def _inventory(session, principal, key):
    identities = list(session.scalars(select(ExternalIdentity).where(
        ExternalIdentity.principal_id == principal.id).order_by(ExternalIdentity.id)))
    memberships = list(session.scalars(select(WorkspaceMember).where(
        WorkspaceMember.principal_id == principal.id).order_by(WorkspaceMember.workspace_id)))
    member_ids = {m.workspace_id for m in memberships}
    generations = {m.workspace_id:m.generation for m in memberships}
    policies = dict(session.execute(select(Workspace.id,Workspace.authorization_policy)).all())
    grants = list(session.execute(select(ProjectACL, Project.workspace_id).join(Project).where(
        ProjectACL.principal_id == principal.id).order_by(ProjectACL.project_id)))
    dependencies = [ErasureDependency(kind='workspace_membership', resource_id=m.workspace_id, role=m.role)
                    for m in memberships]
    delegations = list(session.scalars(select(ActorDelegation).where(or_(
        ActorDelegation.actor_principal_id == principal.id,
        ActorDelegation.sponsor_principal_id == principal.id)).order_by(ActorDelegation.id)))
    dependencies.extend(ErasureDependency(kind='actor_delegation', resource_id=d.id,
        role='sponsor' if d.sponsor_principal_id == principal.id else 'actor')
        for d in delegations if d.revoked_at is None)
    dormant = []
    for acl, workspace_id in grants:
        active = workspace_id in member_ids and (policies.get(workspace_id) != 'collaboration-v1' or acl.membership_generation == generations[workspace_id])
        if active or (acl.role == 'owner' and policies.get(workspace_id) != 'collaboration-v1'):
            dependencies.append(ErasureDependency(kind='project_grant', resource_id=acl.project_id, role=acl.role))
        else:
            dormant.append(acl.project_id)
    credentials = list(session.scalars(select(Credential).where(Credential.principal_id == principal.id)
                                      .order_by(Credential.id)))
    external_grants = list(session.scalars(select(ExternalGrant).join(ExternalIdentity).where(
        ExternalIdentity.principal_id == principal.id).order_by(ExternalGrant.id)))
    bindings = list(session.scalars(select(ScopeBinding).where(ScopeBinding.principal_id == principal.id)
                                   .order_by(ScopeBinding.scope_id)))
    # Hash all mutable identity/authority inputs. Context history is deliberately
    # excluded: preserving someone else's shared events is not a dependency.
    def values(rows):
        return [{c.name: getattr(row, c.name) for c in row.__table__.columns} for row in rows]
    state = {'principal': values([principal]), 'identities': values(identities),
             'memberships': values(memberships), 'grants': values([a for a, _ in grants]),
             'credentials': values(credentials), 'external_grants': values(external_grants),
             'bindings': values(bindings), 'delegations': values(delegations),
             'grant_workspace_policies': {str(w):policies.get(w) for _,w in grants}}
    preview = ErasurePreview(principal_id=principal.id, erased=principal.erased_at is not None,
                             revision=_fingerprint(key, state), external_identity_count=len(identities),
                             dependencies=dependencies, dormant_project_ids=dormant)
    return preview, identities, credentials


def preview_erasure(operator, request: ErasureTarget) -> ErasurePreview:
    _authorized(operator, request.actor)
    with operator.session_factory.begin() as session:
        principal = _locked_principal(session, request.principal_id)
        return _inventory(session, principal, operator.erasure_key)[0]


def erase_identity(operator, request: ErasureRequest) -> ErasureResult:
    _authorized(operator, request.actor)
    expected = sorted((x.issuer, x.subject.get_secret_value()) for x in request.expected_identities)
    data = request.model_dump(mode='json', exclude={'expected_identities', 'expected_dormant_project_ids'})
    data['expected_identities'] = expected
    data['expected_dormant_project_ids'] = sorted(str(x) for x in request.expected_dormant_project_ids)
    request_hash = _fingerprint(operator.erasure_key, data)

    def execute(session):
        return erase_in_transaction(session, operator.erasure_key, request)

    result = operator._run('erase_identity', request, execute, fingerprint={'hmac_sha256': request_hash})
    return ErasureResult.model_validate(result)


def erase_in_transaction(session, key, request):
    """Shared erasure implementation; caller verifies operator authority and commits."""
    expected = sorted((x.issuer, x.subject.get_secret_value()) for x in request.expected_identities)
    principal = _locked_principal(session, request.principal_id)
    preview, identities, credentials = _inventory(session, principal, key)
    if principal.erased_at is not None:
        raise ErasureConflictError('principal already erased; retry the original operation ID')
    actual = sorted((x.issuer, x.subject) for x in identities)
    if (not hmac.compare_digest(preview.revision, request.expected_revision) or actual != expected
            or set(preview.dormant_project_ids) != request.expected_dormant_project_ids):
        raise ErasureConflictError('identity confirmation changed; review a fresh erasure preview')
    if preview.dependencies:
        raise ErasureDependencyError('resolve workspace membership and project ownership/access dependencies first')
    now = datetime.now(timezone.utc)
    # Credential audit keeps only opaque IDs/actions/timestamps. Remove the
    # identifying label, scope/resource metadata and usable hash from each key.
    for credential in credentials:
        credential.name = 'Erased principal'
        credential.token_hash = secrets.token_hex(32)
        credential.revoked_at = credential.revoked_at or now
        credential.expires_at = None
        credential.workspace_ids, credential.operations, credential.resource = [], [], None
        credential.project_ids = []
        credential.classification_revision = credential.delegation_id = credential.delegation_revision = None
    for delegation in session.scalars(select(ActorDelegation).where(or_(
            ActorDelegation.actor_principal_id == principal.id,
            ActorDelegation.sponsor_principal_id == principal.id))):
        delegation.workspace_ids, delegation.project_ids, delegation.operations = [], [], []
    identity_ids = [x.id for x in identities]
    session.execute(delete(ExternalGrant).where(ExternalGrant.identity_id.in_(identity_ids)))
    session.execute(delete(ExternalIdentity).where(ExternalIdentity.principal_id == principal.id))
    session.execute(delete(ScopeBinding).where(ScopeBinding.principal_id == principal.id))
    session.execute(delete(ProjectACL).where(ProjectACL.principal_id == principal.id))
    from contitext.imports import _clear, ACTIVE
    from contitext.models import ProjectImport
    for staged in session.scalars(select(ProjectImport).where(
            ProjectImport.creator_principal_id == principal.id,
            ProjectImport.state.in_(ACTIVE)).with_for_update()):
        _clear(session, staged, 'aborted')
    # Prior operator receipts can contain credential names and workspace
    # labels. Keep operation identity/digests, redact results for this actor.
    receipts = session.scalars(select(OperatorOperation).where(
        or_(OperatorOperation.result['principal_id'].astext == str(principal.id),
            OperatorOperation.result['sponsor_principal_id'].astext == str(principal.id))).with_for_update())
    for receipt in receipts:
        receipt.result = {'principal_id': str(principal.id), 'erased': True}
    principal.name, principal.erased_at = 'Erased principal', now
    return ErasureResult(principal_id=principal.id, erased=True, erased_at=now).model_dump(mode='json')
