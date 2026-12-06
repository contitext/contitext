"""Both real host models exercise 0.11 selection; synthetic isolated Core accounts."""

import asyncio
import json
import os
from pathlib import Path
import shlex

import pytest

from contitext.connections import client_config, entry_for, rename, select_default
from contitext.routes import current
from contitext.session_client import call, connect
from native_client_harness import Report
from native_claude_harness import NativeClaude, ClaudeReport
from native_codex_chat import NativeCodexChat
from test_routes import pair  # noqa: F401

HOST = os.environ.get("CONTITEXT_NATIVE_CONNECTIONS")
pytestmark = pytest.mark.skipif(
    HOST not in ("codex", "claude"),
    reason="explicit native 0.11 connection acceptance only",
)


def test_native_default_all_switch_and_status(pair, tmp_path):
    registry, _, _ = pair
    rename(registry, "private", "personal")
    rename(registry, "hosted", "contitext-cloud")
    select_default(registry, "contitext-cloud")
    config = client_config(registry)
    helper = [
        next(iter(config["mcpServers"].values()))["command"],
        "-I",
        "-m",
        "contitext.cli", "--json",
        "--connections-file",
        str(registry),
    ]
    protocol = (
        Path(__file__).parents[1] / "integrations/PROJECT-CONTEXT-PROTOCOL.md"
    ).read_text()
    routing = {
        "route_helper": helper,
        "connections": [
            {
                "name": name,
                "server": "contitext-" + name,
                **entry_for(registry, name)[2]["_contitext"],
            }
            for name in ("personal", "contitext-cloud")
        ],
    }
    protocol += "\nTrusted installed named configuration:\n" + json.dumps(routing)
    cls = NativeClaude if HOST == "claude" else NativeCodexChat
    report = ClaudeReport() if HOST == "claude" else Report()
    report.data["mode"] = (
        "actual native model-mediated 0.11 chat; synthetic independent Core instances"
    )

    async def scenario():
        async with cls(
            tmp_path / (HOST + "-commands"),
            config,
            protocol=protocol,
            helper=shlex.join(helper),
        ) as client:
            thread = await client.start()
            scope = "claude:" + thread if HOST == "claude" else client.scopes[thread]
            text, calls, errors = await client.chat(thread, "contitext: list")
            trace = tmp_path / "first-list.json"
            trace.write_text(json.dumps({"text": text, "calls": calls}, indent=2))
            trace.chmod(0o600)
            assert not errors, errors
            assert (
                "Using default connection contitext-cloud" in text
                and "team/website" in text
            ), text
            assert current(registry, scope)["route"] is None
            report.passed(
                "default list identifies the selected connection without binding"
            )
            text, _, errors = await client.chat(thread, "contitext: list --all")
            assert not errors, errors
            assert (
                "personal" in text
                and "contitext-cloud" in text
                and current(registry, scope)["route"] is None
            ), text
            report.passed("explicit list all reports both instances without binding")
            text, _, errors = await client.chat(thread, "contitext: use team/website")
            assert not errors, errors
            route = current(registry, scope)["route"]
            assert (
                route["identity"]
                == entry_for(registry, "contitext-cloud")[2]["_contitext"]
            )
            assert "contitext-cloud" in text, text
            report.passed("unqualified use follows the shared default")
            select_default(registry, "personal")
            text, _, errors = await client.chat(thread, "contitext: status")
            assert not errors, errors
            assert (
                current(registry, scope)["route"] == route and "contitext-cloud" in text
            ), text
            report.passed("terminal default change preserves bound native status")
            text, _, errors = await client.chat(
                thread,
                "contitext: handoff Completed synthetic connection acceptance. Next action: continue on the personal connection.",
            )
            assert not errors, errors
            async with connect(entry_for(registry, "contitext-cloud")[2]) as core:
                context = await call(
                    core, "context_get", {"project_id": "team/website"}
                )
                assert context["latest_handoff"] is not None
                saved = context["latest_handoff"]["event_id"]
            report.passed("native handoff is durable on the original connection")
            text, _, errors = await client.chat(
                thread, "contitext: use --connection personal team/website"
            )
            assert not errors, errors
            assert (
                current(registry, scope)["route"]["identity"]
                == entry_for(registry, "personal")[2]["_contitext"]
            )
            assert "personal" in text, text
            async with connect(entry_for(registry, "contitext-cloud")[2]) as core:
                assert (
                    await call(core, "context_get", {"project_id": "team/website"})
                )["latest_handoff"]["event_id"] == saved
            report.passed(
                "explicit switch resolves the same project name only in the chosen instance"
            )
            text, _, errors = await client.chat(thread, "contitext: status")
            assert not errors and "personal" in text, text
            report.passed("native status shows the switched connection")

    asyncio.run(scenario())
