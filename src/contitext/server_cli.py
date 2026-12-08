"""`contitext server …`: operator commands that run on the server itself.

Every command except ``install`` needs owner-level database access. Inside the
deployment's ``operator`` container (where ``DATABASE_URL`` is set) commands
run directly. On the server host, in the deployment directory (or with
``--directory``), the same command is run in a one-off ``operator`` container
and its result is shown here; files such as new credentials are written on the
host, never inside the container.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
from uuid import UUID

from contitext.server_setup import AGENT_CREDENTIAL_DAYS, AGENT_OPERATIONS, SetupError, install_arguments

MANAGEMENT_HOURS = 24


class ServerError(SetupError):
    pass


def add_arguments(commands) -> None:
    server = commands.add_parser(
        "server", help="Install and operate a self-hosted Core (run these on the server).",
        description="Operator commands. Run them on the server, in the deployment directory, "
                    "or pass --directory. Commands that need the database run in the deployment's "
                    "operator container automatically.")
    actions = server.add_subparsers(dest="server_action", required=True, metavar="ACTION", title="server commands")

    install = actions.add_parser("install", help="Configure and start a new deployment from a source checkout.")
    install_arguments(install)

    upgrade = actions.add_parser("upgrade", help="Back up the database, rebuild from this checkout and migrate.",
                                 description="On the host: back up the database, rebuild and restart; the operator "
                                             "step applies migrations. With --check: a read-only inventory.")
    upgrade.add_argument("--check", action="store_true", help="Read-only inventory and integrity comparison; changes nothing.")
    snapshot = upgrade.add_mutually_exclusive_group()
    snapshot.add_argument("--snapshot", type=Path, help="With --check: save a new private integrity baseline.")
    snapshot.add_argument("--compare", type=Path, help="With --check: compare with a saved baseline.")
    upgrade.add_argument("--no-backup", action="store_true", help="Skip the database backup (not recommended).")

    actions.add_parser("status", help="Check the service, database, credentials and access without writing.")
    actions.add_parser("backup", help="Back up the deployment's database to backups/ (also an earlier deployment's).",
                       description="Writes a private pg_dump file under DIR/backups. Works on 0.13 deployments and on "
                                   "earlier Docker Compose deployments, such as ~/.local/share/contitext/service.")

    user = actions.add_parser("user", help="Add or list the people and agents that use this server.")
    users = user.add_subparsers(dest="user_action", required=True, metavar="ACTION")
    add = users.add_parser("add", help="Create a user and optionally add them to a workspace.")
    add.add_argument("name", help="Display name; used to refer to the user in other server commands.")
    add.add_argument("--human", action="store_true", help="A person (can receive management credentials). Default: an agent identity.")
    add.add_argument("--workspace", help="Add the user to this workspace.")
    add.add_argument("--role", choices=["member", "owner"], default="member", help="Workspace role (default: member).")
    add.add_argument("--existing", action="store_true",
                     help="The person already has an account here (for example, they are returning): "
                          "add that account to --workspace, or change its --role there, instead of creating one.")
    users.add_parser("list", help="List users and their workspaces.")
    classify = users.add_parser("classify", help="Say whether an account from before 0.13 is a person or an agent.",
                                description="Accounts created before 0.13 were not marked as people or agents. "
                                            "Collaboration workspaces need to know; classify each one once.")
    classify.add_argument("name", help="User name or ID.")
    kind = classify.add_mutually_exclusive_group(required=True)
    kind.add_argument("--human", action="store_true", help="A person.")
    kind.add_argument("--agent", action="store_true", help="An agent identity.")

    credential = actions.add_parser("credential", help="Issue, list, rotate or revoke credentials.")
    credentials = credential.add_subparsers(dest="credential_action", required=True, metavar="ACTION")
    issue = credentials.add_parser("issue", help="Issue a credential for a user to a new private file.",
                                   description="Agent credentials last a year by default and are limited to the "
                                               "agent tools. --management issues a human management credential "
                                               "(sharing, delete, restore, purge) valid for at most 24 hours.")
    issue.add_argument("user", help="User name or ID.")
    issue.add_argument("--management", action="store_true", help="Human management credential (24 hours at most).")
    issue.add_argument("--days", type=int, help=f"Agent credential lifetime in days (default {AGENT_CREDENTIAL_DAYS}).")
    issue.add_argument("--label", help="Credential label shown in lists.")
    issue.add_argument("--output", type=Path, required=True, help="New private JSON file; never overwritten.")
    listing = credentials.add_parser("list", help="List credential metadata; never tokens.")
    listing.add_argument("--user", help="Only this user's credentials.")
    rotate = credentials.add_parser("rotate", help="Replace a credential with a new token; the old one stops working.")
    rotate.add_argument("credential_id", type=UUID)
    rotate.add_argument("--output", type=Path, required=True, help="New private JSON file; never overwritten.")
    credentials.add_parser("revoke", help="Revoke a credential; history is kept.").add_argument("credential_id", type=UUID)
    credentials.add_parser("import-config").set_defaults(import_config=True)

    workspace = actions.add_parser("workspace", help="Switch workspaces to collaboration permissions.")
    workspaces = workspace.add_subparsers(dest="workspace_action", required=True, metavar="ACTION")
    switch = workspaces.add_parser(
        "upgrade", help="Let a workspace share, rename and give per-person roles (preview unless --confirm).",
        description="Workspaces created before 0.13 cannot share or rename projects. This switches them to "
                    "collaboration permissions. People's existing agent and management connections keep working "
                    "when their credential is already limited to this server and workspace; the preview lists "
                    "any that would stop. Without --confirm nothing changes.")
    switch.add_argument("workspace", nargs="?", help="Workspace name (default: every workspace that needs it).")
    switch.add_argument("--confirm", metavar="WORKSPACE",
                        help="Repeat the workspace name (or 'all' without a name) to make the change.")

    maintenance = actions.add_parser("maintenance", help="Run bounded trash, account-deletion and import-expiry tasks.")
    maintenance.add_argument("--limit", type=int, default=100)

    instance = actions.add_parser("instance", help="Show or fork this deployment's instance identity.")
    instances = instance.add_subparsers(dest="instance_action", required=True, metavar="ACTION")
    instances.add_parser("show")
    fork = instances.add_parser("fork", help="Give an offline clone a new identity; stop all services first.")
    fork.add_argument("--expect-instance", required=True)

    # Operator recovery of a self-service account deletion; not listed in help.
    deletion = actions.add_parser("account-deletion")
    deletion.add_argument("deletion_action", choices=["inspect", "cancel", "retry"])
    deletion.add_argument("--principal", type=UUID, required=True)
    deletion.add_argument("--deletion-id", type=UUID, required=True)
    deletion.add_argument("--actor", required=True)
    deletion.add_argument("--operation-id", type=UUID, required=True)

    run = actions.add_parser("run")  # Container entry point; not listed in help.
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8000)
    actions.add_parser("prepare")  # Container entry point; not listed in help.

    leaves = []
    for parser in actions.choices.values():
        nested = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
        leaves += list(nested[0].choices.values()) if nested else [parser]
    for parser in leaves:
        parser.add_argument("--directory", type=Path, default=None, help=argparse.SUPPRESS if parser in (run,) else
                            "Deployment directory on this host (default: the current directory).")
    # Internal: inside the container, credential tokens go to stdout for the host to write.
    for parser in (issue, rotate):
        parser.add_argument("--deliver-stdout", action="store_true", help=argparse.SUPPRESS)


# ---------------------------------------------------------------------------
# Dispatch


def run(args) -> dict:
    action = args.server_action
    if action == "install":
        from contitext.server_setup import install
        args.directory = args.directory or Path.cwd()
        return install(args)
    if action == "prepare":
        from contitext.server_setup import prepare
        return prepare()
    if action == "run":
        serve(args)
        return {}
    if action == "backup":
        directory = deployment(args)
        path = backup_database(directory)
        return {"backup": str(path), "bytes": path.stat().st_size,
                "next": [f"Restore it into a new 0.13 deployment: contitext server install --restore {path}"]}
    if os.environ.get("DATABASE_URL"):
        return local(args)
    return delegate(args)


def serve(args) -> None:
    import uvicorn
    from contitext.remote import RemoteSettings
    try:
        RemoteSettings.from_env()
    except (KeyError, ValueError):
        raise ServerError("configure a valid CONTITEXT_RESOURCE_URL ending in /mcp") from None
    uvicorn.run("contitext.remote:app_from_env", factory=True, host=args.host, port=args.port,
                access_log=False, proxy_headers=False)


# ---------------------------------------------------------------------------
# On the host: run the same command in the operator container.


def deployment(args) -> Path:
    directory = Path(args.directory or Path.cwd()).resolve()
    if not (directory / "compose.yaml").is_file() or not (directory / ".env").is_file():
        raise ServerError(
            f"{directory} is not a Contitext deployment (compose.yaml and .env not found). "
            "Run this on the server in the directory where `contitext server install` ran, or pass --directory DIR.")
    return directory


def compose(directory: Path, *arguments, capture=True, timeout=1800):
    docker = shutil.which("docker")
    if docker is None:
        raise ServerError("Docker with Compose is required on the server")
    try:
        return subprocess.run([docker, "compose", *arguments], cwd=directory, capture_output=capture,
                              text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise ServerError("Docker Compose did not finish in time; inspect `docker compose ps` in " + str(directory)) from None


def container_argv(args) -> list[str]:
    """Rebuild the command for the container from the parsed arguments."""
    action = args.server_action
    argv = ["contitext", "--json", "server", action]
    if action == "upgrade":
        argv.append("--check")
        if args.snapshot or args.compare:
            raise ServerError("--snapshot and --compare write host files; run them inside the operator container")
    elif action == "user":
        argv.append(args.user_action)
        if args.user_action == "classify":
            argv += [args.name, "--human" if args.human else "--agent"]
        if args.user_action == "add":
            argv += [args.name, "--role", args.role]
            argv += ["--human"] if args.human else []
            argv += ["--existing"] if args.existing else []
            argv += ["--workspace", args.workspace] if args.workspace else []
    elif action == "credential":
        argv.append(args.credential_action)
        if args.credential_action == "issue":
            argv += [args.user, "--output", "-", "--deliver-stdout"]
            argv += ["--management"] if args.management else []
            argv += ["--days", str(args.days)] if args.days is not None else []
            argv += ["--label", args.label] if args.label else []
        elif args.credential_action == "rotate":
            argv += [str(args.credential_id), "--output", "-", "--deliver-stdout"]
        elif args.credential_action == "revoke":
            argv.append(str(args.credential_id))
        elif args.credential_action == "list" and args.user:
            argv += ["--user", args.user]
    elif action == "workspace":
        argv.append(args.workspace_action)
        argv += [args.workspace] if args.workspace else []
        argv += ["--confirm", args.confirm] if args.confirm else []
    elif action == "maintenance":
        argv += ["--limit", str(args.limit)]
    elif action == "account-deletion":
        argv += [args.deletion_action, "--principal", str(args.principal), "--deletion-id", str(args.deletion_id),
                 "--actor", args.actor, "--operation-id", str(args.operation_id)]
    elif action == "instance":
        argv.append(args.instance_action)
        if args.instance_action == "fork":
            argv += ["--expect-instance", args.expect_instance]
    return argv


def delegate(args) -> dict:
    directory = deployment(args)
    action = args.server_action
    if action == "credential" and args.credential_action in {"issue", "rotate"} and args.output.exists():
        raise ServerError(f"{args.output} already exists; choose a new file")
    if action == "upgrade" and not args.check:
        return upgrade_host(args, directory)
    result = compose(directory, "run", "--rm", "-T", "--no-deps", "operator", *container_argv(args))
    lines = [line for line in (result.stdout or "").splitlines() if line.strip()]
    try:
        value = json.loads(lines[-1]) if lines else None
    except ValueError:
        value = None
    # A failed check still prints its full report; the exit code is derived from it again here.
    if not isinstance(value, dict) or (result.returncode != 0 and "error" in value):
        detail = value.get("error") if isinstance(value, dict) else None
        if not detail:
            tail = (result.stderr or "").strip().splitlines()[-1:]
            detail = ("the operator container failed: " + tail[0]) if tail else "the operator container failed"
        if "postgres" in (result.stderr or "") and "No such service" not in (result.stderr or ""):
            detail += "; is the deployment running? Check with: contitext server status"
        raise ServerError(detail)
    token = value.pop("token", None)
    if token is not None:
        write_credential(args.output, token)
        value["credential_file"] = str(args.output.resolve())
        value.setdefault("next", []).extend(connect_hints(directory, args.output.resolve(), value))
    if action == "status":
        value = {**status_host(directory), **value}
        state = value["services"].get("app")
        running = state in {"healthy", "running"}
        value.setdefault("checks", []).insert(0, {
            "check": "service", "ok": running,
            "detail": "running" if running else (f"{state or 'not created'}; start it with: docker compose up -d --wait "
                                                 "(see docker compose logs app)")})
        if not running:
            value["ok"] = False
    return value


def write_credential(path: Path, token: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(json.dumps({"token": token}) + "\n")


def connect_hints(directory: Path, credential: Path, value: dict) -> list[str]:
    management = " --management" if value.get("purpose") == "human_management" else ""
    return [f"On another machine: contitext connection add NAME --ssh THIS_HOST --server-dir {directory} "
            f"--credential-file {credential}{management}"]


def status_host(directory: Path) -> dict:
    result = compose(directory, "ps", "--all", "--format", "json")
    services = {}
    for line in (result.stdout or "").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        for entry in item if isinstance(item, list) else [item]:
            services[entry.get("Service", "?")] = entry.get("Health") or entry.get("State", "")
    return {"services": services}


def upgrade_host(args, directory: Path) -> dict:
    backup = None
    if not args.no_backup:
        backup = backup_database(directory)
    result = compose(directory, "up", "-d", "--build", "--wait", timeout=3600)
    if result.returncode != 0:
        tail = (result.stderr or "").strip().splitlines()[-3:]
        raise ServerError("the upgrade did not start cleanly; the database backup is kept"
                          + (f" at {backup}" if backup else "") + ". Last output: " + " | ".join(tail))
    return {"status": "ok", "backup": str(backup) if backup else None,
            "message": "Rebuilt from this checkout; migrations were applied by the operator step."}


def backup_database(directory: Path) -> Path:
    folder = directory / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = folder / f"contitext-{stamp}.dump"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    docker = shutil.which("docker")
    if docker is None:
        os.close(fd)
        path.unlink()
        raise ServerError("Docker with Compose is required on the server")
    with os.fdopen(fd, "wb") as stream:
        result = subprocess.run([docker, "compose", "exec", "-T", "postgres", "sh", "-c",
                                 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"'],
                                cwd=directory, stdout=stream, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    if result.returncode != 0 or path.stat().st_size == 0:
        path.unlink()
        raise ServerError("database backup failed; nothing was changed. Is the deployment running? "
                          "Use --no-backup only if you have another backup.")
    return path


# ---------------------------------------------------------------------------
# Inside the operator container: direct database access.


def local(args) -> dict:
    from contitext.config import Settings
    from contitext.db import create_database_engine, create_session_factory
    action = args.server_action
    if action == "status":
        from contitext.diagnostics import doctor
        return doctor(connections_file=args.connections_file)
    if action == "upgrade":
        if not args.check:
            from contitext import cli
            try:
                cli.migrate()
            except Exception:
                # Never echo driver errors: they can contain database URLs and passwords.
                return {"status": "error", "ok": False,
                        "message": "Migration failed; check database connectivity, schema and operator configuration."}
            return {"status": "ok", "message": "Database migrations applied."}
        from contitext.upgrade import inspect_upgrade, compare_snapshot, write_snapshot
        result = inspect_upgrade(Settings.from_env(require_auth=False).database_url)
        if args.compare:
            compare_snapshot(result, args.compare)
        if args.snapshot:
            write_snapshot(result, args.snapshot)
        return result
    settings = Settings.from_env(require_auth=False,
                                 allow_legacy_tokens=getattr(args, "import_config", False))
    engine = create_database_engine(settings.database_url)
    try:
        factory = create_session_factory(engine)
        if action == "maintenance":
            from contitext.db import require_current_schema
            from contitext.maintenance import maintain
            require_current_schema(engine)
            return maintain(factory, limit=args.limit)
        if action == "account-deletion":
            from contitext.operator_v1 import OperatorV1
            from contitext.account_deletion import CancelAccountRequest, erasure_key
            key = erasure_key() if args.deletion_action == "retry" else None
            operator = OperatorV1(factory, allowed_actors={args.actor}, erasure_key=key)
            request = CancelAccountRequest(actor=args.actor, operation_id=str(args.operation_id),
                                           principal_id=args.principal, deletion_id=args.deletion_id)
            return getattr(operator, args.deletion_action + "_account_deletion")(request)
        if action == "instance":
            from contitext.instance import instance_id, fork_instance
            value = instance_id(factory) if args.instance_action == "show" else fork_instance(factory, args.expect_instance)
            return {"instance_id": str(value)}
        if action == "workspace":
            return upgrade_workspaces(factory, args)
        if action == "user":
            if args.user_action == "classify":
                return classify_user(factory, args)
            return add_user(factory, args) if args.user_action == "add" else list_users(factory)
        if action == "credential":
            return credential(factory, args)
    finally:
        engine.dispose()
    raise ServerError("unknown server action")


def upgrade_workspaces(factory, args) -> dict:
    from contitext.db import require_current_schema
    from contitext.workspace_policy import switch
    require_current_schema(factory.kw["bind"])
    expected = args.workspace or "all"
    if args.confirm is not None and args.confirm != expected:
        raise ServerError(f"--confirm must repeat {expected!r}; nothing changed")
    result = switch(factory, args.workspace, apply=args.confirm is not None)
    result["confirm_with"] = "contitext server workspace upgrade " + (
        f"{args.workspace} --confirm {args.workspace}" if args.workspace else "--confirm all")
    return result


def find_user(session, reference: str):
    from sqlalchemy import select
    from contitext.models import Principal
    try:
        identifier = UUID(reference)
    except ValueError:
        identifier = None
    query = select(Principal).where(Principal.erased_at.is_(None))
    query = query.where(Principal.id == identifier) if identifier else query.where(Principal.name == reference)
    matches = list(session.scalars(query))
    if not matches:
        raise ServerError(f"no user named {reference!r}; list users with: contitext server user list")
    if len(matches) > 1:
        raise ServerError(f"{len(matches)} users are named {reference!r}; use the user ID from: contitext server user list")
    return matches[0]


def workspaces_of(session, principal_id) -> list:
    from sqlalchemy import select
    from contitext.models import Workspace, WorkspaceMember
    return list(session.execute(select(Workspace.id, Workspace.slug, WorkspaceMember.role)
                                .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
                                .where(WorkspaceMember.principal_id == principal_id)
                                .order_by(Workspace.slug)))


def add_user(factory, args) -> dict:
    from uuid import uuid4
    from sqlalchemy import select
    from contitext.audit import permission_success
    from contitext.models import Principal
    from contitext.workspaces import change_membership
    name = args.name.strip()
    if not name or "\n" in name or len(name) > 256:
        raise ServerError("user name must be a non-empty single line")
    shown = json.dumps(name) if " " in name else name
    with factory.begin() as session:
        existing = session.scalar(select(Principal).where(Principal.name == name, Principal.erased_at.is_(None)))
        if existing is not None and not args.existing:
            raise ServerError(same_name(session, existing, shown, args.workspace))
        if existing is None and args.existing:
            raise ServerError(f"there is no account named {name!r}; leave out --existing to create one")
        if existing is not None:
            if args.human and existing.actor_kind != "human":
                raise ServerError(f"the existing account {name!r} is not a person; leave out --human")
            if not args.workspace:
                raise ServerError("with --existing, name the workspace to add the account to: --workspace W")
            if (args.workspace, args.role) in [(slug, role) for _, slug, role in workspaces_of(session, existing.id)]:
                raise ServerError(f"{name} is already {args.role} of workspace {args.workspace}; "
                                  f"to give them a credential: contitext server credential issue {shown} --output FILE.json")
            principal = existing
            previous = next((role for _, slug, role in workspaces_of(session, existing.id) if slug == args.workspace), None)
        else:
            previous = None
            principal = Principal(id=uuid4(), name=name, actor_kind="human" if args.human else "agent")
            session.add(principal)
            session.flush()
            permission_success(session, "principal_create", subject_principal_id=principal.id)
        if args.workspace:
            change_membership(session, args.workspace, None, principal.id, args.role, operator=True)
        result = {"user": name, "user_id": str(principal.id), "kind": principal.actor_kind, "existing": existing is not None,
                  "previous_role": previous,
                  "added_to": args.workspace, "role": args.role if args.workspace else None,
                  "workspaces": [{"workspace": slug, "role": role} for _, slug, role in workspaces_of(session, principal.id)]}
    hint = f"contitext server credential issue {shown} --output FILE.json"
    return {**result, "next": [f"Issue a credential: {hint}"]}


def same_name(session, existing, shown, workspace) -> str:
    """An account already has this name: say whose it is, and both ways forward."""
    from datetime import datetime, timezone
    from sqlalchemy import func, select
    from contitext.models import Credential
    now = datetime.now(timezone.utc)
    active = session.scalar(select(func.count()).select_from(Credential).where(
        Credential.principal_id == existing.id, Credential.revoked_at.is_(None),
        (Credential.expires_at.is_(None) | (Credential.expires_at > now))))
    spaces = ", ".join(f"{slug} ({role})" for _, slug, role in workspaces_of(session, existing.id)) or "none"
    where = workspace or "WORKSPACE"
    return (f"an account named {existing.name!r} already exists ({str(existing.id)[:8]}…, created "
            f"{existing.created_at:%Y-%m-%d}; workspaces: {spaces}; active credentials: {active}). "
            "Is it the same person?\n"
            f"  Yes, they are returning:  contitext server user add {shown} --existing --workspace {where}\n"
            f"  No, a different person:   give them a distinguishing name, such as their full name: "
            f"contitext server user add \"FULL NAME\" --human --workspace {where}")


def classify_user(factory, args) -> dict:
    """Mark a pre-0.13 ("legacy") account as a person or an agent; classified accounts are not changed."""
    from uuid import uuid4
    from sqlalchemy import select, text
    from contitext.audit import permission_success
    from contitext.models import Principal
    kind = "human" if args.human else "agent"
    with factory.begin() as session:
        # Same lock as provisioning and erasure: fences concurrent principal changes.
        session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('contitext:provision', 0))"))
        principal = session.scalar(select(Principal).where(Principal.id == find_user(session, args.name).id)
                                   .with_for_update())
        if principal.actor_kind != "legacy":
            label = "a person" if principal.actor_kind == "human" else "an agent identity"
            if principal.actor_kind == kind:
                return {"user": principal.name, "user_id": str(principal.id), "kind": kind, "changed": False}
            raise ServerError(f"{principal.name} is already {label}; only accounts from before 0.13 are classified here")
        principal.actor_kind, principal.classification_revision = kind, uuid4()
        permission_success(session, "principal_classify", subject_principal_id=principal.id)
        return {"user": principal.name, "user_id": str(principal.id), "kind": kind, "changed": True}


def list_users(factory) -> dict:
    from sqlalchemy import select
    from contitext.models import Principal
    with factory() as session:
        users = []
        for principal in session.scalars(select(Principal).where(Principal.erased_at.is_(None)).order_by(Principal.name)):
            users.append({"user": principal.name, "user_id": str(principal.id), "kind": principal.actor_kind,
                          "workspaces": [f"{slug} ({role})" for _, slug, role in workspaces_of(session, principal.id)]})
    return {"users": users}


def credential(factory, args) -> dict:
    from contitext import credentials as store
    action = args.credential_action
    if getattr(args, "import_config", False):
        with factory.begin() as session:
            return store.import_config(session, os.environ.get("CONTITEXT_AUTH_TOKENS", ""))
    if action in {"issue", "rotate"} and not args.deliver_stdout:
        if args.output.exists():
            raise ServerError(f"{args.output} already exists; choose a new file")
    with factory.begin() as session:
        if action == "list":
            from sqlalchemy import select
            from contitext.models import Credential, Principal
            query = select(Credential, Principal.name).join(Principal, Principal.id == Credential.principal_id)
            if args.user:
                query = query.where(Credential.principal_id == find_user(session, args.user).id)
            rows = session.execute(query.order_by(Credential.created_at, Credential.id))
            return {"credentials": [{**store.metadata(item), "user": name} for item, name in rows]}
        from contitext.models import Principal
        if action == "revoke":
            item, changed = store.revoke(session, args.credential_id)
            return {**store.metadata(item), "changed": changed, "user": session.get(Principal, item.principal_id).name}
        if action == "rotate":
            item, token = store.rotate(session, args.credential_id)
        else:
            item, token = issue(session, args)
        result = {**store.metadata(item), "user": session.get(Principal, item.principal_id).name,
                  "rotated": action == "rotate"}
        if args.deliver_stdout:
            # The host writes the file; the token never touches container storage.
            return {**result, "token": token}
        write_credential(args.output, token)
        return {**result, "credential_file": str(args.output.resolve())}


def issue(session, args):
    from contitext import credentials as store
    resource = os.environ.get("CONTITEXT_RESOURCE_URL")
    if not resource:
        raise ServerError("CONTITEXT_RESOURCE_URL is not configured for this deployment")
    principal = find_user(session, args.user)
    workspaces = [identifier for identifier, _, _ in workspaces_of(session, principal.id)]
    if not workspaces:
        shown = json.dumps(principal.name) if " " in principal.name else principal.name
        raise ServerError(f"{principal.name} belongs to no workspace; add the account to one first: "
                          f"contitext server user add {shown} --existing --workspace WORKSPACE")
    now = datetime.now(timezone.utc)
    if args.management:
        if args.days is not None:
            raise ServerError("management credentials last at most 24 hours; --days applies to agent credentials")
        if principal.actor_kind != "human":
            raise ServerError(f"{principal.name} is not a person; management credentials are issued only to "
                              "users created with --human")
        from contitext.actors import COLLABORATION_OPERATIONS
        return store.issue(session, principal.id, args.label or "Management", purpose="human_management",
                           authorization_policy="collaboration-v1", resource=resource, workspace_ids=workspaces,
                           operations=sorted(COLLABORATION_OPERATIONS),
                           expires_at=now + timedelta(hours=MANAGEMENT_HOURS) - timedelta(seconds=5))
    days = AGENT_CREDENTIAL_DAYS if args.days is None else args.days
    if not 1 <= days <= 3650:
        raise ServerError("--days must be between 1 and 3650")
    if principal.actor_kind == "human":
        # Works in collaboration and legacy workspaces alike.
        return store.issue(session, principal.id, args.label or "Agent", resource=resource, workspace_ids=workspaces,
                           operations=AGENT_OPERATIONS, expires_at=now + timedelta(days=days),
                           authorization_policy="collaboration-v1")
    if any(policy == "collaboration-v1" for policy in workspace_policies(session, workspaces)):
        raise ServerError(f"{principal.name} is not a person, and its workspaces use collaboration permissions; "
                          "issue the agent credential to the person the agent works for instead")
    return store.issue(session, principal.id, args.label or "Agent", resource=resource, workspace_ids=workspaces,
                       operations=AGENT_OPERATIONS, expires_at=now + timedelta(days=days))


def workspace_policies(session, workspace_ids):
    from sqlalchemy import select
    from contitext.models import Workspace
    return list(session.scalars(select(Workspace.authorization_policy).where(Workspace.id.in_(workspace_ids))))


def errors():
    """Exceptions that are reported as a one-line command error."""
    from contitext.config import ConfigurationError
    from contitext.auth import AuthenticationError
    return (SetupError, ConfigurationError, AuthenticationError, FileExistsError, ValueError)
