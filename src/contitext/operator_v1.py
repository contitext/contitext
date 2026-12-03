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
from sqlalchemy import select, text

from contitext.auth import AuthenticationError, PrincipalIdentity
from contitext.credentials import digest, issue, metadata, revoke, validate_grant
from contitext.models import ExternalGrant, ExternalIdentity, OperatorOperation, Principal, Workspace, WorkspaceMember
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


class OperatorV1:
    def __init__(self, session_factory, *, allowed_actors: frozenset[str]):
        if not allowed_actors or not all(isinstance(a, str) and a.strip() for a in allowed_actors):
            raise ValueError("configure explicit authenticated operator actors")
        self.session_factory = session_factory
        self.allowed_actors = frozenset(allowed_actors)

    def _run(self, action: str, request: Operation, execute: Callable, *, fingerprint=None) -> dict:
        if request.actor not in self.allowed_actors:
            raise AuthenticationError("operator actor is not authorized")
        data = fingerprint if fingerprint is not None else request.model_dump(mode="json")
        # Pydantic sets are canonicalized before hashing to make retries stable.
        for key in ("operations", "workspace_ids"):
            if key in data:
                data[key] = sorted(data[key])
        request_hash = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with self.session_factory.begin() as session:
            session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                            {"key": "contitext:operator:" + json.dumps([request.actor, request.operation_id])})
            previous = session.get(OperatorOperation, (request.actor, request.operation_id))
            if previous is not None:
                if previous.action != action or previous.request_hash != request_hash:
                    raise IdempotencyConflictError("operation ID already used for a different request")
                return previous.result
            result = execute(session)
            session.add(OperatorOperation(actor=request.actor, operation_id=request.operation_id,
                action=action, request_hash=request_hash, result=result))
            return result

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
            workspace = session.scalar(select(Workspace).where(Workspace.slug == request.workspace_slug))
            if workspace is None:
                workspace = Workspace(id=uuid4(), slug=request.workspace_slug, display_name=request.workspace_name)
                session.add(workspace)
                session.flush()
                session.add(WorkspaceMember(workspace_id=workspace.id, principal_id=identity.principal_id, role="owner"))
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
            grant = session.scalar(select(ExternalGrant).where(ExternalGrant.id == request.grant_id).with_for_update())
            if grant is None:
                raise ValueError("grant does not exist")
            grant.revoked_at = grant.revoked_at or datetime.now(timezone.utc)
            return {"grant_id": str(grant.id), "revoked_at": grant.revoked_at.isoformat()}
        return self._run("revoke_grant", request, execute)


def resolve_external_grant(session_factory, *, issuer: str, subject: str, grant_id: UUID) -> PrincipalIdentity:
    """Call only after external token verification, on every authenticated call."""
    with session_factory() as session:
        row = session.execute(select(ExternalGrant, Principal).join(
            ExternalIdentity, ExternalGrant.identity_id == ExternalIdentity.id).join(
            Principal, Principal.id == ExternalIdentity.principal_id).where(
                ExternalGrant.id == grant_id, ExternalIdentity.issuer == issuer,
                ExternalIdentity.subject == subject, ExternalGrant.revoked_at.is_(None),
                ExternalGrant.expires_at > datetime.now(timezone.utc))).one_or_none()
        if row is None:
            raise AuthenticationError("external grant is not active")
        grant, principal = row
        return PrincipalIdentity(principal.id, principal.name,
            frozenset(UUID(v) for v in grant.workspace_ids), frozenset(grant.operations))
