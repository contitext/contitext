"""Opt-in model-mediated Codex acceptance with invocation-only configuration."""

import asyncio
import json
import os
from pathlib import Path
import signal
import tomllib
from uuid import uuid4

from native_client_harness import NativeCodex


class NativeCodexChat(NativeCodex):
    def __init__(self, directory, config, *, protocol, helper=None):
        super().__init__(directory, config)
        self.protocol = protocol
        self.events = asyncio.Queue()
        self.scopes = {}

    async def __aenter__(self):
        self.directory.mkdir(mode=0o700)
        # Override only this disposable app-server invocation; retain native auth.
        # No user config files or HOME/CODEX_HOME values are replaced.
        tables = []
        for name, entry in self.config["mcpServers"].items():
            values = (
                "command="
                + json.dumps(entry["command"])
                + ",args="
                + json.dumps(entry["args"])
                + ",startup_timeout_sec=30"
            )
            tables.append(json.dumps(name) + "={" + values + "}")
        override = "mcp_servers={" + ",".join(tables) + "}"
        config_root = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
        config_file = config_root / "config.toml"
        inherited = (
            tomllib.loads(config_file.read_text()).get("mcp_servers", {})
            if config_file.is_file()
            else {}
        )
        arguments = []
        for name in inherited:
            if name not in self.config["mcpServers"]:
                arguments += [
                    "-c",
                    "mcp_servers." + json.dumps(name) + ".enabled=false",
                ]
        self.log = (self.directory / "native.log").open("w")
        os.chmod(self.log.name, 0o600)
        self.process = await asyncio.create_subprocess_exec(
            "codex",
            "--no-daemon",
            *arguments,
            "-c",
            override,
            "app-server",
            "--stdio",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=self.log,
            cwd=self.directory,
            start_new_session=True,
        )
        self.reader = asyncio.create_task(self.read())
        await self.call(
            "initialize",
            {
                "clientInfo": {
                    "name": "contitext_native_chat_acceptance",
                    "version": "0.11.0",
                },
                "capabilities": {"experimentalApi": True},
            },
        )
        self.process.stdin.write(b'{"method":"initialized","params":{}}\n')
        await self.process.stdin.drain()
        return self

    async def read(self):
        while line := await self.process.stdout.readline():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if "id" in value and "method" in value:
                params = value.get("params", {})
                server = params.get("serverName")
                known = (
                    "project_list",
                    "project_current",
                    "context_get",
                    "context_handoff",
                )
                allowed = (
                    value["method"] == "mcpServer/elicitation/request"
                    and server in self.config["mcpServers"]
                    and params.get("threadId") in self.scopes
                    and params.get("_meta", {}).get("codex_approval_kind")
                    == "mcp_tool_call"
                    and params.get("mode") == "form"
                    and params.get("requestedSchema")
                    == {"type": "object", "properties": {}}
                    and params.get("message")
                    in [
                        f'Allow the {server} MCP server to run tool "{name}"?'
                        for name in known
                    ]
                )
                arguments = params.get("_meta", {}).get("tool_params", {})
                if "scope_id" in arguments:
                    allowed = (
                        allowed
                        and arguments["scope_id"] == self.scopes[params["threadId"]]
                    )
                if "project_id" in arguments:
                    allowed = allowed and arguments["project_id"] == "team/website"
                if not allowed:
                    path = self.directory / "unexpected-approval.json"
                    path.write_text(json.dumps(value, indent=2))
                    path.chmod(0o600)
                    raise AssertionError(
                        "Unexpected native approval; details in private test artifact"
                    )
                # Approve this exact synthetic fixture call, never persist a grant.
                self.process.stdin.write(
                    (
                        json.dumps(
                            {
                                "id": value["id"],
                                "result": {"action": "accept", "content": {}},
                            }
                        )
                        + "\n"
                    ).encode()
                )
                await self.process.stdin.drain()
            elif value.get("id") in self.pending:
                future = self.pending.pop(value["id"])
                if not future.done():
                    future.set_result(value)
            else:
                await self.events.put(value)
        for future in self.pending.values():
            if not future.done():
                future.set_exception(RuntimeError("Native Codex closed"))

    async def start(self):
        scope = "codex:" + str(uuid4())
        instructions = (
            self.protocol
            + "\nRuntime scope_id: "
            + scope
            + "; session_id: "
            + scope
            + ".\n"
        )
        instructions += "This isolated acceptance session may use only its installed helper and the named Contitext entries. Return short English responses. Do not inspect user configuration or other tools."
        result = await self.call(
            "thread/start",
            {
                "cwd": str(self.directory),
                "ephemeral": True,
                "sandbox": "workspace-write",
                "approvalPolicy": "on-request",
                "baseInstructions": instructions,
            },
        )
        thread = result["thread"]["id"]
        self.scopes[thread] = scope
        return thread

    async def chat(self, thread, prompt):
        turn = await self.call(
            "turn/start",
            {
                "threadId": thread,
                "input": [{"type": "text", "text": prompt}],
                "sandboxPolicy": {
                    "type": "workspaceWrite",
                    "writableRoots": [str(self.directory.parent)],
                    "networkAccess": True,
                },
            },
        )
        identifier = turn["turn"]["id"]
        texts = []
        calls = []
        errors = []
        async with asyncio.timeout(150):
            while True:
                event = await self.events.get()
                params = event.get("params", {})
                if params.get("threadId") != thread:
                    continue
                if (
                    event.get("method") == "item/completed"
                    and params.get("turnId") == identifier
                ):
                    item = params["item"]
                    if item["type"] == "agentMessage":
                        texts.append(item["text"])
                    if item["type"] in (
                        "mcpToolCall",
                        "commandExecution",
                        "dynamicToolCall",
                    ):
                        calls.append(item)
                        if (
                            item.get("error")
                            or item.get("status") == "failed"
                            or item.get("exitCode", 0) not in (0, None)
                        ):
                            errors.append(item)
                if (
                    event.get("method") == "turn/completed"
                    and params["turn"]["id"] == identifier
                ):
                    assert params["turn"]["status"] == "completed", params["turn"].get(
                        "error"
                    )
                    if errors:
                        path = self.directory / "failed-tools.json"
                        path.write_text(json.dumps(errors, indent=2))
                        path.chmod(0o600)
                        print(
                            json.dumps(
                                [
                                    {
                                        "type": v["type"],
                                        "server": v.get("server"),
                                        "error": v.get("error"),
                                        "exitCode": v.get("exitCode"),
                                    }
                                    for v in errors
                                ]
                            ),
                            flush=True,
                        )
                    return "\n".join(texts), calls, errors

    async def __aexit__(self, *args):
        # The invocation has its own group: close only these synthetic connectors.
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(self.process.pid, sig)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(self.process.wait(), 10)
                break
            except TimeoutError:
                pass
        self.reader.cancel()
        await asyncio.gather(self.reader, return_exceptions=True)
        self.log.close()
