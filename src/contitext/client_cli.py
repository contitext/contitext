"""Terminal commands that work through a connection: connection, project, context, share, token, account."""
from __future__ import annotations

import json
from pathlib import Path
import sys

from contitext import client as cfg
from contitext.client import CLOUD_URL, Client
from contitext.errors import ContitextError, Invalid


def add_parsers(commands) -> None:
    conn = commands.add_parser("connection", help="Servers this computer uses.")
    a = conn.add_subparsers(dest="action", required=True, metavar="ACTION")
    add = a.add_parser("add", help="Add or update a connection.")
    add.add_argument("name", help="A short name, e.g. cloud or home.")
    where = add.add_mutually_exclusive_group()
    where.add_argument("--cloud", action="store_true", help=f"Contitext Cloud ({CLOUD_URL}).")
    where.add_argument("--url", help="The server's address, e.g. https://contitext.example.com.")
    add.add_argument("--token-file", type=Path, help="File holding the context token (for agents).")
    add.add_argument("--manage-token-file", type=Path, help="File holding a manage token (sharing, deleting, tokens).")
    add.add_argument("--default", action="store_true", help="Make it the default connection.")
    a.add_parser("list", help="List connections.")
    rm = a.add_parser("remove", help="Forget a connection on this computer (nothing on the server changes).")
    rm.add_argument("name")
    default = a.add_parser("default", help="Set the default connection.")
    default.add_argument("name")
    a.add_parser("check", help="Check that every connection answers and who you are there.")

    project = commands.add_parser("project", help="Projects: list, create, archive, delete, export, import.")
    a = project.add_subparsers(dest="action", required=True, metavar="ACTION")
    ls = a.add_parser("list", help="Projects you can use.")
    ls.add_argument("--archived", action="store_true", help="Include archived projects.")
    ls.add_argument("--trash", action="store_true", help="Your deleted projects, until they are erased.")
    create = a.add_parser("create", help="Create a project.")
    create.add_argument("project")
    create.add_argument("--name", dest="display_name", help="Display name.")
    for verb, text in (("archive", "Make a project read-only and hide it from the list."),
                       ("unarchive", "Make an archived project writable again."),
                       ("delete", "Move a project to the trash; erased after 30 days."),
                       ("restore", "Restore a project from the trash.")):
        a.add_parser(verb, help=text).add_argument("project")
    rename = a.add_parser("rename", help="Change a project's display name.")
    rename.add_argument("project")
    rename.add_argument("display_name")
    export = a.add_parser("export", help="Write a project and all its entries to a file.")
    export.add_argument("project")
    export.add_argument("-o", "--output", type=Path, help="Default: PROJECT.jsonl")
    imp = a.add_parser("import", help="Create a project from an export file.")
    imp.add_argument("file", type=Path)
    imp.add_argument("--as", dest="as_name", help="Project name to use instead of the one in the file.")

    context = commands.add_parser("context", help="Read and write a project's context.")
    a = context.add_subparsers(dest="action", required=True, metavar="ACTION")
    a.add_parser("show", help="Latest handoff and what happened since.").add_argument("project")
    log = a.add_parser("log", help="Entries, newest first.")
    log.add_argument("project")
    log.add_argument("-n", "--limit", type=int, default=20)
    log.add_argument("--kind", action="append", choices=("note", "decision", "question", "checkpoint", "handoff"))
    search = a.add_parser("search", help="Entries containing all the words.")
    search.add_argument("project")
    search.add_argument("query", nargs="+")
    record = a.add_parser("record", help="Record a note, decision, question or checkpoint.")
    record.add_argument("project")
    record.add_argument("kind", choices=("note", "decision", "question", "checkpoint"))
    record.add_argument("text", nargs="+")
    handoff = a.add_parser("handoff", help="Write a handoff.")
    handoff.add_argument("project")
    handoff.add_argument("--summary", required=True)
    handoff.add_argument("--next", dest="next_action", required=True)
    handoff.add_argument("--blocker", action="append", default=[])

    share = commands.add_parser("share", help="Who can use a project.")
    a = share.add_subparsers(dest="action", required=True, metavar="ACTION")
    a.add_parser("list", help="Members of a project.").add_argument("project")
    sadd = a.add_parser("add", help="Share a project with a user.")
    sadd.add_argument("project")
    sadd.add_argument("user")
    sadd.add_argument("--role", choices=("writer", "reader"), default="writer")
    srm = a.add_parser("remove", help="Stop sharing a project with a user.")
    srm.add_argument("project")
    srm.add_argument("user")
    a.add_parser("leave", help="Leave a project someone shared with you.").add_argument("project")

    token = commands.add_parser("token", help="Your tokens on a server.")
    a = token.add_subparsers(dest="action", required=True, metavar="ACTION")
    a.add_parser("list", help="Your tokens (never their secrets).")
    tc = a.add_parser("create", help="Create a token, e.g. for another computer.")
    tc.add_argument("name", help="What it is for, e.g. the computer's name.")
    tc.add_argument("--scope", choices=("context", "manage"), default="context")
    tc.add_argument("--project", action="append", help="Limit it to these projects.")
    tc.add_argument("--days", type=int, help="Expire after this many days.")
    tc.add_argument("--output", type=Path, required=True, help="New file for the token (mode 600).")
    a.add_parser("revoke", help="Revoke a token.").add_argument("token_id")

    account = commands.add_parser("account", help="Your account on a server.")
    a = account.add_subparsers(dest="action", required=True, metavar="ACTION")
    a.add_parser("show", help="Who you are on this connection.")
    ad = a.add_parser("delete", help="Erase your account and every project you own.")
    ad.add_argument("--confirm", required=True, metavar="USER", help="Your user name, to confirm.")

    for parser in (project, context, share, token, account):
        for sub in parser._subparsers._group_actions[0].choices.values():
            sub.add_argument("--connection", help="Connection to use (default: the default one).")


MANAGE = {("project", "delete"), ("project", "restore"), ("project", "rename"), ("project", "import"),
          ("share", "add"), ("share", "remove"), ("token", "list"), ("token", "create"), ("token", "revoke"),
          ("account", "delete")}


def run(args, emit) -> int:
    if args.command == "connection":
        return emit(_connection(args))
    scope = "manage" if (args.command, args.action) in MANAGE else "context"
    with Client(args.connection, scope=scope) as c:
        return emit(_dispatch(c, args))


def _connection(args):
    data = cfg.load()
    if args.action == "list":
        return [{"name": n, "url": e["url"], "default": n == data["default"],
                 "manage_token": bool(e.get("manage_token"))} for n, e in data["connections"].items()]
    if args.action == "check":
        out = []
        for name in data["connections"]:
            try:
                with Client(name) as c:
                    me = c.get("/v1/me")
                    version = c.get("/version")
                out.append({"name": name, "ok": True, "user": me["user"], "server": version["version"]})
            except ContitextError as error:
                out.append({"name": name, "ok": False, "error": error.message})
        return out
    if args.action in ("remove", "default"):
        if args.name not in data["connections"]:
            raise Invalid(f"no connection {args.name!r}")
        if args.action == "default":
            data["default"] = args.name
        else:
            entry = data["connections"].pop(args.name)
            for scope in ("context", "manage"):
                if entry.get(f"{scope}_token"):
                    Path(entry[f"{scope}_token"]).unlink(missing_ok=True)
            if data["default"] == args.name:
                data["default"] = next(iter(data["connections"]), None)
        cfg.save(data)
        return {"default": data["default"], "connections": list(data["connections"])}
    if not cfg.NAME.fullmatch(args.name):
        raise Invalid("a connection name is lower-case letters, digits and '-'")
    entry = dict(data["connections"].get(args.name, {}))
    url = CLOUD_URL if args.cloud else args.url or entry.get("url")
    if not url:
        raise Invalid("say where: --cloud or --url URL")
    entry["url"] = url.rstrip("/").removesuffix("/mcp")
    if not entry.get("context_token") and not args.token_file:
        raise Invalid("a new connection needs --token-file (the context token)")
    for scope, source in (("context", args.token_file), ("manage", args.manage_token_file)):
        if source:
            entry[f"{scope}_token"] = str(cfg.write_token(args.name, scope, source.read_text()))
    data["connections"][args.name] = entry
    if args.default or not data["default"]:
        data["default"] = args.name
    cfg.save(data)
    with Client(args.name) as c:
        me = c.get("/v1/me")
    return {"added": args.name, "url": entry["url"], "user": me["user"], "default": data["default"] == args.name}


def _dispatch(c: Client, args):
    action = (args.command, args.action)
    if action == ("project", "list"):
        return c.get("/v1/projects", params={"archived": args.archived, "trash": args.trash})
    if action == ("project", "create"):
        return c.post("/v1/projects", json={"name": args.project, "display_name": args.display_name})
    if action == ("project", "import"):
        return c.post("/v1/import", params={"name": args.as_name} if args.as_name else None,
                      content=args.file.read_bytes())
    if action == ("token", "list"):
        return c.get("/v1/tokens")
    if action == ("token", "create"):
        result = c.post("/v1/tokens", json={"name": args.name, "scope": args.scope, "projects": args.project,
                                            "expires_days": args.days})
        from contitext.server_cli import _write_secret
        _write_secret(args.output, result.pop("token"))
        return {**result, "written_to": str(args.output)}
    if action == ("token", "revoke"):
        return c.request("DELETE", f"/v1/tokens/{args.token_id}")
    if action == ("account", "show"):
        return {**c.get("/v1/me"), "connection": c.name, "url": c.url}
    if action == ("account", "delete"):
        return c.request("DELETE", "/v1/account", json={"confirm": args.confirm})
    if action == ("project", "restore"):
        # Deleted projects are not resolvable by short name; the trash is always the caller's own.
        me = c.get("/v1/me")["user"]
        name = args.project if "/" in args.project else f"{me}/{args.project}"
        owner, _, project = name.partition("/")
        return c.post(f"/v1/projects/{owner}/{project}/restore")
    base = c.project_path(args.project)
    if action[0] == "project":
        if args.action in ("archive", "unarchive"):
            return c.post(f"{base}/{args.action}")
        if args.action == "delete":
            return c.request("DELETE", base)
        if args.action == "rename":
            return c.request("PATCH", base, json={"display_name": args.display_name})
        if args.action == "export":
            text = c.get(f"{base}/export")
            output = args.output or Path(base.rsplit("/", 1)[1] + ".jsonl")
            output.write_text(text)
            return {"written_to": str(output), "entries": max(0, text.count("\n") - 1)}
    if action == ("context", "show"):
        return c.get(base)
    if action == ("context", "log"):
        return c.get(f"{base}/events", params={"limit": args.limit, "kind": args.kind or []})
    if action == ("context", "search"):
        return c.get(f"{base}/search", params={"q": " ".join(args.query)})
    if action == ("context", "record"):
        return c.post(f"{base}/events", json={"kind": args.kind, "text": " ".join(args.text), "agent": "terminal"})
    if action == ("context", "handoff"):
        return c.post(f"{base}/handoffs", json={"summary": args.summary, "next_action": args.next_action,
                                                "blockers": args.blocker, "agent": "terminal"})
    if action == ("share", "list"):
        return c.get(f"{base}/members")
    if action == ("share", "add"):
        return c.request("PUT", f"{base}/members/{args.user}", json={"role": args.role})
    if action == ("share", "remove"):
        return c.request("DELETE", f"{base}/members/{args.user}")
    if action == ("share", "leave"):
        me = c.get("/v1/me")["user"]
        return c.request("DELETE", f"{base}/members/{me}")
    raise Invalid(f"unknown command {' '.join(action)}")
