"""Public command line.

Users work with connections, projects, context and sharing; everything that
needs direct database access lives under ``contitext server`` and runs on the
server. Commands used only by agent integrations stay out of ``--help``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from importlib.metadata import version
from pathlib import Path

from contitext.cli_output import ArgumentParser, VersionAction, output_arguments, emit


def migrate() -> None:
    from alembic import command
    from alembic.config import Config

    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    command.upgrade(config, "head")


# Renamed commands keep working for one release and say what to type instead.
# Each entry: old leading words -> new leading words.
RENAMED = {
    ("update-check",): ("upgrade", "--check"),
    ("doctor",): ("server", "status"),
    ("migrate",): ("server", "upgrade"),
    ("upgrade-check",): ("server", "upgrade", "--check"),
    ("maintenance",): ("server", "maintenance"),
    ("instance",): ("server", "instance"),
    ("mcp-http",): ("server", "run"),
    ("credential", "list"): ("server", "credential", "list"),
    ("credential", "revoke"): ("server", "credential", "revoke"),
    ("credential", "import-config"): ("server", "credential", "import-config"),
    ("project", "package"): ("project", "export"),
    ("project", "package-verify"): ("project", "verify"),
    ("project", "trash", "list"): ("project", "trash"),
}
# Removed commands: what to use instead.
REMOVED = {
    "init": "contitext server install",
    "serve": "contitext server run (the REST API was removed; use MCP over HTTP)",
    "principal": "contitext server user add|list",
    "access": "contitext share",
    "workspace": "contitext server user add NAME --workspace W, or contitext share",
    "admin": "contitext server install (the first-run seed) or contitext server user add",
    "credential": "contitext server credential issue USER --output FILE",
}


def rewrite(argv: list[str]) -> list[str]:
    """Translate a renamed command, printing one notice; leave everything else."""
    # Global options precede the command.
    index = 0
    while index < len(argv) and argv[index].startswith("-"):
        index += 2 if argv[index] in {"--connections-file", "--env-file"} else 1
    if argv[index:index + 1] == ["--local-operator"]:
        index += 1
    head = argv[index:]
    for old, new in sorted(RENAMED.items(), key=lambda item: -len(item[0])):
        if tuple(head[:len(old)]) == old:
            print(f"Note: `contitext {' '.join(old)}` is now `contitext {' '.join(new)}`.", file=sys.stderr)
            rest = [a for a in head[len(old):] if a != "--local-operator"]
            prefix = [a for a in argv[:index] if a != "--local-operator"]
            return prefix + list(new) + rest
    if head[:2] == ["project", "update"]:
        raise SystemExit('contitext: `project update` was removed in 0.13. Use: contitext project rename PROJECT "New name"')
    if head and head[0] in REMOVED and not (head[0] == "credential" and len(head) > 1 and head[1] in {"list", "revoke", "import-config"}):
        raise SystemExit(f"contitext: `{head[0]}` was removed in 0.13. Use: {REMOVED[head[0]]}")
    return argv


def _only_global_options(argv):
    """True when no command was given, as in plain `contitext`."""
    index = 0
    while index < len(argv) and argv[index] in {"--connections-file", "--env-file", "--json"}:
        index += 1 if argv[index] == "--json" else 2
    return index >= len(argv)


def build_parser():
    from contitext.cli_output import program_name
    parser = ArgumentParser(
        prog=program_name() or "contitext",
        description="Project continuity for AI agents.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Getting started:\n"
            "  contitext setup                     what to do next on this computer\n"
            "  contitext connection list           where your projects live\n"
            "  contitext project list              your projects\n"
            "  contitext context show PROJECT      latest handoff, decisions and questions\n"
            "\n"
            "In a chat, the same words without the group: `contitext: list`,\n"
            "`contitext: search TEXT`, `contitext: record decision TEXT`.\n"
            "\n"
            "On a self-hosted server: contitext server --help\n"
            "Details for any command: contitext COMMAND --help"
        ),
    )
    parser.add_argument("--version", action=VersionAction, version=version("contitext"))
    from contitext.connections import default_registry
    parser.add_argument("--connections-file", type=Path, default=default_registry(), help=argparse.SUPPRESS)
    # Private dotenv for a self-run stdio server or reader: `contitext --env-file F mcp`.
    parser.add_argument("--env-file", type=Path, action="append", default=[], help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True, title="commands", metavar="COMMAND")

    from contitext.connections import add_arguments as add_connections
    add_connections(commands)
    from contitext.project_cli import add_arguments as add_projects
    add_projects(commands)
    from contitext.context_cli import add_arguments as add_context
    add_context(commands)
    from contitext.share_cli import add_arguments as add_share
    add_share(commands)
    from contitext.agents_cli import arguments as add_agents
    add_agents(commands)
    commands.add_parser("setup", help="Where this computer stands, and the next command to run.")
    from contitext.lifecycle_cli import add_arguments as add_lifecycle
    add_lifecycle(commands)
    from contitext.version_cli import arguments as version_arguments
    version_arguments(commands)
    from contitext.local_upgrade import arguments as upgrade_arguments
    upgrade_arguments(commands)
    from contitext.server_cli import add_arguments as add_server
    add_server(commands)

    # Agent integrations and internal entry points: intentionally not listed.
    add_internal(commands)
    # 0.12 spelling with explicit revisions; hidden, kept for scripts until 0.14.
    from contitext.sharing_cli import add_arguments as add_sharing
    add_sharing(commands)
    return parser


def add_internal(commands) -> None:
    from contitext.hook_contracts import CLIENTS, PLUGIN_CLIENTS
    plugins = commands.add_parser("plugins")
    plugin_commands = plugins.add_subparsers(dest="plugin_action", required=True)
    plugin_export = plugin_commands.add_parser("export")
    plugin_export.add_argument("--client", choices=["hermes", "openclaw", "opencode"], required=True)
    plugin_export.add_argument("--output", type=Path, required=True)
    plugin_export.add_argument("--connection", type=Path, required=True)
    plugin_export.add_argument("--mappings", type=Path, required=True)
    plugin_export.add_argument("--checkpoints", action="store_true")
    plugin_export.add_argument("--state-dir", type=Path)
    plugin_export.add_argument("--dry-run", action="store_true")
    hooks = commands.add_parser("hooks")
    hook_commands = hooks.add_subparsers(dest="hook_action", required=True)
    hook_install = hook_commands.add_parser("install")
    hook_install.add_argument("--client", choices=CLIENTS, required=True)
    hook_install.add_argument("--config", type=Path, required=True, help="Explicit client hooks/settings JSON to merge.")
    hook_install.add_argument("--connection", type=Path, required=True)
    hook_install.add_argument("--mappings", type=Path, required=True)
    hook_install.add_argument("--dry-run", action="store_true")
    hook_install.add_argument("--checkpoints", action="store_true", help="Opt in to candidate progress capture and durable retry.")
    hook_install.add_argument("--state-dir", type=Path)
    hook_install.add_argument("--timeout", dest="worker_timeout", type=float, help="Explicit worker budget in seconds (0.1–10); runtime end deadlines still apply.")
    hook_status = hook_commands.add_parser("status")
    hook_status.add_argument("--state-dir", type=Path, required=True)
    hook_disable = hook_commands.add_parser("disable", help="Remove only generated hooks for this client.")
    hook_disable.add_argument("--client", choices=CLIENTS, required=True)
    hook_disable.add_argument("--config", type=Path, required=True)
    hook_disable.add_argument("--dry-run", action="store_true")
    hook_doctor = hook_commands.add_parser("doctor", help="Read-only configuration and MCP connectivity checks.")
    hook_doctor.add_argument("--client", choices=CLIENTS, required=True)
    hook_doctor.add_argument("--config", type=Path, required=True)
    hook_doctor.add_argument("--connection", type=Path, required=True)
    hook_doctor.add_argument("--mappings", type=Path, required=True)
    hook_doctor.add_argument("--state-dir", type=Path)
    hook_doctor.add_argument("--timeout", type=float, default=3)
    for action in ("flush", "checkpoint"):
        operation = hook_commands.add_parser(action)
        operation.add_argument("--client", choices=CLIENTS + PLUGIN_CLIENTS, required=True)
        operation.add_argument("--connection", type=Path, required=True)
        operation.add_argument("--mappings", type=Path, required=True)
        operation.add_argument("--state-dir", type=Path, required=True)
        operation.add_argument("--session-id", required=True)
        operation.add_argument("--conversation-id", help="Required stable conversation ID for Cursor or Hermes.")
        operation.add_argument("--source-id", help="Stable milestone identifier for an explicit intermediate candidate.")
        operation.add_argument("--task-id")
    mappings = commands.add_parser("mapping")
    mapping_commands = mappings.add_subparsers(dest="mapping_action", required=True)
    for action in ("add", "list", "remove"):
        mapping = mapping_commands.add_parser(action)
        mapping.add_argument("--mappings", type=Path, required=True, help="Explicit absolute private mapping file; never discovered from a repository.")
        mapping.add_argument("--connection", type=Path, required=True, help="Trusted command/args MCP connection JSON.")
        if action != "list":
            selector = mapping.add_mutually_exclusive_group(required=True)
            selector.add_argument("--remote")
            selector.add_argument("--directory", type=Path)
        if action == "add":
            mapping.add_argument("--project", required=True, help="Qualified workspace/project reference.")
    resolve = commands.add_parser("resolve")
    resolve.add_argument("--mappings", type=Path, required=True)
    resolve.add_argument("--connection", type=Path, required=True)
    resolve.add_argument("--cwd", type=Path, required=True)
    resolve.add_argument("--scope-id", required=True)
    resolve.add_argument("--session-id", required=True)
    resolve.add_argument("--bind", action="store_true", help="Opt in to atomic bind-if-unbound; never replace an existing binding.")
    resolve.add_argument("--timeout", type=float, default=5, help="Total connection/resolve timeout in seconds (0.1–30).")
    reader = commands.add_parser("export")
    reader.add_argument("--output", type=Path, required=True, help="Dedicated empty or managed reading folder; parent must exist.")
    reader.add_argument("--project", action="append", help="Explicit project ID; repeat to select several. Default: all accessible projects.")
    reader.add_argument("--watch", type=int, metavar="SECONDS", help="Refresh repeatedly; minimum 10 seconds. Otherwise export once.")
    client = commands.add_parser("client-config")
    transport = client.add_mutually_exclusive_group(required=True)
    transport.add_argument("--connection", type=Path, help="Existing stdio or HTTP connection profile.")
    transport.add_argument("--config-file", help="Absolute private dotenv of a self-run stdio server.")
    client.add_argument("--bridge", action="store_true", help="Generate a resilient local stdio connector entry.")
    client.add_argument("--executable", default="contitext", help="Installed executable path for --config-file.")
    client.add_argument("--credential-file", help="Absolute private token dotenv; overrides the shared token.")
    commands.add_parser("mcp")
    connector = commands.add_parser("connect")
    connector.add_argument("--connection", type=Path, required=True)
    commands.add_parser("mcp-smoke")


def main(argv: list[str] | None = None) -> None:
    from contitext.cli_output import ProgramName, program_name
    name = program_name()
    streams = sys.stdout, sys.stderr
    if name:
        commands = [*next(a for a in build_parser()._actions
                          if isinstance(a, argparse._SubParsersAction)).choices,
                    *(old[0] for old in RENAMED), *REMOVED, "COMMAND"]
        sys.stdout, sys.stderr = (ProgramName(s, name, commands) for s in streams)
    try:
        _main(argv)
    except SystemExit as exit:
        # A message given to SystemExit is printed after main returns, past the renaming streams.
        if name and isinstance(exit.code, str):
            exit.code = sys.stderr.rename(exit.code)
        raise
    finally:
        sys.stdout, sys.stderr = streams


def _main(argv):
    argv = rewrite(list(sys.argv[1:] if argv is None else argv))
    if _only_global_options(argv):
        argv = [*argv, "setup"]
    parser = build_parser()
    output_arguments(parser, argv)
    args = parser.parse_args(argv)
    parser.usage_on_error = False
    try:
        dispatch(parser, args)
    except KeyboardInterrupt:
        raise SystemExit(130) from None


def dispatch(parser, args) -> None:
    command = args.command
    if command == "resolve" and not 0.1 <= args.timeout <= 30:
        parser.error("--timeout must be between 0.1 and 30 seconds")
    if command == "export" and args.watch is not None and args.watch < 10:
        parser.error("--watch must be at least 10 seconds")
    if args.env_file and command not in {"mcp", "export", "server", "mcp-smoke"}:
        parser.error("--env-file is only for a self-run stdio server: contitext --env-file FILE mcp")
    if command == "upgrade":
        if getattr(args, "check", False):
            return run_version(parser, args)
        from contitext.local_upgrade import run as run_upgrade
        raise SystemExit(run_upgrade(args))
    for env_file in args.env_file:
        from dotenv import dotenv_values
        if not env_file.is_file():
            parser.error("configuration file does not exist")
        try:
            values = dotenv_values(env_file, interpolate=False)
        except (OSError, UnicodeError):
            parser.error("cannot read configuration file")
        os.environ.update({key: value for key, value in values.items() if value is not None})
    if command == "version":
        return run_version(parser, args)
    if command == "server":
        from contitext.server_cli import run as run_server, errors
        from sqlalchemy.exc import SQLAlchemyError
        try:
            result = run_server(args)
        except errors() as exc:
            parser.error(str(exc))
        except SQLAlchemyError:
            parser.error("database operation failed; check that the deployment is running and migrated "
                         "(contitext server status)")
        if args.server_action != "run":
            emit(args, result)
            if args.server_action in {"status"} and result.get("ok") is False:
                raise SystemExit(1)
            if args.server_action == "upgrade" and not result.get("ok", True):
                raise SystemExit(1)
            if args.server_action == "maintenance" and (result.get("errors") or result.get("accounts_blocked", 0)):
                raise SystemExit(1)
        return
    if getattr(args, "lifecycle", False):
        from contitext.lifecycle_cli import run as run_lifecycle
        from contitext.resolution import ResolutionError
        try:
            emit(args, run_lifecycle(args))
        except (ResolutionError, ValueError, OSError) as error:
            parser.error(str(error))
        return
    if command == "setup":
        from contitext.setup_guide import document
        emit(args, document(args.connections_file))
        return
    if command == "agents":
        from contitext.agents_cli import run as run_agents
        from contitext.agent_jsonc import InstallError
        from contitext.resolution import ResolutionError
        try:
            result = run_agents(args)
        except (InstallError, ResolutionError, ValueError, OSError) as error:
            parser.error(str(error) if isinstance(error, (InstallError, ResolutionError, ValueError))
                         else "cannot read or write an agent configuration file; nothing was changed")
        emit(args, result)
        return
    if command == "share":
        from contitext.share_cli import run as run_share
        from contitext.resolution import ResolutionError
        from contitext.tunnel import TunnelError
        try:
            result = run_share(args)
        except (ResolutionError, TunnelError, ValueError) as error:
            parser.error(str(error))
        except (EOFError, KeyboardInterrupt):
            parser.error("nothing changed")
        emit(args, result)
        return
    if command == "sharing":
        from contitext.sharing_cli import run as run_sharing
        from contitext.resolution import ResolutionError
        print("`contitext sharing` is now `contitext share`, which takes account names; "
              "see: contitext share --help", file=sys.stderr)
        try:
            emit(args, run_sharing(args))
        except (ResolutionError, OSError, ValueError) as error:
            parser.error(str(error))
        return
    if command == "connection":
        from contitext.connections import manage as manage_connections
        from contitext.resolution import ResolutionError
        from contitext.tunnel import TunnelError
        try:
            result = manage_connections(args)
        except (ResolutionError, TunnelError, OSError, ValueError) as error:
            parser.error(str(error))
        except (EOFError, KeyboardInterrupt):
            parser.error("not added")
        emit(args, result)
        if args.connection_action == "check" and not result["ok"]:
            raise SystemExit(1)
        return
    if command == "context":
        from contitext.context_cli import run as run_context
        from contitext.resolution import ResolutionError
        from contitext.tunnel import TunnelError
        try:
            result = run_context(args)
        except (ResolutionError, TunnelError, ValueError) as error:
            parser.error(str(error))
        except KeyboardInterrupt:
            parser.error("stopped")
        emit(args, result)
        return
    if command == "project":
        from contitext.project_cli import run as run_project
        from contitext.resolution import ResolutionError
        from contitext.auth import AuthenticationError, GrantDeniedError, ProjectNotFoundError
        from contitext.limits import ResourceLimitError
        try:
            result = run_project(args)
        except (ResolutionError, ValueError, AuthenticationError, GrantDeniedError, ProjectNotFoundError,
                ResourceLimitError) as error:
            parser.error(str(error))
        except (EOFError, KeyboardInterrupt):
            parser.error("nothing changed")
        except OSError:
            parser.error("cannot access the file or private state; check paths, ownership and free space")
        emit(args, result)
        return
    if command == "plugins":
        from contitext.plugin_export import export
        from contitext.resolution import ResolutionError
        try:
            emit(args, export(args))
        except (ResolutionError, OSError, ValueError):
            parser.error("plugin export failed; check explicit paths, private state and a new output directory")
        return
    if command == "connect":
        import asyncio
        from contitext.connector import run
        from contitext.resolution import ResolutionError
        try:
            asyncio.run(run(args.connection))
        except (ResolutionError, OSError):
            parser.error("cannot load the explicit connection profile")
        return
    if command == "hooks":
        return run_hooks(parser, args)
    if command in {"mapping", "resolve"}:
        import asyncio
        from contitext.resolution import ResolutionError, edit_mapping
        from contitext.session_client import resolve_command
        try:
            result = edit_mapping(args) if command == "mapping" else asyncio.run(resolve_command(args))
        except ResolutionError as exc:
            parser.error(str(exc))
        emit(args, result)
        if command == "resolve" and result["status"] in {"unmatched", "ambiguous"}:
            raise SystemExit(1)
        return
    if command == "export":
        from contitext.reader import run
        from contitext.auth import AuthenticationError
        from contitext.config import ConfigurationError
        from contitext.projector import ProjectionSafetyError
        try:
            raise SystemExit(run(args))
        except (AuthenticationError, ConfigurationError, ValueError, OSError, ProjectionSafetyError):
            parser.error("cannot start reader; check authentication, output ownership, permissions, and configuration")
    if command == "client-config":
        from contitext.diagnostics import client_config
        try:
            emit(args, client_config(args))
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        return
    if command == "mcp":
        from contitext.mcp_server import main as run_mcp
        run_mcp()
    elif command == "mcp-smoke":
        from contitext.mcp_smoke import run_smoke
        import asyncio
        try:
            asyncio.run(run_smoke())
        except Exception:
            emit(args, {"status": "error", "message": "MCP smoke check failed; check the disposable test deployment and its credentials."}, error=True)
            raise SystemExit(1) from None
        emit(args, {"status": "ok", "message": "All eight MCP tools passed the smoke check."})


def run_version(parser, args) -> None:
    from contitext.version_cli import run
    from contitext.resolution import ResolutionError
    try:
        run(args)
    except (ResolutionError, OSError, ValueError, TimeoutError) as error:
        parser.error(str(error) if isinstance(error, (ResolutionError, ValueError)) else "version probe unavailable")


def run_hooks(parser, args) -> None:
    from contitext.hook_config import install
    from contitext.resolution import ResolutionError
    try:
        if args.hook_action == "install":
            result = install(args)
        elif args.hook_action == "disable":
            from contitext.hook_config import disable
            result = disable(args)
        elif args.hook_action == "doctor":
            import asyncio
            from contitext.hook_diagnostics import doctor
            if not 0.1 <= args.timeout <= 10:
                raise ResolutionError("timeout must be between 0.1 and 10 seconds")
            result = asyncio.run(doctor(args))
        elif args.hook_action == "status":
            from contitext.outbox import status
            result = status(args.state_dir)
        else:
            from contitext.hooks import run_supervised
            from contitext.outbox import stage, status
            args.timeout, args.max_bytes = 3, 12000
            event = {"hook_event_name": "Checkpoint", "session_id": args.session_id}
            if args.client in ("cursor", "hermes"):
                if not args.conversation_id:
                    raise ResolutionError("Cursor/Hermes checkpoint/flush requires --conversation-id")
                event["conversation_id"] = args.conversation_id
            if args.hook_action == "checkpoint":
                if not args.source_id:
                    raise ResolutionError("checkpoint requires --source-id")
                summary = sys.stdin.read(65537)
                if len(summary.encode()) > 65536 or not summary.strip():
                    raise ResolutionError("provide a nonempty bounded summary on stdin")
                event.update(last_assistant_message=summary, source_id=args.source_id)
                if stage(args, event) is None:
                    raise ResolutionError("no captured binding; start the session with the configured hook first")
            run_supervised(args, json.dumps(event).encode())
            result = status(args.state_dir)
        emit(args, result)
    except ResolutionError as exc:
        parser.error(str(exc))
    except OSError:
        parser.error("hook configuration failed; check trusted paths, permissions and existing hooks")


if __name__ == "__main__":
    main()
