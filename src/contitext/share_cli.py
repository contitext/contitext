"""`contitext share list|add|remove|leave`: who can use a project (or a workspace).

People are named by account name (or account ID); never by a pasted revision or
generation. Each change reads the current state, then applies it with the
revisions the server just returned, through the management connection paired
with the chosen connection.
"""
from __future__ import annotations

import argparse
import asyncio
import shlex
import sys
from uuid import UUID, uuid4

from contitext import project_refs
from contitext.resolution import ResolutionError

CONNECTION_HELP = "Use this connection (default: the default connection, or the only one)."
PROJECT_ROLES = ("reader", "writer", "owner")
WORKSPACE_ROLES = ("member", "owner")
ERRORS = {
    "management_target_not_found": "not found, or you do not own it",
    "management_revision_or_operation_conflict": "access changed while this ran; nothing was changed by this "
                                                 "command, so run it again",
    "ownership_transfer_required": "this would leave no owner; give someone else the owner role first",
    "invalid_management_request": "the server did not accept the request; it may need Contitext 0.13 or later",
}


def add_arguments(commands) -> None:
    share = commands.add_parser(
        "share", help="Who can use a project: list, add, remove, or leave one shared with you.",
        description="Share a project with another account on the same server. Name people by their account "
                    "name. With --workspace, the same commands manage a workspace's members.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=("examples:\n"
                "  contitext share list notes\n"
                "  contitext share add notes alice --role writer\n"
                "  contitext share remove notes alice\n"
                "  contitext share leave team-notes\n"
                "  contitext share list --workspace team\n"
                "\n"
                "Sharing needs a management connection, like archive and delete; the error explains how to add one."))
    actions = share.add_subparsers(dest="action", required=True, metavar="ACTION", title="share commands")

    listing = actions.add_parser("list", help="Who can use the project, and their roles.",
                                 usage="contitext share list (PROJECT | --workspace W) [--connection NAME]")
    listing.add_argument("targets", nargs="*", metavar="PROJECT", help=argparse.SUPPRESS)

    add = actions.add_parser("add", help="Give someone access, or change their role.",
                             usage="contitext share add (PROJECT | --workspace W) USER --role ROLE "
                                   "[--account ID] [--connection NAME]")
    add.add_argument("targets", nargs="*", metavar="PROJECT USER", help=argparse.SUPPRESS)
    add.add_argument("--role", required=True, choices=PROJECT_ROLES + ("member",),
                     help="reader, writer or owner for a project; member or owner with --workspace.")
    add.add_argument("--add-member", action="store_true",
                     help="Also add the person to the project's workspace when they are not in it yet.")
    add.add_argument("--account", metavar="ID",
                     help="Confirm which account you mean by its ID (the first 8 characters are enough), when "
                          "the person is not in the workspace yet; adds them to it.")

    remove = actions.add_parser("remove", help="Take someone's access away.",
                                usage="contitext share remove (PROJECT | --workspace W) USER [--connection NAME]")
    remove.add_argument("targets", nargs="*", metavar="PROJECT USER", help=argparse.SUPPRESS)

    leave = actions.add_parser("leave", help="Stop using a project someone shared with you.",
                               usage="contitext share leave (PROJECT | --workspace W) [--confirm NAME] "
                                     "[--connection NAME]")
    leave.add_argument("targets", nargs="*", metavar="PROJECT", help=argparse.SUPPRESS)
    leave.add_argument("--confirm", metavar="NAME", help="Confirm without a question by repeating the name.")

    for parser in (listing, add, remove, leave):
        parser.add_argument("--workspace", metavar="W", help="Manage this workspace's members instead of a project.")
        parser.add_argument("--connection", help=CONNECTION_HELP)


def _targets(args):
    """(project, user) from the positionals, given --workspace or not."""
    wants_user = args.action in {"add", "remove"}
    expected = (0 if args.workspace else 1) + (1 if wants_user else 0)
    if len(args.targets) != expected:
        shape = ("--workspace W" if args.workspace else "PROJECT") + (" USER" if wants_user else "")
        raise ResolutionError(f"usage: contitext share {args.action} {shape}")
    project = None if args.workspace else args.targets[0]
    user = args.targets[-1] if wants_user else None
    if args.action == "add":
        allowed = WORKSPACE_ROLES if args.workspace else PROJECT_ROLES
        if args.role not in allowed:
            raise ResolutionError(f"--role must be {' or '.join(allowed)}" + (" with --workspace" if args.workspace else ""))
    return project, user


def run(args) -> dict:
    from contitext.connections import entry_for, selection_metadata
    from contitext.lifecycle_cli import Remote
    from contitext.namespaces import validate_slug
    from contitext.project_cli import _projects, management_connection
    project, user = _targets(args)
    name, paired_from = management_connection(args, "share")
    profile = entry_for(args.connections_file, name)[2]
    shown = paired_from or name
    remote = Remote(profile)
    if args.workspace:
        workspace = validate_slug(args.workspace)
        full = None
    else:
        projects = asyncio.run(_projects(profile, archived=True))
        full = project_refs.resolve(project, [p["project_id"] for p in projects], shown)
        workspace = full.split("/")[0]
    session = Session(remote, workspace, full, shown, me=profile["_contitext"]["principal_id"])
    result = {"list": session.list, "add": lambda: session.add(user, args.role, add_member=args.add_member, account=args.account),
              "remove": lambda: session.remove(user),
              "leave": lambda: session.leave(args.confirm, typed=args.workspace or project)}[args.action]()
    base = {**selection_metadata(shown, profile, None, full), "workspace": workspace,
            "project": project_refs.short(full) if full else None, "project_id": full}
    if paired_from:
        base["notice"] = f"Using {name}, the management connection for {paired_from}"
    return {**base, **result}


class Session:
    def __init__(self, remote, workspace, project, connection, *, me):
        self.remote, self.workspace, self.project, self.connection, self.me = remote, workspace, project, connection, me
        self.root = "/v1/management/" + (f"projects/{project}" if project else f"workspaces/{workspace}")

    def call(self, method, path, *, params=None, body=None):
        from contitext.lifecycle_cli import LifecycleCLIError
        try:
            return self.remote.request(method, path, params=params, body=body, errors=ERRORS)
        except LifecycleCLIError as error:
            if method != "GET" and "not confirmed" in str(error):
                where = self.project or f"--workspace {self.workspace}"
                raise ResolutionError(f"the server did not confirm the change, so it may or may not have happened. "
                                      f"Check with: contitext share list {where} --connection {self.connection}; "
                                      f"running the same command again is safe.") from None
            raise ResolutionError(str(error)) from None

    # Reads.
    def _members(self, path, **params):
        members, cursor, state = [], None, None
        while True:
            state = self.call("GET", path, params={**params, **({"cursor": cursor} if cursor else {})})
            members.extend(state["members"])
            cursor = state.get("next_cursor")
            if not cursor or len(members) > 10000:
                return state, members

    def list(self) -> dict:
        _, members = self._members(self.root + ("/access" if self.project else "/members"))
        for member in members:
            member["you"] = member["principal_id"] == self.me
        return {"members": members}

    def person(self, user) -> dict:
        """The one account a person means, by account name or ID."""
        try:
            return {"principal_id": str(UUID(user)), "name": None, "workspace_role": "unknown"}
        except ValueError:
            pass
        found = self.call("GET", f"/v1/management/workspaces/{self.workspace}/people", params={"name": user})["people"]
        if not found:
            hint = ("This server finds people by account name, not email address. "
                    if "@" in user else "")
            raise ResolutionError(f"{self.connection} has no account named {user}. {hint}"
                                  f"On a self-hosted server, list accounts with: contitext server user list")
        if len(found) > 1:
            lines = [f"{self.connection} has {len(found)} accounts named {user}; use the account ID:"]
            lines += [f"  {p['principal_id']}  ({p['actor_kind']})" for p in found]
            raise ResolutionError("\n".join(lines))
        return found[0]

    # Changes.
    def _admit(self, person, user):
        """Make the person a workspace member, as the person explicitly allowed."""
        state = self.call("GET", f"/v1/management/workspaces/{self.workspace}/members", params={"limit": 1})
        return self.call("PUT", f"/v1/management/workspaces/{self.workspace}/members", body={
            "operation_id": str(uuid4()), "expected_membership_revision": state["membership_revision"],
            "principal_id": person["principal_id"], "role": "member"})

    def _not_member(self, user, person=None):
        """The named account is not in the workspace: show whose it is, so nobody shares with a namesake."""
        command, skip = [], False
        for a in sys.argv[1:]:
            if skip:
                skip = False
            elif a == "--account":
                skip = True
            elif a not in {"--json", "--add-member"} and not a.startswith("--account="):
                command.append(a)
        account = str((person or {}).get("principal_id") or "")[:8]
        where = (f", where {project_refs.short(self.project)} lives" if self.project else "")
        created = str((person or {}).get("created_at") or "")[:10]
        kind = "person" if (person or {}).get("actor_kind") == "human" else (person or {}).get("actor_kind", "account")
        about = f" The account named {user} is {account}… ({kind}" + (f", created {created}" if created else "") + ")."
        return ResolutionError(
            f"{user} is not in workspace {self.workspace}{where}.{about if account else ''} "
            f"Is it the person you mean?\n"
            f"  Yes, add them to the workspace" + (" and share in one step" if self.project else "") + ":\n"
            f"    {shlex.join(['contitext', *command, '--account', account or 'ID'])}\n"
            f"  No, someone new with the same name: their account needs a distinguishing name, such as their full "
            f"name; ask the server's operator to create it, then share with that name.")

    def add(self, user, role, *, add_member=False, account=None) -> dict:
        person = self.person(user)
        target = person["principal_id"]
        if account is not None:
            if len(account) < 8 or not str(target).startswith(account.lower()):
                raise ResolutionError(f"--account {account} is not the account named {user} "
                                      f"({str(target)[:8]}…); nothing changed")
            add_member = True
        if not self.project:
            if person.get("workspace_role") is None and not add_member:
                raise self._not_member(user, person)
            state = self.call("GET", self.root + "/members", params={"limit": 1})
            receipt = self.call("PUT", self.root + "/members", body={
                "operation_id": str(uuid4()), "expected_membership_revision": state["membership_revision"],
                "principal_id": target, "role": role})
            return {"user": person.get("name") or user, "role": role, "previous_role": receipt["previous_role"]}
        added = False
        if person["workspace_role"] is None:
            if not add_member:
                raise self._not_member(user, person)
            self._admit(person, user)
            added = True
        state = self._recipient(target, user, add_member)
        receipt = self.call("PUT", self.root + "/access", body={
            "operation_id": str(uuid4()), "expected_membership_revision": state["membership_revision"],
            "expected_access_revision": state["access_revision"], "principal_id": target,
            "expected_membership_generation": state["recipient"]["membership_generation"], "role": role})
        return {"user": person.get("name") or user, "role": role, "previous_role": receipt["previous_role"],
                "added_to_workspace": added}

    def _recipient(self, target, user, add_member):
        from contitext.lifecycle_cli import LifecycleCLIError
        try:
            return self.remote.request("GET", self.root + "/access", params={"recipient_id": target, "limit": 1},
                                       errors=ERRORS)
        except LifecycleCLIError as error:
            if "access changed" in str(error):  # 409: the recipient is not a workspace member.
                if add_member is None:
                    raise ResolutionError(f"{user} has no access to {project_refs.short(self.project)}") from None
                raise self._not_member(user) from None
            raise ResolutionError(str(error)) from None

    def remove(self, user) -> dict:
        person = self.person(user)
        target = person["principal_id"]
        if target == self.me:
            where = self.project and project_refs.short(self.project) or f"--workspace {self.workspace}"
            raise ResolutionError(f"to stop your own access, use: contitext share leave {where}")
        if not self.project:
            state = self.call("GET", self.root + "/members", params={"limit": 1})
            receipt = self.call("PUT", self.root + "/members", body={
                "operation_id": str(uuid4()), "expected_membership_revision": state["membership_revision"],
                "principal_id": target, "role": None})
        else:
            state = self._recipient(target, user, None)
            receipt = self.call("PUT", self.root + "/access", body={
                "operation_id": str(uuid4()), "expected_membership_revision": state["membership_revision"],
                "expected_access_revision": state["access_revision"], "principal_id": target,
                "expected_membership_generation": state["recipient"]["membership_generation"], "role": None})
        return {"user": person.get("name") or user, "role": None, "previous_role": receipt["previous_role"]}

    def leave(self, confirm, *, typed) -> dict:
        from contitext.lifecycle_cli import LifecycleCLIError, confirm_exact
        reference = self.project or self.workspace
        try:
            confirm_exact(reference, confirm, label="Leave", typed=typed)
        except LifecycleCLIError as error:
            raise ResolutionError(str(error)) from None
        state = self.call("GET", self.root + "/self")
        body = {"operation_id": str(uuid4()), "expected_membership_revision": state["membership_revision"]}
        if self.project:
            body["expected_access_revision"] = state["access_revision"]
        receipt = self.call("POST", self.root + "/leave", body=body)
        return {"left": True, "previous_role": receipt["previous_role"]}
