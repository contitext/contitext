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


def _is_event(value) -> bool:
    return isinstance(value, dict) and "kind" in value and "payload" in value


def _event(event: dict) -> str:
    """One entry on one line: time, kind, text, who wrote it."""
    payload = event["payload"] or {}
    if event["kind"] == "handoff":
        text = f"{payload.get('summary', '')} Next: {payload.get('next_action', '')}"
    else:
        text = payload.get("text") or json.dumps(payload, ensure_ascii=False)
    who = event.get("author") or ""
    if event.get("agent"):
        who += f" via {event['agent']}"
    when = (event.get("created_at") or "")[:16].replace("T", " ")
    replaced = "  [replaced]" if event.get("replaced_by") else ""
    return f"{when}  {event['kind']:<10}  {text}  ({who}){replaced}"


def _context(c: dict) -> str:
    """A project and where it stands: what an agent says after use or status."""
    lines = [f"{c['full_name']} ({c['role']}, {c['state']}, {c['events']} entries)"]
    handoff = c.get("latest_handoff")
    if handoff:
        p = handoff["payload"]
        lines += ["", "Latest handoff: " + _event(handoff).split("  ", 1)[0] + f" by {handoff.get('author')}",
                  f"  Summary: {p.get('summary', '')}"]
        for label, key in (("Done", "completed"), ("Now", "current"), ("Blockers", "blockers")):
            for item in p.get(key) or []:
                lines.append(f"  {label}: {item}")
        lines.append(f"  Next: {p.get('next_action', '')}")
    else:
        lines += ["", "No handoff yet."]
    if c.get("since_handoff"):
        lines += ["", "Since then:"] + [f"  {_event(e)}" for e in c["since_handoff"]]
    if c.get("recent_decisions"):
        lines += ["", "Recent decisions:"] + [f"  {_event(e)}" for e in c["recent_decisions"]]
    if c.get("open_questions"):
        lines += ["", "Open questions:"] + [f"  {_event(e)}" for e in c["open_questions"]]
    return "\n".join(lines)


def render(value) -> str:
    """Plain text for people: entries one per line, a project with its handoff, other
    lists of records as a table and records as `key: value` lines."""
    if isinstance(value, dict) and "latest_handoff" in value:
        return _context(value)
    if _is_event(value):
        return ("Already recorded: " if value.get("duplicate") else "Saved: ") + _event(value)
    if isinstance(value, list) and value and all(_is_event(v) for v in value):
        return "\n".join(_event(v) for v in value)
    if isinstance(value, dict) and isinstance(value.get("events"), list) and all(_is_event(v) for v in value["events"]):
        return "\n".join(_event(v) for v in value["events"]) or "(none)"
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
        from contitext import client_cli
        return client_cli.run(args, emit)
    except ContitextError as error:
        print(f"contitext: {error.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
