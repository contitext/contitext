"""Self-hosted server setup: configuration, database preparation and install.

A self-hosted deployment has exactly one shape:

* PostgreSQL with two roles: an owner role for migrations and trusted operator
  commands, and a restricted runtime role for the service;
* ``contitext server run`` serving MCP, management, lifecycle, import and export
  over HTTP, bound to loopback on the host;
* database-issued credentials only.

Remote clients reach it through an SSH tunnel or an HTTPS front end (for
example Tailscale Serve or Caddy); nothing else is exposed.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
from urllib.parse import urlsplit
from uuid import uuid4

SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
RUNTIME_ROLE = "contitext_runtime"
DEFAULT_PORT = 18791
# The eight MCP tools plus read-only export, used by the optional reader.
AGENT_OPERATIONS = ["context_get", "context_handoff", "context_record", "context_search", "export",
                    "project_bind", "project_create", "project_current", "project_list"]
AGENT_CREDENTIAL_DAYS = 365
CREDENTIAL_FILE = "agent-credential.json"
PROFILE_FILE = "agent-connection.json"


class SetupError(RuntimeError):
    pass


def install_arguments(install) -> None:
    """Options of `contitext server install`; also used by scripts/bootstrap.py."""
    install.add_argument("--user", default="Local owner", help="Display name of the first human user.")
    install.add_argument("--workspace", default="personal", help="Initial workspace slug.")
    install.add_argument("--project", default="welcome", help="Initial project; never selected in a chat automatically.")
    install.add_argument("--name", default=None, help="Initial project display name.")
    install.add_argument("--port", type=int, default=DEFAULT_PORT, help="Loopback port for the service.")
    install.add_argument("--url", default=None, help="Public https://…/mcp address when an HTTPS front end is used.")
    install.add_argument("--restore", type=Path, metavar="BACKUP",
                         help="Start from a database backup of an earlier deployment (a pg_dump file) instead of a "
                              "new database. Its projects, accounts and server identity are kept; nothing is seeded.")
    install.add_argument("--no-start", action="store_true", help="Only write the configuration.")
    install.add_argument("--verbose", action="store_true", help="Show Docker Compose output.")


def _literal_json(value) -> str:
    # JSON unicode escapes avoid differing dotenv backslash and interpolation rules.
    return (json.dumps(value, separators=(",", ":"))
            .replace("\\\\", "\\u005c").replace("'", "\\u0027").replace("$", "\\u0024"))


def configuration(*, workspace="personal", workspace_name=None, project="welcome", project_name=None,
                  user="Local owner", port=DEFAULT_PORT, url=None, http=True) -> tuple[dict[str, str], dict, str]:
    """Return private dotenv values, a summary and the initial agent token.

    With ``http`` the initial credential is bounded for ``mcp-http``: bound to
    the service URL and the initial workspace, limited to the agent
    operations, and expiring after a year. The token is never written to the
    dotenv file; only its hash is part of the seed.
    """
    if not SLUG.fullmatch(workspace):
        raise SetupError("workspace must be a slug of 1-128 letters, digits, dots, underscores or hyphens")
    if not SLUG.fullmatch(project):
        raise SetupError("project must contain only letters, digits, dots, underscores or hyphens")
    for value in (user, workspace_name, project_name):
        if value is not None and (not value.strip() or "\n" in value or "\r" in value):
            raise SetupError("names must be non-empty single lines")
    if not 1 <= int(port) <= 65535:
        raise SetupError("port must be between 1 and 65535")
    local = f"127.0.0.1:{port}"
    resource = url or f"http://{local}/mcp"
    from contitext.urls import secure_url
    try:
        resource = secure_url(resource)
    except ValueError as exc:
        raise SetupError(str(exc)) from None
    if urlsplit(resource).path != "/mcp":
        raise SetupError("the service URL must end with /mcp")
    hosts = sorted({urlsplit(resource).netloc, local})

    principal, token = str(uuid4()), "ctx_" + secrets.token_urlsafe(32)
    owner_password, runtime_password = secrets.token_hex(24), secrets.token_hex(24)
    credential = {"principal_id": principal, "name": "Initial local agent",
                  "token_sha256": hashlib.sha256(token.encode()).hexdigest()}
    if http:
        credential.update(resource=resource, workspaces=[workspace], operations=AGENT_OPERATIONS,
                          expires_in_days=AGENT_CREDENTIAL_DAYS)
    seed = {
        "principals": [{"id": principal, "name": user, "actor_kind": "human"}],
        "workspaces": [{"slug": workspace, "display_name": workspace_name or workspace}],
        "memberships": [{"workspace": workspace, "principal_id": principal, "role": "owner"}],
        "projects": [{"id": f"{workspace}/{project}", "display_name": project_name or project, "status": "active"}],
        "acls": [{"project_id": f"{workspace}/{project}", "principal_id": principal, "role": "owner"}],
        "credentials": [credential],
    }
    values = {
        "POSTGRES_USER": "contitext", "POSTGRES_DB": "contitext", "POSTGRES_PASSWORD": owner_password,
        "CONTITEXT_OWNER_DATABASE_URL": f"postgresql+psycopg://contitext:{owner_password}@postgres:5432/contitext",
        "CONTITEXT_RUNTIME_DATABASE_URL": f"postgresql+psycopg://{RUNTIME_ROLE}:{runtime_password}@postgres:5432/contitext",
        "CONTITEXT_PORT": str(port),
        "CONTITEXT_RESOURCE_URL": resource,
        "CONTITEXT_ALLOWED_HOSTS": ",".join(hosts),
        "CONTITEXT_SEED_JSON": _literal_json(seed),
        "CONTITEXT_SMOKE_PROJECT_ID": f"{workspace}/{project}",
        "CONTITEXT_READER_UID": str(os.getuid()) if hasattr(os, "getuid") else "10001",
        "CONTITEXT_READER_GID": str(os.getgid()) if hasattr(os, "getgid") else "10001",
    }
    if not http:
        # Only the local stdio entry point accepts bare project IDs; the HTTP
        # service always uses workspace/project.
        values["CONTITEXT_COMPATIBILITY_WORKSPACE"] = workspace
    summary = {"workspace": workspace, "project_reference": f"{workspace}/{project}",
               "principal_id": principal, "url": resource}
    return values, summary, token


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(text)


def write_agent_files(directory: Path, url: str, token: str) -> Path:
    """Write the private agent credential and a connection profile using it."""
    credential = directory / CREDENTIAL_FILE
    profile = directory / PROFILE_FILE
    _write_private(credential, json.dumps({"token": token}) + "\n")
    _write_private(profile, json.dumps({"url": url, "credential_file": str(credential)}, indent=2) + "\n")
    return profile


def write_configuration(path: Path, values: dict[str, str]) -> None:
    """Create a new mode-0600 dotenv file; never overwrite an existing one."""
    lines = ["# Private credentials. Do not commit, share, or shell-source this file."]
    lines += [f"{key}='{value}'" for key, value in values.items()]
    _write_private(path, "\n".join(lines) + "\n")


def _role_from_url(url: str) -> tuple[str, str]:
    parts = urlsplit(url.replace("postgresql+psycopg://", "postgresql://", 1))
    if not parts.username or not parts.password or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", parts.username):
        raise SetupError("CONTITEXT_RUNTIME_DATABASE_URL needs a lowercase role name and password")
    from urllib.parse import unquote
    return parts.username, unquote(parts.password)


def prepare(environ=None) -> dict:
    """Run with the owner role: migrate, provision the runtime role, seed once.

    Safe to repeat on every start. The runtime role's password follows the
    configuration, so rotating it only needs a configuration change.
    """
    values = os.environ if environ is None else environ
    from sqlalchemy import text
    from contitext.config import Settings
    from contitext.cli import migrate
    from contitext.database_roles import grant_runtime_access
    from contitext.db import create_database_engine
    settings = Settings.from_env(values, require_auth=False)
    runtime_url = values.get("CONTITEXT_RUNTIME_DATABASE_URL", "")
    role, password = _role_from_url(runtime_url)
    migrate()
    engine = create_database_engine(settings.database_url)
    try:
        with engine.begin() as connection:
            quoted = connection.dialect.identifier_preparer.quote(role)
            exists = connection.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": role})
            literal = connection.scalar(text("SELECT quote_literal(:value)"), {"value": password})
            verb = "ALTER" if exists else "CREATE"
            connection.execute(text(f"{verb} ROLE {quoted} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {literal}"))
            database = connection.scalar(text("SELECT current_database()"))
            connection.execute(text(f"GRANT CONNECT ON DATABASE {connection.dialect.identifier_preparer.quote(database)} TO {quoted}"))
            grant_runtime_access(connection, role)
    finally:
        engine.dispose()
    seeded = {}
    if values.get("CONTITEXT_SEED_JSON"):
        from contitext.admin import SeedDocument, seed_database
        seeded = seed_database(settings.database_url, SeedDocument.model_validate_json(values["CONTITEXT_SEED_JSON"]), if_empty=True)
    return {"status": "ok", "runtime_role": role, "seeded": seeded}


def _compose(directory: Path, *args: str, check=True, capture=False):
    docker = shutil.which("docker")
    if docker is None:
        raise SetupError("Docker with Compose is required; install it and retry")
    return subprocess.run([docker, "compose", *args], cwd=directory, check=check, text=True,
                          capture_output=capture)


def compose_project_name(directory: Path) -> str:
    """The Compose project name for a checkout: COMPOSE_PROJECT_NAME, or the directory name as Compose normalizes it."""
    name = os.environ.get("COMPOSE_PROJECT_NAME") or directory.name
    return re.sub(r"[^a-z0-9_-]", "", name.lower()).lstrip("_-")


def compose_project_in_use(name: str) -> bool:
    """Whether Docker already has containers or the database volume of Compose project `name`."""
    docker = shutil.which("docker")
    if docker is None or not name:
        return False
    containers = subprocess.run([docker, "ps", "-aq", "--filter", f"label=com.docker.compose.project={name}"],
                                capture_output=True, text=True, check=False)
    volumes = subprocess.run([docker, "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={name}"],
                             capture_output=True, text=True, check=False)
    return bool(containers.stdout.strip() or volumes.stdout.strip())


def port_in_use(port: int) -> bool:
    """Whether something already listens on 127.0.0.1:port, where the service will publish."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def discard_new_deployment(directory: Path) -> None:
    """Undo a first start that failed: its containers, its new volume and the files the install wrote.

    Only called after install has checked that no other deployment uses this Compose project name,
    so the volume removed here is the one this install just created.
    """
    _compose(directory, "down", "-v", "--remove-orphans", check=False, capture=True)
    for name in (".env", CREDENTIAL_FILE, PROFILE_FILE):
        (directory / name).unlink(missing_ok=True)


def _instance_id(directory: Path) -> str | None:
    """Read the instance identity of a started deployment, or None if unavailable."""
    from uuid import UUID
    try:
        result = _compose(directory, "exec", "-T", "postgres", "sh", "-c",
                          'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "SELECT instance_id FROM core_instance"',
                          capture=True)
        return str(UUID(result.stdout.strip()))
    except (subprocess.CalledProcessError, ValueError, SetupError):
        return None


def restore_install(directory: Path, env: Path, backup: Path, url: str, verbose=False) -> dict:
    """Fill the new database from a backup, then start; prepare() migrates it and adds the runtime role."""
    def failed(step, exc):
        detail = (getattr(exc, "stderr", "") or "").strip().splitlines()[-3:]
        discard_new_deployment(directory)
        return SetupError(f"{step} failed. The new deployment was removed again; the backup is untouched. "
                          "Fix the problem and run the same command again. Last output: " + " | ".join(detail))
    try:
        _compose(directory, "up", "-d", "--wait", "postgres", capture=not verbose)
    except subprocess.CalledProcessError as exc:
        raise failed("starting the database", exc) from None
    with backup.open("rb") as stream:
        custom = stream.read(5) == b"PGDMP"
    command = ('pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-acl --exit-on-error' if custom
               else 'psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"')
    docker = shutil.which("docker")
    with backup.open("rb") as stream:
        result = subprocess.run([docker, "compose", "exec", "-T", "postgres", "sh", "-c", command], cwd=directory,
                                stdin=stream, capture_output=True)
    if result.returncode != 0:
        error = subprocess.CalledProcessError(result.returncode, command)
        error.stderr = result.stderr.decode("utf-8", "replace")
        raise failed(f"restoring {backup.name}", error)
    try:
        _compose(directory, "up", "-d", "--build", "--wait", capture=not verbose)
    except subprocess.CalledProcessError as exc:
        raise failed("starting the deployment", exc) from None
    found = _compose(directory, "exec", "-T", "postgres", "sh", "-c",
                     'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA -F "|" -c "'
                     "SELECT 'account', name, actor_kind FROM principals WHERE erased_at IS NULL "
                     "UNION ALL SELECT 'workspace', slug, authorization_policy FROM workspaces "
                     "UNION ALL SELECT 'projects', count(*)::text, '' FROM projects WHERE lifecycle_state <> 'purged' "
                     "UNION ALL SELECT 'ownerless', w.slug, '' FROM workspaces w WHERE NOT EXISTS (SELECT 1 FROM "
                     "workspace_members m JOIN principals p ON p.id = m.principal_id WHERE m.workspace_id = w.id "
                     "AND m.role = 'owner' AND p.actor_kind IN ('human', 'legacy'))\"",
                     capture=True, check=False).stdout.splitlines()
    rows = [line.split("|") for line in found if line.count("|") == 2]
    accounts = [(name, kind) for what, name, kind in rows if what == "account"]
    legacy = [w for what, w, policy in rows if what == "workspace" and policy != "collaboration-v1"]
    quoted = lambda name: json.dumps(name) if " " in name else name  # noqa: E731
    steps = [f"Mark each account from before 0.13 as a person (or --agent): contitext server user classify "
             f"{quoted(name)} --human" for name, kind in accounts if kind == "legacy"]
    people = [name for name, kind in accounts if kind in {"human", "legacy"}]
    for what, slug, _ in rows:
        if what == "ownerless":
            who = quoted(people[0]) if len(people) == 1 else "NAME"
            steps.append(f"Make a person the owner of workspace {slug}: contitext server user add {who} --existing "
                         f"--workspace {slug} --role owner")
    if legacy:
        steps.append("Let the restored workspaces share and rename (preview first): contitext server workspace upgrade")
    credential = directory / CREDENTIAL_FILE
    if people:
        steps.append(f"Give a person a credential: contitext server credential issue {quoted(people[0])} "
                     f"--output {credential}")
    steps.append(f"Connect from another machine: contitext connection add NAME --ssh THIS_HOST --server-dir {directory}")
    # Like a new install: the connection profile names the service URL and the default credential file.
    _write_private(directory / PROFILE_FILE, json.dumps({"url": url, "credential_file": str(credential)}, indent=2) + "\n")
    return {"configuration": str(env), "url": url, "restored": str(backup), "started": True,
            "instance_id": _instance_id(directory),
            "projects": next((int(n) for what, n, _ in rows if what == "projects"), None),
            "accounts": [name for name, _ in accounts], "next": steps}


def install(args) -> dict:
    """Write configuration in a source checkout and start the deployment."""
    directory = Path(args.directory).resolve()
    if not (directory / "compose.yaml").is_file() or not (directory / "Dockerfile").is_file():
        raise SetupError(f"{directory} is not a Contitext source checkout (compose.yaml and Dockerfile are required)")
    env = directory / ".env"
    for existing in (env, directory / CREDENTIAL_FILE, directory / PROFILE_FILE):
        if existing.exists():
            raise SetupError(f"{existing} already exists; this deployment is already configured. "
                             "Remove the deployment first to start over.")
    values, summary, token = configuration(workspace=args.workspace, project=args.project, project_name=args.name,
                                           user=args.user, port=args.port, url=args.url)
    backup = getattr(args, "restore", None)
    project = compose_project_name(directory)
    if (backup is not None or not args.no_start) and compose_project_in_use(project):
        # Compose names a deployment after its directory: a second checkout with the
        # same name would take over the other deployment's containers and database.
        raise SetupError(f"Docker already has a deployment named {project!r} (from a directory with the same name). "
                         "Use a checkout directory with a different name, for example: "
                         f"git clone … {directory.parent / (project + '-2')}")
    if (backup is not None or not args.no_start) and port_in_use(args.port):
        free = next((p for p in range(args.port + 10, args.port + 500, 10) if not port_in_use(p)), None)
        raise SetupError(f"port {args.port} on 127.0.0.1 is already in use; nothing was written. "
                         + (f"Choose a free port, for example: --port {free}" if free else "Choose a free port with --port"))
    if backup is not None:
        backup = Path(backup).expanduser().resolve()
        if not backup.is_file():
            raise SetupError(f"{backup} is not a file; give the backup made from the earlier deployment")
        if args.no_start:
            raise SetupError("--restore starts the database to fill it; leave out --no-start")
        # The backup brings its own accounts and projects; the first-run seed and its credential do not apply.
        values.pop("CONTITEXT_SEED_JSON")
        values.pop("CONTITEXT_SMOKE_PROJECT_ID")
        write_configuration(env, values)
        return restore_install(directory, env, backup, values["CONTITEXT_RESOURCE_URL"], args.verbose)
    write_configuration(env, values)
    # Agents on this machine use the loopback address; the credential is bound
    # to the configured service URL, which the Host header carries.
    profile = write_agent_files(directory, summary["url"], token)
    summary["configuration"] = str(env)
    summary["agent_profile"] = str(profile)
    if args.no_start:
        summary["started"] = False
        return summary
    try:
        _compose(directory, "up", "-d", "--build", "--wait", capture=not args.verbose)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip().splitlines()[-5:]
        discard_new_deployment(directory)
        raise SetupError("starting the deployment failed, so it was removed again (nothing is kept). Fix the "
                         "problem and run the same command again. Last output: " + " | ".join(detail)) from None
    summary["started"] = True
    summary["instance_id"] = _instance_id(directory)
    pin = (f"--expect-instance {summary['instance_id']}" if summary["instance_id"]
           else f"--expect-instance <instance_id from: contitext connection inspect --profile {profile}>")
    summary["next"] = [
        f"Connect this machine: contitext connection add NAME --profile {profile} {pin} "
        f"--expect-principal {summary['principal_id']}",
        f"Connect another machine over SSH: contitext connection add NAME --ssh THIS_HOST --server-dir {directory}",
    ]
    return summary
