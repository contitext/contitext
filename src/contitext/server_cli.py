"""`contitext server …`: run and administer a server. Needs DATABASE_URL; runs where the database is."""
from __future__ import annotations

import os
from uuid import UUID
from pathlib import Path
import sys

from sqlalchemy import select

from contitext import service
from contitext.db import engine_for, session_factory, transaction, upgrade
from contitext.errors import ContitextError, NotFound
from contitext.models import Token, User


def add_parser(commands) -> None:
    server = commands.add_parser("server", help="Run and administer a Contitext server (needs DATABASE_URL).")
    actions = server.add_subparsers(dest="action", required=True, metavar="ACTION")
    run = actions.add_parser("run", help="Upgrade the database if needed, then serve MCP and the API over HTTP.")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8000)
    actions.add_parser("upgrade", help="Bring the database schema to this version.")
    init = actions.add_parser("init", help="First run: create the database schema and the admin user with tokens.")
    init.add_argument("--user", required=True, help="The admin's user name, e.g. jessy.")
    init.add_argument("--name", required=True, help="The admin's display name.")
    init.add_argument("--token-dir", type=Path, required=True,
                      help="Directory for the new token files (manage.token, context.token, admin.token).")
    users = actions.add_parser("user", help="Users on this server.").add_subparsers(dest="user_action", required=True)
    add = users.add_parser("add", help="Add a user.")
    add.add_argument("name")
    add.add_argument("--user", help="User name (default: from the email or name).")
    add.add_argument("--email")
    add.add_argument("--admin", action="store_true")
    users.add_parser("list", help="List users.")
    users.add_parser("suspend", help="Stop an account: its tokens and sign-in no longer work. "
                                     "Nothing is deleted.").add_argument("user")
    users.add_parser("resume", help="Let a suspended account be used again.").add_argument("user")
    remove = users.add_parser("delete", help="Delete a user, their projects and tokens.")
    remove.add_argument("user")
    remove.add_argument("--yes", action="store_true", help="Confirm; nothing is deleted without it.")
    tokens = actions.add_parser("token", help="Issue and revoke tokens.").add_subparsers(dest="token_action", required=True)
    issue = tokens.add_parser("issue", help="Issue a token for a user and write it to a file.")
    issue.add_argument("user")
    issue.add_argument("--name", required=True, help="What it is for, e.g. the computer's name.")
    issue.add_argument("--scope", choices=("context", "manage", "admin"), default="context")
    issue.add_argument("--output", type=Path, required=True, help="New file to write the token to (mode 600).")
    revoke = tokens.add_parser("revoke", help="Revoke a token by id.")
    revoke.add_argument("token_id")
    tokens.add_parser("list", help="List tokens (never their secrets).")
    actions.add_parser("purge", help="Erase projects whose 30 days in the trash are over.")


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("contitext server: set DATABASE_URL to the PostgreSQL database")
    return url


def _write_secret(path: Path, secret: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(secret + "\n")


def _user(session, handle: str) -> User:
    user = session.scalar(select(User).where(User.handle == handle))
    if user is None:
        raise NotFound(f"no user {handle!r}")
    return user


def run(args, emit) -> int:
    url = _database_url()
    if args.action == "run":
        import uvicorn
        from contitext.api import create_app
        upgrade(url)
        factory = session_factory(engine_for(url))
        uvicorn.run(create_app(factory, public_url=os.environ.get("CONTITEXT_PUBLIC_URL"),
                               authorization_server=os.environ.get("CONTITEXT_AUTHORIZATION_SERVER")), host=args.host, port=args.port, proxy_headers=True,
                    forwarded_allow_ips="*", log_level="info")
        return 0
    if args.action == "upgrade":
        upgrade(url)
        return emit({"upgraded": True})
    if args.action == "init":
        upgrade(url)
    factory = session_factory(engine_for(url))
    try:
        with transaction(factory) as session:
            return emit(_administer(session, args))
    except ContitextError as error:
        print(f"contitext server: {error.message}", file=sys.stderr)
        return 1


def _administer(session, args):
    if args.action == "init":
        if session.scalar(select(User.id).limit(1)) is not None:
            raise ContitextError("this server already has users; use `contitext server user add`")
        user = service.create_user(session, None, args.name, handle=args.user, admin=True)
        written = {}
        for scope in ("manage", "context", "admin"):
            token = service.admin_issue(session, None, user["id"], f"{args.user} {scope} (server init)", scope)
            path = args.token_dir / f"{scope}.token"
            _write_secret(path, token["token"])
            written[scope] = str(path)
        return {"user": user["user"], "tokens": written}
    if args.action == "purge":
        return {"erased": service.purge_expired(session)}
    if args.action == "user":
        if args.user_action == "add":
            return service.create_user(session, None, args.name, handle=args.user, email=args.email, admin=args.admin)
        if args.user_action == "list":
            return [service.user_dict(u) for u in session.scalars(select(User).order_by(User.created_at))]
        user = _user(session, args.user)
        if args.user_action in ("suspend", "resume"):
            return service.set_suspended(session, user, args.user_action == "suspend")
        if not args.yes:
            raise ContitextError(f"this erases {args.user} and every project they own; repeat with --yes")
        return service._delete_user(session, None, user.id)
    if args.token_action == "issue":
        user = _user(session, args.user)
        token = service.admin_issue(session, None, str(user.id), args.name, args.scope)
        _write_secret(args.output, token.pop("token"))
        return {**token, "written_to": str(args.output)}
    if args.token_action == "list":
        rows = session.execute(select(Token, User.handle).join(User).order_by(Token.created_at))
        return [{**service.token_dict(t), "user": h} for t, h in rows]
    token = session.get(Token, UUID(args.token_id))
    if token is None:
        raise NotFound("no such token")
    if token.revoked_at is None:
        token.revoked_at = service.now()
    return service.token_dict(token)
