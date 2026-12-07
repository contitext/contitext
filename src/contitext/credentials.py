"""Trusted-operator credential lifecycle and per-request database authentication."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from contitext.audit import permission_success
from contitext.auth import AuthenticationError, GRANT_OPERATIONS, PrincipalIdentity, TokenStore, active_principal
from contitext.models import Credential, CredentialAudit, Principal, WorkspaceMember


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class DatabaseTokenStore:
    """No identity cache: each new request observes committed revocation."""

    def __init__(self, session_factory, *, resource=None):
        self.session_factory = session_factory
        self.resource = resource

    def resolve(self, token: str) -> PrincipalIdentity:
        if not token:
            raise AuthenticationError("invalid bearer credential")
        try:
            with self.session_factory() as session:
                row = session.execute(
                    select(Principal, Credential).join(Credential, Credential.principal_id == Principal.id)
                    .where(Credential.token_hash == digest(token), Credential.revoked_at.is_(None), Principal.erased_at.is_(None), Principal.deletion_requested_at.is_(None),
                           (Credential.expires_at.is_(None) | (Credential.expires_at > func.clock_timestamp())))
                ).one_or_none()
                if row is None:
                    raise AuthenticationError("invalid bearer credential")
                principal, credential = row
                from contitext.auth import credential_identity
                if credential.authorization_policy == 'collaboration-v1' and (
                        not self.resource or credential.resource != self.resource):
                    raise AuthenticationError('credential resource does not match this service')
                return credential_identity(principal,credential,resource=self.resource)
        except SQLAlchemyError:
            raise AuthenticationError("credential authentication unavailable; check database and migrations") from None

    def __repr__(self):
        return "DatabaseTokenStore(plaintext=redacted, cache=disabled)"


def configured_token(environ=None) -> str:
    """This process's own credential: CONTITEXT_MCP_TOKEN, or a private JSON file.

    ``CONTITEXT_CREDENTIAL_FILE`` names a ``{"token": ...}`` file, such as the
    agent credential written by ``contitext server install``. Empty when
    neither is configured or the file is unreadable.
    """
    values = os.environ if environ is None else environ
    token = values.get("CONTITEXT_MCP_TOKEN", "")
    path = values.get("CONTITEXT_CREDENTIAL_FILE", "")
    if token or not path:
        return token
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        value = data.get("token") if isinstance(data, dict) else None
        return value if isinstance(value, str) else ""
    except (OSError, ValueError):
        return ""


def validate_grant(session, principal_id, workspace_ids, operations, expires_at):
    if (not workspace_ids or len(workspace_ids) > 100 or not operations
            or not set(operations) <= GRANT_OPERATIONS or expires_at is None
            or expires_at.tzinfo is None or expires_at <= datetime.now(timezone.utc)):
        raise ValueError("a grant needs workspaces, supported operations and a future aware expiry")
    active_principal(session, principal_id)
    expected = {UUID(str(v)) for v in workspace_ids}
    found = set(session.scalars(select(WorkspaceMember.workspace_id).where(
        WorkspaceMember.principal_id == principal_id,
        WorkspaceMember.workspace_id.in_(expected),
    ).with_for_update(read=True)))
    if found != expected:
        raise ValueError("principal must belong to every granted workspace")


def metadata(item: Credential) -> dict:
    return {
        "credential_id": str(item.id), "principal_id": str(item.principal_id),
        "purpose": item.purpose, "name": item.name, "created_at": item.created_at.astimezone(timezone.utc).isoformat(),
        "expires_at": item.expires_at.astimezone(timezone.utc).isoformat() if item.expires_at else None,
        "revoked_at": item.revoked_at.astimezone(timezone.utc).isoformat() if item.revoked_at else None,
    }


def audit(session, item: Credential, action: str, related_id: UUID | None = None):
    session.add(CredentialAudit(id=uuid4(), credential_id=item.id,
                                action=action, related_credential_id=related_id))


def issue(session, principal_id: UUID, name: str, *, expires_at=None, workspace_ids=None, operations=None, token=None, resource=None,
          authorization_policy="legacy-v1", project_ids=None, delegation_id=None,
          classification_revision=None, purpose="context") -> tuple[Credential, str]:
    if not name.strip():
        raise ValueError("credential name must not be empty")
    active_principal(session, principal_id)
    if expires_at is not None and (expires_at.tzinfo is None or expires_at <= datetime.now(timezone.utc)):
        raise ValueError("credential expiry must be an aware time in the future")
    from contitext.actors import DESTRUCTIVE_OPERATIONS
    if purpose not in ('context', 'human_management'):
        raise ValueError('invalid credential purpose')
    if purpose == 'human_management':
        if authorization_policy != 'collaboration-v1' or active_principal(session, principal_id).actor_kind != 'human' or delegation_id is not None:
            raise ValueError('human management credentials require an explicitly classified human and collaboration bounds')
    elif set(operations or ()) & DESTRUCTIVE_OPERATIONS:
        raise ValueError('destructive operations require an explicitly issued human_management credential')
    bounds = {}
    if authorization_policy == 'collaboration-v1':
        from contitext.actors import grant_bounds
        bounds = grant_bounds(session, principal_id, workspace_ids=workspace_ids, project_ids=project_ids,
            operations=operations, expires_at=expires_at, resource=resource, delegation_id=delegation_id,
            classification_revision=classification_revision, purpose=purpose)
    elif authorization_policy != 'legacy-v1' or any(x is not None for x in (project_ids, delegation_id, classification_revision)):
        raise ValueError('new credential bounds require collaboration-v1')
    elif workspace_ids is not None or operations is not None:
        validate_grant(session, principal_id, workspace_ids, operations, expires_at)
    token = token or "ctx_" + secrets.token_urlsafe(32)
    if len(token) < 32 or len(token) > 4096 or any(c.isspace() for c in token):
        raise ValueError("credential must contain 32–4096 non-whitespace characters")
    item = Credential(id=uuid4(), principal_id=principal_id, name=name.strip(),
                      token_hash=digest(token), expires_at=expires_at, purpose=purpose,
                      workspace_ids=sorted(str(v) for v in workspace_ids) if workspace_ids is not None else None,
                      operations=sorted(operations) if operations is not None else None, resource=resource)
    for key, value in bounds.items():
        setattr(item, key, value)
    session.add(item)
    session.flush()
    audit(session, item, "issued")
    permission_success(session, 'credential_issue', subject_principal_id=item.principal_id,
                       subject_credential_id=item.id, subject_credential_kind='database')
    return item, token


def locked(session, credential_id: UUID) -> Credential:
    owner = session.scalar(select(Credential.principal_id).where(Credential.id == credential_id))
    if owner is None:
        raise ValueError("credential does not exist")
    active_principal(session, owner)
    item = session.scalar(select(Credential).where(Credential.id == credential_id).with_for_update())
    if item is None:
        raise ValueError("credential does not exist")
    return item


def revoke(session, credential_id: UUID) -> tuple[Credential, bool]:
    item = locked(session, credential_id)
    changed = item.revoked_at is None
    if changed:
        item.revoked_at = datetime.now(timezone.utc)
        audit(session, item, "revoked")
    permission_success(session, 'credential_revoke', subject_principal_id=item.principal_id,
                       subject_credential_id=item.id, subject_credential_kind='database')
    return item, changed


def rotate(session, credential_id: UUID, *, expires_at=None) -> tuple[Credential, str]:
    previous = locked(session, credential_id)
    now = datetime.now(timezone.utc)
    if previous.revoked_at is not None or (previous.expires_at is not None and previous.expires_at <= now):
        raise ValueError("cannot rotate an inactive credential; issue a new credential")
    replacement, token = issue(session, previous.principal_id, previous.name,
                               expires_at=expires_at or previous.expires_at,
                               workspace_ids=previous.workspace_ids, operations=previous.operations, resource=previous.resource,
                               authorization_policy=previous.authorization_policy, project_ids=previous.project_ids,
                               delegation_id=previous.delegation_id, classification_revision=previous.classification_revision, purpose=previous.purpose)
    previous.revoked_at = now
    audit(session, previous, "rotated", replacement.id)
    permission_success(session, 'credential_rotate', subject_principal_id=previous.principal_id,
                       subject_credential_id=replacement.id, subject_credential_kind='database', related_credential_id=previous.id)
    return replacement, token


def import_hash(session, token_hash: str, principal_id: UUID, name: str, *,
                workspace_ids=None, operations=None, resource=None, expires_at=None) -> bool:
    """Store one pre-hashed token; True when inserted, False when already present.

    Optional bounds follow the same rules as ``credential issue``. Never resets
    revocation, expiry or bounds of an existing row.
    """
    if active_principal(session, principal_id, required=False) is None:
        raise ValueError("credential refers to an unprovisioned principal")
    bounds = {}
    if any(v is not None for v in (workspace_ids, operations, resource, expires_at)):
        validate_grant(session, principal_id, workspace_ids, operations, expires_at)
        if not resource:
            raise ValueError("a bounded credential needs its service resource")
        bounds = {"workspace_ids": sorted(str(v) for v in workspace_ids), "operations": sorted(operations),
                  "resource": resource, "expires_at": expires_at}
    inserted = session.execute(insert(Credential).values(
        id=uuid4(), principal_id=principal_id, name=name, token_hash=token_hash, **bounds,
    ).on_conflict_do_nothing(index_elements=[Credential.token_hash]).returning(Credential.id)).scalar_one_or_none()
    if inserted:
        audit(session, session.get(Credential, inserted), "imported")
        permission_success(session, 'credential_import', subject_principal_id=principal_id,
                           subject_credential_id=inserted, subject_credential_kind='database')
        return True
    item = session.scalar(select(Credential).where(Credential.token_hash == token_hash))
    if item.principal_id != principal_id:
        raise ValueError("credential is already assigned to another principal")
    return False


def import_config(session, raw: str) -> dict:
    # Parse through the existing validator; only hash/identity pairs leave it.
    store = TokenStore.from_json(raw)
    imported = existing = 0
    for token_hash, identity in store.hashed_credentials():
        if import_hash(session, token_hash.hex(), identity.principal_id, "Imported configuration credential"):
            imported += 1
        else:
            existing += 1
    return {"imported": imported, "existing": existing}


def positive_seconds(value):
    import argparse
    try:
        seconds = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expiry must be a positive number of seconds") from None
    if not 1 <= seconds <= 315360000:
        raise argparse.ArgumentTypeError("expiry must be between 1 and 315360000 seconds")
    return seconds


def add_arguments(commands):
    parser = commands.add_parser("credential", help="Manage credentials with trusted database access.")
    actions = parser.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="List metadata only; never tokens or hashes.")
    listing.add_argument("--principal", type=UUID)
    issuance = actions.add_parser("issue", help="Issue one token to a new private file.")
    issuance.add_argument("principal_id", type=UUID)
    issuance.add_argument("--name", required=True)
    issuance.add_argument('--purpose', choices=['context', 'human_management'], default='context')
    issuance.add_argument('--workspace', type=UUID, action='append', help='Explicit bounded workspace UUID; repeat for multiple workspaces.')
    issuance.add_argument('--operation', action='append', help='Explicit operation grant; repeat for multiple operations.')
    issuance.add_argument('--resource', help='HTTPS resource of this instance, required for human management.')
    renewal = actions.add_parser("rotate", help="Atomically replace a credential and revoke its old token.")
    renewal.add_argument("credential_id", type=UUID)
    for action in (issuance, renewal):
        action.add_argument("--output", type=Path, required=True, help="New 0600 dotenv file; never overwrite.")
        action.add_argument("--expires-in", type=positive_seconds, metavar="SECONDS")
        action.add_argument("--format", choices=["dotenv", "json"], default="dotenv", help="Private credential file format; named HTTP connections use JSON.")
    actions.add_parser("revoke", help="Revoke a token without deleting history.").add_argument("credential_id", type=UUID)
    actions.add_parser("audit", help="Show credential lifecycle metadata.").add_argument("credential_id", type=UUID)
    actions.add_parser("import-config", help="Import configured token hashes without reviving revoked credentials.")


def manage(args, session_factory) -> dict:
    created_path = None
    created_stat = None
    try:
        with session_factory.begin() as session:
            if args.action == "list":
                query = select(Credential).order_by(Credential.created_at, Credential.id)
                if args.principal:
                    query = query.where(Credential.principal_id == args.principal)
                return {"credentials": [metadata(item) for item in session.scalars(query)]}
            if args.action == "import-config":
                return import_config(session, os.environ.get("CONTITEXT_AUTH_TOKENS", ""))
            if args.action == "audit":
                if session.get(Credential, args.credential_id) is None:
                    raise ValueError("credential does not exist")
                rows = session.scalars(select(CredentialAudit).where(CredentialAudit.credential_id == args.credential_id)
                                       .order_by(CredentialAudit.created_at, CredentialAudit.id))
                return {"audit": [{"event_id": str(row.id), "action": row.action,
                                   "created_at": row.created_at.astimezone(timezone.utc).isoformat(),
                                   "related_credential_id": str(row.related_credential_id) if row.related_credential_id else None}
                                  for row in rows]}
            if args.action == "revoke":
                item, changed = revoke(session, args.credential_id)
                return {**metadata(item), "changed": changed}
            expires_at = (datetime.now(timezone.utc) + timedelta(seconds=args.expires_in)) if args.expires_in else None
            if args.action == "issue":
                item, token = issue(session, args.principal_id, args.name, expires_at=expires_at,
                    purpose=getattr(args,"purpose","context"), workspace_ids=getattr(args,"workspace",None), operations=getattr(args,"operation",None), resource=getattr(args,"resource",None),
                    authorization_policy='collaboration-v1' if getattr(args,'purpose','context') == 'human_management' else 'legacy-v1')
            else:
                item, token = rotate(session, args.credential_id, expires_at=expires_at)
            # Delivery precedes commit. Failure rolls back issue/rotation, preserving
            # the old token. The output contains only client config, not DB access.
            fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            created_path = args.output
            created_stat = os.fstat(fd)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                if getattr(args, 'format', 'dotenv') == 'json':
                    stream.write(json.dumps({'token': token})+'\n')
                else:
                    stream.write("# Private client credential. Do not commit or share.\n")
                    stream.write(f"CONTITEXT_MCP_TOKEN='{token}'\n")
                stream.flush()
                os.fsync(stream.fileno())
            result = {**metadata(item), "configuration": str(args.output.resolve())}
        return result
    except BaseException:
        # Do not remove a file someone else replaced after we created it.
        if created_path is not None:
            try:
                current = created_path.lstat()
                if (current.st_dev, current.st_ino) == (created_stat.st_dev, created_stat.st_ino):
                    created_path.unlink()
            except OSError:
                pass
        raise
