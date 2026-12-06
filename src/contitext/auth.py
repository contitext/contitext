"""Local bearer-token authentication and project authorization."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
from types import MappingProxyType
from typing import Any, Mapping
from uuid import UUID

from sqlalchemy.orm import Session



class AuthenticationError(RuntimeError):
    """Raised when a bearer credential is absent or unknown."""


class ProjectNotFoundError(RuntimeError):
    """Used for both unknown and unauthorized projects."""


class GrantDeniedError(RuntimeError):
    """An authenticated grant does not permit this operation."""


GRANT_OPERATIONS = frozenset({
    "project_list", "project_create", "project_bind", "project_current",
    "context_get", "context_search", "context_record", "context_handoff", "export", "project_import",
})


@dataclass(frozen=True)
class PrincipalIdentity:
    principal_id: UUID
    name: str
    workspace_ids: frozenset[UUID] | None = None
    operations: frozenset[str] | None = None
    credential_id: UUID | None = None
    credential_kind: str = 'config'
    authorization_policy: str = 'legacy-v1'
    project_ids: frozenset[UUID] | None = None
    resource: str | None = None
    purpose: str = "context"

    def require_operation(self, operation: str) -> None:
        if self.operations is not None and operation not in self.operations:
            raise GrantDeniedError("credential does not permit this operation")


def require_context(identity):
    if identity.purpose != 'context':
        raise GrantDeniedError('human management credentials cannot access context or MCP; use a separate context credential')
    return identity


def credential_identity(principal, credential, *, kind='database', resource=None):
    """Only authenticators call this with a verified live credential/grant row."""
    return PrincipalIdentity(principal.id,principal.name,
        frozenset(UUID(v) for v in credential.workspace_ids) if credential.workspace_ids is not None else None,
        frozenset(credential.operations) if credential.operations is not None else None,
        credential.id,kind,credential.authorization_policy,
        frozenset(UUID(v) for v in credential.project_ids) if credential.project_ids is not None else None, resource, credential.purpose)


@dataclass(frozen=True)
class _StoredCredential:
    token_hash: bytes
    identity: PrincipalIdentity


class TokenStore:
    """Resolve local bearer credentials while retaining hashes only."""

    def __init__(self, credentials: Mapping[bytes, PrincipalIdentity]) -> None:
        self._credentials = MappingProxyType(dict(credentials))

    @classmethod
    def from_json(cls, raw: str) -> "TokenStore":
        try:
            parsed: Any = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AuthenticationError("invalid CONTITEXT_AUTH_TOKENS JSON") from exc
        if not isinstance(parsed, dict) or not parsed:
            raise AuthenticationError("at least one local bearer credential is required")

        credentials: dict[bytes, PrincipalIdentity] = {}
        for plaintext, details in parsed.items():
            if not isinstance(plaintext, str) or not plaintext:
                raise AuthenticationError("bearer credentials must be non-empty strings")
            if not isinstance(details, dict):
                raise AuthenticationError("credential metadata must be an object")
            try:
                identity = PrincipalIdentity(
                    principal_id=UUID(str(details["principal_id"])),
                    name=str(details["name"]),
                )
            except (KeyError, ValueError) as exc:
                raise AuthenticationError("credential metadata requires principal_id and name") from exc
            digest = hashlib.sha256(plaintext.encode("utf-8")).digest()
            if digest in credentials:
                raise AuthenticationError("duplicate bearer credential")
            credentials[digest] = identity
        return cls(credentials)

    def resolve(self, bearer_token: str) -> PrincipalIdentity:
        candidate = hashlib.sha256(bearer_token.encode("utf-8")).digest()
        for digest, identity in self._credentials.items():
            if hmac.compare_digest(candidate, digest):
                return identity
        raise AuthenticationError("invalid bearer credential")

    def __repr__(self) -> str:
        return f"TokenStore(credentials={len(self._credentials)}, plaintext=redacted)"

    def hashed_credentials(self):
        """Trusted migration input; never includes plaintext tokens."""
        return tuple(self._credentials.items())


ROLE_LEVEL = {"reader": 1, "writer": 2, "owner": 3}


def require_project_access(
    session: Session,
    principal_id: UUID,
    project_id: str,
    minimum_role: str = "reader",
) -> str:
    """Return the granted role or raise the non-enumerating not-found error."""
    from contitext.namespaces import ProjectResolver
    return ProjectResolver().resolve(session, principal_id, project_id, minimum_role).role


def active_principal(session, principal_id, *, required=True, lock=True):
    """Fence erasure for a transaction, including already-resolved identities.

    SHARE (not KEY SHARE) conflicts with the erased_at update. Take this before
    credential, membership, workspace or project locks. Read-only snapshots may
    use lock=False: they represent authorization at their snapshot's start.
    """
    from sqlalchemy import select
    from contitext.models import Principal
    statement = select(Principal).where(Principal.id == principal_id)
    if lock:
        statement = statement.with_for_update(read=True)
    item = session.scalar(statement.execution_options(populate_existing=True))
    if item is None and required:
        raise AuthenticationError("authenticated principal is not provisioned")
    if item is not None and item.erased_at is not None:
        raise AuthenticationError("principal is erased")
    if item is not None and item.deletion_requested_at is not None:
        raise AuthenticationError("account deletion is pending; contact the operator to cancel within the cancellation window")
    return item


class LiveTokenStore:
    """Keep static credential compatibility while checking the live tombstone."""

    def __init__(self, store, session_factory):
        self.store, self.session_factory = store, session_factory

    def resolve(self, token):
        identity = self.store.resolve(token)
        from sqlalchemy.exc import SQLAlchemyError
        try:
            with self.session_factory() as session:
                principal = active_principal(session, identity.principal_id, required=False, lock=False)
                if principal is not None and principal.config_revoked_at is not None:
                    raise AuthenticationError("configuration credentials were revoked; issue a new database credential")
        except SQLAlchemyError:
            raise AuthenticationError("identity authentication unavailable; check database and migrations") from None
        return identity
