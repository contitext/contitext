"""`contitext context show|log|search|record`; servers are stand-ins."""
from __future__ import annotations

import json

import httpx
import pytest

from contitext import cli, connections, context_cli, project_cli
from contitext.cli_output import render
from contitext.resolution import ResolutionError
from test_project_commands import INSTANCE, PRINCIPAL, PROJECTS, enroll


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "config" / "connections.json"
    path.parent.mkdir(mode=0o700)
    (tmp_path / "token.json").write_text('{"token": "ctx_test_only"}')
    (tmp_path / "token.json").chmod(0o600)
    enroll(path, "hub", {"url": "https://hub.example.com/mcp", "credential_file": str(tmp_path / "token.json")},
           monkeypatch=monkeypatch)

    async def projects(profile, *, archived=False):
        return PROJECTS
    monkeypatch.setattr(project_cli, "_projects", projects)
    return path


def parse(registry, *argv):
    return cli.build_parser().parse_args(["--connections-file", str(registry), "context", *argv])


def run(registry, *argv):
    return context_cli.run(parse(registry, *argv))


EVENT = {"event_id": "e1", "event_kind": "decision", "agent_id": "claude-code", "created_at": "2026-12-07T14:01:00+00:00",
         "payload": {"text": "Ship 0.13 after the hub-2 trial"}}


def test_show_reads_the_context_of_the_short_named_project(registry, monkeypatch):
    calls = []

    async def tool(profile, name, arguments):
        calls.append((name, arguments))
        return {"overview": {"project_id": "personal/notes", "display_name": "Notes", "status": "active"},
                "status": None, "unresolved_questions": [], "recent_decisions": [EVENT],
                "latest_handoff": {**EVENT, "event_kind": "handoff", "payload": {
                    "summary": "Finished C3", "next_action": "Start C4", "completed": [], "current": [],
                    "blockers": ["Waiting for hub-2"]}}}
    monkeypatch.setattr(context_cli, "_tool", tool)
    result = run(registry, "show", "notes")
    assert calls == [("context_get", {"project_id": "personal/notes"})]
    lines = render(parse(registry, "show", "notes"), result)
    assert lines[0] == "hub · notes" and lines[1] == "Notes · active"
    assert any(line.startswith("Latest handoff") and "by claude-code" in line for line in lines)
    assert "  Summary  Finished C3" in lines and "  Next     Start C4" in lines and "  Blockers Waiting for hub-2" in lines
    assert "Recent decisions (1)" in lines and lines[-1] == "Timeline: contitext context log notes --connection hub"


def test_search_passes_the_query_and_limit(registry, monkeypatch):
    seen = {}

    async def tool(profile, name, arguments):
        seen.update(name=name, **arguments)
        return {"query": "hub-2", "results": [{"event": EVENT, "rank": 0.5}], "total_count": 1, "next_cursor": None}
    monkeypatch.setattr(context_cli, "_tool", tool)
    result = run(registry, "search", "notes", "hub-2", "--limit", "5")
    assert seen == {"name": "context_search", "project_id": "personal/notes", "query": "hub-2", "limit": 5}
    lines = render(parse(registry, "search", "notes", "hub-2"), result)
    assert lines[0] == 'hub · notes — 1 result for "hub-2"'
    assert lines[2].split() == ["WHEN", "KIND", "BY", "TEXT"] and "Ship 0.13 after the hub-2 trial" in lines[3]


def test_record_binds_a_terminal_scope_and_writes_text(registry, monkeypatch):
    sent = {}

    async def write(profile, binding, arguments):
        sent.update(binding=binding, arguments=arguments)
        return {**EVENT, "payload": arguments["payload"]}
    monkeypatch.setattr(context_cli, "_write", write)
    result = run(registry, "record", "notes", "decision", "Ship 0.13 after the hub-2 trial")
    assert sent["binding"] == {"project_id": "personal/notes", "scope_id": "terminal:personal/notes", "session_id": "terminal"}
    arguments = sent["arguments"]
    assert arguments["event_kind"] == "decision" and arguments["payload"] == {"text": "Ship 0.13 after the hub-2 trial"}
    assert arguments["agent_id"] == "contitext-cli" and arguments["idempotency_key"].startswith("contitext-cli:")
    assert arguments["source_id"] == arguments["idempotency_key"]
    assert render(parse(registry, "record", "notes", "decision", "x"), result)[0] == \
        "Recorded decision in hub · notes."
    with pytest.raises(SystemExit):
        parse(registry, "record", "notes", "checkpoint", "x")  # Checkpoints and handoffs belong to agents.
    with pytest.raises(ResolutionError, match="write some text"):
        run(registry, "record", "notes", "note", "   ")


def test_unconfirmed_record_prints_a_retry_with_the_same_key(registry, monkeypatch):
    async def write(profile, binding, arguments):
        raise OSError("connection reset")
    monkeypatch.setattr(context_cli, "_write", write)
    monkeypatch.setattr("sys.argv", ["contitext", "context", "record", "notes", "note", "hello world"])
    with pytest.raises(ResolutionError) as error:
        run(registry, "record", "notes", "note", "hello world")
    message = str(error.value)
    assert "may or may not be saved" in message
    assert "contitext context record notes note 'hello world' --idempotency-key contitext-cli:" in message
    key = message.rsplit("--idempotency-key ", 1)[1]
    sent = {}

    async def retry(profile, binding, arguments):
        sent.update(arguments)
        return EVENT
    monkeypatch.setattr(context_cli, "_write", retry)
    run(registry, "record", "notes", "note", "hello world", "--idempotency-key", key)
    assert sent["idempotency_key"] == key


def fake_server(monkeypatch, handler):
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


PINS = {"x-contitext-instance": INSTANCE, "x-contitext-principal": PRINCIPAL}


def test_log_reads_the_timeline_with_identity_pins(registry, monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"events": [EVENT], "next_cursor": "c2"}, headers=PINS)
    fake_server(monkeypatch, handler)
    result = run(registry, "log", "notes", "--limit", "1", "--kind", "decision")
    sent = requests[0]
    assert sent.url.path == "/v1/projects/personal/notes/events"
    assert sent.url.params.get_list("kind") == ["decision"] and sent.url.params["limit"] == "1"
    assert sent.headers["x-contitext-instance"] == INSTANCE and sent.headers["authorization"] == "Bearer ctx_test_only"
    lines = render(parse(registry, "log", "notes"), result)
    assert lines[0] == "hub · notes — newest first"
    assert lines[2].split() == ["WHEN", "KIND", "BY", "TEXT"] and "decision" in lines[3]
    assert lines[-1] == "Older entries: contitext context log notes --connection hub --limit 1 --cursor c2"


def test_log_refuses_a_server_that_answers_as_someone_else(registry, monkeypatch):
    fake_server(monkeypatch, lambda request: httpx.Response(
        200, json={"events": [EVENT], "next_cursor": None},
        headers={**PINS, "x-contitext-instance": "99999999-9999-4999-8999-999999999999"}))
    with pytest.raises(ResolutionError, match="identity did not match"):
        run(registry, "log", "notes")


@pytest.mark.parametrize("status,body", [(405, {"detail": "Method Not Allowed"}), (404, {"detail": "Not Found"})])
def test_log_on_an_older_server_says_what_still_works(registry, monkeypatch, status, body):
    fake_server(monkeypatch, lambda request: httpx.Response(status, json=body))
    with pytest.raises(ResolutionError, match="needs Contitext 0.13 or later.*context show"):
        run(registry, "log", "notes")


def test_empty_results_say_so(registry):
    args = parse(registry, "log", "notes")
    assert render(args, {"connection": "hub", "project": "notes", "events": [], "next_cursor": None})[-1] == \
        "Nothing recorded yet."
    args = parse(registry, "search", "notes", "x")
    assert render(args, {"connection": "hub", "project": "notes", "query": "x", "results": [], "total_count": 0})[-1] == \
        'Nothing matches "x".'


def test_help_lists_the_four_actions(capsys):
    with pytest.raises(SystemExit):
        cli.main(["context", "--help"])
    listed = capsys.readouterr().out
    for action in ("show", "log", "search", "record"):
        assert f"    {action} " in listed


def test_json_output_keeps_the_server_document(registry, monkeypatch, capsys):
    async def tool(profile, name, arguments):
        return {"query": "q", "results": [], "total_count": 0, "next_cursor": None}
    monkeypatch.setattr(context_cli, "_tool", tool)
    cli.main(["--connections-file", str(registry), "--json", "context", "search", "notes", "q"])
    document = json.loads(capsys.readouterr().out)
    assert document["project_id"] == "personal/notes" and document["total_count"] == 0


def test_record_then_show_and_search_against_a_real_stdio_server(migrated_database_url, monkeypatch, tmp_path):
    """The terminal scope binding and record work on a real server, twice, without duplicates."""
    import asyncio
    import sys
    from pathlib import Path
    from types import SimpleNamespace
    from uuid import uuid4

    from sqlalchemy import create_engine

    import contitext
    from contitext.db import create_session_factory
    from contitext.instance import instance_id
    from stdio_server import stdio_server
    monkeypatch.setenv("DATABASE_URL", migrated_database_url)
    server = stdio_server(tmp_path / "server.env", project="notes")
    engine = create_engine(migrated_database_url)
    try:
        launcher = tmp_path / "candidate.py"
        launcher.write_text("import sys\nsys.path.insert(0," + repr(str(Path(contitext.__file__).parents[1])) + ")\n"
                            "from contitext.cli import main\nmain()\n")
        profile = {"command": sys.executable, "args": [str(launcher), "--env-file", str(server["configuration"]), "mcp"],
                   "_contitext": {"connection_id": str(uuid4()),
                                  "instance_id": str(instance_id(create_session_factory(engine))),
                                  "principal_id": server["principal_id"]}}
        project = server["project_reference"]
        args = SimpleNamespace(kind="decision", text="Ship after the trial", idempotency_key="contitext-cli:fixed")
        first = context_cli.record(profile, project, args)
        again = context_cli.record(profile, project, args)
        assert first["event_id"] == again["event_id"] and first["scope_id"] == f"terminal:{project}"
        context = asyncio.run(context_cli._tool(profile, "context_get", {"project_id": project}))
        assert [e["payload"]["text"] for e in context["recent_decisions"]] == ["Ship after the trial"]
        found = asyncio.run(context_cli._tool(profile, "context_search", {"project_id": project, "query": "trial"}))
        assert found["total_count"] == 1
    finally:
        engine.dispose()
