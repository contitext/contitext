"""The terminal's management commands against a real server, as a person types them, read as a person reads them."""
import json
import sys
from datetime import datetime, timedelta, timezone

import pytest

from test_actors import actors  # noqa: F401 (fixture)
from test_management import identities


@pytest.fixture
def runtime_factory(actors, migrated_database_url):  # noqa: F811
    """The server's sessions as a deployment's restricted runtime role, so missing grants fail here."""
    from uuid import uuid4
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from contitext.database_roles import grant_runtime_access, require_runtime_role
    from contitext.db import create_session_factory
    admin = create_engine(migrated_database_url)
    role = "walkthrough_runtime_" + uuid4().hex[:12]
    with admin.begin() as connection:
        connection.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD 'synthetic-test-only' "
                                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT"))
        grant_runtime_access(connection, role)
    runtime = create_engine(make_url(migrated_database_url).set(username=role, password="synthetic-test-only"))
    try:
        require_runtime_role(runtime)
        yield create_session_factory(runtime)
    finally:
        runtime.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP OWNED BY {role}"))
            connection.execute(text(f"DROP ROLE {role}"))
        admin.dispose()


@pytest.fixture
def terminal(actors, runtime_factory, tmp_path, monkeypatch, capsys):  # noqa: F811
    from contitext import cli
    from contitext.actors import COLLABORATION_OPERATIONS
    from contitext.credentials import issue
    from contitext.instance import instance_id
    from contitext.server_setup import AGENT_OPERATIONS
    from test_remote_mcp import running_server
    ids, factory, *_ = identities(actors)
    monkeypatch.setenv("CONTITEXT_HOME", str(tmp_path / "home"))
    registry = tmp_path / "home" / "config" / "connections.json"
    with running_server(runtime_factory) as url:
        expires = datetime.now(timezone.utc) + timedelta(hours=1)
        with factory.begin() as session:
            _, agent = issue(session, ids["human"], "Agent", expires_at=expires, workspace_ids={ids["workspace"]},
                             operations=AGENT_OPERATIONS, resource=url, authorization_policy="collaboration-v1")
            _, admin = issue(session, ids["human"], "Management", expires_at=expires, workspace_ids={ids["workspace"]},
                             operations=sorted(COLLABORATION_OPERATIONS), resource=url,
                             authorization_policy="collaboration-v1", purpose="human_management")
        pins = ["--expect-instance", str(instance_id(factory)), "--expect-principal", str(ids["human"])]
        for name, token in (("agent", agent), ("admin", admin)):
            (tmp_path / f"{name}.json").write_text(json.dumps({"token": token}))
            (tmp_path / f"{name}.json").chmod(0o600)

        def run(*argv):
            """(exit code, stdout, stderr) of one command."""
            code = 0
            try:
                cli.main(["--connections-file", str(registry), *argv])
            except SystemExit as exit:
                code = exit.code if isinstance(exit.code, int) else 1
            captured = capsys.readouterr()
            return code, captured.out, captured.err

        assert run("connection", "add", "hub", "--url", url, "--credential-file", str(tmp_path / "agent.json"), *pins)[0] == 0
        run.factory, run.ids = factory, ids
        run.admin = ["connection", "add", "hub-admin", "--url", url, "--credential-file", str(tmp_path / "admin.json"),
                     "--management", *pins]
        yield run


def test_management_commands_work_and_explain_themselves(terminal, tmp_path):
    run = terminal
    assert run("project", "create", "demo", "--name", "Demo")[1].startswith("Created hub · demo (Demo).")
    assert run("context", "record", "demo", "decision", "Ship on Fridays")[0] == 0
    code, _, err = run("project", "copy", "demo", "--to", "hub", "--as", "demo-copy")
    assert code == 2 and "Copying needs management rights; hub is an agent connection" in err

    code, out, _ = run(*run.admin)
    assert code == 0 and out.startswith("Added management connection hub-admin")
    code, out, _ = run("project", "copy", "demo", "--to", "hub", "--as", "demo-copy")
    assert (code, out.splitlines()[0]) == (0, "Copied hub · team/demo to hub · team/demo-copy (1 event). "
                                              "The original is unchanged.")
    assert "Ship on Fridays" in run("context", "log", "demo-copy")[1]

    assert run("project", "rename", "demo", "Demo 2")[1].startswith("Renamed hub · demo: Demo → Demo 2")
    out = run("project", "archive", "demo", "--dry-run")[1]
    assert out.startswith("Would archive hub · demo") and "Nothing changed." in out
    assert run("project", "archive", "demo", "--confirm", "demo")[1].startswith("Archived hub · demo.")
    assert "1 archived project not shown" in run("project", "list")[1]
    code, _, err = run("context", "record", "demo", "note", "after archive")
    assert code == 2 and "demo is archived and read-only; nothing was recorded" in err
    assert run("project", "unarchive", "demo", "--confirm", "demo")[1].startswith("Unarchived hub · demo.")

    assert run("project", "delete", "demo-copy", "--confirm", "demo-copy")[1].startswith("Moved hub · demo-copy to the trash.")
    assert "demo-copy" in run("project", "trash")[1]
    assert run("project", "restore", "demo-copy", "--confirm", "demo-copy")[1].startswith("Restored hub · demo-copy")
    code, _, err = run("project", "purge", "demo-copy", "--confirm", "demo-copy", "--purge-confirm", "demo-copy")
    assert code == 2 and "demo-copy is not in the trash" in err
    run("project", "delete", "demo-copy", "--confirm", "demo-copy")
    out = run("project", "purge", "demo-copy", "--confirm", "demo-copy", "--purge-confirm", "demo-copy")[1]
    assert out.startswith("Permanently deleted hub · demo-copy.")
    assert run("project", "trash")[1].startswith("The trash is empty.")
    assert "1 person" in run("share", "list", "demo")[1]
    assert run("share", "add", "demo", "reader", "--role", "writer")[0] == 0
    assert "reader" in run("share", "list", "demo")[1]
    assert run("share", "remove", "demo", "reader")[0] == 0


def test_a_server_refusal_is_reported_as_the_server_said_it(terminal):
    run = terminal
    run(*run.admin)
    code, _, err = run("account", "delete", "--dry-run")
    assert code == 2 and "the server refused: account deletion is unavailable" in err
    assert "not confirmed" not in err


def test_a_workspace_from_before_sharing_is_switched_on_the_server_and_connections_keep_working(terminal):
    from argparse import Namespace
    from contitext.cli_output import workspace_upgrade
    from contitext.models import Credential, Workspace
    from contitext.server_cli import ServerError, upgrade_workspaces
    from sqlalchemy import select
    run = terminal
    with run.factory.begin() as session:  # As a pre-0.13 server left it.
        session.get(Workspace, run.ids["workspace"]).authorization_policy = "legacy-v1"
        for credential in session.scalars(select(Credential).where(Credential.principal_id == run.ids["human"],
                                                                    Credential.purpose == "context")):
            credential.authorization_policy, credential.classification_revision = "legacy-v1", None
    run(*run.admin)
    code, _, err = run("project", "rename", "project", "Renamed")
    assert code == 2 and "run: contitext server workspace upgrade" in err

    preview = upgrade_workspaces(run.factory, Namespace(workspace="team", confirm=None))
    lines = workspace_upgrade(preview)
    assert lines[0].startswith("Would switch workspace team to collaboration permissions")
    assert "  keeps working: human · Agent" in lines
    assert lines[-1] == "Nothing changed. To switch: contitext server workspace upgrade team --confirm team"
    with pytest.raises(ServerError, match="nothing changed"):
        upgrade_workspaces(run.factory, Namespace(workspace="team", confirm="all"))
    assert run("project", "rename", "project", "Renamed")[0] == 2

    done = upgrade_workspaces(run.factory, Namespace(workspace="team", confirm="team"))
    assert workspace_upgrade(done)[0].startswith("Switched workspace team")
    assert run("project", "rename", "project", "Renamed")[1].startswith("Renamed hub · project")
    assert run("context", "record", "project", "note", "still connected")[0] == 0
    again = workspace_upgrade(upgrade_workspaces(run.factory, Namespace(workspace="team", confirm=None)))
    assert again == ["Workspace team already uses collaboration permissions."]


def test_sharing_with_another_person_is_what_they_see(terminal, tmp_path):
    from datetime import datetime, timedelta, timezone
    from contitext.credentials import issue
    from contitext.instance import instance_id
    from contitext.server_setup import AGENT_OPERATIONS
    run = terminal
    run(*run.admin)
    url = next(a for a in run.admin if a.startswith("http"))
    with run.factory.begin() as session:
        _, token = issue(session, run.ids["reader"], "Agent", workspace_ids={run.ids["workspace"]},
                         expires_at=datetime.now(timezone.utc) + timedelta(hours=1), operations=AGENT_OPERATIONS,
                         resource=url, authorization_policy="collaboration-v1")
    (tmp_path / "reader.json").write_text(json.dumps({"token": token}))
    (tmp_path / "reader.json").chmod(0o600)
    assert run("project", "create", "notes", "--name", "Notes")[0] == 0
    assert run("context", "record", "notes", "decision", "Ship on Fridays")[0] == 0
    code, out, err = run("connection", "add", "guest", "--url", url, "--credential-file", str(tmp_path / "reader.json"),
                         "--expect-instance", str(instance_id(run.factory)), "--expect-principal", str(run.ids["reader"]))
    assert code == 0, err
    assert run("connection", "default", "hub")[0] == 0
    assert "notes" not in run("project", "list", "--connection", "guest")[1]
    assert run("share", "add", "notes", "reader", "--role", "reader")[1].startswith("Shared hub · notes with reader as reader.")
    assert "notes    Notes    active  reader" in run("project", "list", "--connection", "guest")[1]
    assert "Ship on Fridays" in run("context", "log", "notes", "--connection", "guest")[1]
    code, _, err = run("context", "record", "notes", "note", "from the guest", "--connection", "guest")
    assert code == 2 and "you can read notes on guest but not write to it; nothing was recorded" in err
    assert "(was reader)" in run("share", "add", "notes", "reader", "--role", "writer")[1]
    assert run("context", "record", "notes", "note", "from the guest", "--connection", "guest")[0] == 0
    log = run("context", "log", "notes")[1]
    assert [line.split()[3] for line in log.splitlines()[3:5]] == ["reader", "human"]  # BY: who wrote it.
    assert "from the guest" in log
    assert run("share", "remove", "notes", "reader")[1].startswith("Removed reader from hub · notes")
    code, _, err = run("context", "log", "notes", "--connection", "guest")
    assert code == 2 and "guest has no project named notes" in err
    out = run("connection", "remove", "guest", "--dry-run")[1]
    assert out.splitlines()[:2] == ["Would remove the connection guest from this computer.",
                                    "  · Its credential is revoked on the server (unless another connection here "
                                    "uses it), so it stops working on every machine that uses it."]
    assert out.splitlines()[-1] == "Nothing changed. To remove: contitext connection remove guest --confirm guest"
    out = run("connection", "remove", "guest", "--confirm", "guest")[1]
    assert out.splitlines()[0] == ("Removed the connection guest from this computer. Its credential is revoked on "
                                   "the server, so it stops working everywhere it was used. Projects and data on "
                                   "the server were not touched.")
    assert "it no longer works" in out and "External credential file retained" not in out
