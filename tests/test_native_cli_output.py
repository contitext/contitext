"""Opt-in real hosts using freshly reinstalled adapters and native hook commands."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import install_agent_adapters
from contitext import __version__
from contitext.connections import (
    client_config,
    enroll_transport,
    entry_for,
    select_default,
)
from contitext.credentials import issue
from contitext.hook_config import install
from contitext.instance import instance_id
from contitext.models import Project, ContextEvent
from contitext.outbox import atomic_json
from contitext.routes import current
from native_claude_harness import NativeClaude
from native_codex_chat import NativeCodexChat
from test_actors import actors, OPS
from test_remote_mcp import running_server

HOST = os.environ.get("CONTITEXT_NATIVE_CLI_OUTPUT")
pytestmark = pytest.mark.skipif(
    HOST not in ("codex", "claude"), reason="explicit native CLI output acceptance only"
)


def test_reinstalled_json_helpers_and_hooks(actors, tmp_path):
    ids, factory, _, _ = actors
    tmp_path.chmod(0o700)
    with factory.begin() as session:
        session.get(Project, ids["project"]).slug = "website"
    with running_server(factory) as url:
        with factory.begin() as session:
            _, token = issue(
                session,
                ids["human"],
                "Synthetic context connection",
                workspace_ids=[ids["workspace"]],
                operations=OPS,
                authorization_policy="collaboration-v1",
                resource=url,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        secret = tmp_path / "key.json"
        atomic_json(secret, {"token": token})
        registry = tmp_path / "connections.json"
        asyncio.run(
            enroll_transport(
                registry,
                "work",
                {"url": url, "credential_file": str(secret)},
                str(instance_id(factory)),
                str(ids["human"]),
            )
        )
        select_default(registry, "work")
        config = client_config(registry)
        configuration = tmp_path / "mcp.json"
        atomic_json(configuration, config)
        home = tmp_path / "adapter-home"
        home.mkdir(mode=0o700)
        options = [
            "--home",
            str(home),
            "--config",
            str(configuration),
            "--connections-file",
            str(registry),
            "--target",
            HOST,
        ]
        install_agent_adapters.main(options)
        install_agent_adapters.main(
            options
        )  # Reinstallation, not a handwritten helper.
        instruction_path = home / (
            ".codex/AGENTS.md" if HOST == "codex" else ".claude/CLAUDE.md"
        )
        protocol = instruction_path.read_text()
        objects = [
            json.loads(raw)
            for raw in re.findall(r"```json\n(.*?)\n```", protocol, re.S)
        ]
        route = next(
            value["route_helper"] for value in objects if "route_helper" in value
        )
        version = next(
            value["version_helper"] for value in objects if "version_helper" in value
        )
        upgrade = next(
            value["upgrade_helper"] for value in objects if "upgrade_helper" in value
        )
        assert "--json" in route and "--json" in version and "--json" in upgrade
        cls = NativeClaude if HOST == "claude" else NativeCodexChat
        observations = []

        async def scenario():
            # All three helper prefixes are installed trusted vectors, scoped to
            # this disposable native invocation. Real user configuration is untouched.
            helpers = [shlex.join(value) for value in (route, version, upgrade)]
            async with cls(
                tmp_path / (HOST + "-cli"), config, protocol=protocol, helper=helpers
            ) as client:
                thread = await client.start()
                scope = (
                    "claude:" + thread if HOST == "claude" else client.scopes[thread]
                )

                async def chat(prompt):
                    response, calls, errors = await client.chat(thread, prompt)
                    observations.append(
                        {
                            "prompt": prompt,
                            "text": response,
                            "calls": calls,
                            "errors": errors,
                        }
                    )
                    atomic_json(tmp_path / "native-cli-observations.json", observations)
                    return response, calls, errors

                await chat("contitext: use team/website")
                binding = current(registry, scope)["route"]["binding"]
                assert binding["project_id"] == "team/website"
                response, calls, errors = await chat("contitext: version")
                assert __version__ in response and not errors
                assert any(
                    "version" in json.dumps(call) and "--json" in json.dumps(call)
                    for call in calls
                )
                response, calls, _ = await chat("contitext: upgrade --dry-run")
                assert any(
                    "upgrade" in json.dumps(call)
                    and "--dry-run" in json.dumps(call)
                    and "--json" in json.dumps(call)
                    for call in calls
                )
                # An unpublished 0.12 candidate has no same-series stable target.
                # A structured refusal is valid; this test never installs a package.
                assert (
                    response and current(registry, scope)["route"]["binding"] == binding
                )
                assert (
                    "JSONDecodeError" not in response
                    and "Unexpected token" not in response
                )
                profile_path = entry_for(registry, "work")[1]["profile"]
                mappings = tmp_path / "mappings.json"
                from contitext.resolution import connection_key, load_connection

                atomic_json(
                    mappings,
                    {
                        "version": 1,
                        "connection": connection_key(
                            load_connection(Path(profile_path))
                        ),
                        "mappings": [],
                    },
                )
                hooks = SimpleNamespace(
                    client=HOST,
                    config=tmp_path / "hooks.json",
                    connection=Path(profile_path),
                    mappings=mappings,
                    checkpoints=True,
                    state_dir=tmp_path / "outbox",
                    dry_run=False,
                    worker_timeout=7,
                )
                install(hooks)
                generated = json.loads(hooks.config.read_text())
                command = shlex.split(
                    generated["hooks"]["SessionStart"][0]["hooks"][0]["command"]
                )
                session_id = scope.split(":", 1)[1]

                def invoke(argv, data=None):
                    process = subprocess.run(
                        argv, input=data, capture_output=True, text=True, timeout=20
                    )
                    assert process.returncode == 0, process.stderr
                    return json.loads(process.stdout)

                loaded = await asyncio.to_thread(
                    invoke,
                    command,
                    json.dumps(
                        {
                            "hook_event_name": "SessionStart",
                            "session_id": session_id,
                            "cwd": str(tmp_path),
                        }
                    ),
                )
                assert scope in json.dumps(loaded)
                # Exercise the terminal checkpoint helper installed for this host;
                # the native hook module remains a separate machine protocol.
                checkpoint = route[:5] + [
                    "hooks",
                    "checkpoint",
                    "--client",
                    HOST,
                    "--connection",
                    profile_path,
                    "--mappings",
                    str(mappings),
                    "--state-dir",
                    str(hooks.state_dir),
                    "--session-id",
                    session_id,
                    "--source-id",
                    "cli-output-checkpoint",
                ]
                result = await asyncio.to_thread(
                    invoke, checkpoint, "CLI output native checkpoint verification"
                )
                assert result["pending"] == 0
                with factory() as session:
                    events = list(
                        session.scalars(
                            select(ContextEvent).where(
                                ContextEvent.project_id == ids["project"]
                            )
                        )
                    )
                    assert any(
                        "CLI output native checkpoint verification"
                        in json.dumps(event.payload)
                        for event in events
                    )
                await chat(
                    "contitext: handoff Verified CLI output and hooks. Next: review the 0.12 draft."
                )
                with factory() as session:
                    assert (
                        session.scalar(
                            select(ContextEvent).where(
                                ContextEvent.project_id == ids["project"],
                                ContextEvent.event_kind == "handoff",
                            )
                        )
                        is not None
                    )
                assert current(registry, scope)["route"]["binding"] == binding

        asyncio.run(scenario())
