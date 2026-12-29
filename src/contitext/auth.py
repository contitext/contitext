"""Bearer tokens: issue, hash, authenticate.

A token belongs to one user and has one scope:

- ``context``: what agents need — list, create and use projects, read and write context.
- ``manage``: everything ``context`` can do, plus sharing, renaming, deleting,
  tokens, import and deleting the account. For the person, not for agents.
- ``admin``: the instance's user administration (``/admin``), for the server's
  operator or the Cloud panel.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from contitext.errors import Forbidden, Invalid, Unauthorized
from contitext.models import Token, User

SCOPES = ("context", "manage", "admin")
PREFIX = "ctx_"
SUSPENDED = "this account is suspended; contact whoever runs this server"


def digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def new_token() -> str:
    return PREFIX + secrets.token_urlsafe(32)


@dataclass(frozen=True)
class Caller:
    user_id: UUID
    handle: str
    name: str
    token_id: UUID | None
    scope: str
    project_ids: frozenset[UUID] | None = None
    is_admin: bool = False
    token_name: str | None = None

    def require(self, scope: str) -> None:
        allowed = {"context": ("context", "manage"), "manage": ("manage",), "admin": ("admin",)}[scope]
        if self.scope not in allowed:
            raise Forbidden(f"this needs a {scope} token; this one is {self.scope}",
                            needed_scope=scope)

    def may_use(self, project_id: UUID) -> bool:
        return self.project_ids is None or project_id in self.project_ids


def caller_for(user: User, token: Token | None, scope: str | None = None) -> Caller:
    return Caller(user.id, user.handle, user.name, token.id if token else None,
                  token.scope if token else (scope or "manage"),
                  frozenset(token.project_ids) if token and token.project_ids is not None else None,
                  user.is_admin, token.name if token else None)


def authenticate(session: Session, bearer: str | None, act_as: str | None = None) -> Caller:
    """The caller behind a bearer token.

    An admin token may act for one user (``act_as`` is the user's id): the Cloud
    panel does this for the person signed in to it. The result is that user with
    manage scope; the audit log records the admin token."""
    caller = _authenticate(session, bearer)
    if act_as is None:
        return caller
    caller.require("admin")
    try:
        user = session.get(User, UUID(act_as))
    except ValueError:
        user = None
    if user is None:
        raise Unauthorized("the user to act for does not exist")
    if user.suspended_at is not None:
        raise Forbidden(SUSPENDED)
    return Caller(user.id, user.handle, user.name, caller.token_id, "manage", None, user.is_admin)


def _authenticate(session: Session, bearer: str | None) -> Caller:
    if not bearer:
        raise Unauthorized("a bearer token is required")
    now = datetime.now(timezone.utc)
    row = session.execute(select(Token, User).join(User, User.id == Token.user_id)
                          .where(Token.token_hash == digest(bearer))).one_or_none()
    if row is None:
        raise Unauthorized("unknown token")
    token, user = row
    if user.suspended_at is not None:
        raise Forbidden(SUSPENDED)
    if token.revoked_at is not None:
        raise Unauthorized("this token was revoked")
    if token.expires_at is not None and token.expires_at <= now:
        raise Unauthorized("this token has expired")
    if token.scope == "admin" and not user.is_admin:
        raise Unauthorized("admin token for a user who is no longer an admin")
    if token.last_used_at is None or now - token.last_used_at > timedelta(minutes=5):
        session.execute(update(Token).where(Token.id == token.id).values(last_used_at=now))
    return caller_for(user, token)


def issue(session: Session, user: User, name: str, scope: str, *, project_ids=None,
          expires_at: datetime | None = None, secret: str | None = None) -> tuple[Token, str]:
    name = name.strip()
    if not name:
        raise Invalid("a token needs a name")
    if scope not in SCOPES:
        raise Invalid(f"scope must be one of {', '.join(SCOPES)}")
    if scope == "admin" and not user.is_admin:
        raise Forbidden("only an admin user can hold an admin token")
    if expires_at is not None and expires_at <= datetime.now(timezone.utc):
        raise Invalid("expiry must be in the future")
    secret = secret or new_token()
    token = Token(user_id=user.id, name=name, token_hash=digest(secret), scope=scope,
                  project_ids=sorted(project_ids) if project_ids is not None else None,
                  expires_at=expires_at)
    session.add(token)
    session.flush()
    return token, secret
