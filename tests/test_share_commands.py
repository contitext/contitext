"""`contitext share …` by account name; the management server is a stand-in."""
from __future__ import annotations

import pytest

from contitext import cli, project_cli, share_cli
from contitext.cli_output import render
from contitext.lifecycle_cli import LifecycleCLIError
from contitext.resolution import ResolutionError
from test_project_commands import PRINCIPAL, PROJECTS, enroll

ALICE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
GEN = "99999999-9999-4999-8999-999999999999"


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "config" / "connections.json"
    path.parent.mkdir(mode=0o700)
    (tmp_path / "token.json").write_text('{"token": "ctx_test_only"}')
    (tmp_path / "token.json").chmod(0o600)
    transport = {"url": "https://hub.example.com/mcp", "credential_file": str(tmp_path / "token.json")}
    enroll(path, "hub", transport, monkeypatch=monkeypatch)
    enroll(path, "hub-admin", transport, management=True, monkeypatch=monkeypatch)

    async def projects(profile, *, archived=False):
        return PROJECTS
    monkeypatch.setattr(project_cli, "_projects", projects)
    from contitext import connections
    connections.select_default(path, "hub")
    return path


class Server:
    """Answers the management routes share uses; records every request."""

    def __init__(self, *, people=None, member=True):
        self.sent = []
        self.people = [{"principal_id": ALICE, "name": "alice", "actor_kind": "human",
                        "workspace_role": "member" if member else None}] if people is None else people
        self.member = member
        self.acl = {}

    def request(self, method, path, *, params=None, body=None, errors=None):
        self.sent.append((method, path, params, body))
        if path.endswith("/people"):
            return {"workspace_id": "w", "people": [p for p in self.people if p["name"] == params["name"]]}
        state = {"workspace_id": "w", "project_id": "p", "membership_revision": "m1", "access_revision": "a1",
                 "members": [{"principal_id": PRINCIPAL, "name": "jessy", "role": "owner", "actor_kind": "human",
                              "membership_generation": GEN}], "next_cursor": None}
        if method == "GET" and path.endswith("/access") and params and "recipient_id" in params:
            if not self.member:
                raise LifecycleCLIError(errors["management_revision_or_operation_conflict"])
            return {**state, "recipient": {"principal_id": params["recipient_id"], "membership_generation": GEN}}
        if method == "GET":
            return state
        if path.endswith("/members") and method == "PUT":
            self.member = True
        previous = self.acl.get(body.get("principal_id", PRINCIPAL), "owner" if path.endswith("/leave") else None)
        if path.endswith("/access"):
            self.acl[body["principal_id"]] = body["role"]
        return {"operation_id": body["operation_id"], "previous_role": previous, "applied_role": body.get("role")}


@pytest.fixture
def server(monkeypatch):
    fake = Server()
    monkeypatch.setattr("contitext.lifecycle_cli.Remote.request", lambda self, *a, **k: fake.request(*a, **k))
    return fake


def parse(registry, *argv):
    return cli.build_parser().parse_args(["--connections-file", str(registry), "share", *argv])


def run(registry, *argv):
    return share_cli.run(parse(registry, *argv))


def test_add_looks_up_the_name_and_applies_the_fresh_revisions(registry, server):
    result = run(registry, "add", "notes", "alice", "--role", "writer")
    assert [(m, p) for m, p, _, _ in server.sent] == [
        ("GET", "/v1/management/workspaces/personal/people"),
        ("GET", "/v1/management/projects/personal/notes/access"),
        ("PUT", "/v1/management/projects/personal/notes/access")]
    body = server.sent[-1][3]
    assert body["principal_id"] == ALICE and body["role"] == "writer"
    assert (body["expected_membership_revision"], body["expected_access_revision"],
            body["expected_membership_generation"]) == ("m1", "a1", GEN)
    assert result["notice"] == "Using hub-admin, the management connection for hub"
    lines = render(parse(registry, "add", "notes", "alice", "--role", "writer"), result)
    assert lines[0] == "Shared hub · notes with alice as writer."


def test_someone_outside_the_workspace_needs_an_explicit_add_member(registry, server, monkeypatch):
    server.people[0]["workspace_role"] = None
    server.member = False
    monkeypatch.setattr("sys.argv", ["contitext", "share", "add", "notes", "alice", "--role", "reader"])
    with pytest.raises(ResolutionError) as error:
        run(registry, "add", "notes", "alice", "--role", "reader")
    message = str(error.value)
    assert "alice is not in workspace personal, where notes lives. The account named alice is aaaaaaaa… (person" in message
    assert "Is it the person you mean?" in message and "someone new with the same name" in message
    assert "contitext share add notes alice --role reader --account aaaaaaaa" in message
    assert not [s for s in server.sent if s[0] != "GET"]
    with pytest.raises(ResolutionError, match="--account bbbbbbbb is not the account named alice"):
        run(registry, "add", "notes", "alice", "--role", "reader", "--account", "bbbbbbbb")
    assert not [s for s in server.sent if s[0] != "GET"]
    result = run(registry, "add", "notes", "alice", "--role", "reader", "--account", "aaaaaaaa")
    puts = [(p, b["role"]) for m, p, _, b in server.sent if m == "PUT"]
    assert puts == [("/v1/management/workspaces/personal/members", "member"),
                    ("/v1/management/projects/personal/notes/access", "reader")]
    assert render(parse(registry, "add", "notes", "alice", "--role", "reader"), result)[0] == \
        "Added alice to workspace personal."


def test_unknown_and_ambiguous_names_say_what_to_type(registry, server):
    with pytest.raises(ResolutionError, match="hub has no account named bob@example.com. This server finds people "
                                              "by account name, not email"):
        run(registry, "add", "notes", "bob@example.com", "--role", "reader")
    server.people = [{"principal_id": ALICE, "name": "alice", "actor_kind": "human", "workspace_role": "member"},
                     {"principal_id": GEN, "name": "alice", "actor_kind": "agent", "workspace_role": None}]
    with pytest.raises(ResolutionError) as error:
        run(registry, "add", "notes", "alice", "--role", "reader")
    assert "hub has 2 accounts named alice; use the account ID" in str(error.value) and GEN in str(error.value)
    run(registry, "add", "notes", ALICE, "--role", "reader")  # An ID needs no lookup.
    assert server.sent[-1][3]["principal_id"] == ALICE


def test_remove_and_its_edge_cases(registry, server):
    result = run(registry, "remove", "notes", "alice")
    assert server.sent[-1][3]["role"] is None
    assert render(parse(registry, "remove", "notes", "alice"), result)[0] == \
        "alice had no access to hub · notes; nothing changed."
    server.acl[ALICE] = "writer"
    result = run(registry, "remove", "notes", "alice")
    assert render(parse(registry, "remove", "notes", "alice"), result)[0] == \
        "Removed alice from hub · notes (was writer)."
    server.people.append({"principal_id": PRINCIPAL, "name": "jessy", "actor_kind": "human", "workspace_role": "owner"})
    with pytest.raises(ResolutionError, match="use: contitext share leave notes"):
        run(registry, "remove", "notes", "jessy")
    server.member = False
    with pytest.raises(ResolutionError, match="alice has no access to notes"):
        run(registry, "remove", "notes", "alice")


def test_leave_asks_for_the_name_then_leaves(registry, server):
    with pytest.raises(ResolutionError, match="add: --confirm notes"):
        run(registry, "leave", "notes")
    assert not server.sent
    result = run(registry, "leave", "notes", "--confirm", "notes")
    assert [(m, p) for m, p, _, _ in server.sent] == [
        ("GET", "/v1/management/projects/personal/notes/self"),
        ("POST", "/v1/management/projects/personal/notes/leave")]
    assert set(server.sent[-1][3]) == {"operation_id", "expected_membership_revision", "expected_access_revision"}
    assert render(parse(registry, "leave", "notes"), result)[0] == "You left hub · notes (was owner)."


def test_list_shows_names_and_marks_you(registry, server):
    result = run(registry, "list", "notes")
    lines = render(parse(registry, "list", "notes"), result)
    assert lines[0] == "hub · notes — who has access"
    assert lines[2].split() == ["USER", "ROLE", "KIND"] and lines[3].split() == ["jessy", "(you)", "owner", "human"]


def test_workspace_members_use_the_same_commands(registry, server):
    result = run(registry, "add", "--workspace", "team", "alice", "--role", "member")
    assert server.sent[-1][1] == "/v1/management/workspaces/team/members" and server.sent[-1][3]["role"] == "member"
    assert render(parse(registry, "add", "--workspace", "team", "alice", "--role", "member"), result)[0] == \
        "alice is now member of workspace team on hub."
    with pytest.raises(ResolutionError, match="--role must be member or owner with --workspace"):
        run(registry, "add", "--workspace", "team", "alice", "--role", "writer")
    with pytest.raises(ResolutionError, match="usage: contitext share add PROJECT USER"):
        run(registry, "add", "notes", "--role", "writer")
    lines = render(parse(registry, "list", "--workspace", "team"), run(registry, "list", "--workspace", "team"))
    assert lines[0] == "workspace team on hub — who has access"


def test_without_a_management_connection_explains_how_to_add_one(registry, server, tmp_path):
    from contitext import connections
    connections.manage(parse_connection(registry, "remove", "hub-admin", "--confirm", "hub-admin"))
    with pytest.raises(ResolutionError, match="Sharing needs management rights; hub is an agent connection"):
        run(registry, "list", "notes")


def parse_connection(registry, *argv):
    return cli.build_parser().parse_args(["--connections-file", str(registry), "connection", *argv])


def test_old_sharing_command_is_hidden_and_points_to_share(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    listed = capsys.readouterr().out
    assert "    share " in listed and "sharing" not in listed
    with pytest.raises(SystemExit):
        cli.main(["sharing", "project", "list", "a/b", "--connection", "nope"])
    assert "`contitext sharing` is now `contitext share`" in capsys.readouterr().err
