"""Terminal commands. The everyday ones are the chat commands without the colon:
`contitext: use demo` in a conversation is `contitext use demo` in a terminal.
Like agents, the terminal selects a project for the folder it runs in, so agents
and the terminal in the same folder work on the same project."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from urllib.parse import urlparse

import httpx2

from contitext import client as cfg
from contitext.client import CLOUD_URL, Client
from contitext.errors import ContitextError, Invalid

KINDS = ("note", "decision", "question", "checkpoint")
# The commands a conversation has too (the MCP server's instructions list them).
CHAT = ("list", "create", "use", "status", "search", "record", "checkpoint", "handoff", "archive", "unarchive")


def add_parsers(commands) -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--connection", help="Which server, if you signed in to several (see contitext connections).")
    on_project = argparse.ArgumentParser(add_help=False)
    on_project.add_argument("--project", help="This project instead of the one selected for this folder.")

    def add(name, text, *parents, group=commands):
        return group.add_parser(name, help=text, parents=[common, *parents])

    login = commands.add_parser("login", help="Sign in with a code you enter in any browser.")
    login.add_argument("url", nargs="?", default=CLOUD_URL, help=f"The server (default: Contitext Cloud, {CLOUD_URL}).")
    login.add_argument("--as", dest="name", help="Name for this connection (default: cloud, or the server's host).")
    login.add_argument("--token-file", type=Path, help="For a server without browser sign-in: a file holding a token.")
    logout = commands.add_parser("logout", help="Sign out: revoke this computer's token and forget it.")
    logout.add_argument("name", nargs="?", help="Which connection (default: the default one).")
    commands.add_parser("connections", help="Servers this computer is signed in to.")

    # The chat commands.
    ls = add("list", "Projects you can use.")
    ls.add_argument("--archived", action="store_true", help="Include archived projects.")
    ls.add_argument("--trash", action="store_true", help="Your deleted projects, until they are erased.")
    create = add("create", "Create a project.")
    create.add_argument("project")
    create.add_argument("--name", dest="display_name", help="Display name.")
    add("use", "Select the project this folder works on and show its context.").add_argument("project")
    add("status", "This folder's project: latest handoff and what happened since.", on_project)
    search = add("search", "Entries that have any of the words, the most relevant first.", on_project)
    search.add_argument("words", nargs="+")
    search.add_argument("-n", "--limit", type=int, default=20)
    search.add_argument("--kind", action="append", choices=(*KINDS, "handoff"))
    search.add_argument("--since", metavar="DATE", help="Only entries from this day on, such as 2026-12-01.")
    search.add_argument("--replaced", action="store_true", help="Include entries that a newer one replaced.")
    record = add("record", "Record a note, decision, question or checkpoint.", on_project)
    record.add_argument("kind", choices=KINDS)
    record.add_argument("text", nargs="+")
    add("checkpoint", "Record a checkpoint.", on_project).add_argument("text", nargs="+")
    handoff = add("handoff", "Write a handoff.", on_project)
    handoff.add_argument("summary", nargs="+")
    handoff.add_argument("--next", dest="next_action", required=True, help="The next executable action.")
    handoff.add_argument("--blocker", action="append", default=[])
    add("archive", "Make a project read-only and hide it from the list.").add_argument("project")
    add("unarchive", "Make an archived project writable again.").add_argument("project")

    # More, for people (most are in the Cloud panel too).
    log = add("log", "Entries, newest first.", on_project)
    log.add_argument("-n", "--limit", type=int, default=20)
    log.add_argument("--kind", action="append", choices=(*KINDS, "handoff"))
    add("delete", "Move a project to the trash; erased after 30 days.").add_argument("project")
    add("restore", "Restore a project from the trash.").add_argument("project")
    rename = add("rename", "Change a project's display name.")
    rename.add_argument("project")
    rename.add_argument("display_name")
    export = add("export", "Write a project and all its entries to a file.")
    export.add_argument("project")
    export.add_argument("-o", "--output", type=Path, help="Default: PROJECT.jsonl")
    imp = add("import", "Create a project from an export file.")
    imp.add_argument("file", type=Path)
    imp.add_argument("--as", dest="as_name", help="Project name to use instead of the one in the file.")

    share = commands.add_parser("share", help="Who can use a project.").add_subparsers(
        dest="action", required=True, metavar="ACTION")
    add("list", "Members of a project.", group=share).add_argument("project")
    sadd = add("add", "Share a project with a user.", group=share)
    sadd.add_argument("project")
    sadd.add_argument("user")
    sadd.add_argument("--role", choices=("writer", "reader"), default="writer")
    srm = add("remove", "Stop sharing a project with a user.", group=share)
    srm.add_argument("project")
    srm.add_argument("user")
    add("leave", "Leave a project someone shared with you.", group=share).add_argument("project")

    token = commands.add_parser("token", help="Tokens, for agents or scripts that cannot sign in.").add_subparsers(
        dest="action", required=True, metavar="ACTION")
    add("list", "Your tokens, including those agents got by signing in (never their secrets).", group=token)
    tc = add("create", "Create a token.", group=token)
    tc.add_argument("name", help="What it is for.")
    tc.add_argument("--scope", choices=("context", "manage"), default="context")
    tc.add_argument("--project", action="append", help="Limit it to these projects.")
    tc.add_argument("--days", type=int, help="Expire after this many days.")
    tc.add_argument("--output", type=Path, required=True, help="New file for the token (mode 600).")
    tr = add("rename", "Rename a token, e.g. to say which computer it is on.", group=token)
    tr.add_argument("token_id")
    tr.add_argument("name")
    add("revoke", "Revoke a token.", group=token).add_argument("token_id")

    account = commands.add_parser("account", help="Your account.").add_subparsers(
        dest="action", required=True, metavar="ACTION")
    add("show", "Who you are on this server.", group=account)
    ad = add("delete", "Erase your account and every project you own.", group=account)
    ad.add_argument("--confirm", required=True, metavar="USER", help="Your user name, to confirm.")


def run(args, emit) -> int:
    if args.command == "login":
        return emit(_login(args))
    if args.command == "logout":
        return emit(_logout(args.name))
    if args.command == "connections":
        data = cfg.load()
        return emit([{"name": n, "url": e["url"], "user": e.get("user"), "default": n == data["default"]}
                     for n, e in data["connections"].items()])
    with Client(args.connection) as c:
        return emit(_dispatch(c, args))


def _login(args) -> dict:
    url = args.url.rstrip("/").removesuffix("/mcp")
    if not urlparse(url).scheme:
        url = "https://" + url
    host = (urlparse(url).hostname or "").lower()
    # A name, not an address: "127-0-0-1" rather than "127".
    default = host.replace(".", "-").replace(":", "-") if host.replace(".", "").isdigit() or ":" in host \
        else host.split(".")[0]
    name = args.name or ("cloud" if url == CLOUD_URL else default)
    if not cfg.NAME.fullmatch(name):
        raise Invalid("a connection name is lower-case letters, digits and '-'; pick one with --as NAME")
    if args.token_file:
        secret = args.token_file.read_text()
    else:
        from contitext import login
        metadata = login.sign_in_service(url)
        if metadata is None:
            raise ContitextError(f"{url} has no sign-in service. Ask its operator for a token and run: "
                                 f"contitext login {url} --token-file FILE")
        secret = login.device_sign_in(url, metadata)
    secret = secret.strip()
    try:
        answer = httpx2.get(f"{url}/v1/me", headers={"Authorization": f"Bearer {secret}"}, timeout=15)
    except httpx2.HTTPError as error:
        raise ContitextError(f"{url} did not answer: {error}") from None
    if answer.status_code != 200:
        raise ContitextError(f"{url} did not accept the token ({answer.status_code})")
    me = answer.json()
    data = cfg.load()
    data["connections"][name] = {"url": url, "token": str(cfg.write_token(name, secret)), "user": me["user"]}
    if data["default"] not in data["connections"]:
        data["default"] = name
    cfg.save(data)
    return {"signed_in": name, "url": url, "user": me["user"], "default": data["default"] == name}


def _logout(name: str | None) -> dict:
    name, entry = cfg.connection(name)
    revoked = False
    try:
        with Client(name, timeout=10) as c:
            token_id = c.get("/v1/me").get("token_id")
            if token_id:
                c.request("DELETE", f"/v1/tokens/{token_id}")
                revoked = True
    except ContitextError:
        pass
    data = cfg.load()
    data["connections"].pop(name, None)
    Path(entry["token"]).unlink(missing_ok=True)
    if data["default"] == name:
        data["default"] = next(iter(data["connections"]), None)
    cfg.save(data)
    return {"signed_out": name, "token_revoked": revoked}


def _here() -> str:
    return os.getcwd()


def _selected(c: Client, args) -> str:
    project = getattr(args, "project", None)
    if not project:
        found = c.get("/v1/workspace", params={"workspace": _here()})
        if not found["bound"]:
            raise ContitextError("no project selected in this folder. See them with contitext list, "
                                 "then: contitext use PROJECT")
        project = found["full_name"]
    return c.project_path(project)


def _dispatch(c: Client, args):
    command = args.command
    if command == "list":
        return c.get("/v1/projects", params={"archived": args.archived, "trash": args.trash})
    if command == "create":
        return c.post("/v1/projects", json={"name": args.project, "display_name": args.display_name})
    if command == "use":
        return c.request("PUT", "/v1/workspace", json={"workspace": _here(), "project": args.project})
    if command == "status":
        if args.project:
            return c.get(c.project_path(args.project))
        found = c.get("/v1/workspace", params={"workspace": _here()})
        if not found["bound"]:
            raise ContitextError("no project selected in this folder. See them with contitext list, "
                                 "then: contitext use PROJECT")
        return found
    if command == "search":
        return c.get(f"{_selected(c, args)}/search", params={
            "q": " ".join(args.words), "limit": args.limit, "kind": args.kind or [], "since": args.since,
            "replaced": args.replaced})
    if command in ("record", "checkpoint"):
        kind = args.kind if command == "record" else "checkpoint"
        return c.post(f"{_selected(c, args)}/events", json={"kind": kind, "text": " ".join(args.text),
                                                              "agent": "terminal"})
    if command == "handoff":
        return c.post(f"{_selected(c, args)}/handoffs", json={
            "summary": " ".join(args.summary), "next_action": args.next_action, "blockers": args.blocker,
            "agent": "terminal"})
    if command == "log":
        return c.get(f"{_selected(c, args)}/events", params={"limit": args.limit, "kind": args.kind or []})
    if command in ("archive", "unarchive"):
        return c.post(f"{c.project_path(args.project)}/{command}")
    if command == "delete":
        return c.request("DELETE", c.project_path(args.project))
    if command == "restore":
        # Deleted projects are not resolvable by short name; the trash is always the caller's own.
        name = args.project if "/" in args.project else f"{c.get('/v1/me')['user']}/{args.project}"
        owner, _, project = name.partition("/")
        return c.post(f"/v1/projects/{owner}/{project}/restore")
    if command == "rename":
        return c.request("PATCH", c.project_path(args.project), json={"display_name": args.display_name})
    if command == "export":
        base = c.project_path(args.project)
        text = c.get(f"{base}/export")
        output = args.output or Path(base.rsplit("/", 1)[1] + ".jsonl")
        output.write_text(text)
        return {"written_to": str(output), "entries": max(0, text.count("\n") - 1)}
    if command == "import":
        return c.post("/v1/import", params={"name": args.as_name} if args.as_name else None,
                      content=args.file.read_bytes())
    action = (command, args.action)
    if action == ("token", "list"):
        return c.get("/v1/tokens")
    if action == ("token", "create"):
        result = c.post("/v1/tokens", json={"name": args.name, "scope": args.scope, "projects": args.project,
                                            "expires_days": args.days})
        from contitext.server_cli import _write_secret
        _write_secret(args.output, result.pop("token"))
        return {**result, "written_to": str(args.output)}
    if action == ("token", "rename"):
        return c.request("PATCH", f"/v1/tokens/{args.token_id}", json={"name": args.name})
    if action == ("token", "revoke"):
        return c.request("DELETE", f"/v1/tokens/{args.token_id}")
    if action == ("account", "show"):
        return {**c.get("/v1/me"), "connection": c.name, "url": c.url}
    if action == ("account", "delete"):
        return c.request("DELETE", "/v1/account", json={"confirm": args.confirm})
    base = c.project_path(args.project)
    if action == ("share", "list"):
        return c.get(f"{base}/members")
    if action == ("share", "add"):
        return c.request("PUT", f"{base}/members/{args.user}", json={"role": args.role})
    if action == ("share", "remove"):
        return c.request("DELETE", f"{base}/members/{args.user}")
    if action == ("share", "leave"):
        return c.request("DELETE", f"{base}/members/{c.get('/v1/me')['user']}")
    raise Invalid(f"unknown command {command}")
