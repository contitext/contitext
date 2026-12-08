"""Terminal presentation only; service documents and MCP/hook protocols stay intact."""

from __future__ import annotations

from types import SimpleNamespace

import argparse
import json
from pathlib import Path
import shlex
import sys
import unicodedata


class ProgramName:
    """Write `contitext COMMAND` hints as the command people actually type.

    A side-by-side candidate runs as `contitext-next` (CONTITEXT_PROGRAM), so
    its hints must name that, or following one would run the installed release.
    Only `contitext` followed by one of its own commands changes; paths, chat
    syntax (`contitext: list`) and prose stay as they are.
    """

    def __init__(self, stream, name, commands):
        import re
        self._stream, self._name = stream, name
        words = "|".join(sorted((re.escape(c) for c in commands), key=len, reverse=True))
        self._pattern = re.compile(rf"(?<![\w/.:-])contitext(?= (?:{words})(?![\w-]))")

    def rename(self, text):
        text = self._pattern.sub(self._name, text)
        return self._name + text[len("contitext"):] if text.startswith("contitext: ") else text

    def write(self, text):
        return self._stream.write(self._pattern.sub(self._name, text))

    def __getattr__(self, name):
        return getattr(self._stream, name)


def program_name():
    """The candidate's command name from its wrapper, or None for the release."""
    import os
    import re
    name = os.environ.get("CONTITEXT_PROGRAM", "")
    return name if re.fullmatch(r"contitext-[a-z0-9]+", name) else None


class ArgumentParser(argparse.ArgumentParser):
    """Share explicit output selection with nested parsers, including parse errors."""

    json_errors = False
    # After parsing, errors are about the request, not the command line: no usage text.
    usage_on_error = True

    def error(self, message):
        document = {"error": message}
        try:
            structured = json.loads(message)
        except (ValueError, TypeError):
            structured = None
        if (
            isinstance(structured, dict)
            and structured.get("code") == "route_selection_failed"
        ):
            document = structured
        if self.json_errors:
            print(json.dumps(document))
            self.exit(2)
        if document is structured:
            message = "\n".join(details(document, include_ids=True))
        if not self.usage_on_error:
            self.exit(2, f"{self.prog}: error: {message}\n")
        super().error(message)


class VersionAction(argparse._VersionAction):
    def __call__(self, parser, namespace, values, option_string=None):
        print(
            json.dumps({"version": self.version})
            if parser.json_errors
            else self.version
        )
        parser.exit()


def output_arguments(parser, argv):
    # Do this after building the tree so pre-existing --json flags are reused.
    before_separator = argv[: argv.index("--")] if "--" in argv else argv
    enabled = "--json" in before_separator

    def visit(current):
        current.json_errors = enabled
        option = current._option_string_actions.get("--json")
        if option is None:
            option = current.add_argument(
                "--json",
                action="store_true",
                help="Print the machine-readable JSON document.",
            )
        option.default = argparse.SUPPRESS
        for action in current._actions:
            if isinstance(action, argparse._SubParsersAction):
                for child in action.choices.values():
                    visit(child)

    visit(parser)
    # A subparser default must not overwrite a preceding global flag.
    parser.set_defaults(json=False)


def text(value):
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    raw = str(value)
    # Names and server messages must not control the user's terminal.
    return "".join(
        c
        if unicodedata.category(c) not in {"Cc", "Cf", "Cs"}
        else {"\n": "\\n", "\r": "\\r", "\t": "\\t"}.get(c, f"\\u{ord(c):04x}")
        for c in raw
    )


def width(value):
    return sum(
        0
        if unicodedata.combining(c)
        else 2
        if unicodedata.east_asian_width(c) in {"W", "F"}
        else 1
        for c in value
    )


def display_name(value, limit=28):
    value = text(value)
    if width(value) <= limit:
        return value
    result = ""
    for c in value:
        if width(result + c) > limit - 1:
            break
        result += c
    return result + "…"


def size(value):
    number = float(value)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if abs(number) < 1024 or unit == "GiB":
            return f"{int(number)} B" if unit == "B" else f"{number:.1f} {unit}"
        number /= 1024


def counted(number, noun):
    singular = {"entries": "entry", "policies": "policy", "people": "person"}.get(
        noun, noun[:-1] if noun.endswith("s") else noun
    )
    return f"{number} {singular if number == 1 else noun}"


def table(headers, rows, noun):
    rows = [[text(cell) for cell in row] for row in rows]
    widths = [
        max([width(header), *(width(row[i]) for row in rows)])
        for i, header in enumerate(headers)
    ]
    lines = [
        "  ".join(
            cell + " " * (widths[i] - width(cell)) for i, cell in enumerate(row)
        ).rstrip()
        for row in [headers, *rows]
    ]
    return [*lines, counted(len(rows), noun)]


# These are available intact with --json, but drown the result in terminal use.
INTERNAL = {
    "uuid",
    "connection_id",
    "revision",
    "lifecycle_revision",
    "membership_revision",
    "access_revision",
    "expected_revision",
    "expected_binding_updated_at",
    "sha256",
    "content_sha256",
    "format",
    "policy",
    "manifest",
    "identity",
    "authentication",
    "source_authentication",
    "payload_hash",
    "request_hash",
}
WARNINGS = {
    "warnings",
    "warning",
    "notes",
    "note",
    "next_step",
    "next_steps",
    "next_action",
    "resume",
    "notice",
    "deprecated_alias",
}


def label(key):
    return key.replace("_", " ").capitalize()


def details(value, *, prefix="", include_ids=False):
    """Readable labeled fallback for uncommon management actions, never dict repr."""
    lines = []
    for key, item in value.items():
        if key in WARNINGS or key in INTERNAL or key.endswith("_sha256"):
            continue
        if not include_ids and key in {
            "id",
            "principal_id",
            "project_uuid",
            "operation_id",
            "event_id",
        }:
            continue
        title = prefix + label(key)
        if isinstance(item, dict):
            lines.extend(details(item, prefix=title + " / ", include_ids=include_ids))
        elif isinstance(item, list):
            if item and all(isinstance(row, dict) for row in item):
                lines.append(title + ":")
                keys = list(
                    dict.fromkeys(
                        k
                        for row in item
                        for k in row
                        if k not in INTERNAL and k not in WARNINGS
                    )
                )
                scalar = [
                    k
                    for k in keys
                    if all(not isinstance(row.get(k), (dict, list)) for row in item)
                ]
                if scalar:
                    lines.extend(
                        table(
                            [k.upper() for k in scalar],
                            [
                                [
                                    display_name(row.get(k))
                                    if k in {"name", "display_name"}
                                    else row.get(k)
                                    for k in scalar
                                ]
                                for row in item
                            ],
                            key.replace("_", " "),
                        )
                    )
                else:
                    for row in item:
                        lines.extend(
                            "  " + line
                            for line in details(row, include_ids=include_ids)
                        )
            elif item:
                lines.append(title + ": " + " · ".join(text(v) for v in item))
            else:
                lines.append(title + ": none")
        else:
            rendered = (
                size(item)
                if key.endswith("bytes") and isinstance(item, (int, float))
                else text(item)
            )
            lines.append(title + ": " + rendered)
    return lines


def notices(value):
    lines = []
    for key in value:
        if key in WARNINGS and value[key]:
            items = value[key] if isinstance(value[key], list) else [value[key]]
            for item in items:
                if isinstance(item, dict):
                    lines.extend(
                        "- " + line for line in details(item, include_ids=True)
                    )
                else:
                    lines.append("- " + text(item))
    return lines


def project_reference(project):
    reference = (
        project.get("project_id") or project.get("reference") or project.get("id", "—")
    )
    workspace = project.get("workspace")
    return (
        f"{workspace}/{reference}"
        if workspace and "/" not in str(reference)
        else reference
    )


def project_list(value, connection="local", *, indent=""):
    """One connection's projects under a title line; short names unless two workspaces share one."""
    from contitext.project_refs import display_names
    references = [project_reference(project) for project in value["projects"]]
    names = display_names(references)
    rows = []
    for project, reference in zip(value["projects"], references):
        state = project.get("lifecycle_state")
        status = project.get("status", "active")
        if state in {"archived", "deleted"}:
            date = (
                project.get("lifecycle_changed_at") or project.get("changed_at") or ""
            )[:10]
            status = f"[{state}" + (f" {date}" if date else "") + "]"
        rows.append(
            [
                names[reference],
                display_name(project.get("display_name", project.get("name", ""))),
                status,
                project.get("role", ""),
            ]
        )
    default = value.get("selection_source") == "default" or value.get("default") is True
    lines = [text(connection) + (" (default connection)" if default else "")]
    if not indent:
        lines.append("")
    if rows:
        lines += [indent + line for line in table(["PROJECT", "NAME", "STATUS", "ROLE"], rows, "projects")]
    else:
        lines.append(indent + "No projects yet. Create one: contitext project create NAME --name \"Display name\"")
    hidden = value.get("archived_hidden")
    if hidden:
        lines.append(indent + (f"{hidden} archived projects not shown; show them" if hidden != 1 else
                               "1 archived project not shown; show it") + " with: contitext project list --archived")
    if value.get("next_cursor"):
        lines.append(indent + "More results available; use --json for next_cursor.")
    return lines


def upgrade_check(value):
    errors = value.get("errors", [])
    lines = [
        "Upgrade check: OK, no problems found"
        if value["ok"]
        else f"Upgrade check: FAILED, {len(errors)} problems"
    ]
    lines.extend("- " + text(error) for error in errors)
    lines.extend(
        [
            f"Instance   {text(value.get('instance_id'))}",
            f"Schema     {text(value.get('schema'))} (target {text(value.get('target_schema'))})",
        ]
    )
    counts = value.get("tables", {})
    lines.append(
        "Data       "
        + " · ".join(
            counted(counts[key]["count"], noun)
            if key in counts
            else noun + " not inspected"
            for key, noun in [
                ("projects", "projects"),
                ("context_events", "events"),
                ("scope_bindings", "bindings"),
                ("principals", "principals"),
            ]
        )
    )
    if value.get("compatibility_workspace"):
        lines.append(
            "Workspace  "
            + text(value["compatibility_workspace"])
            + (
                " (collaboration rules activated)"
                if value.get("collaboration_activated")
                else " (collaboration rules not activated)"
            )
        )
    if value.get("comparison"):
        lines.extend(details({"comparison": value["comparison"]}))
    lines.extend(notices(value))
    lines.append("Full snapshot with hashes: contitext server upgrade --check --json")
    return lines


CHECK_NAMES = {"service": "Service", "postgresql": "Database", "mcp_identity": "Agent sign-in", "schema": "Schema",
               "configuration": "Configuration"}


def doctor(value, args):
    checks = value.get("checks", [])
    undeliverable = value.get("undeliverable", {})
    failures = sum(not check["ok"] for check in checks)
    lines = [f"Server status: {failures} failed checks" if failures else "Server status: OK"]
    lines += [
        f"Version       {text(value.get('version'))}",
        f"Build commit  {text(value.get('build_commit'))}",
        f"Installation  {text(value.get('install_method'))}",
        "Update check  "
        + text(
            value.get("update", {}).get("error")
            or value.get("update", {}).get("status", "unknown")
        ),
    ]
    for check in checks:
        detail = check.get("detail")
        description = (
            "; ".join(
                " · ".join(text(v) for v in row.values())
                if isinstance(row, dict)
                else text(row)
                for row in detail
            )
            if isinstance(detail, list)
            else text(detail)
        )
        lines.append(
            ("OK " if check["ok"] else "! ")
            + CHECK_NAMES.get(check["check"], label(check["check"]))
            + ": "
            + description
        )
    if isinstance(undeliverable, list):
        count = sum(item.get("count", 0) for item in undeliverable)
        unavailable = any(item.get("unavailable") for item in undeliverable)
        if count:
            lines.append(
                f"! {count} undeliverable writes. Inspect: contitext connection check"
            )
        if unavailable:
            lines.append("! Some undeliverable directories could not be inspected.")
        if count or unavailable:
            lines[0] = f"Server status: {failures} failed checks, warnings present"
    elif undeliverable:
        lines.append("! Undeliverable write inventory unavailable.")
    if getattr(args, "undeliverable", False):
        lines.extend(details({"undeliverable": undeliverable}))
    return lines


def kinds_text(kinds):
    names = {"note": "note", "decision": "decision", "question": "question", "checkpoint": "checkpoint",
             "handoff": "handoff"}
    parts = [counted(n, names.get(k, k) + "s") for k, n in (kinds or {}).items() if n]
    return ", ".join(parts)


def package_summary(manifest):
    events = manifest.get("events", {})
    line = "  " + counted(events.get("count", 0), "events")
    if kinds_text(events.get("kinds")):
        line += f" ({kinds_text(events['kinds'])})"
    if events.get("bytes") is not None:
        line += f", {size(events['bytes'])}"
    if events.get("first_created_at") and events.get("last_created_at"):
        line += f", {when(events['first_created_at'])} to {when(events['last_created_at'])}"
    return line


def package_report(value, connection=None):
    """An export or a verification, in a few lines; every digest stays in --json."""
    manifest = value.get("manifest", {})
    source = manifest.get("source", {})
    project = text(source.get("reference"))
    if value.get("path"):
        where = f"{connection} · {project}" if connection else project
        lines = [f"Exported {where} to {text(value['path'])}"]
    else:
        lines = [("Verified: " if value.get("verified") else "Not verified: ") + project
                 + f" from server {text(source.get('instance_id'))}"]
    lines.append(package_summary(manifest))
    if value.get("verified"):
        lines.append("  The file is complete and unchanged. It does not prove who wrote the events.")
    references = (value.get("outside_references") or {}).get("count")
    if references:
        lines.append(f"  {counted(references, 'references')} point outside this project; "
                     "see them with --json.")
    lines.extend(notices(value))
    return lines


LIFECYCLE_DONE = {
    "archive": "Archived {t}. It is read-only and hidden from `contitext project list`; members can still read it. "
               "Undo: contitext project unarchive {p} --confirm {p}",
    "unarchive": "Unarchived {t}. It is writable again.",
    "delete": "Moved {t} to the trash. Restore it until {d}: contitext project restore {p} --confirm {p}",
    "restore": "Restored {t} from the trash, with its full history.",
    "purge": "Permanently deleted {t}. This cannot be undone.",
}
LIFECYCLE_PREVIEW = {
    "archive": "Would archive {t}: it becomes read-only and hidden from `contitext project list`; members keep read access.",
    "unarchive": "Would make {t} writable again.",
    "delete": "Would move {t} to the trash: nobody can use it, and it can be restored until the server's retention period ends.",
    "restore": "Would bring {t} back from the trash.",
    "purge": "Would permanently delete {t} from the trash.",
}


def lifecycle_output(action, value, *, preview=False):
    project = value.get("project_name") or str(value.get("reference", "")).rsplit("/", 1)[-1]
    target = f"{text(value.get('for_connection') or value.get('connection'))} · {text(project)}"
    others = max(len(value.get("members") or []) - 1, 0)
    if preview:
        lines = [LIFECYCLE_PREVIEW[action].format(t=target, p=project)]
        if others and action in {"archive", "delete", "purge"}:
            lines.append(f"  {counted(others, 'other members')} {'are' if others != 1 else 'is'} affected.")
        lines.append("Nothing changed. To go ahead: contitext project " + action + f" {project}")
    else:
        lines = [LIFECYCLE_DONE[action].format(t=target, p=project, d=when(value.get("purge_after"))[:10])]
    via = value.get("connection") if value.get("for_connection") not in {None, value.get("connection")} else None
    return [*lines, *([f"(Sent with {via}, the management connection for {value['for_connection']}.)"] if via else [])]


def server_users(value):
    rows = [[u.get("user", ""), u.get("kind", ""), ", ".join(u.get("workspaces") or []) or "—", u.get("user_id", "")]
            for u in value["users"]]
    return table(["USER", "KIND", "WORKSPACES", "ID"], rows, "users")


def server_installed(value):
    if not value["started"]:
        return [f"Wrote the configuration: {text(value.get('configuration'))}. Nothing was started.",
                "Start it with: docker compose up -d --build --wait"]
    if value.get("restored"):
        lines = [f"Started a 0.13 deployment from the backup {text(value['restored'])}: "
                 f"{counted(value.get('projects') or 0, 'projects')}, accounts: "
                 f"{', '.join(text(a) for a in value.get('accounts') or []) or 'none'}.",
                 f"  Server {text(value.get('instance_id'))} (the same identity as before), {text(value.get('url'))}"]
    else:
        lines = [f"Started a new deployment: workspace {text(value.get('workspace'))}, "
                 f"project {text(value.get('project_reference'))}.",
                 f"  Server {text(value.get('instance_id'))}, {text(value.get('url'))}"]
    steps = value.get("next") or []
    return [*lines, *(["", "Next:"] if steps else []), *(f"  {i}. {text(step)}" for i, step in enumerate(steps, 1))]


def server_user_added(value):
    kind = "person" if value.get("kind") == "human" else "agent identity"
    who = f"{text(value['user'])} ({kind}, {text(value['user_id'])[:8]}…)"
    if value.get("existing") and value.get("previous_role"):
        lines = [f"{who} is now {text(value['role'])} of workspace {text(value['added_to'])} "
                 f"(was {text(value['previous_role'])})."]
    elif value.get("existing"):
        lines = [f"Added the existing account {who} to workspace {text(value['added_to'])} as {text(value['role'])}."]
    elif value.get("added_to"):
        lines = [f"Created {who} in workspace {text(value['added_to'])} as {text(value['role'])}."]
    else:
        lines = [f"Created {who}. It is in no workspace yet."]
    return [*lines, *("Next: " + text(step) for step in value.get("next", []))]


def server_credential_changed(value):
    kind = "management" if value.get("purpose") == "human_management" else "agent"
    who = " · ".join(text(v) for v in (value.get("user"), value.get("name")) if v) or "this account"
    if "changed" in value:  # revoke
        if not value["changed"]:
            return [f"Credential {text(value['credential_id'])} ({who}) was already revoked on "
                    f"{when(value.get('revoked_at'))[:10]}; nothing changed."]
        return [f"Revoked {kind} credential {text(value['credential_id'])} ({who}). It stops working now."]
    verb = "Replaced the credential; the old token stops working now. New" if value.get("rotated") else "Issued"
    expires = str(value.get("expires_at") or "")
    until = f"{expires[:16].replace('T', ' ')} UTC" if kind == "management" else expires[:10]
    lines = [f"{verb} {kind} credential {text(value['credential_id'])} for {who}, valid until {text(until)}."]
    if value.get("credential_file"):
        lines.append(f"  Saved to {text(value['credential_file'])} (keep it private; it is shown nowhere else).")
    return [*lines, *("Next: " + text(step) for step in value.get("next", []))]


def credential_state(item):
    from datetime import datetime, timezone
    if item.get("revoked_at"):
        return "revoked " + when(item["revoked_at"])[:10]
    try:
        if datetime.fromisoformat(item["expires_at"]) <= datetime.now(timezone.utc):
            return "expired"
    except (KeyError, TypeError, ValueError):
        pass
    return "active"


def server_credentials(value):
    purposes = {"context": "agent", "human_management": "management"}
    rows = [[c.get("credential_id", ""), c.get("user") or c.get("principal_id", ""),
             purposes.get(c.get("purpose"), c.get("purpose", "")), c.get("name") or "—",
             when(c.get("created_at"))[:10], when(c.get("expires_at"))[:10], credential_state(c)]
            for c in value["credentials"]]
    return [*table(["ID", "USER", "KIND", "LABEL", "CREATED", "EXPIRES", "STATE"], rows, "credentials"),
            "Revoke one with: contitext server credential revoke ID"]


def workspace_upgrade(value):
    """`server workspace upgrade`: what changes (or changed) per workspace, then how to confirm."""
    lines, applied = [], value.get("applied")
    for item in value["workspaces"]:
        verb = "Switched" if applied else "Would switch"
        lines.append(f"{verb} workspace {text(item['workspace'])} to collaboration permissions "
                     "(sharing, renaming and per-person roles).")
        for row in item.get("credentials_converted", []):
            lines.append(f"  keeps working: {text(row['user'])} · {text(row.get('label') or row['credential_id'])}")
        for row in item.get("credentials_stopped", []):
            lines.append(f"  STOPS working: {text(row['user'])} · {text(row.get('label') or row['credential_id'])} "
                         f"({text(row['credential_id'])}); issue a new one afterwards: "
                         f"contitext server credential issue {text(row['user'])} --output FILE")
        for blocker in item.get("blockers", []):
            lines.append("  BLOCKED: " + text(blocker))
    for name in value.get("already_collaboration", []):
        lines.append(f"Workspace {text(name)} already uses collaboration permissions.")
    if not value["workspaces"]:
        return lines or ["No workspaces found."]
    if applied:
        return lines
    if any(item.get("blockers") for item in value["workspaces"]):
        return [*lines, "Nothing changed. Fix what is BLOCKED, then run this again."]
    return [*lines, "Nothing changed. To switch: " + text(value.get("confirm_with", ""))]


SERVER_OUTPUT = {"status": "doctor", "maintenance": "maintenance", "instance": "instance",
                 "credential": "credential", "user": "principal", "workspace": "workspace-upgrade",
                 "install": "server-install", "backup": "server-backup"}


TEXT_KEYS = ("text", "summary", "decision", "question", "note", "content", "message", "title")


def event_text(payload, limit=96):
    """One line for an event: its text, summary or first string, else its JSON."""
    if not isinstance(payload, dict):
        return display_name(payload, limit)
    value = next((payload[k] for k in TEXT_KEYS if isinstance(payload.get(k), str) and payload[k].strip()), None)
    if value is None:
        value = next((v for v in payload.values() if isinstance(v, str) and v.strip()), None)
    if value is None:
        value = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return display_name(" ".join(str(value).split()), limit)


def when(value):
    """An event time in the local time zone, to the minute."""
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(value)).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return text(value)


def context_heading(value, connection, suffix=""):
    default = " (default connection)" if value.get("selection_source") == "default" else ""
    return f"{text(connection)} · {text(value.get('project'))}{default}{suffix}"


def event_rows(events, authors=None):
    """BY is the account that wrote the entry when the server names it, else the agent's label."""
    authors = authors or {}
    return [[when(e.get("created_at")), e.get("event_kind", ""),
             authors.get(str(e.get("principal_id")), e.get("agent_id", "")),
             event_text(e.get("payload"))] for e in events]


def context_output(action, value, connection):
    project = text(value.get("project"))
    if action == "record":
        event = value.get("event", {})
        return [f"Recorded {text(event.get('event_kind'))} in {text(connection)} · {project}.",
                f"  {event_text(event.get('payload'), 200)}"]
    if action == "show":
        context = value.get("context", {})
        overview = context.get("overview", {})
        lines = [context_heading(value, connection),
                 f"{display_name(overview.get('display_name', ''), 60)} · {text(overview.get('status', 'active'))}"]
        handoff = context.get("latest_handoff")
        if handoff:
            payload = handoff.get("payload", {})
            lines += ["", f"Latest handoff  {when(handoff.get('created_at'))}  by {text(handoff.get('agent_id'))}"]
            for label, key in (("Summary", "summary"), ("Next", "next_action")):
                if payload.get(key):
                    lines.append(f"  {label:<9}{event_text(payload[key], 200)}")
            for label, key in (("Done", "completed"), ("Current", "current"), ("Blockers", "blockers")):
                items = payload.get(key)
                if isinstance(items, list) and items:
                    lines.append(f"  {label:<9}{event_text(items[0], 200)}")
                    lines += [f"  {'':<9}{event_text(item, 200)}" for item in items[1:]]
        else:
            lines += ["", "No handoff yet."]
        status = context.get("status")
        if status:
            lines += ["", f"Latest checkpoint  {when(status.get('created_at'))}  by {text(status.get('agent_id'))}",
                      f"  {event_text(status.get('payload'), 200)}"]
        for title, key in (("Open questions", "unresolved_questions"), ("Recent decisions", "recent_decisions")):
            items = context.get(key) or []
            if items:
                lines += ["", f"{title} ({len(items)})"]
                lines += [f"  {when(e.get('created_at'))[:10]}  {event_text(e.get('payload'))}" for e in items]
        return [*lines, "", f"Timeline: contitext context log {project} --connection {text(connection)}"]
    if action == "log":
        events = value.get("events", [])
        if not events:
            return [context_heading(value, connection), "Nothing recorded yet."]
        lines = [context_heading(value, connection, " — newest first"), ""]
        lines += table(["WHEN", "KIND", "BY", "TEXT"], event_rows(events, value.get("authors")), "entries")
        if value.get("next_cursor"):
            lines.append(f"Older entries: contitext context log {project} --connection {text(connection)} "
                         f"--limit {len(events)} --cursor {text(value['next_cursor'])}")
        return lines
    if action == "search":
        results = value.get("results", [])
        query = text(value.get("query", ""))
        if not results:
            return [context_heading(value, connection), f'Nothing matches "{query}".']
        total = value.get("total_count", len(results))
        lines = [context_heading(value, connection, f' — {counted(total, "results")} for "{query}"'), ""]
        lines += table(["WHEN", "KIND", "BY", "TEXT"], event_rows([r.get("event", {}) for r in results]), "shown")
        lines[-1] = f"{len(results)} shown"
        if value.get("next_cursor"):
            lines.append(f"More: contitext context search {project} {shlex.quote(text(value.get('query', '')))} "
                         f"--connection {text(connection)} --cursor {text(value['next_cursor'])}")
        return lines
    return details(value)


def share_output(action, value, connection):
    where = (f"{text(connection)} · {text(value.get('project'))}" if value.get("project_id")
             else f"workspace {text(value.get('workspace'))} on {text(connection)}")
    user = text(value.get("user"))
    was = f" (was {text(value['previous_role'])})" if value.get("previous_role") else ""
    if action == "list":
        members = value.get("members", [])
        rows = [[(m.get("name") or m["principal_id"]) + (" (you)" if m.get("you") else ""), m.get("role", ""),
                 m.get("actor_kind", "")] for m in members]
        return [f"{where} — who has access", "", *table(["USER", "ROLE", "KIND"], rows, "people"), *notices(value)]
    if action == "add":
        lines = []
        if value.get("added_to_workspace"):
            lines.append(f"Added {user} to workspace {text(value.get('workspace'))}.")
        if value.get("project_id"):
            if value.get("previous_role") == value.get("role"):
                lines.append(f"{user} already had {text(value['role'])} access to {where}; nothing changed.")
            else:
                lines.append(f"Shared {where} with {user} as {text(value['role'])}{was}.")
        else:
            lines.append(f"{user} is now {text(value['role'])} of {where}{was}.")
        return [*lines, *notices(value)]
    if action == "remove":
        if not value.get("previous_role"):
            return [f"{user} had no access to {where}; nothing changed.", *notices(value)]
        return [f"Removed {user} from {where}{was}.", *notices(value)]
    if action == "leave":
        return [f"You left {where}{was}.", *notices(value)]
    return details(value)


def home_path(value):
    """Paths under the home directory, shortened to ~ for reading."""
    home = str(Path.home())
    value = str(value)
    return "~" + value[len(home):] if value == home or value.startswith(home + "/") else value


def agents_output(action, value):
    if action == "status":
        agents = value.get("agents", [])
        lines = []
        if value.get("sandbox"):
            lines += [f"Candidate sandbox: {text(home_path(value['sandbox']))} (your real agents are not read)", ""]
        if agents:
            lines += table(["AGENT", "STATE", "CONNECTIONS"],
                           [[a["agent"], a["state"], ", ".join(a["connections"]) or "—"] for a in agents], "agents")[:-1]
            for agent in agents:
                lines += [f"  {agent['agent']}: {text(problem)}" for problem in agent["problems"]]
        else:
            lines.append("No agent has Contitext yet.")
        if value.get("not_installed") and agents:
            lines += ["", "Not installed: " + ", ".join(value["not_installed"])]
        return [*lines, *(["", *[text(step) for step in value["next_steps"]]] if value.get("next_steps") else [])]
    targets = ", ".join(value.get("targets", []))
    changed = value.get("changed", [])
    dry = value.get("status") == "dry-run"
    if action == "install":
        if not changed:
            lines = [f"{targets}: already up to date."]
        else:
            lines = [f"Would change {targets}:" if dry else f"Installed Contitext in {targets}."]
    else:
        if not changed:
            lines = [f"{targets}: nothing of Contitext's to remove."]
        else:
            lines = [f"Would change {targets}:" if dry else f"Removed Contitext from {targets}."]
    if changed:
        if not dry:
            lines.append("Changed:")
        lines += ["  " + text(home_path(path)) for path in changed]
    if value.get("backup"):
        lines.append("Backup: " + text(home_path(value["backup"])))
    lines += ["Kept: " + text(item) for item in value.get("kept", [])]
    if changed and not dry and value.get("next_steps"):
        lines += ["", "Next:", *("  " + text(step) for step in value["next_steps"])]
    return lines


def output_command(args) -> str:
    """The renderer for a command; `server ACTION` reuses the operator renderers."""
    command = getattr(args, "command", "") or ""
    if command != "server":
        return command
    action = getattr(args, "server_action", "")
    if action == "upgrade":
        return "upgrade-check" if getattr(args, "check", False) else "migrate"
    return SERVER_OUTPUT.get(action, command)


def maintenance_failed(args, value):
    return (output_command(args) == 'maintenance' or
        (getattr(args, 'command', None) == 'project' and getattr(args, 'action', None) == 'import-maintenance')) and bool(value.get('errors') or value.get('accounts_blocked', 0))


def connection_check(value):
    lines = []
    for item in value["connections"]:
        if item.get("status") == "ok":
            account = item.get("account_name") or item.get("principal_id")
            lines.append(f"OK      {text(item['name'])}  {text(item.get('address', ''))}  account {text(account)}  "
                         f"{item.get('milliseconds', 0)} ms")
            lines.append(f"        server {text(item.get('instance_id'))}  account ID {text(item.get('principal_id'))}")
        else:
            lines.append(f"FAILED  {text(item['name'])}  {text(item.get('address', ''))}")
            lines.append(f"        {text(item.get('error', 'no response'))}")
    undeliverable = value.get("undeliverable")
    if isinstance(undeliverable, list):
        count = sum(entry.get("count", 0) for entry in undeliverable)
        if count:
            lines.append(f"! {count} writes on this computer could not be delivered:")
            lines.extend(details({"undeliverable": undeliverable}))
        if any(entry.get("unavailable") for entry in undeliverable):
            lines.append("! Some undeliverable directories could not be inspected.")
    elif undeliverable:
        lines.append("! Undeliverable writes could not be inspected.")
    return [*lines, counted(len(value["connections"]), "connections")]


def render(args, value):
    command = output_command(args)
    action = next(
        (
            getattr(args, k)
            for k in (
                "action",
                "connection_action",
                "instance_action",
                "hook_action",
                "plugin_action",
                "mapping_action",
                "admin_command",
            )
            if getattr(args, k, None)
        ),
        "",
    )
    connection = value.get("connection", getattr(args, "connection", None)) or "local"
    if command == "mcp-smoke" and value.get("status") == "ok":
        return ["contitext mcp smoke: ok"]
    if command == "migrate" and value.get("status") == "ok":
        return ["Database migrations applied."]
    if command == "upgrade-check":
        return upgrade_check(value)
    if command == "doctor":
        return doctor(value, args)
    if command == "context":
        return context_output(action, value, connection)
    if command == "share":
        return share_output(action, value, connection)
    if command == "agents":
        return agents_output(getattr(args, "agents_action", ""), value)
    if command == "setup":
        from contitext.setup_guide import render as render_setup
        return render_setup(value)
    if "mcpServers" in value:
        lines = [
            "MCP client configuration: " + str(len(value["mcpServers"])) + " servers"
        ]
        for name, entry in value["mcpServers"].items():
            lines.extend([text(name) + ":", *("  " + line for line in details(entry))])
        return [
            *lines,
            "- Use --json to generate an importable client configuration document.",
        ]
    if "connections" in value:
        groups = value["connections"]
        if action == "list" and command == "connection":
            if not groups:
                return ["No connections yet. Add one, for example:",
                        "  contitext connection add contitext-cloud --preset contitext-cloud --credential-file FILE",
                        "  contitext connection add NAME --ssh SERVER_HOST --server-dir /path/to/deployment"]
            def account(v):
                shown = v.get("account_name") or str(v.get("account", v.get("principal_id")))
                return shown[:8] + "…" if not v.get("account_name") and len(shown) == 36 else shown
            unnamed = any(not v.get("account_name") and len(str(v.get("account", v.get("principal_id")))) == 36
                          for v in groups)
            return [*table(
                ["NAME", "DEFAULT", "ADDRESS", "ACCOUNT"],
                [
                    [
                        v["name"],
                        "yes" if v.get("default") else "",
                        v.get("address", ""),
                        account(v)
                        + (" (management)" if v.get("purpose") == "human_management" else ""),
                    ]
                    for v in groups
                ],
                "connections",
            ), *(["Account names appear after: contitext connection check"] if unnamed else [])]
        if action == "check" and command == "connection":
            return connection_check(value)
        lines = []
        for group in groups:
            name = group.get("connection", group.get("name", "unknown"))
            if lines:
                lines.append("")
            if "projects" in group:
                lines.extend(project_list(group, name, indent="  "))
            else:
                lines += [text(name), "  FAILED: " + text(group.get("error", "unavailable"))]
        return lines
    if command == "connection" and action == "add" and value.get("instance_id"):
        kind = "management connection" if value.get("purpose") == "human_management" else "connection"
        where = value.get("address") or ("ssh " + value["ssh"] if value.get("ssh") else "")
        lines = [f"Added {kind} {text(value['name'])}" + (f" ({text(where)})" if where else "")
                 + f", signed in as {text(value.get('account_name') or value.get('account'))}.",
                 f"  Server {text(value['instance_id'])}"]
        if value.get("purpose") == "human_management":
            lines.append("  It is used only by this terminal, never by agents, and expires within 24 hours.")
        else:
            lines.append("Next: contitext project list")
        return [*lines, *notices(value)]
    if command == "connection" and action == "rename" and value.get("name"):
        return [f"Renamed the connection to {text(value['name'])}. "
                "Refresh agents that use it: contitext agents install", *notices(value)]
    if command == "project" and action in LIFECYCLE_DONE and "lifecycle_state" in value:
        return lifecycle_output(action, value, preview=getattr(args, "dry_run", False))
    if command == "project" and action == "trash" and isinstance(value.get("projects"), list) and not value["projects"]:
        return ["The trash is empty.", *notices(value)]
    if command == "project" and action == "create" and "project_id" in value:
        default = " (default connection)" if value.get("selection_source") == "default" else ""
        short = str(value["project_id"]).rsplit("/", 1)[-1]
        return [f"Created {text(connection)} · {text(short)} ({display_name(value.get('display_name', ''))}){default}. "
                f"You are its {text(value.get('role', 'owner'))}.",
                f"Use it in a chat: contitext: use {text(short)}"]
    if command == "project" and action == "copy" and "copied" in value:
        events = f" ({counted(value['events'], 'events')})" if isinstance(value.get("events"), int) else ""
        if value["copied"]:
            return [f"Copied {text(value['from'])} to {text(value['to'])}{events}. The original is unchanged.",
                    *notices(value)]
        state = text(value.get("import", {}).get("state", "unknown"))
        return [f"Copy of {text(value['from'])} to {text(value['to'])} is not complete: {state}.", *notices(value)]
    if command == "workspace-upgrade" and isinstance(value.get("workspaces"), list):
        return workspace_upgrade(value)
    if command == "principal" and isinstance(value.get("users"), list):
        return server_users(value)
    if command == "credential" and isinstance(value.get("credentials"), list):
        return server_credentials(value)
    if command == "principal" and "user_id" in value and "changed" in value:
        label = "a person" if value["kind"] == "human" else "an agent identity"
        if not value["changed"]:
            return [f"{text(value['user'])} is already {label}; nothing changed."]
        return [f"{text(value['user'])} is now {label}.",
                "Next, if its workspace is from before 0.13: contitext server workspace upgrade"]
    if command == "principal" and "user_id" in value and "users" not in value:
        return server_user_added(value)
    if command == "server-backup" and value.get("backup"):
        return [f"Backed up the database to {text(value['backup'])} ({value.get('bytes', 0):,} bytes, private).",
                *("Next: " + text(step) for step in value.get("next", []))]
    if command == "server-install" and value.get("started") is not None:
        return server_installed(value)
    if command == "credential" and "credential_id" in value:
        return server_credential_changed(value)
    if command == "project" and action == "rename" and "display_name" in value:
        if not value.get("changed"):
            return [f"{text(value['project_id'])} is already named {display_name(value['display_name'])}."]
        return [f"Renamed {text(connection)} · {text(str(value['project_id']).rsplit('/', 1)[-1])}: "
                f"{display_name(value.get('previous_display_name', ''))} → "
                f"{display_name(value['display_name'])}", *notices(value)]
    if command == "project" and action == "show" and "project_id" in value:
        default = " (default connection)" if value.get("selection_source") == "default" else ""
        state = value.get("lifecycle_state")
        status = state if state in {"archived", "deleted"} else value.get("status", "active")
        return [f"{text(connection)} · {text(value.get('project'))}{default}",
                f"Name        {display_name(value.get('display_name', ''))}",
                f"Full name   {text(value['project_id'])}",
                f"Status      {text(status)}",
                f"Your role   {text(value.get('role', ''))}"]
    if isinstance(value.get("projects"), list):
        return [*project_list(value, connection), *[line for line in notices(value)
                                                    if "Using default connection" not in line]]
    if command == "connection" and action == "default":
        return [
            ("Default connection: " + text(value["default"]))
            if value["default"]
            else "Default connection cleared.",
            *notices(value),
        ]
    if "packages" in value:
        lines = [line for item in value["packages"] for line in package_report(item, value.get("connection"))]
        return lines if len(value["packages"]) == 1 else [*lines, counted(len(value["packages"]), "packages")]
    if "manifest" in value and "verified" in value:
        return package_report(value)
    if "imports" in value:
        return [line for item in value["imports"] for line in render(args, item)] + [
            f"{len(value['imports'])} imports"
        ]
    if command == "instance":
        return ["Instance: " + text(value["instance_id"])]
    if command == "project" and action == "import":
        lines = ["Import: " + text(value.get("state", "preview"))]
        if value.get("import_id"):
            lines.append("Import ID: " + text(value["import_id"]))
        lines.extend(
            details({k: v for k, v in value.items() if k not in {"import_id", "state"}})
        )
        # Integrity digests are explicitly requested as part of this verification report.
        report = value.get("report", value.get("plan", {}))
        for stage in ("package", "staged", "activated"):
            if isinstance(report.get(stage), dict):
                for digest in ("sha256", "content_sha256"):
                    if report[stage].get(digest):
                        lines.append(
                            stage.capitalize()
                            + " "
                            + {
                                "sha256": "SHA-256",
                                "content_sha256": "content SHA-256",
                            }[digest]
                            + ": "
                            + report[stage][digest]
                        )
        return [*lines, *notices(value), *notices(report)]
    if command == "connection" and value.get("label"):
        summary = text(value["label"])
    elif command == "project" and any(
        k in value for k in ("project_id", "reference", "id")
    ):
        summary = f"{connection} · {project_reference(value)}"
    elif command == "connection" and action == "remove" and value.get("removed"):
        lines = [text(value.get("message", "Local connection removed. Nothing on the server was deleted."))]
        if value.get("undeliverable_writes"):
            lines.append(f"  {counted(value['undeliverable_writes'], 'unsent writes')} kept: contitext doctor")
        return [*lines, *notices(value)]
    elif command == "connection" and action == "remove" and "server_data_deleted" in value:
        name = text(value.get("connection"))
        lines = [f"Would remove the connection {name} from this computer."]
        if value.get("credential_will_be_revoked"):
            lines.append("  · Its credential is revoked on the server (unless another connection here uses it), "
                         "so it stops working on every machine that uses it.")
        for route in value.get("conversation_routes") or []:
            lines.append(f"  · The chat using {text(route.get('project_id'))} must choose again with: contitext: use")
        lines.append("  · Projects and data on the server are not touched.")
        if getattr(args, "dry_run", False):
            lines.append(f"Nothing changed. To remove: contitext connection remove {name} --confirm {name}")
        return lines
    else:
        summary = "Contitext " + command + (" " + action if action else "")
    failed = maintenance_failed(args, value) or value.get("ok") is False or value.get("status") in {
        "error",
        "failed",
        "partial",
        "unmatched",
        "ambiguous",
    }
    preview = getattr(args, "dry_run", False)
    lines = [summary + (": FAILED" if failed else ": preview" if preview else ": OK")]
    # Principal and credential commands are specifically requests for these IDs.
    lines.extend(
        details(
            value,
            include_ids=command in {"principal", "credential", "access", "workspace"},
        )
    )
    lines.extend(notices(value))
    lines.append("Full details: add --json.")
    return lines


def emit(args, value, *, error=False, preview=False):
    if getattr(args, "json", False):
        print(
            json.dumps(value, sort_keys=True),
            file=sys.stderr if preview else sys.stdout,
            flush=True,
        )
        return
    failed = (
        error
        or maintenance_failed(args, value)
        or value.get("ok") is False
        or value.get("status")
        in {"error", "failed", "partial", "unmatched", "ambiguous"}
    )
    if preview:
        args = SimpleNamespace(**{**vars(args), "dry_run": True})
    print(
        "\n".join(render(args, value)),
        file=sys.stderr if failed or preview else sys.stdout,
        flush=True,
    )
