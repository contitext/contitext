"""The terminal client against a real server."""
import json
import re
import socket
import sys
import threading
import time

import pytest
import uvicorn

from contitext import cli
from contitext.api import INSTRUCTIONS, create_app
from contitext.client_cli import CHAT


@pytest.fixture
def server(factory, people):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = uvicorn.Config(create_app(factory, purge=False), host="127.0.0.1", port=port, log_level="warning")
    instance = uvicorn.Server(config)
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    while not instance.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    instance.should_exit = True
    thread.join(5)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTITEXT_HOME", str(tmp_path / "config"))
    return tmp_path


def run(capsys, *argv):
    code = cli.main(["--json", *argv])
    out = capsys.readouterr()
    assert code == 0, out.err
    return json.loads(out.out)


def test_terminal_flow(server, home, people, capsys, monkeypatch):
    monkeypatch.chdir(home)
    people.add("ann")
    (home / "ctx").write_text(people.tokens["ann"]["context"])
    (home / "mng").write_text(people.tokens["ann"]["manage"])
    # This server has no browser sign-in, so login says how to use a token instead.
    assert cli.main(["login", server]) == 1
    assert "--token-file" in capsys.readouterr().err
    signed = run(capsys, "login", server, "--as", "local", "--token-file", str(home / "ctx"))
    assert signed == {"signed_in": "local", "url": server, "user": "ann", "default": True}
    run(capsys, "create", "demo", "--name", "Demo")
    assert cli.main(["status"]) == 1 and "contitext use PROJECT" in capsys.readouterr().err
    assert run(capsys, "use", "demo")["project"] == "demo"
    run(capsys, "record", "decision", "Use", "Postgres")
    run(capsys, "checkpoint", "Schema", "done")
    run(capsys, "handoff", "Server", "works", "--next", "Write the client")
    assert run(capsys, "status")["latest_handoff"]["payload"]["next_action"] == "Write the client"
    assert run(capsys, "search", "postgres")[0]["kind"] == "decision"
    assert run(capsys, "search", "postgres", "--kind", "note", "--since", "2026-01-01") == []
    assert [e["kind"] for e in run(capsys, "log")["events"]] == ["handoff", "checkpoint", "decision"]
    run(capsys, "archive", "demo")
    assert run(capsys, "list") == []
    run(capsys, "unarchive", "demo")
    # The selection belongs to the folder: agents in it use the same project, other folders do not.
    assert run(capsys, "status")["full_name"] == "ann/demo"
    assert run(capsys, "status", "--project", "demo")["full_name"] == "ann/demo"
    other = home / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    assert cli.main(["status"]) == 1 and "no project selected in this folder" in capsys.readouterr().err
    monkeypatch.chdir(home)
    # Deleting needs full access, and says where to get it.
    assert cli.main(["delete", "demo"]) == 1
    assert "full access" in capsys.readouterr().err
    run(capsys, "login", server, "--as", "local", "--token-file", str(home / "mng"))
    assert run(capsys, "status")["full_name"] == "ann/demo"
    out = home / "demo.jsonl"
    run(capsys, "export", "demo", "-o", str(out))
    run(capsys, "delete", "demo")
    assert run(capsys, "list", "--trash")[0]["project"] == "demo"
    run(capsys, "restore", "demo")
    assert run(capsys, "import", str(out), "--as", "copy")["imported_events"] == 3
    token = run(capsys, "token", "create", "laptop", "--output", str(home / "laptop.token"))
    assert (home / "laptop.token").stat().st_mode & 0o777 == 0o600
    run(capsys, "token", "revoke", token["id"])
    assert cli.main(["list"]) == 0 and "demo" in capsys.readouterr().out
    # Signing out revokes this computer's token on the server.
    assert run(capsys, "logout") == {"signed_out": "local", "token_revoked": True}
    assert run(capsys, "connections") == []
    assert cli.main(["list"]) == 1 and "contitext login" in capsys.readouterr().err


def test_chat_and_terminal_have_the_same_commands():
    listed = re.findall(r"^- ([a-z]+)", INSTRUCTIONS, re.M)
    listed += re.findall(r"^- [a-z]+ [A-Z]+, ([a-z]+)", INSTRUCTIONS, re.M)
    assert sorted(set(listed) - {"help"}) == sorted(CHAT)
    commands = cli.parser()._subparsers._group_actions[0].choices
    assert set(CHAT) <= set(commands)


def test_terminal_output_is_readable():
    from contitext.cli import render
    decision = {"id": "1", "kind": "decision", "payload": {"text": "Use a light theme"}, "author": "Jessy",
                "agent": "codex", "created_at": "2026-12-09T15:29:23.620293+00:00", "imported": False}
    handoff = {"id": "2", "kind": "handoff", "author": "Jessy", "agent": "terminal",
               "created_at": "2026-12-09T15:50:24+00:00", "imported": False,
               "payload": {"summary": "Navigation sketch done", "next_action": "Confirm the search box",
                           "completed": [], "current": [], "blockers": []}}
    context = {"project": "proj", "full_name": "jessy/proj", "role": "owner", "state": "active", "events": 6,
               "latest_handoff": handoff, "since_handoff": [decision], "recent_decisions": [decision],
               "open_questions": [{**decision, "kind": "question"}]}
    text = render(context)
    assert text.startswith("jessy/proj (owner, active, 6 entries)")
    assert "Summary: Navigation sketch done" in text and "Next: Confirm the search box" in text
    assert "2026-12-09 15:29  decision    Use a light theme  (Jessy via codex)" in text
    assert "Open questions:" in text and "{" not in text
    assert render([{**decision, "replaced_by": "3"}]).endswith("[replaced]")
    assert render([decision, handoff]).splitlines()[1].endswith(
        "Navigation sketch done Next: Confirm the search box  (Jessy via terminal)")
    assert render(decision).startswith("Saved: 2026-12-09 15:29  decision")
