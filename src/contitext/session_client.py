"""MCP client operations for explicitly configured local automation."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from contitext.resolution import ResolutionError, load_connection, load_mappings, select_mapping


class UnboundScope(ResolutionError):
    pass


class TargetUnavailable(ResolutionError):
    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(message)


async def call(client, name: str, args: dict) -> dict:
    result = await client.call_tool(name, args)
    if result.isError:
        for item in result.content:
            message = getattr(item, 'text', '')
            prefix = f'Error executing tool {name}: '
            if message.startswith(prefix): message = message[len(prefix):]
            import re
            if re.fullmatch(r'[A-Za-z0-9._/-]+ was deleted on [0-9-]+\. Its owner can restore it until [0-9-]+\.', message):
                raise TargetUnavailable('project_deleted', message)
            if message in {'project not found', 'credential does not permit this operation', 'invalid bearer credential',
                'principal is erased', 'principal is not active', 'collaboration migration required: replace this legacy credential'} or message.startswith('account deletion is pending;'):
                raise TargetUnavailable('access_revoked', message)
        if name == 'project_current' and any(
            getattr(item, 'text', '') == 'scope is not bound'
            or getattr(item, 'text', '') == 'Error executing tool project_current: scope is not bound'
            for item in result.content
        ):
            raise UnboundScope('scope is not bound')
        detail = ' '.join(getattr(item, 'text', '') for item in result.content).strip()
        prefix = f'Error executing tool {name}: '
        if detail.startswith(prefix): detail = detail[len(prefix):]
        detail = ''.join(c if c.isprintable() else ' ' for c in detail)[:300]
        # A tool error is a definite answer: the server processed and refused it.
        raise ToolRejected(f'{name} was refused: {detail}' if detail else
                           'Contitext request failed; check server version, access and configuration')
    if not isinstance(result.structuredContent, dict):
        raise ResolutionError('Contitext returned an unsupported response')
    return result.structuredContent


class ToolRejected(ResolutionError):
    """The server answered with a tool error; the request had no effect."""


class ConnectionAuthenticationError(ResolutionError):
    pass


class ConnectionIdentityError(ConnectionAuthenticationError):
    pass


async def verify_connection(client, connection):
    from contitext.versioning import check_remote
    catalog = await client.list_tools()
    check_remote(catalog.meta)
    expected = connection.get('_contitext')
    if expected is not None:
        from contitext.connections import catalog_identity
        actual = catalog_identity(catalog)
        if not actual['verified']:
            raise ConnectionIdentityError('server lacks verified instance identity; no legacy fallback')
        if any(actual[key] != expected[key] for key in ('instance_id','principal_id')):
            raise ConnectionIdentityError('connection instance or account changed; explicit re-enrollment required')



def http_token(connection):
    from contitext.resolution import read_local_json
    try:
        data = read_local_json(Path(connection['credential_file']), private=True)
        token = data.get('token')
        if set(data) != {'token'} or not isinstance(token, str) or not token or len(token) > 4096 or any(c.isspace() for c in token):
            raise ValueError
        return token
    except (ResolutionError, ValueError, OSError):
        raise ConnectionAuthenticationError('a private credential file containing a valid token is required') from None


@contextmanager
def bounded_stderr(tail):
    import os
    import threading
    reader, writer = os.pipe()
    def drain():
        with os.fdopen(reader, 'rb', buffering=0) as stream:
            while chunk := stream.read(4096):
                tail[0] = (tail[0] + chunk)[-8192:]
    thread = threading.Thread(target=drain, daemon=True)
    thread.start()
    sink = os.fdopen(writer, 'wb', buffering=0)
    try:
        yield sink
    finally:
        sink.close()
        thread.join(1)


@asynccontextmanager
async def connect(connection: dict, *, startup_timeout: float = 5):
    if connection.get("_contitext_management"):
        raise ConnectionAuthenticationError("management-only connections cannot access MCP")
    from mcp import ClientSession
    from mcp.types import Implementation
    from contitext import __version__
    client_info = Implementation(name='contitext-client', version=__version__,
        contitextProtocols={'connection': {'minimum': 1, 'maximum': 1}})
    async def initialize(client):
        from mcp.shared.exceptions import McpError
        from contitext.versioning import check_remote, CompatibilityError, version_key
        try:
            result = await client.initialize()
        except McpError as error:
            data = error.error.data
            if isinstance(data, dict) and data.get('code') == 'client_upgrade_required':
                version_key(data.get('minimum_version'))
                raise CompatibilityError(data['minimum_version'], protocol=data.get('protocol') is True) from None
            raise
        check_remote(result.capabilities.experimental)
        await verify_connection(client, connection)
    from mcp.client.stdio import StdioServerParameters, stdio_client
    if 'url' in connection:
        import httpx
        from mcp.client.streamable_http import streamable_http_client
        from contitext.tunnel import aendpoint
        async with aendpoint(connection) as (url, routing):
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+http_token(connection),
                    'Contitext-Client-Version': __version__, 'Contitext-Connection-Protocol': '1', **routing},
                    timeout=httpx.Timeout(15,connect=5),trust_env=False,follow_redirects=False) as http:
                async with streamable_http_client(url,http_client=http) as (read,write,_):
                    async with ClientSession(read,write,client_info=client_info) as client:
                        async with asyncio.timeout(startup_timeout):
                            await initialize(client)
                        yield client
    else:
        # Drain stderr continuously, retaining only a bounded private in-memory
        # tail for fixed error classification. No raw diagnostic reaches stdout.
        tail = [b'']
        try:
            with bounded_stderr(tail) as errors:
                transport = {key: value for key, value in connection.items() if not key.startswith("_contitext")}
                from contitext.updates import child_environment
                transport['env'] = child_environment(transport.get('env'))
                async with stdio_client(StdioServerParameters(**transport), errlog=errors) as (read, write):
                    async with ClientSession(read, write, client_info=client_info) as client:
                        async with asyncio.timeout(startup_timeout):
                            await initialize(client)
                        yield client
        except Exception:
            message = tail[0].decode('utf-8', errors='replace').lower()
            if any(marker in message for marker in ('permission denied', 'host key verification failed', 'command not found', 'no such file or directory')):
                raise ConnectionAuthenticationError('check SSH credentials, host trust and remote executable configuration') from None
            raise


async def resolve_with_client(client, mappings: dict, cwd: Path, scope_id: str, session_id: str, *, bind: bool) -> dict:
    if not scope_id.strip() or not session_id.strip() or max(len(scope_id), len(session_id)) > 512:
        raise ResolutionError('stable nonempty scope and session identifiers are required')
    try:
        current = await call(client, 'project_current', {'scope_id': scope_id})
    except UnboundScope:
        current = None
    if current is not None:
        # Runtime bindings outrank even ambiguous repository mappings.
        return {'status': 'bound', 'source': 'binding', 'project_id': current['project_id'], 'binding': current}
    selection = select_mapping(mappings() if callable(mappings) else mappings, cwd)
    result = {'status': selection.status, 'source': selection.source, 'project_id': selection.project}
    if selection.status != 'matched':
        return result
    if not bind:
        # Authorization is checked even in preview mode. Never return a guessed hidden project.
        await call(client, 'context_get', {'project_id': selection.project})
        return result
    tools = await client.list_tools()
    binding_tool = next((t for t in tools.tools if t.name == 'project_bind'), None)
    if binding_tool is None or 'if_unbound' not in binding_tool.inputSchema.get('properties', {}):
        raise ResolutionError('server lacks atomic automatic binding; upgrade the server or use explicit selection')
    binding = await call(client, 'project_bind', {'scope_id': scope_id, 'session_id': session_id,
                                               'project_id': selection.project, 'if_unbound': True})
    # The server can return a concurrent manual selection. Its result is authoritative.
    return {'status': 'bound', 'source': selection.source, 'project_id': binding['project_id'], 'binding': binding}


async def resolve_command(args) -> dict:
    connection = load_connection(args.connection)
    mappings = lambda: load_mappings(args.mappings, connection)
    try:
        async with asyncio.timeout(args.timeout):
            async with connect(connection) as client:
                if '_contitext' in connection:
                    from contitext.routes import guard
                    async with guard(client,connection,args.scope_id):
                        return await resolve_with_client(client, mappings, args.cwd, args.scope_id, args.session_id, bind=args.bind)
                return await resolve_with_client(client, mappings, args.cwd, args.scope_id, args.session_id, bind=args.bind)
    except ResolutionError:
        raise
    except Exception:
        raise ResolutionError('project resolution unavailable; connection failed or timed out') from None
