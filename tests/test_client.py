"""The terminal client, agent installation, the MCP proxy and the hook, against a real server."""
import asyncio
import io
import json
import socket
import sys
import threading
import time

import pytest
import uvicorn

from contitext import agents, cli
from contitext.api import create_app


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


def test_terminal_flow(server, home, people, capsys):
    people.add("ann")
    (home / "ctx").write_text(people.tokens["ann"]["context"])
    (home / "mng").write_text(people.tokens["ann"]["manage"])
    added = run(capsys, "connection", "add", "local", "--url", server, "--token-file", str(home / "ctx"))
    assert added == {"added": "local", "url": server, "user": "ann", "default": True}
    run(capsys, "project", "create", "demo", "--name", "Demo")
    run(capsys, "context", "record", "demo", "decision", "Use", "Postgres")
    run(capsys, "context", "handoff", "demo", "--summary", "S", "--next", "N")
    assert run(capsys, "context", "show", "demo")["latest_handoff"]["payload"]["next_action"] == "N"
    assert run(capsys, "context", "search", "demo", "postgres")[0]["kind"] == "decision"
    # Deleting needs the manage token, and says how to add it.
    assert cli.main(["project", "delete", "demo"]) == 1
    assert "manage token" in capsys.readouterr().err
    run(capsys, "connection", "add", "local", "--manage-token-file", str(home / "mng"))
    out = home / "demo.jsonl"
    run(capsys, "project", "export", "demo", "-o", str(out))
    run(capsys, "project", "delete", "demo")
    assert run(capsys, "project", "list", "--trash")[0]["project"] == "demo"
    run(capsys, "project", "restore", "demo")
    assert run(capsys, "project", "import", str(out), "--as", "copy")["imported_events"] == 2
    token = run(capsys, "token", "create", "laptop", "--output", str(home / "laptop.token"))
    assert (home / "laptop.token").stat().st_mode & 0o777 == 0o600
    run(capsys, "token", "revoke", token["id"])
    assert run(capsys, "connection", "check")[0]["ok"]
    assert cli.main(["project", "list"]) == 0 and "demo" in capsys.readouterr().out


def _fake_agents(home):
    (home / ".claude").mkdir()
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"},
        "contitext-contitext-cloud": {"command": "/old"}}, "keep": 1}))
    (home / ".claude/CLAUDE.md").write_text("# Mine\n\n<!-- BEGIN CONTITEXT MANAGED BLOCK -->\nOLD-PROTOCOL\n"
                                            "<!-- END CONTITEXT MANAGED BLOCK -->\n\nMore of mine\n")
    (home / ".claude/settings.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "/old/python -m contitext.hooks --client claude"}]}],
        "SessionStart": [{"hooks": [{"type": "command", "command": "other-tool"}]}]}, "theme": "dark"}))
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text('model = "x"\n\n[mcp_servers.contitext-personal]\n"command" = "/old"\n'
                                             '"args" = []\n\n[mcp_servers.other]\ncommand = "y"\n')
    (home / ".hermes").mkdir()
    (home / ".hermes/config.yaml").write_text('model: x\nmcp_servers: {"contitext-cloud": {"command": "/old"}, '
                                              '"gh": {"command": "gh"}}\nplugins: []\n')
    (home / ".openclaw").mkdir()
    (home / ".openclaw/openclaw.json").write_text(json.dumps({"mcp": {"servers": {}}}))


def test_agents_install_status_remove(server, home, people, capsys):
    people.add("ann")
    (home / "ctx").write_text(people.tokens["ann"]["context"])
    run(capsys, "connection", "add", "cloud", "--url", server, "--token-file", str(home / "ctx"))
    run(capsys, "connection", "add", "home", "--url", server, "--token-file", str(home / "ctx"))
    _fake_agents(home)
    assert {r["agent"]: r["state"] for r in agents.status(home)} == {
        "claude": "needs install", "codex": "needs install", "hermes": "needs install", "openclaw": "needs install"}
    results = agents.install(home)
    assert all("error" not in r for r in results), results
    assert {r["agent"]: r["state"] for r in agents.status(home)} == {
        "claude": "ok", "codex": "ok", "hermes": "ok", "openclaw": "ok"}
    claude = json.loads((home / ".claude.json").read_text())
    assert sorted(claude["mcpServers"]) == ["contitext", "contitext-home", "other"] and claude["keep"] == 1
    assert claude["mcpServers"]["contitext"]["args"][-1] == "cloud"
    md = (home / ".claude/CLAUDE.md").read_text()
    assert md.count("BEGIN CONTITEXT") == 1 and "OLD-PROTOCOL" not in md and "# Mine" in md and "More of mine" in md
    settings = json.loads((home / ".claude/settings.json").read_text())
    assert "Stop" not in settings["hooks"] and settings["theme"] == "dark"
    assert [h["command"] for g in settings["hooks"]["SessionStart"] for h in g["hooks"]][0] == "other-tool"
    codex = (home / ".codex/config.toml").read_text()
    assert "contitext-personal" not in codex and "[mcp_servers.other]" in codex and "[mcp_servers.contitext]" in codex
    assert 'default_tools_approval_mode = "approve"' in codex
    assert settings["permissions"]["allow"] == ["mcp__contitext", "mcp__contitext-home"]
    hermes = (home / ".hermes/config.yaml").read_text()
    assert '"gh"' in hermes and "contitext-cloud" not in hermes and "plugins: []" in hermes
    assert (home / ".hermes/skills/contitext/SKILL.md").exists()
    assert agents.install(home)[0]["changed"] == []          # idempotent
    agents.remove(home)
    assert sorted(json.loads((home / ".claude.json").read_text())["mcpServers"]) == ["other"]
    assert "CONTITEXT" not in (home / ".claude/CLAUDE.md").read_text()
    assert "permissions" not in json.loads((home / ".claude/settings.json").read_text())
    assert not (home / ".hermes/skills/contitext/SKILL.md").exists()
    assert (home / ".claude.json.contitext-backup").exists()


def test_mcp_proxy_and_hook(server, home, people, capsys, monkeypatch):
    people.add("ann")
    (home / "ctx").write_text(people.tokens["ann"]["context"])
    run(capsys, "connection", "add", "cloud", "--url", server, "--token-file", str(home / "ctx"))
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    import os

    async def through_proxy():
        params = StdioServerParameters(command=sys.executable, args=["-m", "contitext.cli", "mcp-proxy"],
                                       env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
        async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
            await session.initialize()
            assert len((await session.list_tools()).tools) == 7
            await session.call_tool("project_create", {"name": "viaproxy"})
            used = await session.call_tool("project_use", {"conversation_id": "claude:s1", "project": "viaproxy"})
            assert used.structuredContent["full_name"] == "ann/viaproxy"
            await session.call_tool("context_handoff", {"conversation_id": "claude:s1", "summary": "Proxy works",
                                                        "next_action": "Test the hook"})
    asyncio.run(through_proxy())

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "s1"})))
    assert cli.main(["hook", "claude"]) == 0
    context = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "claude:s1" in context and "Proxy works" in context and "Test the hook" in context
    # A broken connection never blocks the agent.
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert cli.main(["hook", "claude"]) == 0
