"""The terminal's management commands against a real server, as a person types them, read as a person reads them."""
import json
import sys
from datetime import datetime, timedelta, timezone

import pytest

from test_actors import actors  # noqa: F401 (fixture)
from test_management import identities


@pytest.fixture
def terminal(actors, tmp_path, monkeypatch, capsys):  # noqa: F811
    from contitext import cli
    from contitext.actors import COLLABORATION_OPERATIONS
    from contitext.credentials import issue
    from contitext.instance import instance_id
    from contitext.server_setup import AGENT_OPERATIONS
    from test_remote_mcp import running_server
    ids, factory, *_ = identities(actors)
    monkeypatch.setenv("CONTITEXT_HOME", str(tmp_path / "home"))
    registry = tmp_path / "home" / "config" / "connections.json"
    with running_server(factory) as url:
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


def test_a_server_refusal_is_reported_as_the_server_said_it(terminal):
    run = terminal
    run(*run.admin)
    code, _, err = run("account", "delete", "--dry-run")
    assert code == 2 and "the server refused: account deletion is unavailable" in err
    assert "not confirmed" not in err
