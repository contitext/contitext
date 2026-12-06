"""A stable local MCP endpoint with independently supervised remote transport.

No request is queued or replayed. Only connection establishment is retried.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import random
import sys
from uuid import UUID

import httpx
import jsonschema
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from contitext import __version__
from contitext.resolution import ResolutionError, load_connection
from contitext.session_client import TargetUnavailable
from contitext.session_client import ConnectionAuthenticationError, ConnectionIdentityError, connect
from contitext.versioning import CompatibilityError, CONNECTOR_KEY, RUNTIME_KEY, version_document, check_remote

WRITES = frozenset({'project_create','project_bind','context_record','context_handoff'})


@dataclass(frozen=True)
class RecoveryPolicy:
    connect_timeout: float = 5
    request_timeout: float = 15
    heartbeat_interval: float = 5
    retry_delays: tuple[float, ...] = (1,2,4,8,15)


class IncompatibleServer(Exception):
    pass


class ManagementCredential(Exception):
    pass


class AccountChanged(Exception):
    pass


def failures(error):
    if isinstance(error, BaseExceptionGroup):
        for child in error.exceptions:
            yield from failures(child)
    else:
        yield error


def classify(error):
    for item in failures(error):
        if isinstance(item, CompatibilityError):
            return 'client_upgrade_required', False
        if isinstance(item,ManagementCredential):
            return 'management_credential_not_agent',False
        if isinstance(item,AccountChanged):
            return 'account_changed',False
        if isinstance(item,IncompatibleServer):
            return 'incompatible_server',False
        if isinstance(item,ConnectionIdentityError):
            return 'connection_identity_changed',False
        if isinstance(item,ConnectionAuthenticationError):
            return 'authentication_required',False
        if isinstance(item,(ResolutionError,FileNotFoundError)):
            return 'configuration_required',False
        if isinstance(item,httpx.HTTPStatusError):
            if item.response.status_code in (401,403):
                return 'authentication_required',False
            if item.response.status_code in (400,404,405):
                return 'incompatible_server',False
    return 'connection_unavailable',True


def error_result(code, *, outcome='not_sent', retryable=True, arguments=None, cause=None, compatibility=None):
    messages = {
        'connection_removed':'This local connection was removed. Re-add a connection and explicitly select a project; server data was not deleted.',
        'connection_starting':'Contitext is still establishing its first connection; retry this call.',
        'connection_unavailable':'Contitext is temporarily offline; retry after connectivity returns.',
        'management_credential_not_agent':'This credential is for human management. Enroll a context credential for the agent connection; keep management credentials in the terminal or control panel.',
        'authentication_required':'Contitext needs valid credentials or SSH configuration.',
        'configuration_required':'Check the explicitly configured Contitext connection.',
        'connection_identity_changed':'The enrolled instance or account changed; explicitly re-enroll before starting a new connector.',
        'account_changed':'The remote account changed; review the connection before starting a new connector.',
        'incompatible_server':'The remote server does not support this connector or request.',
        'client_upgrade_required':'Upgrade this Contitext client before reconnecting.',
        'route_selection_required':'Use the installed connection route helper to select this conversation explicitly.',
        'route_changed':'This connection, project or binding revision is not the active conversation route; reread and explicitly select it.',
        'result_unknown':'The request was sent but its outcome is unknown; reconcile before repeating a write.',
    }
    payload={'code':code,'message':messages[code],'outcome':outcome,'retryable':retryable}
    if compatibility is not None:
        payload.update(compatibility.details, message=str(compatibility))
    if cause is not None:
        payload['cause']=cause
    if arguments and 'idempotency_key' in arguments:
        payload['idempotency_key']=arguments['idempotency_key']
        if outcome=='unknown':
            payload['recovery']='Retry the identical request, including provenance and idempotency_key, after checking the current binding.'
    return types.CallToolResult(isError=True,content=[types.TextContent(type='text',text=json.dumps(payload))])


class Connector:
    def __init__(self,connection,*,policy=RecoveryPolicy(),connection_factory=connect,diagnostic=None):
        self.connection,self.policy,self.connection_factory=connection,policy,connection_factory
        self.diagnostic=diagnostic or (lambda state:None)
        self.client=None
        self.remote_tools={}
        self.remote_metadata={}
        self.compatibility_error=None
        self.principal_id=None
        self.generation=0
        self.code='connection_starting'
        self.initial_attempt_done=asyncio.Event()
        self.retryable=True
        self.wake=asyncio.Event()
        self.disconnected=asyncio.Event()
        self.task=None
        self.disconnect_reason=('connection_unavailable',True)

    async def __aenter__(self):
        self.task=asyncio.create_task(self.supervise())
        return self

    async def __aexit__(self,*exc):
        self.task.cancel()
        try:
            await self.task
        except asyncio.CancelledError:
            pass

    def state(self,code,retryable,delay=None):
        self.code,self.retryable=code,retryable
        self.initial_attempt_done.set()
        self.diagnostic({'state':code,'retry_in_seconds':delay})

    def metadata(self):
        value = {**self.remote_metadata, CONNECTOR_KEY: version_document(),
            'io.contitext/connection_state': self.code,
            'io.contitext/core_version_status': 'connected' if self.client is not None else
                'last_connected' if RUNTIME_KEY in self.remote_metadata else 'unavailable'}
        if self.compatibility_error is not None:
            value['io.contitext/connection_error'] = {**self.compatibility_error.details,
                'message': str(self.compatibility_error)}
        return value

    def invalidate(self,generation,code='connection_unavailable',retryable=True):
        if self.generation==generation:
            self.client=None
            self.disconnect_reason=(code,retryable)
            self.state(code,retryable)
            self.disconnected.set()

    def retired(self):
        source=self.connection.get('_contitext_path')
        if not source or '_contitext' not in self.connection:return False
        from contitext.undeliverable import retired
        receipt=retired(source)
        return bool(receipt and receipt.get('identity')==self.connection['_contitext'])

    async def supervise(self):
        failures_count=0
        while True:
            self.wake.clear()
            try:
                if self.retired():
                    self.state('connection_removed',False)
                    await asyncio.Future()
                deadline=asyncio.get_running_loop().time()+self.policy.connect_timeout
                async with self.connection_factory(self.connection,startup_timeout=self.policy.connect_timeout) as client:
                    async with asyncio.timeout_at(deadline):
                        catalog=await client.list_tools()
                        check_remote(catalog.meta)
                        if (catalog.meta or {}).get('io.contitext/credential_purpose') == 'human_management':
                            raise ManagementCredential
                    try:
                        principal_id=str(UUID(catalog.meta['io.contitext/principal_id']))
                    except (KeyError,TypeError,ValueError,AttributeError):
                        raise IncompatibleServer from None
                    if self.principal_id is not None and self.principal_id!=principal_id:
                        raise AccountChanged
                    self.principal_id=principal_id
                    self.remote_tools={t.name:t for t in catalog.tools}
                    self.remote_metadata=catalog.meta or {}
                    self.compatibility_error=None
                    self.generation+=1
                    self.disconnected.clear()
                    self.client=client
                    failures_count=0
                    self.state('connected',True)
                    while not self.disconnected.is_set():
                        try:
                            await asyncio.wait_for(self.disconnected.wait(),self.policy.heartbeat_interval)
                        except TimeoutError:
                            if self.retired():
                                self.invalidate(self.generation,'connection_removed',False)
                                continue
                            async with asyncio.timeout(self.policy.connect_timeout):
                                await client.send_ping()
                    self.client=None
            except asyncio.CancelledError:
                self.client=None
                raise
            except Exception as error:
                self.client=None
                self.compatibility_error=next((e for e in failures(error) if isinstance(e,CompatibilityError)),None)
                code,retryable=classify(error)
                self.state(code,retryable)
            else:
                self.state(*self.disconnect_reason)
            if not self.retryable:
                # Account changes require an explicitly restarted connector. A
                # tool call may recheck corrected credentials/configuration.
                if self.code in {'account_changed','connection_identity_changed','connection_removed'}:
                    await asyncio.Future()
                await self.wake.wait()
                continue
            base=self.policy.retry_delays[min(failures_count,len(self.policy.retry_delays)-1)]
            delay=min(self.policy.retry_delays[-1],base*random.uniform(.8,1.2))
            failures_count+=1
            self.state(self.code,True,delay)
            await asyncio.sleep(delay)

    async def call(self,name,arguments):
        # A local retirement is authoritative even if the peer is unreachable
        # or the now-deleted credential file prevents a new handshake.
        try:
            if self.retired():
                self.invalidate(self.generation,'connection_removed',False)
                return error_result('connection_removed',retryable=False,arguments=arguments)
        except (ResolutionError,OSError,ValueError):
            return error_result('configuration_required',retryable=False,arguments=arguments)
        # One-shot MCP clients may call immediately after local initialization.
        # Let the initial handshake settle, without delaying local discovery or
        # waiting through retries after a known outage. Never replay this call.
        if not self.initial_attempt_done.is_set():
            try:
                async with asyncio.timeout(self.policy.connect_timeout):
                    await self.initial_attempt_done.wait()
            except TimeoutError:
                return error_result('connection_starting',arguments=arguments)
        client,generation=self.client,self.generation
        if client is None:
            if not self.retryable and self.code not in {'account_changed','connection_identity_changed'}:
                self.wake.set()
            return error_result(self.code,retryable=self.retryable,arguments=arguments,compatibility=self.compatibility_error)
        if '_contitext' in self.connection:
            from contitext.routes import guard
            if name == 'project_bind':
                return error_result('route_selection_required',retryable=False)
            if name in {'context_get','context_search','context_record','context_handoff'}:
                arguments=dict(arguments)
                scope=arguments.pop('route_scope_id',None) if name in {'context_get','context_search'} else arguments.get('scope_id')
                if not scope:
                    return error_result('route_selection_required',retryable=False)
                try:
                    async with guard(client,self.connection,scope,project=arguments.get('project_id'),timeout=self.policy.request_timeout) as route:
                        if name in {'context_record','context_handoff'}:
                            tool=self.remote_tools.get(name)
                            if tool is None or 'expected_binding_updated_at' not in tool.inputSchema.get('properties',{}):
                                return error_result('incompatible_server',retryable=False)
                            expected=route['binding']['updated_at']
                            from datetime import datetime
                            provided=arguments.get('expected_binding_updated_at',expected)
                            if datetime.fromisoformat(provided.replace('Z','+00:00')) != datetime.fromisoformat(expected.replace('Z','+00:00')):
                                return error_result('route_changed',retryable=False)
                            arguments['expected_binding_updated_at']=expected
                        return await self.forward(client,generation,name,arguments)
                except TargetUnavailable as error:
                    from contitext.undeliverable import directories, move
                    from contitext.resolution import connection_key
                    try:
                        for directory in directories(Path(self.connection['_contitext_path'])):
                            if directory.exists(): move(directory, key=connection_key(self.connection), reason=error.reason, scope=scope)
                    except (OSError, ResolutionError):
                        pass  # Retain the original candidate; doctor exposes inaccessible state.
                    return types.CallToolResult(isError=True, content=[types.TextContent(type='text',text=str(error))],
                        structuredContent={'code':error.reason,'message':str(error),'retryable':False,'outcome':'not_sent'})
                except (ResolutionError,OSError,ValueError,TypeError,AttributeError):
                    return error_result('route_changed',retryable=False)
                except Exception as error:
                    code,retryable=classify(error)
                    self.invalidate(generation,code,retryable)
                    return error_result(code,retryable=retryable)
        return await self.forward(client,generation,name,arguments)

    async def forward(self,client,generation,name,arguments):
        tool=self.remote_tools.get(name)
        if tool is None:
            return error_result('incompatible_server',retryable=False)
        try:
            jsonschema.validate(arguments,tool.inputSchema)
        except (jsonschema.ValidationError,jsonschema.SchemaError):
            return error_result('incompatible_server',retryable=False)
        try:
            async with asyncio.timeout(self.policy.request_timeout):
                result=await client.call_tool(name,arguments)
            if self.generation!=generation:
                raise ConnectionError
            return result
        except asyncio.CancelledError:
            # The MCP session sends cancellation. Never replay after cancellation.
            raise
        except Exception as error:
            code,retryable=classify(error)
            self.invalidate(generation,code,retryable)
            return error_result('result_unknown' if name in WRITES else code,
                outcome='unknown' if name in WRITES else 'failed',retryable=retryable,arguments=arguments,cause=code)


async def run(path: Path):
    if not path.is_absolute():
        raise ResolutionError('connection path must be absolute')
    connection=load_connection(path)
    # SDK transport diagnostics can include endpoint details; emit only our
    # bounded state transitions. stdout belongs exclusively to MCP framing.
    logging.getLogger('mcp').setLevel(logging.CRITICAL)
    logging.getLogger('httpx').setLevel(logging.CRITICAL)
    from contitext.mcp_server import create_mcp_server
    definitions=create_mcp_server(None,lambda:None)
    catalog=await definitions.list_tools()
    if '_contitext' in connection:
        for tool in catalog:
            if tool.name in {'context_get','context_search'}:
                tool.inputSchema['properties']['route_scope_id']={'type':'string','description':'Stable conversation scope selected by the local route helper.'}
                tool.inputSchema.setdefault('required',[]).append('route_scope_id')
            if tool.name == 'project_bind':
                tool.description='Verified connections require the local connection route select helper to bind and publish the conversation route.'
    def diagnostic(state):
        print(json.dumps(state),file=sys.stderr,flush=True)
    from contitext.updates import monitoring
    async with monitoring(), Connector(connection,diagnostic=diagnostic) as connector:
        server=Server('contitext-connector',version=__version__)
        @server.list_tools()
        async def list_tools():
            return types.ListToolsResult(tools=catalog, _meta=connector.metadata())
        @server.call_tool()
        async def call_tool(name,arguments):
            result = await connector.call(name,arguments)
            result.meta = {**connector.metadata(), **(result.meta or {})}
            return result
        async with stdio_server() as (read,write):
            await server.run(read,write,server.create_initialization_options())
