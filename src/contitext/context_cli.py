"""`contitext context show|log|search|record`: a project's context, read and written from a terminal.

Reads and writes go to the connection's server as the connection's account. A
terminal note binds its own scope (``terminal:<project>``) so it never touches a
chat conversation's binding.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shlex
import sys
from urllib.parse import quote
from uuid import uuid4

from contitext import project_refs
from contitext.resolution import ResolutionError

CONNECTION_HELP = "Use this connection (default: the default connection, or the only one)."
RECORD_KINDS = ("note", "decision", "question")
AGENT_ID = "contitext-cli"


def add_arguments(commands) -> None:
    context = commands.add_parser(
        "context", help="A project's context: latest handoff, decisions, timeline, search and notes.",
        description="Read a project's context, or add a note, decision or question, without going through an agent.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=("examples:\n"
                "  contitext context show notes\n"
                "  contitext context log notes --limit 50\n"
                '  contitext context search notes "release plan"\n'
                '  contitext context record notes decision "Ship 0.13 after the hub-2 trial"\n'
                "\n"
                "In a chat: `contitext: status`, `contitext: search` and `contitext: record` do the same\n"
                "for the project the conversation uses."))
    actions = context.add_subparsers(dest="action", required=True, metavar="ACTION", title="context commands")

    show = actions.add_parser("show", help="The project's latest handoff, status, decisions and open questions.")
    show.add_argument("project")
    show.add_argument("--connection", help=CONNECTION_HELP)

    log = actions.add_parser("log", help="The project's timeline, newest first.")
    log.add_argument("project")
    log.add_argument("--limit", type=_limit, default=20, help="How many entries (1-100, default 20).")
    log.add_argument("--kind", action="append", choices=("note", "decision", "question", "checkpoint", "handoff"),
                     help="Only this kind; repeat for several.")
    log.add_argument("--cursor", help=argparse.SUPPRESS)
    log.add_argument("--connection", help=CONNECTION_HELP)

    search = actions.add_parser("search", help="Search the project's context.")
    search.add_argument("project")
    search.add_argument("query", metavar="TEXT")
    search.add_argument("--limit", type=_limit, default=20, help="How many results (1-100, default 20).")
    search.add_argument("--cursor", help=argparse.SUPPRESS)
    search.add_argument("--connection", help=CONNECTION_HELP)

    record = actions.add_parser("record", help="Add a note, decision or question to the project.")
    record.add_argument("project")
    record.add_argument("kind", choices=RECORD_KINDS, metavar="KIND", help="note, decision or question.")
    record.add_argument("text", metavar="TEXT")
    record.add_argument("--connection", help=CONNECTION_HELP)
    record.add_argument("--idempotency-key", help=argparse.SUPPRESS)


def _limit(value):
    number = int(value)
    if not 1 <= number <= 100:
        raise argparse.ArgumentTypeError("must be between 1 and 100")
    return number


def run(args) -> dict:
    from contitext.connections import selected_for_cli, selection_metadata
    from contitext.project_cli import _projects
    name, _, profile = selected_for_cli(args)
    projects = asyncio.run(_projects(profile, archived=True))
    full = project_refs.resolve(args.project, [p["project_id"] for p in projects], name)
    base = {**selection_metadata(name, profile, args.connection_source, full), "project": project_refs.short(full), "project_id": full}
    if args.action == "show":
        return {**base, "context": asyncio.run(_tool(profile, "context_get", {"project_id": full}))}
    if args.action == "search":
        arguments = {"project_id": full, "query": args.query, "limit": args.limit}
        if args.cursor:
            arguments["cursor"] = args.cursor
        return {**base, **asyncio.run(_tool(profile, "context_search", arguments))}
    if args.action == "log":
        return {**base, **events(profile, full, limit=args.limit, kinds=args.kind, cursor=args.cursor)}
    if args.action == "record":
        role = next((p.get("role") for p in projects if p["project_id"] == full), None)
        if role == "reader":
            raise ResolutionError(f"you can read {args.project} on {name} but not write to it; nothing was recorded. "
                                  "Ask an owner for writer access: contitext share add PROJECT PERSON --role writer")
        return {**base, "event": record(profile, full, args)}
    raise ResolutionError(f"unknown context action {args.action}")


async def _tool(profile, name, arguments):
    from contitext.session_client import ToolRejected, call, connect
    try:
        async with asyncio.timeout(30):
            async with connect(profile) as client:
                return await call(client, name, arguments)
    except Exception as error:
        rejected = error
        while isinstance(rejected, BaseExceptionGroup) and len(rejected.exceptions) == 1:
            rejected = rejected.exceptions[0]
        if isinstance(rejected, (ToolRejected, ResolutionError)):
            raise rejected from None
        raise ResolutionError("the server did not answer; check the connection with: contitext connection check") from None


async def _write(profile, binding, arguments):
    """Bind the terminal scope, then record, in one session."""
    from contitext.session_client import call, connect
    async with asyncio.timeout(30):
        async with connect(profile) as client:
            await call(client, "project_bind", binding)
            return await call(client, "context_record", arguments)


def record(profile, project, args):
    if not args.text.strip():
        raise ResolutionError("write some text to record")
    scope = f"terminal:{project}"
    key = args.idempotency_key or f"contitext-cli:{uuid4()}"
    arguments = {"project_id": project, "scope_id": scope, "session_id": "terminal", "agent_id": AGENT_ID,
                 "source_kind": "terminal", "source_id": key, "event_kind": args.kind,
                 "payload": {"text": args.text}, "idempotency_key": key}
    binding = {"project_id": project, "scope_id": scope, "session_id": "terminal"}
    from contitext.session_client import TargetUnavailable, ToolRejected
    try:
        return asyncio.run(_write(profile, binding, arguments))
    except Exception as error:
        rejected = error
        while isinstance(rejected, BaseExceptionGroup) and len(rejected.exceptions) == 1:
            rejected = rejected.exceptions[0]
        if isinstance(rejected, TargetUnavailable):
            # A definite answer: the server refuses writes it does not permit as "not found".
            raise ResolutionError(f"{args.project} cannot be written with this connection; nothing was recorded. "
                                  "Check your access: contitext project list") from None
        if isinstance(rejected, ToolRejected):
            if "is archived and read-only" in str(rejected):
                short = args.project
                raise ResolutionError(f"{short} is archived and read-only; nothing was recorded. "
                                      f"To write again: contitext project unarchive {short}") from None
            raise rejected from None
        retry = [a for a in sys.argv[1:] if not a.startswith("--idempotency-key")]
        if "--idempotency-key" in retry:
            index = retry.index("--idempotency-key")
            del retry[index:index + 2]
        command = shlex.join(["contitext", *retry, "--idempotency-key", key])
        raise ResolutionError("the server did not confirm the record, so it may or may not be saved.\n"
                              "Retry with the same key; it is never saved twice:\n  " + command) from None


def events(profile, project, *, limit=20, kinds=None, cursor=None) -> dict:
    """GET /v1/projects/P/events on a 0.13 server, with the connection's identity pins."""
    import httpx
    from contitext.session_client import http_token
    from contitext.tunnel import TunnelError, base_url, endpoint
    from contitext.urls import secure_url
    if "url" not in profile:
        raise ResolutionError("`context log` needs an HTTP or SSH connection; this one runs a local command")
    secure_url(profile["url"])  # Refuses plain HTTP to a non-loopback host.
    pins = profile["_contitext"]
    headers = {"Authorization": "Bearer " + http_token(profile),
               "x-contitext-instance": pins["instance_id"], "x-contitext-principal": pins["principal_id"]}
    params = [("limit", str(limit)), *[("kind", k) for k in kinds or []], *([("cursor", cursor)] if cursor else [])]
    path = "/v1/projects/" + quote(project, safe="/") + "/events"
    try:
        with endpoint(profile) as (url, routing), \
                httpx.Client(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(30, connect=5)) as client:
            response = client.get(base_url(url) + path, headers={**headers, **routing}, params=params)
    except TunnelError as error:
        raise ResolutionError(str(error)) from None
    except httpx.HTTPError:
        raise ResolutionError("the server did not answer; check the connection with: contitext connection check") from None
    if response.status_code in (404, 405) and "x-contitext-instance" not in response.headers:
        if response.status_code == 405 or _detail(response) == "Not Found":
            raise ResolutionError("this server has no timeline yet; it needs Contitext 0.13 or later. "
                                  "`contitext context show` works on older servers.")
    if response.status_code != 200:
        raise ResolutionError({401: "the server did not accept the connection's credential",
                               403: "this credential cannot read the project",
                               404: "project not found",
                               409: "the server's identity did not match the connection; "
                                    "check it with: contitext connection check",
                               422: "the server refused the request; an older-entries cursor may have expired"}.get(response.status_code, "the server refused the request"))
    if any(response.headers.get(k) != v for k, v in headers.items() if k.startswith("x-contitext-")):
        raise ResolutionError("the server's identity did not match the connection; check it with: contitext connection check")
    try:
        value = response.json()
        if not isinstance(value, dict) or not isinstance(value.get("events"), list):
            raise ValueError
    except ValueError:
        raise ResolutionError("the server returned an unreadable timeline") from None
    return value


def _detail(response):
    try:
        return json.loads(response.content).get("detail")
    except (ValueError, AttributeError):
        return None
