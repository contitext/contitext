"""`contitext mcp-proxy`: a local stdio MCP server that forwards every message to a
connection's /mcp, adding its token. Agents that run local MCP servers use this,
so tokens stay in Contitext's own files instead of agent settings."""
from __future__ import annotations

import anyio
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.stdio import stdio_server

from contitext.client import _token, connection


async def _pipe(source, sink):
    async with source, sink:
        async for message in source:
            if isinstance(message, Exception):
                continue
            await sink.send(message)


async def serve(name: str | None) -> None:
    name, entry = connection(name)
    headers = {"Authorization": f"Bearer {_token(entry, 'context')}"}
    url = entry["url"].rstrip("/") + "/mcp"
    async with stdio_server() as (local_read, local_write):
        async with streamablehttp_client(url, headers=headers, timeout=30, sse_read_timeout=300) as (remote_read, remote_write, _):
            async with anyio.create_task_group() as group:
                group.start_soon(_pipe, local_read, remote_write)
                group.start_soon(_pipe, remote_read, local_write)


def run(name: str | None) -> int:
    anyio.run(serve, name)
    return 0
