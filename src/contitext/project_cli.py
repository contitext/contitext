"""`contitext project …`: projects on a connection, named the way people name them.

People type a project's short name (``notes``); servers always receive the
full ``workspace/notes`` reference. A short name works when exactly one
project on that connection has it.

Archive, delete, restore and purge need a human management credential. When
the chosen connection is an agent connection, the management connection
enrolled for the same server and account is used instead; if there is none,
the error says how to add one.
"""
from __future__ import annotations

import argparse
import asyncio
import shlex
import sys
from types import SimpleNamespace

from contitext import project_refs
from contitext.resolution import ResolutionError

LIFECYCLE = {
    "archive": "Make a project read-only and hide it from the list; reversible with unarchive.",
    "unarchive": "Make an archived project writable again.",
    "delete": "Move a project to the trash; restore it within the server's retention period.",
    "restore": "Bring a project back from the trash.",
    "purge": "Permanently delete a project that is in the trash.",
}
VERBS = {"import": "Importing", "copy": "Copying", "rename": "Renaming", "archive": "Archiving", "unarchive": "Unarchiving", "delete": "Deleting", "restore": "Restoring",
         "purge": "Purging", "trash": "Listing the trash", "share": "Sharing",
         "account": "Deleting your account"}
CONNECTION_HELP = "Use this connection (default: the default connection, or the only one)."


def add_arguments(commands) -> None:
    project = commands.add_parser(
        "project", help="Your projects: list, create, archive, delete, copy, export and import.",
        description="Projects on a connection. Name a project by its short name (notes) or, when two "
                    "workspaces both have one, by its full name (team/notes).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=("examples:\n"
                "  contitext project list\n"
                "  contitext project list --all              every connection\n"
                "  contitext project show notes\n"
                '  contitext project create notes --name "Notes"\n'
                "  contitext project copy notes --to contitext-cloud\n"
                "  contitext project delete notes            asks you to type the name\n"
                "\n"
                "In a chat: `contitext: list` and `contitext: create` do the same."))
    actions = project.add_subparsers(dest="action", required=True, metavar="ACTION", title="project commands")

    listing = actions.add_parser("list", help="List your projects on a connection.")
    listing.add_argument("--archived", action="store_true", help="Include archived (read-only) projects.")
    choice = listing.add_mutually_exclusive_group()
    choice.add_argument("--connection", help=CONNECTION_HELP)
    choice.add_argument("--all", action="store_true", help="List the projects on every connection.")

    show = actions.add_parser("show", help="Show one project: name, status and your role.")
    show.add_argument("project")
    show.add_argument("--connection", help=CONNECTION_HELP)

    create = actions.add_parser("create", help="Create a project.")
    create.add_argument("project", help="Short name, or workspace/name when you belong to several workspaces.")
    create.add_argument("--name", required=True, help="Display name.")
    create.add_argument("--connection", help=CONNECTION_HELP)

    rename = actions.add_parser("rename", help="Change a project's display name.",
                                description="Change a project's display name; its short name and history stay the same. "
                                            "Needs a management connection, like archive and delete.")
    rename.add_argument("project")
    rename.add_argument("display_name", metavar="NAME", help="The new display name.")
    rename.add_argument("--connection", help=CONNECTION_HELP)

    for action, text in LIFECYCLE.items():
        parser = actions.add_parser(action, help=text)
        parser.add_argument("project")
        parser.add_argument("--connection", help=CONNECTION_HELP)
        parser.add_argument("--confirm", metavar="PROJECT", help="Confirm without a question by repeating the project name.")
        parser.add_argument("--dry-run", action="store_true", help="Only show what would happen.")
        parser.add_argument("--purge-confirm", metavar="PROJECT",
                            help="With purge, the second confirmation." if action == "purge" else argparse.SUPPRESS)
        parser.add_argument("--operation-id", type=_uuid, help=argparse.SUPPRESS)
        parser.add_argument("--resume-operation", type=_uuid, help=argparse.SUPPRESS)
    trash = actions.add_parser("trash", help="List projects in the trash.")
    trash.add_argument("--connection", help=CONNECTION_HELP)
    trash.add_argument("--cursor", help=argparse.SUPPRESS)

    copy = actions.add_parser("copy", help="Copy a project with its full history to another connection.",
                              description="Copy a project, with its full history, to a new project on another "
                                          "connection (or under a new name on the same one). The original is kept.")
    copy.add_argument("project")
    copy.add_argument("--to", required=True, metavar="CONNECTION", help="Destination connection.")
    copy.add_argument("--as", dest="as_name", metavar="PROJECT", help="Name of the new project (default: the same name).")
    copy.add_argument("--connection", help="Source connection. " + CONNECTION_HELP)
    copy.add_argument("--wait", type=float, default=600, help=argparse.SUPPRESS)

    export = actions.add_parser("export", help="Write a project's full history to a .ctxpkg file.")
    export.add_argument("project", nargs="?")
    export.add_argument("--output", type=_path, required=True, help="New .ctxpkg file (a directory with --all).")
    export.add_argument("--all", action="store_true", help="One file per project on the connection.")
    export.add_argument("--connection", help=CONNECTION_HELP)

    importing = actions.add_parser("import", help="Create a new project from a .ctxpkg file; never merges.")
    importing.add_argument("packages", type=_path, nargs="*", metavar="FILE")
    importing.add_argument("--to", metavar="CONNECTION", help="Destination connection. " + CONNECTION_HELP)
    importing.add_argument("--as", dest="as_name", metavar="PROJECT", help="Name of the new project (default: the name in the file).")
    importing.add_argument("--name", help="Display name (default: the one in the file).")
    importing.add_argument("--connection", help=argparse.SUPPRESS)
    importing.add_argument("--mapping", type=_path, help=argparse.SUPPRESS)
    importing.add_argument("--dry-run", action="store_true", help="Only check the file and destination.")
    modes = importing.add_mutually_exclusive_group()
    for name in ("resume", "status", "abort"):
        modes.add_argument("--" + name, type=_uuid, help=argparse.SUPPRESS)
    importing.add_argument("--state-dir", type=_path, default=None, help=argparse.SUPPRESS)
    importing.add_argument("--wait", type=float, default=600, help=argparse.SUPPRESS)

    verify = actions.add_parser("verify", help="Check a .ctxpkg file offline.")
    verify.add_argument("package", type=_path, metavar="FILE")


def _uuid(value):
    from uuid import UUID
    return UUID(value)


def _path(value):
    from pathlib import Path
    return Path(value).expanduser()


def run(args) -> dict:
    action = args.action
    if action == "verify":
        from contitext.package_cli import verify_package
        return verify_package(args.package)
    if action == "list":
        return list_projects(args)
    if action in LIFECYCLE or action == "trash":
        return lifecycle(args)
    if action == "rename":
        return rename(args)
    if action == "import":
        return import_packages(args)
    if action == "copy":
        return copy_project(args)
    from contitext.connections import selected_for_cli, selection_metadata
    name, _, profile = selected_for_cli(args)
    source = args.connection_source
    if action == "create":
        reference = asyncio.run(new_reference(args.project, profile, name))
        from contitext.session_client import ToolRejected
        try:
            result = asyncio.run(_project_call(profile, SimpleNamespace(action="create", project_id=reference, name=args.name)))
        except ToolRejected as error:
            if "project ID is unavailable" not in str(error):
                raise
            raise ResolutionError(f"{name} already has a project named {args.project}, or the name is reserved; "
                                  f"nothing was changed. Choose another name, or look at it: "
                                  f"contitext project show {args.project}") from None
        return {**result, **selection_metadata(name, profile, source, result.get("project_id"))}
    projects = asyncio.run(_projects(profile, archived=True))
    if action == "export" and args.all:
        if args.project:
            raise ResolutionError("give a project or --all, not both")
        return _package(args, name, None)
    if not args.project:
        raise ResolutionError("name a project, or use --all")
    full = project_refs.resolve(args.project, [p["project_id"] for p in projects], name)
    if action == "show":
        item = next(p for p in projects if p["project_id"] == full)
        return {**selection_metadata(name, profile, source, full), "project": project_refs.short(full),
                **{k: v for k, v in item.items() if k != "label"}}
    if action == "export":
        return _package(args, name, full)
    raise ResolutionError(f"unknown project action {action}")


async def _project_call(profile, request):
    from contitext.connections import remote_project
    return await remote_project(request, profile)


async def _projects(profile, *, archived=False):
    """Every project this connection can see, as the server names them."""
    if profile.get("_contitext_management"):
        from contitext.lifecycle_cli import remote_list
        values = []
        for trash in (False, True):
            cursor = None
            while True:
                page = await asyncio.to_thread(remote_list, profile, archived=archived and not trash, trash=trash,
                                               cursor=cursor)  # The server lists the trash on its own.
                values.extend(page["projects"])
                cursor = page.get("next_cursor")
                if not cursor:
                    break
        return values
    try:
        return (await _project_call(profile, SimpleNamespace(action="list", archived=archived, owner=None)))["projects"]
    except ResolutionError as error:
        if archived and "archived listing requires" in str(error):
            return (await _project_call(profile, SimpleNamespace(action="list", archived=False, owner=None)))["projects"]
        raise


async def new_reference(project, profile, connection):
    """workspace/project for a new project: the one workspace you can create in, or the one you named."""
    if "/" in project:
        return project
    from contitext.connections import account_details
    workspaces = [w["workspace"] for w in (await account_details(profile, 10)).get("workspaces", [])
                  if isinstance(w, dict) and w.get("workspace")]
    if len(workspaces) == 1:
        return f"{workspaces[0]}/{project}"
    if len(workspaces) > 1:
        lines = [f"you belong to {len(workspaces)} workspaces on {connection}; name one:"]
        lines += [f"  {shlex.join(_without(sys.argv, project, f'{w}/{project}'))}" for w in sorted(workspaces)]
        raise ResolutionError("\n".join(lines))
    return project  # An older server decides; it may accept a bare name.


def _without(argv, old, new):
    command = ["contitext", *[a for a in argv[1:] if a != "--json"]]
    return [new if part == old else part for part in command]


def list_projects(args) -> dict:
    from contitext.connections import all_projects, selected_for_cli, selection_metadata
    if args.all:
        return asyncio.run(all_projects(args))
    name, _, profile = selected_for_cli(args)
    result = asyncio.run(_project_call(profile, SimpleNamespace(action="list", archived=args.archived, owner=None)))
    result["projects"] = [{**p, "label": f"{name} · {p['project_id']}"} for p in result["projects"]]
    return {**result, **selection_metadata(name, profile, args.connection_source)}


def _package(args, connection, reference):
    from contitext.package_cli import run as portability
    request = SimpleNamespace(action="package", project_id=reference, all=args.all, output=args.output,
                              connection=connection, connections_file=args.connections_file)
    return {"connection": connection, **portability(request)}


# Archive, delete, restore, purge and trash.

def management_connection(args, action):
    """The management connection to use, paired with the chosen agent connection when needed."""
    from contitext.connections import load_registry, resolve_selection
    path = args.connections_file
    entries = load_registry(path)["connections"]
    manages = lambda entry: entry.get("purpose") == "human_management"
    if args.connection is not None:
        if args.connection not in entries:
            raise ResolutionError(f"no connection named {args.connection}; see: contitext connection list")
        base = args.connection
    else:
        try:
            (base, _, _), _ = resolve_selection(path)
        except ResolutionError:
            managing = [n for n, e in entries.items() if manages(e)]
            if len(managing) == 1:
                return managing[0], None
            raise
    if manages(entries[base]):
        return base, None
    pairs = sorted(n for n, e in entries.items() if manages(e) and
                   (e["instance_id"], e["principal_id"]) == (entries[base]["instance_id"], entries[base]["principal_id"]))
    if len(pairs) == 1:
        return pairs[0], base
    if len(pairs) > 1:
        raise ResolutionError(f"{base} has {len(pairs)} management connections ({', '.join(pairs)}); "
                              f"choose one with --connection")
    raise ResolutionError(needs_management(path, base, entries[base], action))


def _word(text):
    """One shell word for a command inside single quotes: double-quoted when it has spaces."""
    if text and all(c.isalnum() or c in "@%+=:,./_-" for c in text):
        return text
    return f'"{text}"' if not any(c in text for c in '"$`\\!\'') else shlex.quote(text)


def needs_management(path, name, entry, action):
    from contitext.connections import entry_for
    profile = entry_for(path, name)[2]
    verb = VERBS.get(action, "This")
    lines = [f"{verb} needs management rights; {name} is an agent connection without them.", ""]
    from contitext.connection_presets import is_official
    if is_official(profile):
        return "\n".join([*lines, "Manage projects on Contitext Cloud in the Cloud panel."])
    user = entry.get("account_name") or "YOUR_NAME"
    directory = entry.get("server_dir") or "/path/to/deployment"
    issue = ["contitext", "server", "credential", "issue", user, "--management", "--output", f"{directory}/{name}-admin.json"]
    if profile.get("ssh"):
        host = profile["ssh"]
        remote = f"cd {_word(directory)} && " + " ".join(_word(part) for part in issue)
        lines += ["Issue a management credential on the server (it lasts 24 hours):",
                  "  " + " ".join(["ssh", shlex.quote(host), f"'{remote}'" if "'" not in remote else shlex.quote(remote)]),
                  "Then add it here:",
                  "  " + shlex.join(["contitext", "connection", "add", f"{name}-admin", "--ssh", host, "--server-dir",
                                     directory, "--credential-file", f"{directory}/{name}-admin.json", "--management"])]
    else:
        lines += ["On the server, in its deployment directory, issue a management credential (it lasts 24 hours):",
                  "  " + shlex.join(issue[:-1] + [f"{name}-admin.json"]),
                  "Copy that file here, then add it:",
                  "  " + shlex.join(["contitext", "connection", "add", f"{name}-admin", "--url", profile.get("url", "URL"),
                                     "--credential-file", f"{name}-admin.json", "--management"])]
    return "\n".join(lines)


def lifecycle(args) -> dict:
    from contitext.connections import entry_for
    from contitext import lifecycle_cli
    action = args.action
    name, paired_from = management_connection(args, action)
    profile = entry_for(args.connections_file, name)[2]
    request = SimpleNamespace(**vars(args))
    request.connection, request.command, request.lifecycle = name, "project", True
    if action == "trash":
        request.reference = None
        result = lifecycle_cli.run(request)
    else:
        projects = asyncio.run(_projects(profile, archived=True))
        full = project_refs.resolve(args.project, [p["project_id"] for p in projects], name)
        item = next(p for p in projects if p["project_id"] == full)
        state = item.get("lifecycle_state") or item.get("status")
        if action in {"purge", "restore"} and state != "deleted":
            raise ResolutionError(f"{args.project} is not in the trash, so there is nothing to {action}"
                                  + (f". To delete it permanently, first: contitext project delete {args.project}"
                                     if action == "purge" else ""))
        if action == "unarchive" and state == "active":
            raise ResolutionError(f"{args.project} is not archived; it is already writable")
        request.reference, request.typed = full, args.project
        request.describe = lambda state: describe(action, paired_from or name, args.project, item, state)
        result = lifecycle_cli.run(request)
    if paired_from:
        result["notice"] = f"Using {name}, the management connection for {paired_from}"
    result["project_name"] = getattr(args, "project", None)
    result["for_connection"] = paired_from or name
    return result


def rename(args) -> dict:
    from contitext.connections import entry_for, selection_metadata
    from contitext.lifecycle_cli import Remote
    from contitext.management_v1 import ProjectRename
    from contitext.namespaces import validate_slug
    from pydantic import ValidationError
    try:
        body = ProjectRename(display_name=args.display_name).model_dump()
    except ValidationError:
        raise ResolutionError("the new name must be one non-blank line of at most 256 characters") from None
    name, paired_from = management_connection(args, "rename")
    profile = entry_for(args.connections_file, name)[2]
    projects = asyncio.run(_projects(profile, archived=True))
    full = project_refs.resolve(args.project, [p["project_id"] for p in projects], name)
    path = "/v1/management/projects/" + "/".join(validate_slug(part) for part in full.split("/")) + "/name"
    result = Remote(profile).request("PUT", path, body=body)
    shown = paired_from or name
    return {**selection_metadata(shown, profile, None, full), **result,
            **({"notice": f"Using {name}, the management connection for {paired_from}"} if paired_from else {})}


def describe(action, connection, typed, item, state):
    """What a destructive change will do, in words, before the person confirms."""
    title = item.get("display_name") or typed
    others = max(len(state.get("members") or []) - 1, 0)
    target = f"{connection} · {typed} ({title})"
    if action == "delete":
        lines = [f"This moves {target} to the trash.",
                 "  · Nobody can read or write it from now on"
                 + (f"; {others} other member{'s' if others != 1 else ''} lose access too." if others else "."),
                 f"  · Restore it within the server's retention period (30 days by default): contitext project restore {typed}",
                 "  · After that, server maintenance deletes it permanently."]
    elif action == "purge":
        lines = [f"This permanently deletes {target} from the trash. It cannot be undone."]
    elif action == "restore":
        lines = [f"This brings {target} back from the trash"
                 + (f"; {others} other member{'s' if others != 1 else ''} regain access." if others else ".")]
    else:
        lines = [f"This changes {target}."]
    return [*lines, ""]


# Import and copy.

def _destination(args, connection):
    """Resolve --to/--as; `--to WORKSPACE/PROJECT` is the 0.12 spelling of --as."""
    to, as_name = args.to, args.as_name
    if to and "/" in to and as_name is None:
        print(f"Note: `--to {to}` is now `--as {to}`; --to names a connection.", file=sys.stderr)
        to, as_name = None, to
    return to or connection, as_name


def importing_connection(path, name):
    """The management connection that sends import requests for agent connection `name`, if any."""
    from contitext.connections import load_registry
    entries = load_registry(path)["connections"]
    entry = entries[name]
    if entry.get("purpose") == "human_management":
        raise ResolutionError(f"{name} is a management connection; name the agent connection for the same account")
    pairs = sorted(n for n, e in entries.items() if e.get("purpose") == "human_management" and
                   (e["instance_id"], e["principal_id"]) == (entry["instance_id"], entry["principal_id"]))
    if len(pairs) > 1:
        raise ResolutionError(f"{name} has {len(pairs)} management connections ({', '.join(pairs)}); "
                              "remove all but one to import")
    return pairs[0] if pairs else None


def importer(path, name, action):
    """The paired management connection that will import, checked before any work starts."""
    from contitext.connections import entry_for, load_registry
    management = importing_connection(path, name)
    if management is None:
        from contitext.connection_presets import is_official
        if not is_official(entry_for(path, name)[2]):  # Cloud decides for itself; see _import.
            raise ResolutionError(needs_management(path, name, load_registry(path)["connections"][name], action))
    return management


def _import(request, action):
    """Run an import, explaining a Cloud refusal that management would fix."""
    from contitext.package_cli import PortabilityError, run as portability
    try:
        return portability(request)
    except PortabilityError as error:
        if request.management is None and "403: insufficient_scope" in str(error):
            from contitext.connections import load_registry
            entry = load_registry(request.connections_file)["connections"][request.connection]
            raise ResolutionError(needs_management(request.connections_file, request.connection, entry, action)) from None
        raise


def import_packages(args) -> dict:
    from contitext.connections import selected_for_cli
    from contitext.package_cli import verify_package
    from contitext.user_paths import state_dir
    connection, as_name = _destination(args, args.connection)
    probe = SimpleNamespace(connection=connection, connections_file=args.connections_file)
    name, _, profile = selected_for_cli(probe)
    management = importer(args.connections_file, name, "import")
    destination = None
    if args.packages and not (args.mapping or args.resume):
        if len(args.packages) != 1:
            raise ResolutionError("import one file at a time, naming the new project with --as")
        source = verify_package(args.packages[0])["manifest"]["source"]["reference"]
        destination = asyncio.run(new_reference(as_name or project_refs.short(source), profile, name))
    elif as_name:
        raise ResolutionError("--as names the project created from one file")
    request = SimpleNamespace(action="import", packages=args.packages, destination=destination, name=args.name,
                              mapping=args.mapping, dry_run=args.dry_run, resume=args.resume, status=args.status,
                              abort=args.abort, state_dir=args.state_dir or state_dir() / "imports", wait=args.wait,
                              connection=name, connections_file=args.connections_file, management=management)
    return {"connection": name, **_import(request, "import")}


def copy_project(args) -> dict:
    import tempfile
    from pathlib import Path
    from contitext.connections import selected_for_cli
    from contitext.user_paths import state_dir
    source_name, _, source_profile = selected_for_cli(args)
    projects = asyncio.run(_projects(source_profile, archived=True))
    full = project_refs.resolve(args.project, [p["project_id"] for p in projects], source_name)
    target_name, _, target_profile = selected_for_cli(SimpleNamespace(connection=args.to, connections_file=args.connections_file))
    destination = asyncio.run(new_reference(args.as_name or project_refs.short(full), target_profile, target_name))
    if (target_name, destination) == (source_name, full):
        raise ResolutionError("the copy needs a different connection (--to) or a new name (--as)")
    management = importer(args.connections_file, target_name, "copy")
    work = state_dir() / "copies"
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work) as directory:
        package = Path(directory) / "project.ctxpkg"
        exported = _package(SimpleNamespace(all=False, output=package, connections_file=args.connections_file),
                            source_name, full)
        imported = _import(SimpleNamespace(
            action="import", packages=[package], destination=destination, name=None, mapping=None, dry_run=False,
            resume=None, status=None, abort=None, state_dir=state_dir() / "imports", wait=args.wait,
            connection=target_name, connections_file=args.connections_file, management=management), "copy")
    result = imported["imports"][0]
    return {"copied": result.get("state") == "completed", "from": f"{source_name} · {full}",
            "to": f"{target_name} · {result.get('project_id', destination)}",
            "events": exported["packages"][0].get("manifest", {}).get("events", {}).get("count"), "import": result}
