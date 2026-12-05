import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from test_remote_mcp import remote
from contitext.connector import Connector, RecoveryPolicy
from contitext.resolution import connection_key, load_connection
from contitext.session_client import ConnectionAuthenticationError

POLICY=RecoveryPolicy(connect_timeout=.15,request_timeout=.15,heartbeat_interval=.03,retry_delays=(.01,.02))


async def eventually(predicate,timeout=3):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(.01)


def result_error(result):
    assert result.isError
    return json.loads(result.content[0].text)


class Network:
    def __init__(self):
        self.online=False
        self.principal=str(uuid4())
        self.opens=0
        self.calls=[]
        self.events={}
        self.lose_reply=False
        self.denied=False

    @asynccontextmanager
    async def connect(self,connection,*,startup_timeout):
        self.opens+=1
        if self.denied:
            raise ConnectionAuthenticationError('private credentials')
        if not self.online:
            raise ConnectionError('private host')
        yield self

    async def list_tools(self):
        tools=[types.Tool(name=name,inputSchema={'type':'object'}) for name in ('context_get','context_record','project_bind')]
        return types.ListToolsResult(tools=tools,_meta={'io.contitext/principal_id':self.principal})

    async def send_ping(self):
        if not self.online:
            raise ConnectionError

    async def call_tool(self,name,args):
        self.calls.append((name,args))
        if not self.online:
            raise ConnectionError
        if name=='context_record':
            key=args['idempotency_key']
            self.events.setdefault(key,str(uuid4()))
            if self.lose_reply:
                self.lose_reply=False
                self.online=False
                raise ConnectionError
            return types.CallToolResult(content=[],structuredContent={'event_id':self.events[key]})
        return types.CallToolResult(content=[],structuredContent={'value':'online'})


def test_first_call_waits_for_handshake_and_forwards_once():
    async def run():
        net=Network();net.online=True
        ready=asyncio.Event()
        @asynccontextmanager
        async def delayed(connection,*,startup_timeout):
            await ready.wait()
            yield net
        async with Connector({},policy=POLICY,connection_factory=delayed) as bridge:
            assert bridge.metadata()['io.contitext/connection_state']=='connection_starting'
            task=asyncio.create_task(bridge.call('context_record',{'idempotency_key':'initial'}))
            await asyncio.sleep(.02)
            assert not task.done() and not net.calls
            ready.set()
            assert not (await task).isError
            assert len(net.calls)==1 and len(net.events)==1
    asyncio.run(run())


def test_cancelled_first_call_is_never_sent_after_connection_recovers():
    async def run():
        net=Network();net.online=True;ready=asyncio.Event()
        @asynccontextmanager
        async def delayed(connection,*,startup_timeout):
            await ready.wait()
            yield net
        async with Connector({},policy=POLICY,connection_factory=delayed) as bridge:
            task=asyncio.create_task(bridge.call('context_record',{'idempotency_key':'cancelled'}))
            await asyncio.sleep(.02);task.cancel()
            with pytest.raises(asyncio.CancelledError):await task
            ready.set();await eventually(lambda:bridge.client is not None)
            assert not net.calls and not net.events
    asyncio.run(run())


def test_startup_wait_is_bounded_and_timed_out_write_is_not_replayed():
    async def run():
        net=Network();net.online=True;ready=asyncio.Event()
        @asynccontextmanager
        async def delayed(connection,*,startup_timeout):
            await ready.wait()
            yield net
        async with Connector({},policy=POLICY,connection_factory=delayed) as bridge:
            async with asyncio.timeout(.5):
                error=result_error(await bridge.call('context_record',{'idempotency_key':'timed-out'}))
            assert error['code']=='connection_starting' and error['outcome']=='not_sent'
            ready.set();await eventually(lambda:bridge.client is not None)
            assert not net.calls and not net.events
    asyncio.run(run())


def test_initial_auth_failure_reports_cause_instead_of_startup_offline():
    async def run():
        net=Network();net.denied=True
        async with Connector({},policy=POLICY,connection_factory=net.connect) as bridge:
            error=result_error(await bridge.call('context_get',{}))
            assert error['code']=='authentication_required' and not error['retryable']
            assert not net.calls
    asyncio.run(run())


def test_offline_start_recovery_no_queue_or_implicit_binding():
    async def run():
        net=Network()
        async with Connector({},policy=POLICY,connection_factory=net.connect) as bridge:
            args={'idempotency_key':'one','payload':{'text':'private content'}}
            assert result_error(await bridge.call('context_record',args))['outcome']=='not_sent'
            net.online=True
            await eventually(lambda:bridge.client is not None)
            assert not net.events and not net.calls
            assert not (await bridge.call('context_get',{})).isError
            net.online=False
            await eventually(lambda:bridge.client is None)
            assert result_error(await bridge.call('context_get',{}))['code']=='connection_unavailable'
            net.online=True
            await eventually(lambda:bridge.client is not None)
            assert not (await bridge.call('context_record',args)).isError
            assert len(net.events)==1 and all(name!='project_bind' for name,_ in net.calls)
    asyncio.run(run())


def test_lost_write_ack_keeps_original_key_and_never_replays():
    async def run():
        net=Network();net.online=True
        async with Connector({},policy=POLICY,connection_factory=net.connect) as bridge:
            await eventually(lambda:bridge.client is not None)
            net.lose_reply=True
            args={'idempotency_key':'original','source_id':'same','payload':{'text':'private content'}}
            error=result_error(await bridge.call('context_record',args))
            assert error['outcome']=='unknown' and error['idempotency_key']=='original'
            assert 'private content' not in json.dumps(error)
            event_id=net.events['original']
            net.online=True
            await eventually(lambda:bridge.client is not None)
            assert len(net.calls)==1
            retried=await bridge.call('context_record',args)
            assert retried.structuredContent['event_id']==event_id and len(net.events)==1
    asyncio.run(run())


def test_identity_change_stops_recovery_and_auth_failure_waits_for_call():
    async def run():
        net=Network();net.online=True;net.denied=True
        async with Connector({},policy=POLICY,connection_factory=net.connect) as bridge:
            await eventually(lambda:bridge.code=='authentication_required')
            count=net.opens
            await asyncio.sleep(.05)
            assert net.opens==count
            net.denied=False
            await bridge.call('context_get',{})
            await eventually(lambda:bridge.client is not None)
            net.online=False
            await eventually(lambda:bridge.client is None)
            net.principal=str(uuid4());net.online=True
            await eventually(lambda:bridge.code=='account_changed')
            count=net.opens
            assert result_error(await bridge.call('context_record',{'idempotency_key':'x'}))['code']=='account_changed'
            await asyncio.sleep(.05)
            assert net.opens==count and not net.events
    asyncio.run(run())


def test_deadline_and_cancellation_never_replay():
    async def run():
        net=Network();net.online=True
        async def stuck(name,args):
            net.calls.append((name,args))
            await asyncio.sleep(10)
        net.call_tool=stuck
        async with Connector({},policy=POLICY,connection_factory=net.connect) as bridge:
            await eventually(lambda:bridge.client is not None)
            assert result_error(await bridge.call('context_record',{'idempotency_key':'x'}))['outcome']=='unknown'
            await eventually(lambda:bridge.client is not None)
            assert len(net.calls)==1
            task=asyncio.create_task(bridge.call('context_record',{'idempotency_key':'y'}))
            await eventually(lambda:len(net.calls)==2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.sleep(.05)
            assert len(net.calls)==2
    asyncio.run(run())


def test_http_profile_fingerprint_survives_token_rotation(tmp_path):
    token=tmp_path/'token.json';token.write_text('{"token":"first"}');token.chmod(0o600)
    profile=tmp_path/'connection.json'
    profile.write_text(json.dumps({'url':'https://core.example/mcp','credential_file':str(token)}))
    before=connection_key(load_connection(profile))
    token.write_text('{"token":"second"}')
    assert connection_key(load_connection(profile))==before
    profile.write_text(json.dumps({'url':'https://core.example/mcp','credential_file':str(token),'headers':{'Authorization':'secret'}}))
    with pytest.raises(ValueError):
        load_connection(profile)


def test_real_stdio_offline_initialize_catalog_and_error(tmp_path):
    profile=tmp_path/'offline.json'
    profile.write_text(json.dumps({'command':sys.executable,'args':['-c','raise SystemExit(1)']}))
    async def run():
        params=StdioServerParameters(command=sys.executable,args=['-m','contitext.cli','connect','--connection',str(profile)])
        async with stdio_client(params) as (read,write):
            async with ClientSession(read,write) as session:
                async with asyncio.timeout(2):
                    await session.initialize()
                    assert len((await session.list_tools()).tools)==8
                result=await session.call_tool('project_current',{'scope_id':'same'})
                assert result_error(result)['outcome']=='not_sent'
                # A tool failure must leave the same local session usable.
                assert len((await session.list_tools()).tools)==8
    asyncio.run(run())


def test_one_shot_stdio_call_waits_for_delayed_upstream(tmp_path):
    gate=tmp_path/'ready'
    worker=tmp_path/'upstream.py'
    worker.write_text('''import asyncio,json,sys
from pathlib import Path
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
server=Server('test-core')
@server.list_tools()
async def tools():
    return types.ListToolsResult(tools=[types.Tool(name='project_list',inputSchema={'type':'object'})],
        _meta={'io.contitext/principal_id':'11111111-1111-4111-8111-111111111111'})
@server.call_tool()
async def call(name,args):
    return types.CallToolResult(content=[types.TextContent(type='text',text='{"projects": [], "next_cursor": null}')],
        structuredContent={'projects':[],'next_cursor':None})
async def main():
    while not Path(sys.argv[1]).exists():await asyncio.sleep(.01)
    async with stdio_server() as (read,write):
        await server.run(read,write,server.create_initialization_options())
asyncio.run(main())
''')
    profile=tmp_path/'profile.json'
    profile.write_text(json.dumps({'command':sys.executable,'args':[str(worker),str(gate)]}))
    async def run():
        params=StdioServerParameters(command=sys.executable,args=['-m','contitext.cli','connect','--connection',str(profile)])
        async with stdio_client(params) as (read,write):
            async with ClientSession(read,write) as session:
                await session.initialize()
                catalog=await session.list_tools()
                assert len(catalog.tools)==8 and not gate.exists()
                assert catalog.meta['io.contitext/connection_state']=='connection_starting'
                call=asyncio.create_task(session.call_tool('project_list',{}))
                await asyncio.sleep(.05)
                assert not call.done()
                gate.touch()
                result=await asyncio.wait_for(call,5)
                assert not result.isError and result.structuredContent=={'projects':[],'next_cursor':None}
                # Close after exactly one tool call, as an ephemeral CLI does.
    asyncio.run(run())


@pytest.mark.parametrize('verified',[False,True])
def test_real_stdio_remote_process_loss_recovers_same_local_session(migrated_database_url,tmp_path,verified):
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import create_engine
    from contitext.auth import GRANT_OPERATIONS
    from contitext.db import create_session_factory
    from contitext.operator_v1 import OperatorV1, CredentialRequest
    from test_hosting_identity import provision
    engine=create_engine(migrated_database_url)
    factory=create_session_factory(engine)
    operator=OperatorV1(factory,allowed_actors=frozenset({'test-operator'}))
    owner=provision(operator)
    token='ctx_'+'process-recovery-'*4
    operator.issue_credential(CredentialRequest(actor='test-operator',operation_id='key',principal_id=owner.principal_id,
        name='Test',token=token,resource='https://core.example/mcp',workspace_ids={owner.workspace_id},
        operations=GRANT_OPERATIONS,expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
    env=tmp_path/'server.env';env.write_text(f'DATABASE_URL={migrated_database_url}\nCONTITEXT_AUTH_MODE=database\nCONTITEXT_MCP_TOKEN={token}\n')
    env.chmod(0o600)
    gate=tmp_path/'online'
    worker=tmp_path/'worker.py'
    worker.write_text('''import os,sys,time,threading
from pathlib import Path
gate=Path(sys.argv[1])
if not gate.exists(): raise SystemExit(1)
def watch():
    while gate.exists(): time.sleep(.02)
    os._exit(1)
threading.Thread(target=watch,daemon=True).start()
from contitext.cli import main
main(['--env-file',sys.argv[2],'mcp'])
''')
    import contitext
    worker.write_text(worker.read_text().replace('from contitext.cli import main',
        'sys.path.insert(0,'+repr(str(Path(contitext.__file__).parents[1]))+')\nfrom contitext.cli import main'))
    profile=tmp_path/'remote.json';profile.write_text(json.dumps({'command':sys.executable,'args':[str(worker),str(gate),str(env)]}))
    registry=tmp_path/'connections.json'
    if verified:
        from contitext.connections import enroll,entry_for
        from contitext.instance import instance_id
        gate.touch()
        asyncio.run(enroll(registry,'local',profile,str(instance_id(factory)),str(owner.principal_id)))
        gate.unlink()
        profile=Path(entry_for(registry,'local')[1]['profile'])
    launcher=tmp_path/'connector.py'
    launcher.write_text('import sys\nsys.path.insert(0,'+repr(str(Path(contitext.__file__).parents[1]))+')\n'
                        'from contitext.cli import main\nmain()\n')
    async def run():
        params=StdioServerParameters(command=sys.executable,args=[str(launcher),'connect','--connection',str(profile)])
        async with stdio_client(params) as (read,write):
            async with ClientSession(read,write) as session:
                await session.initialize()
                assert len((await session.list_tools()).tools)==8
                assert (await session.call_tool('project_list',{})).isError
                gate.touch()
                async def restored(name,args):
                    async with asyncio.timeout(20):
                        while True:
                            result=await session.call_tool(name,args)
                            if not result.isError:return result
                            await asyncio.sleep(.1)
                await restored('project_list',{})
                assert not (await session.call_tool('project_create',{'project_id':'one/research','display_name':'Recovery'})).isError
                if verified:
                    from contitext.routes import select
                    binding=(await select(registry,'local','same','same','one/research','unbound'))['route']['binding']
                else:
                    binding=(await session.call_tool('project_bind',{'project_id':'one/research','scope_id':'same','session_id':'same'})).structuredContent
                gate.unlink()
                await asyncio.sleep(.1)
                assert (await session.call_tool('project_current',{'scope_id':'same'})).isError
                assert len((await session.list_tools()).tools)==8
                gate.touch()
                current=(await restored('project_current',{'scope_id':'same'})).structuredContent
                assert current==binding
                if verified:
                    assert not (await session.call_tool('context_get',{'project_id':'one/research','route_scope_id':'same'})).isError
    try:
        asyncio.run(run())
    finally:
        engine.dispose()


def test_real_http_profile_rotation_and_hook_transport(remote,tmp_path):
    from contitext.hook_transport import hook_connection
    from test_remote_mcp import key
    factory,operator,url=remote
    owner,token,_=key(operator,'one',url)
    credential=tmp_path/'token.json';credential.write_text('{"token":"invalid"}');credential.chmod(0o600)
    connection={'url':url,'credential_file':str(credential)}
    async def run():
        async with Connector(connection,policy=RecoveryPolicy(connect_timeout=1,request_timeout=2,heartbeat_interval=.1,retry_delays=(.05,))) as bridge:
            await eventually(lambda:bridge.code=='authentication_required')
            credential.write_text(json.dumps({'token':token}))
            await bridge.call('project_list',{})
            await eventually(lambda:bridge.client is not None)
            assert not (await bridge.call('project_list',{})).isError
            assert bridge.principal_id==str(owner.principal_id)
        async with hook_connection(connection) as client:
            assert not (await client.call_tool('project_list',{})).isError
    asyncio.run(run())


@pytest.mark.parametrize('client',['codex','claude','copilot','cursor','gemini','hermes','openclaw','opencode'])
def test_generated_connector_entry_installs_in_adapter_sandbox(tmp_path,client,capsys,monkeypatch):
    import importlib.util
    from contitext.diagnostics import client_config
    script=Path(__file__).resolve().parents[1]/'scripts/install_agent_adapters.py'
    monkeypatch.syspath_prepend(str(script.parent))
    spec=importlib.util.spec_from_file_location('connector_installer',script)
    installer=importlib.util.module_from_spec(spec);spec.loader.exec_module(installer)
    credential=tmp_path/'token.json';credential.write_text('{"token":"synthetic"}');credential.chmod(0o600)
    profile=tmp_path/'remote.json';profile.write_text(json.dumps({'url':'https://core.example/mcp','credential_file':str(credential)}))
    entry=client_config(SimpleNamespace(connection=profile,bridge=True))
    config=tmp_path/'client.json';config.write_text(json.dumps(entry))
    home=tmp_path/'home';home.mkdir()
    installer.main(['--home',str(home),'--config',str(config),'--target',client,'--yaml-python',sys.executable])
    capsys.readouterr()
    launcher=home/'.local/bin'/('contitext-mcp-'+client)
    assert 'connect --connection' in launcher.read_text() and str(profile) in launcher.read_text()
    assert 'synthetic' not in launcher.read_text()


def test_agent_connector_refuses_human_management_credential_before_tool_forwarding():
    class ManagementNetwork(Network):
        async def list_tools(self):
            result=await super().list_tools()
            result.meta['io.contitext/credential_purpose']='human_management'
            return result
    async def scenario():
        net=ManagementNetwork();net.online=True
        async with Connector({},policy=POLICY,connection_factory=net.connect) as bridge:
            await eventually(lambda:bridge.code=='management_credential_not_agent')
            result=await bridge.call('context_get',{})
            assert result_error(result)['retryable'] is False
            assert result_error(result)['code']=='management_credential_not_agent'
            assert not net.calls and bridge.client is None
    asyncio.run(scenario())
