"""Version 1 trusted operator interface; never expose this object as user MCP tools.

The embedding operator authenticates its actor and supplies an explicit allowlist.
All operations own their transactions. Operation IDs reconcile retries without
persisting plaintext credentials. Email/name values never select an identity.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from typing import Callable
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import delete, select, text

from contitext.auth import AuthenticationError, PrincipalIdentity, active_principal
from contitext.credentials import digest, issue, metadata, revoke, validate_grant
from contitext.models import ActorDelegation, OperationAudit, ExternalGrant, ExternalIdentity, OperatorOperation, Principal, Workspace, WorkspaceMember, WorkspacePolicy, WorkspaceUsage, Credential, Project
from contitext.erasure import ErasureTarget, ErasurePreview, ErasureRequest, ErasureResult
from contitext.namespaces import validate_slug
from contitext.repository import IdempotencyConflictError


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    actor: str = Field(min_length=1, max_length=256)
    operation_id: str = Field(min_length=1, max_length=256)


class ProvisionRequest(Operation):
    issuer: str = Field(min_length=1, max_length=2048)
    subject: str = Field(min_length=1, max_length=512)
    principal_name: str = Field(min_length=1, max_length=256)
    workspace_slug: str
    workspace_name: str = Field(min_length=1, max_length=256)

    @field_validator("workspace_slug")
    @classmethod
    def slug(cls, value):
        return validate_slug(value)


class ProvisionResult(BaseModel):
    identity_id: UUID
    principal_id: UUID
    workspace_id: UUID
    workspace_slug: str


class GrantRequest(Operation):
    identity_id: UUID
    workspace_ids: frozenset[UUID] = Field(min_length=1, max_length=100)
    operations: frozenset[str] = Field(min_length=1)
    expires_at: datetime


class CredentialRequest(Operation):
    principal_id: UUID
    name: str = Field(min_length=1, max_length=256)
    token: SecretStr
    workspace_ids: frozenset[UUID] = Field(min_length=1, max_length=100)
    operations: frozenset[str] = Field(min_length=1)
    expires_at: datetime
    resource: str = Field(min_length=1, max_length=2048)
    replaces: UUID | None = None

    @field_validator("resource")
    @classmethod
    def resource_url(cls, value):
        from contitext.urls import secure_url
        return secure_url(value)

    @field_validator("token")
    @classmethod
    def core_token(cls, value):
        token = value.get_secret_value()
        if not token.startswith("ctx_") or len(token) < 36:
            raise ValueError("Core credentials require ctx_ followed by at least 32 random characters")
        return value


class RevokeRequest(Operation):
    credential_id: UUID


class RevokeGrantRequest(Operation):
    grant_id: UUID


class WorkspaceRequest(Operation):
    workspace_id: UUID
    owner_principal_id: UUID


from contitext.limits import Limits


class PolicyRequest(WorkspaceRequest):
    limits: Limits


class SuspensionRequest(WorkspaceRequest):
    suspended: bool = Field(strict=True)


class PurgeRequest(WorkspaceRequest):
    expected_workspace_slug: str


class OperatorV1:
    def __init__(self, session_factory, *, allowed_actors: frozenset[str], erasure_key: bytes | None = None):
        if not allowed_actors or not all(isinstance(a, str) and a.strip() for a in allowed_actors):
            raise ValueError("configure explicit authenticated operator actors")
        if erasure_key is not None and (not isinstance(erasure_key, bytes) or len(erasure_key) < 32):
            raise ValueError("erasure_key must contain at least 32 private random bytes")
        self.erasure_key = erasure_key
        self.session_factory = session_factory
        self.allowed_actors = frozenset(allowed_actors)

    def _run(self, action: str, request: Operation, execute: Callable, *, fingerprint=None, authorize=None) -> dict:
        from contitext.audit import correlation, denied, failure_outcome
        token = correlation.set(correlation.get() or uuid4())
        try:
            return self._run_impl(action, request, execute, fingerprint=fingerprint, authorize=authorize)
        except Exception as error:
            denied(self.session_factory, None, action, outcome=failure_outcome(error),
                   operator_actor=request.actor if request.actor in self.allowed_actors else None)
            raise
        finally:
            correlation.reset(token)

    def _run_impl(self, action: str, request: Operation, execute: Callable, *, fingerprint=None, authorize=None) -> dict:
        if request.actor not in self.allowed_actors:
            raise AuthenticationError("operator actor is not authorized")
        data = fingerprint if fingerprint is not None else request.model_dump(mode="json")
        # Pydantic sets are canonicalized before hashing to make retries stable.
        for key in ("operations", "workspace_ids", "project_ids"):
            if key in data and data[key] is not None:
                data[key] = sorted(data[key])
        request_hash = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with self.session_factory.begin() as session:
            session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                            {"key": "contitext:operator:" + json.dumps([request.actor, request.operation_id])})
            if authorize is not None:
                authorize(session)
            previous = session.get(OperatorOperation, (request.actor, request.operation_id))
            if previous is not None:
                if previous.action != action or previous.request_hash != request_hash:
                    raise IdempotencyConflictError("operation ID already used for a different request")
                if action not in {"erase_identity", "account_deletion_cancel", "account_deletion_retry", "account_deletion_inspect"} and previous.result.get("principal_id"):
                    active_principal(session, UUID(previous.result["principal_id"]), required=False)
                self._audit_result(session, action, request, previous.result)
                return previous.result
            session.info['contitext_operator_managed'] = True
            result = execute(session)
            session.add(OperatorOperation(actor=request.actor, operation_id=request.operation_id,
                action=action, request_hash=request_hash, result=result))
            self._audit_result(session, action, request, result)
            return result

    def _audit_result(self, session, action, request, result):
        from contitext.audit import operator_success
        targets = {}
        if getattr(request, 'deletion_id', None) is not None:
            targets['lifecycle_operation_id'] = request.deletion_id
        if result.get('principal_id'):
            targets['subject_principal_id'] = UUID(result['principal_id'])
        if result.get('credential_id'):
            targets.update(subject_credential_id=UUID(result['credential_id']), subject_credential_kind='database')
        elif result.get('grant_id'):
            targets.update(subject_credential_id=UUID(result['grant_id']), subject_credential_kind='external')
        if result.get('authorization_revision'):
            targets['authorization_revision'] = UUID(result['authorization_revision'])
        if getattr(request, 'replaces', None):
            targets['related_credential_id'] = request.replaces
        if result.get('workspace_id') and action != 'purge':
            targets.update(workspace_id=UUID(result['workspace_id']), visibility='workspace')
            workspace = session.get(Workspace, targets['workspace_id'])
            if workspace is not None:
                session.info['contitext_audit_workspace_policy'] = workspace.authorization_policy
        operator_success(session, action, actor=request.actor,
                         identity=session.info.get('contitext_audit_identity'), **targets)

    def provision(self, request: ProvisionRequest) -> ProvisionResult:
        def execute(session):
            # Provisioning is infrequent; one transaction lock serializes shared
            # subject/workspace creation without partial identity or owner rows.
            session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('contitext:provision', 0))"))
            identity = session.scalar(select(ExternalIdentity).where(
                ExternalIdentity.issuer == request.issuer, ExternalIdentity.subject == request.subject))
            if identity is None:
                principal = Principal(id=uuid4(), name=request.principal_name)
                session.add(principal)
                session.flush()
                identity = ExternalIdentity(id=uuid4(), issuer=request.issuer, subject=request.subject, principal_id=principal.id)
                session.add(identity)
            active_principal(session, identity.principal_id)
            workspace = session.scalar(select(Workspace).where(Workspace.slug == request.workspace_slug))
            if workspace is None:
                workspace = Workspace(id=uuid4(), slug=request.workspace_slug, display_name=request.workspace_name)
                session.add(workspace)
                session.flush()
                session.add(WorkspaceMember(workspace_id=workspace.id, principal_id=identity.principal_id, role="owner"))
                from contitext.limits import Limits
                session.add(WorkspacePolicy(workspace_id=workspace.id,limits=Limits().model_dump(mode='json')))
            else:
                owner = session.get(WorkspaceMember, (workspace.id, identity.principal_id))
                if owner is None or owner.role != "owner":
                    raise ValueError("workspace ID is unavailable")
            return ProvisionResult(identity_id=identity.id, principal_id=identity.principal_id,
                workspace_id=workspace.id, workspace_slug=workspace.slug).model_dump(mode="json")
        return ProvisionResult.model_validate(self._run("provision", request, execute))

    def grant(self, request: GrantRequest) -> dict:
        def execute(session):
            identity = session.get(ExternalIdentity, request.identity_id)
            if identity is None:
                raise ValueError("external identity does not exist")
            validate_grant(session, identity.principal_id, request.workspace_ids, request.operations, request.expires_at)
            grant = ExternalGrant(id=uuid4(), identity_id=identity.id,
                workspace_ids=sorted(str(v) for v in request.workspace_ids),
                operations=sorted(request.operations), expires_at=request.expires_at)
            session.add(grant)
            return {"grant_id": str(grant.id), "principal_id": str(identity.principal_id),
                "expires_at": request.expires_at.isoformat()}
        return self._run("grant", request, execute)

    def issue_credential(self, request: CredentialRequest) -> dict:
        def execute(session):
            active_principal(session, request.principal_id)
            if request.replaces is not None:
                from contitext.credentials import locked
                previous = locked(session, request.replaces)
                if previous.principal_id != request.principal_id or previous.revoked_at is not None:
                    raise ValueError("cannot replace this credential")
                revoke(session, previous.id)
            credential, _ = issue(session, request.principal_id, request.name,
                expires_at=request.expires_at, workspace_ids=request.workspace_ids,
                operations=request.operations, token=request.token.get_secret_value(), resource=request.resource)
            session.flush()
            return metadata(credential)
        fingerprint = request.model_dump(mode="json")
        fingerprint["token"] = digest(request.token.get_secret_value())
        return self._run("issue_credential", request, execute, fingerprint=fingerprint)

    def revoke_credential(self, request: RevokeRequest) -> dict:
        def execute(session):
            credential, _ = revoke(session, request.credential_id)
            return metadata(credential)
        return self._run("revoke_credential", request, execute)

    def revoke_grant(self, request: RevokeGrantRequest) -> dict:
        def execute(session):
            owner = session.scalar(select(ExternalIdentity.principal_id).join(ExternalGrant).where(ExternalGrant.id == request.grant_id))
            if owner is not None:
                active_principal(session, owner)
            grant = session.scalar(select(ExternalGrant).where(ExternalGrant.id == request.grant_id).with_for_update())
            if grant is None:
                raise ValueError("grant does not exist")
            grant.revoked_at = grant.revoked_at or datetime.now(timezone.utc)
            return {"grant_id": str(grant.id), "revoked_at": grant.revoked_at.isoformat()}
        return self._run("revoke_grant", request, execute)

    def preview_erasure(self, request: ErasureTarget) -> ErasurePreview:
        from contitext.erasure import preview_erasure
        return preview_erasure(self, request)

    def erase_identity(self, request: ErasureRequest) -> ErasureResult:
        from contitext.erasure import erase_identity
        return erase_identity(self, request)

    @staticmethod
    def _workspace(session, request):
        workspace=session.scalar(select(Workspace).where(Workspace.id==request.workspace_id).with_for_update())
        owner=session.get(WorkspaceMember,(request.workspace_id,request.owner_principal_id))
        if workspace is None or owner is None or owner.role!='owner':
            raise ValueError('workspace or authorized owner not found')
        return workspace

    def set_policy(self,request: PolicyRequest) -> dict:
        def execute(session):
            self._workspace(session,request)
            row=session.get(WorkspacePolicy,request.workspace_id)
            if row is None:
                row=WorkspacePolicy(workspace_id=request.workspace_id,limits={})
                session.add(row)
            row.limits=request.limits.model_dump(mode='json')
            return {'workspace_id':str(request.workspace_id),'limits':row.limits}
        return self._run('set_policy',request,execute)

    def suspend(self,request: SuspensionRequest) -> dict:
        def execute(session):
            self._workspace(session,request)
            row=session.get(WorkspacePolicy,request.workspace_id)
            if row is None:
                from contitext.limits import Limits
                row=WorkspacePolicy(workspace_id=request.workspace_id,limits=Limits().model_dump(mode='json'))
                session.add(row)
            row.suspended_at=datetime.now(timezone.utc) if request.suspended else None
            return {'workspace_id':str(request.workspace_id),'suspended':request.suspended}
        return self._run('suspend',request,execute)

    def inspect_account_deletion(self, request):
        from contitext.account_deletion import inspect
        return inspect(self, request)

    def retry_account_deletion(self, request):
        from contitext.account_deletion import retry
        return retry(self, request)

    def cancel_account_deletion(self, request):
        from contitext.account_deletion import cancel, CancelAccountRequest
        return cancel(self, CancelAccountRequest.model_validate(request))

    def purge(self,request: PurgeRequest) -> dict:
        def execute(session):
            workspace=self._workspace(session,request)
            if workspace.slug!=request.expected_workspace_slug:
                raise ValueError('workspace purge confirmation does not match')
            return purge_workspace(session, workspace)
        return self._run('purge',request,execute)

    def usage(self,request: WorkspaceRequest) -> dict:
        if request.actor not in self.allowed_actors:
            raise AuthenticationError('operator actor is not authorized')
        with self.session_factory.begin() as session:
            self._workspace(session,request)
            counts=session.execute(text("""SELECT count(DISTINCT p.id),count(e.event_id),
                coalesce(sum(octet_length(row_to_json(e)::text)) FILTER (WHERE e.event_id IS NOT NULL),0)
                FROM projects p LEFT JOIN context_events e ON e.project_id=p.id WHERE p.workspace_id=:workspace"""),
                {'workspace':request.workspace_id}).one()
            origin_bytes=session.scalar(text('''SELECT coalesce(sum(octet_length(row_to_json(o)::text)),0)
                FROM context_event_origins o JOIN context_events e ON e.event_id=o.event_id
                JOIN projects p ON p.id=e.project_id WHERE p.workspace_id=:workspace'''),
                {'workspace':request.workspace_id})
            row=session.get(WorkspaceUsage,request.workspace_id)
            return {'workspace_id':str(request.workspace_id),'projects':counts[0],'events':counts[1],
                'storage_bytes':counts[2]+origin_bytes,'requests':row.requests if row else 0,
                'window_start':row.window_start.isoformat() if row else None}


def resolve_external_grant(session_factory, *, issuer: str, subject: str, grant_id: UUID, resource: str | None = None) -> PrincipalIdentity:
    """Call only after external token verification, on every authenticated call."""
    with session_factory() as session:
        row = session.execute(select(ExternalGrant, Principal).join(
            ExternalIdentity, ExternalGrant.identity_id == ExternalIdentity.id).join(
            Principal, Principal.id == ExternalIdentity.principal_id).where(
                Principal.erased_at.is_(None), Principal.deletion_requested_at.is_(None), ExternalGrant.id == grant_id, ExternalIdentity.issuer == issuer,
                ExternalIdentity.subject == subject, ExternalGrant.revoked_at.is_(None),
                ExternalGrant.expires_at > datetime.now(timezone.utc))).one_or_none()
        if row is None:
            raise AuthenticationError("external grant is not active")
        grant, principal = row
        from contitext.auth import credential_identity
        if grant.authorization_policy == 'collaboration-v1' and (not resource or grant.resource != resource):
            raise AuthenticationError('external grant resource does not match this service')
        return credential_identity(principal,grant,kind='external',resource=resource)


def purge_workspace(session, workspace):
    """Shared final removal; caller owns the exclusive workspace lock."""
    # Every authorized data transaction holds a shared workspace lock.
    # The exclusive lock above fences in-flight reads/writes before purge.
    projects=list(session.scalars(select(Project.id).where(Project.workspace_id==workspace.id)))
    for model in (Credential,ExternalGrant):
        rows=session.scalars(select(model).where(model.workspace_ids.contains([str(workspace.id)])).with_for_update())
        for row in rows:
            row.workspace_ids=[v for v in row.workspace_ids if v!=str(workspace.id)]
            if row.project_ids is not None:
                row.project_ids=[v for v in row.project_ids if UUID(v) not in projects]
            if not row.workspace_ids or row.project_ids == []:
                row.revoked_at=row.revoked_at or datetime.now(timezone.utc)
    for delegation in session.scalars(select(ActorDelegation).where(
            ActorDelegation.workspace_ids.contains([str(workspace.id)])).with_for_update()):
        delegation.workspace_ids=[v for v in delegation.workspace_ids if v!=str(workspace.id)]
        delegation.project_ids=[v for v in delegation.project_ids if UUID(v) not in projects]
        if not delegation.workspace_ids or not delegation.project_ids:
            delegation.revoked_at=delegation.revoked_at or datetime.now(timezone.utc)
            delegation.operations=[]
    # Migration 0013 deletes only this workspace's ordinary audit rows through
    # a bounded trigger; runtime callers never receive general audit DELETE.
    session.execute(delete(Project).where(Project.workspace_id==workspace.id))
    session.execute(delete(Workspace).where(Workspace.id==workspace.id))
    return {'workspace_id':str(workspace.id),'purged_projects':len(projects),'purged':True}
