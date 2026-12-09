"""The `contitext` command."""
from __future__ import annotations

import argparse
import json
import sys

from contitext import __version__


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def render(value) -> str:
    """Plain text for people: lists of records as a table, records as `key: value` lines."""
    if isinstance(value, list):
        if not value:
            return "(none)"
        if all(isinstance(row, dict) for row in value):
            columns = [k for k in value[0] if not isinstance(value[0][k], (dict, list)) or k == "projects"]
            rows = [[_cell(row.get(k)) for k in columns] for row in value]
            widths = [max(len(c), *(len(r[i]) for r in rows)) for i, c in enumerate(columns)]
            lines = ["  ".join(c.upper().ljust(w) for c, w in zip(columns, widths)).rstrip()]
            lines += ["  ".join(v.ljust(w) for v, w in zip(r, widths)).rstrip() for r in rows]
            return "\n".join(lines)
        return "\n".join(_cell(v) for v in value)
    if isinstance(value, dict):
        return "\n".join(f"{k}: {_cell(v)}" for k, v in value.items())
    return _cell(value)


def _emit(as_json: bool):
    def emit(value) -> int:
        print(json.dumps(value, ensure_ascii=False, default=str) if as_json else render(value))
        return 0
    return emit


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="contitext", description="Shared project context for AI agents.")
    root.add_argument("--version", action="version", version=f"contitext {__version__}")
    root.add_argument("--json", action="store_true", help="Machine-readable output.")
    commands = root.add_subparsers(dest="command", metavar="COMMAND")
    from contitext import client_cli, server_cli
    client_cli.add_parsers(commands)
    agents = commands.add_parser("agents", help="Contitext in your agents (Claude Code, Codex, Cursor, ...).")
    a = agents.add_subparsers(dest="action", required=True, metavar="ACTION")
    for verb, text in (("install", "Add or refresh Contitext in every agent found on this computer."),
                       ("status", "Which agents have Contitext and whether it is current."),
                       ("remove", "Remove Contitext from agents; other settings stay.")):
        sub = a.add_parser(verb, help=text)
        if verb != "status":
            sub.add_argument("--agent", action="append", help="Only this agent (repeatable).")
    proxy = commands.add_parser("mcp-proxy", help="Local stdio MCP server that forwards to a connection (agents run it).")
    proxy.add_argument("--connection")
    hook = commands.add_parser("hook", help="Agent session-start hook (agents run it).")
    hook.add_argument("agent")
    hook.add_argument("--connection")
    server_cli.add_parser(commands)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if not args.command:
        parser().print_help()
        return 0
    emit = _emit(args.json)
    from contitext.errors import ContitextError
    try:
        if args.command == "server":
            from contitext import server_cli
            return server_cli.run(args, emit)
        if args.command == "mcp-proxy":
            from contitext import proxy
            return proxy.run(args.connection)
        if args.command == "hook":
            from contitext import hook
            return hook.run(args.agent, args.connection)
        if args.command == "agents":
            from contitext import agents
            if args.action == "status":
                return emit(agents.status())
            fn = agents.install if args.action == "install" else agents.remove
            return emit(fn(only=args.agent))
        from contitext import client_cli
        return client_cli.run(args, emit)
    except ContitextError as error:
        print(f"contitext: {error.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
