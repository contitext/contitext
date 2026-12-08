"""`contitext agents install|status|remove` and `contitext setup` in a private home."""
from __future__ import annotations

import json
import sys
import tomllib

import pytest

from contitext import agents_cli, cli, connections
from contitext.cli_output import render
from contitext.install_agent_adapters import TARGETS, config_files, instruction_files, launcher
from test_project_commands import OTHER_INSTANCE, enroll

# What people already had before installing Contitext; it must survive install and removal.
EXISTING = {
    "codex": '# my settings\nmodel = "o3"\n\n[mcp_servers.github]\ncommand = "gh-mcp"\n',
    "claude": '{\n  "theme": "dark",\n  "mcpServers": {\n    "github": {"command": "gh-mcp"}\n  }\n}\n',
    "zed": '// Zed settings\n{\n  "vim_mode": true,\n  "context_servers": {"github": {"command": "gh-mcp"}},\n}\n',
    "hermes": "model: local\nmcp_servers:\n  github:\n    command: gh-mcp\n",
    "openclaw": '{"mcp": {"servers": {"github": {"command": "gh-mcp"}}}, "ui": "plain"}\n',
    "copilot": '{"mcpServers": {"github": {"command": "gh-mcp"}}}\n',
    "cursor": '{"mcpServers": {"github": {"command": "gh-mcp"}}}\n',
    "opencode": '{"$schema": "https://opencode.ai/config.json", "mcp": {"servers": {"github": {"type": "local", "command": ["gh-mcp"]}}}}\n',
    "gemini": '{"theme": "Default", "mcpServers": {"github": {"command": "gh-mcp"}}}\n',
}
NOTES = "# My notes\n\nKeep answers short.\n"


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    for target, text in EXISTING.items():
        path = config_files(home)[target]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        notes = instruction_files(home)[target]
        notes.parent.mkdir(parents=True, exist_ok=True)
        if target not in agents_cli.SKILL_TARGETS:
            notes.write_text(NOTES)
    return home


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "config" / "connections.json"
    path.parent.mkdir(mode=0o700)
    (tmp_path / "token.json").write_text('{"token": "ctx_test_only"}')
    (tmp_path / "token.json").chmod(0o600)
    enroll(path, "hub", {"url": "https://hub.example.com/mcp", "credential_file": str(tmp_path / "token.json")},
           monkeypatch=monkeypatch)
    enroll(path, "cloud", {"url": "https://api.example.com/mcp", "credential_file": str(tmp_path / "token.json")},
           instance=OTHER_INSTANCE, monkeypatch=monkeypatch)
    return path


def main(registry, *argv, capsys=None):
    cli.main(["--connections-file", str(registry), "--json", *argv])
    return json.loads(capsys.readouterr().out)


def parse(registry, *argv):
    return cli.build_parser().parse_args(["--connections-file", str(registry), *argv])


def test_install_status_and_remove_every_agent_leaving_other_settings_intact(registry, home, capsys):
    targets = [arg for t in TARGETS for arg in ("--target", t)]
    installed = main(registry, "agents", "install", *targets, "--home", str(home), capsys=capsys)
    assert installed["status"] == "installed" and installed["backup"]
    report = main(registry, "agents", "status", "--home", str(home), capsys=capsys)
    assert {a["agent"]: (a["state"], a["connections"]) for a in report["agents"]} == \
        {t: ("ok", ["cloud", "hub"]) for t in TARGETS}
    assert report["not_installed"] == [] and "next_steps" not in report
    assert tomllib.loads(config_files(home)["codex"].read_text())["mcp_servers"]["contitext-hub"]["command"] == \
        str(launcher(home, "codex", "contitext-hub"))

    removed = main(registry, "agents", "remove", *targets, "--home", str(home), capsys=capsys)
    assert removed["status"] == "removed" and removed["kept"] == []
    for target, text in EXISTING.items():
        after = config_files(home)[target].read_text()
        assert "contitext" not in after, target
        assert agents_cli._parse(target, after, sys.executable) == agents_cli._parse(target, text, sys.executable), target
        notes = instruction_files(home)[target]
        if target in agents_cli.SKILL_TARGETS:
            assert not notes.exists()  # The skill file was only Contitext's.
        else:
            assert notes.read_text() == NOTES
    assert not list((home / ".local/bin").glob("contitext-mcp-*"))
    assert main(registry, "agents", "status", "--home", str(home), capsys=capsys)["agents"] == []


def test_status_notices_new_connections_and_a_moved_installation(registry, home, capsys, tmp_path, monkeypatch):
    main(registry, "agents", "install", "--target", "claude", "--home", str(home), capsys=capsys)
    enroll(registry, "work", {"url": "https://work.example.com/mcp", "credential_file": str(tmp_path / "token.json")},
           instance="44444444-4444-4444-8444-444444444444", monkeypatch=monkeypatch)
    report = agents_cli.status(home, registry)
    claude = report["agents"][0]
    assert claude["state"] == "refresh" and "not connected to: work" in claude["problems"]
    assert report["next_steps"] == ["Refresh: contitext agents install --target claude"]
    notes = instruction_files(home)["claude"]
    notes.write_text(notes.read_text().replace('"version_helper": [\n    "', '"version_helper": [\n    "/gone'))
    assert "the instructions point to a Contitext that is no longer installed" in agents_cli.status(home, registry)["agents"][0]["problems"]
    lines = render(parse(registry, "agents", "status"), report)
    assert lines[0].split() == ["AGENT", "STATE", "CONNECTIONS"] and lines[1].split() == ["claude", "refresh", "cloud,", "hub"]
    assert "  claude: not connected to: work" in lines and lines[-1] == "Refresh: contitext agents install --target claude"


def test_install_without_a_target_refreshes_the_agents_that_have_contitext(registry, home, capsys, tmp_path,
                                                                           monkeypatch):
    with pytest.raises(SystemExit):
        cli.main(["--connections-file", str(registry), "agents", "install", "--home", str(home)])
    assert "no agent has Contitext yet; choose one: contitext agents install --target claude" in capsys.readouterr().err
    main(registry, "agents", "install", "--target", "claude", "--home", str(home), capsys=capsys)
    enroll(registry, "work", {"url": "https://work.example.com/mcp", "credential_file": str(tmp_path / "token.json")},
           instance="44444444-4444-4444-8444-444444444444", monkeypatch=monkeypatch)
    main(registry, "agents", "install", "--home", str(home), capsys=capsys)
    report = agents_cli.status(home, registry)
    assert [(a["agent"], a["state"], a["connections"]) for a in report["agents"]] == [
        ("claude", "ok", ["cloud", "hub", "work"])]
    assert "codex" in report["not_installed"]


def test_remove_keeps_entries_contitext_did_not_write(registry, home, capsys):
    path = config_files(home)["claude"]
    path.write_text('{"mcpServers": {"contitext-mine": {"command": "my-own-server"}, "github": {"command": "gh"}}}\n')
    result = main(registry, "agents", "remove", "--target", "claude", "--home", str(home), capsys=capsys)
    assert result["kept"] == ["claude: contitext-mine (not written by Contitext)"] and result["changed"] == []
    assert "contitext-mine" in path.read_text()
    report = agents_cli.status(home, registry)["agents"][0]
    assert "contitext-mine was not written by Contitext; left as it is" in report["problems"]


def test_remove_dry_run_changes_nothing(registry, home, capsys):
    main(registry, "agents", "install", "--target", "codex", "--home", str(home), capsys=capsys)
    before = config_files(home)["codex"].read_text()
    preview = main(registry, "agents", "remove", "--target", "codex", "--dry-run", "--home", str(home), capsys=capsys)
    assert preview["status"] == "dry-run" and preview["backup"] is None and len(preview["changed"]) == 4
    assert config_files(home)["codex"].read_text() == before
    lines = render(parse(registry, "agents", "remove", "--target", "codex"), preview)
    assert lines[0] == "Would change codex:"


def test_install_needs_a_connection_first(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli.main(["--connections-file", str(tmp_path / "none.json"), "agents", "install", "--target", "claude",
                  "--home", str(tmp_path)])
    assert "add one first: contitext connection add --help" in capsys.readouterr().err


def test_setup_points_to_the_next_step(registry, home, tmp_path):
    from contitext.setup_guide import document, render as render_setup
    empty = document(tmp_path / "none.json", tmp_path / "empty-home")
    assert [s["done"] for s in empty["steps"]] == [False, False, None]
    assert empty["next"][0].startswith("contitext connection add contitext-cloud")
    waiting = document(registry, home)
    assert waiting["steps"][0]["detail"] == "cloud, hub" and waiting["next"][0].startswith("contitext agents install")
    agents_cli.remove(home, ["claude"])  # Nothing installed yet: still nothing.
    from contitext.agents_cli import install
    install(parse(registry, "agents", "install", "--target", "claude", "--home", str(home)))
    ready = document(registry, home)
    assert [s["done"] for s in ready["steps"]] == [True, True, None] and ready["next"] == ["contitext project list"]
    lines = render_setup(ready)
    assert lines[2] == "  [x] 1. Add a connection            cloud, hub"


def test_no_arguments_shows_setup(tmp_path, capsys):
    cli.main(["--connections-file", str(tmp_path / "none.json")])
    assert capsys.readouterr().out.startswith("Contitext setup")


def test_a_candidate_installs_only_into_its_own_sandbox(registry, tmp_path, monkeypatch, capsys):
    real_home = tmp_path / "real-home"
    real_home.mkdir()
    monkeypatch.setenv("HOME", str(real_home))
    candidate = tmp_path / "next-home"
    monkeypatch.setenv("CONTITEXT_HOME", str(candidate))
    sandbox = candidate / "agents"
    result = main(registry, "agents", "install", "--target", "claude", "--target", "codex", capsys=capsys)
    assert result["sandbox"] == str(sandbox)
    assert (sandbox / ".claude/.claude.json").is_file() and (sandbox / ".claude/CLAUDE.md").is_file()
    assert (sandbox / ".codex/config.toml").is_file() and (sandbox / ".codex/AGENTS.md").is_file()
    assert not any(real_home.rglob("*"))  # The real agents are never touched.
    assert f"  CLAUDE_CONFIG_DIR={sandbox / '.claude'} claude" in result["next_steps"]
    assert f"  CODEX_HOME={sandbox / '.codex'} codex" in result["next_steps"]
    report = main(registry, "agents", "status", capsys=capsys)
    assert report["sandbox"] == str(sandbox)
    assert {a["agent"]: a["state"] for a in report["agents"]} == {"claude": "ok", "codex": "ok"}
    with pytest.raises(SystemExit):
        cli.main(["--connections-file", str(registry), "agents", "install", "--target", "cursor"])
    assert "installs only claude and codex" in capsys.readouterr().err
    removed = main(registry, "agents", "remove", "--target", "claude", capsys=capsys)
    assert removed["changed"] and all(path.startswith(str(sandbox)) for path in removed["changed"])
    assert not any(real_home.rglob("*"))


def test_a_candidate_names_itself_in_every_hint(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CONTITEXT_PROGRAM", "contitext-next")
    cli.main(["--connections-file", str(tmp_path / "none.json")])
    out = capsys.readouterr().out
    assert "  contitext-next connection add contitext-cloud --preset contitext-cloud" in out
    assert "`contitext: list`, then `contitext: use PROJECT`" in out  # Chat syntax is unchanged.
    assert "contitext-next COMMAND --help" in out and "\n  contitext " not in out
    with pytest.raises(SystemExit):
        cli.main(["--connections-file", str(tmp_path / "none.json"), "agents", "install", "--target", "claude"])
    assert "contitext-next connection add --help" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "usage: contitext-next" in capsys.readouterr().out
    with pytest.raises(SystemExit) as removed:
        cli.main(["init"])
    assert removed.value.code == "contitext-next: `init` was removed in 0.13. Use: contitext-next server install"
    with pytest.raises(SystemExit):
        cli.main(["doctor", "--directory", str(tmp_path)])
    assert "Note: `contitext-next doctor` is now `contitext-next server status`." in capsys.readouterr().err
    monkeypatch.setenv("CONTITEXT_PROGRAM", "rm -rf /")  # Only a contitext-NAME is taken.
    cli.main(["--connections-file", str(tmp_path / "none.json")])
    assert "  contitext connection add" in capsys.readouterr().out


def test_errors_after_parsing_show_no_usage_text(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli.main(["--connections-file", str(tmp_path / "none.json"), "agents", "install", "--target", "claude",
                  "--home", str(tmp_path)])
    error = capsys.readouterr().err
    assert error.startswith("contitext: error: no agent connections") and "usage:" not in error
