"""The plugin's reminders, run as Claude Code and Codex run them."""
import json
import re
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
PLUGIN = ROOT / "plugins/contitext"


@pytest.fixture
def hook(tmp_path):
    def run(event, *, session="s-1", minutes=None, started_by="cli", **fields):
        env = {"PATH": "/usr/bin:/bin", "CLAUDE_PLUGIN_DATA": str(tmp_path / "data"),
               "CLAUDE_CODE_ENTRYPOINT": started_by}
        if minutes is not None:
            env["CONTITEXT_REMIND_MINUTES"] = str(minutes)
        done = subprocess.run(["sh", PLUGIN / "hooks/contitext.sh", event], env=env, text=True, capture_output=True,
                              input=json.dumps({"session_id": session, "cwd": "/tmp/a", **fields}, ensure_ascii=False))
        assert done.returncode == 0, done.stderr
        return done.stdout

    def later(minutes, session="s-1"):
        work = tmp_path / f"data/sessions/{session}.work"
        if work.exists():
            work.write_text(str(int(time.time()) - minutes * 60))
    run.later = later
    return run


def tool(hook, name, response=None, **more):
    assert hook("tool", tool_name=name, tool_input=more, tool_response=response or {}) == ""


def answer(**result):
    return {"content": [{"type": "text", "text": json.dumps(result)}]}


def test_it_reminds_once_after_unrecorded_work(hook):
    assert "project_status" in hook("start", source="startup")
    tool(hook, "mcp__contitext__project_status", answer(bound=True, project="a", note='"bound": false'))
    assert hook("stop") == ""  # nothing but talk
    tool(hook, "Edit")
    assert hook("stop") == ""  # too early
    hook.later(16)
    assert hook("stop", stop_hook_active=True) == ""
    assert hook("stop", minutes=0) == ""
    assert hook("stop", started_by="sdk-cli") == ""
    reminder = json.loads(hook("stop", stop_hook_active=False, last_assistant_message='"stop_hook_active": true'))
    assert reminder["decision"] == "block" and "context_handoff" in reminder["reason"]
    assert hook("stop") == ""
    tool(hook, "Bash")
    hook.later(16)
    assert hook("stop") != ""


@pytest.mark.parametrize("name", ["mcp__contitext__context_handoff", "mcp__claude_ai_Contitext__context_record"])
def test_a_record_counts_only_if_it_was_saved(hook, name):
    tool(hook, "mcp__contitext__project_use", answer(project="a"))
    tool(hook, "apply_patch")
    hook.later(20)
    tool(hook, name, {**answer(error="offline"), "isError": True}, session_id="other", text='a "quoted" \n text')
    assert hook("stop") != ""
    tool(hook, "apply_patch")
    hook.later(20)
    tool(hook, name, answer(id="1"), session_id="other")
    assert hook("stop") == ""


def test_no_reminder_without_a_project_or_in_another_session(hook):
    tool(hook, "mcp__contitext__project_status", answer(bound=False, message="No project is selected"))
    tool(hook, "Bash")
    hook.later(60)
    assert hook("stop") == ""
    tool(hook, "mcp__contitext__project_use", answer(project="a"))
    assert hook("stop", session="s-2") == ""
    assert hook("stop") != ""


def test_the_manifests_agree():
    claude, codex = (json.loads((PLUGIN / f".{app}-plugin/plugin.json").read_text()) for app in ("claude", "codex"))
    assert all(claude[key] == codex[key] for key in claude)
    for market in (".claude-plugin/marketplace.json", ".agents/plugins/marketplace.json"):
        entry, = json.loads((ROOT / market).read_text())["plugins"]
        source = entry["source"]
        assert (ROOT / (source if isinstance(source, str) else source["path"])).resolve() == PLUGIN.resolve()
    hooks = json.loads((PLUGIN / "hooks/hooks.json").read_text())["hooks"]
    tools = re.compile(hooks["PostToolUse"][0]["matcher"])
    assert tools.search("Bash") and tools.search("mcp__contitext-personal__context_record")
    assert not tools.search("Read") and not tools.search("mcp__contitext__context_search")
