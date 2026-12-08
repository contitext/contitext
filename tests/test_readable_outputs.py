"""Messages and summaries found unclear while trying the 0.13 candidate against a real server."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from contitext import connections
from contitext.cli_output import render
from contitext.resolution import ResolutionError
from test_project_commands import INSTANCE, PRINCIPAL, enroll, registry, server  # noqa: F401 (fixtures)


def test_a_taken_connection_name_is_refused_before_the_server_is_contacted(registry, monkeypatch):
    async def contacted(*args, **kwargs):
        raise AssertionError("the server was contacted")
    monkeypatch.setattr(connections, "inspect_profile", contacted)
    with pytest.raises(ResolutionError, match="^a connection named hub already exists; choose another name, "
                                              "or see your connections: contitext connection list$"):
        asyncio.run(connections.enroll_transport(registry, "hub", {"url": "https://x.example/mcp"}, INSTANCE, PRINCIPAL))


def test_a_connection_added_before_0_13_shows_its_ssh_host_and_learns_its_account_name(tmp_path, monkeypatch):
    path = tmp_path / "config" / "connections.json"
    path.parent.mkdir(mode=0o700)
    old = {"command": "/usr/bin/ssh", "args": ["-T", "-o", "BatchMode=yes", "-i", "/k", "jessy@100.97.247.94"]}
    enroll(path, "personal", old, monkeypatch=monkeypatch)
    registry = connections.load_registry(path)
    del registry["connections"]["personal"]["account_name"]  # As 0.12 wrote it.
    connections._write(path, registry)
    listing = connections.list_connections(path)
    lines = render(SimpleNamespace(command="connection", connection_action="list"), listing)
    assert lines[1].split() == ["personal", "ssh", "jessy@100.97.247.94", PRINCIPAL[:8] + "…"]
    assert lines[-1] == "Account names appear after: contitext connection check"

    async def inspect(profile, timeout=5, **kwargs):
        return {"verified": True, "instance_id": INSTANCE, "principal_id": PRINCIPAL}

    async def details(profile, timeout, *, management=False):
        return {"name": "Jessy"}
    monkeypatch.setattr(connections, "inspect_profile", inspect)
    monkeypatch.setattr(connections, "account_details", details)
    assert asyncio.run(connections.check_connections(path))["connections"][0]["account_name"] == "Jessy"
    assert connections.list_connections(path)["connections"][0]["account_name"] == "Jessy"


def test_create_says_what_happened_and_what_to_type_next(registry, server, monkeypatch):
    from contitext import project_cli
    from contitext.session_client import ToolRejected
    from test_project_commands import run
    assert render(SimpleNamespace(command="project", action="create"),
                  {"project_id": "personal/notes", "display_name": "Notes", "role": "owner", "connection": "hub",
                   "selection_source": "default"}) == [
        "Created hub · notes (Notes) (default connection). You are its owner.", "Use it in a chat: contitext: use notes"]
    async def refused_call(profile, request):
        raise ToolRejected("the server refused: project ID is unavailable")
    monkeypatch.setattr(project_cli, "_project_call", refused_call)
    with pytest.raises(ResolutionError) as refused:
        run(registry, "create", "notes", "--name", "Other")
    assert str(refused.value) == ("hub already has a project named notes, or the name is reserved; nothing was changed. "
                                  "Choose another name, or look at it: contitext project show notes")


def test_export_and_verify_count_every_kind_in_a_few_lines():
    manifest = {"source": {"reference": "personal/notes", "instance_id": INSTANCE},
                "events": {"count": 3, "bytes": 3277, "kinds": {"note": 1, "decision": 1, "question": 1,
                                                               "checkpoint": 0, "handoff": 0},
                           "first_created_at": "2026-12-08T06:41:54+00:00", "last_created_at": "2026-12-08T06:41:57+00:00"}}
    exported = render(SimpleNamespace(command="project", action="export"),
                      {"connection": "hub", "packages": [{"path": "notes.ctxpkg", "verified": True, "manifest": manifest}]})
    assert exported[0] == "Exported hub · personal/notes to notes.ctxpkg"
    assert exported[1].startswith("  3 events (1 note, 1 decision, 1 question), 3.2 KiB, ")
    assert len(exported) == 3


def test_server_lists_are_tables_people_can_read():
    users = render(SimpleNamespace(command="server", server_action="user"),
                   {"users": [{"kind": "human", "user": "Test owner", "user_id": PRINCIPAL,
                               "workspaces": ["personal (owner)"]}]})
    assert users[0].split() == ["USER", "KIND", "WORKSPACES", "ID"]
    assert users[1].split() == ["Test", "owner", "human", "personal", "(owner)", PRINCIPAL]
    credentials = render(SimpleNamespace(command="server", server_action="credential"),
                         {"credentials": [{"credential_id": INSTANCE, "user": "Test owner", "purpose": "human_management",
                                           "name": None, "created_at": "2026-12-07T13:03:41+00:00",
                                           "expires_at": "2000-01-01T00:00:00+00:00", "revoked_at": None}]})
    assert credentials[0].split() == ["ID", "USER", "KIND", "LABEL", "CREATED", "EXPIRES", "STATE"]
    assert credentials[1].split()[2:4] == ["owner", "management"] and credentials[1].split()[-1] == "expired"
    assert credentials[-1] == "Revoke one with: contitext server credential revoke ID"


def test_account_deletion_uses_the_paired_management_connection(registry, server, monkeypatch, tmp_path):
    from contitext import lifecycle_cli
    used = []

    class Remote:
        def __init__(self, profile):
            used.append(profile["_contitext_management"])
            raise ResolutionError("stop here")
    monkeypatch.setattr(lifecycle_cli, "Remote", Remote)
    args = SimpleNamespace(command="account", action="delete", connection=None, connections_file=registry,
                           dry_run=True, resume_operation=None, lifecycle=True)
    with pytest.raises(ResolutionError, match="^Deleting your account needs management rights; hub is an agent"):
        lifecycle_cli.run(args)
    enroll(registry, "hub-admin", {"url": "http://127.0.0.1:18791/mcp", "ssh": "hub-2",
                                   "credential_file": str(tmp_path / "token.json")}, management=True, monkeypatch=monkeypatch)
    with pytest.raises(ResolutionError, match="stop here"):
        lifecycle_cli.run(args)
    assert used == [True]
