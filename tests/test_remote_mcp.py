"""Real HTTP transport, identity isolation and authoritative grant verification."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import socket
import threading
import time
import json
from uuid import UUID, uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import pytest
from sqlalchemy import create_engine
import uvicorn

from contitext.db import create_session_factory
from contitext.operator_v1 import OperatorV1, CredentialRequest, GrantRequest, RevokeRequest
from contitext.remote import RemoteSettings, RemoteVerifier, create_remote_app
from test_hosting_identity import provision


@contextmanager
def running_server(factory,issuer="https://issuer.example"):
    sock = socket.socket()
    sock.bind(('127.0.0.1',0))
    port = sock.getsockname()[1]
    url = f'http://127.0.0.1:{port}/mcp'
    settings = RemoteSettings(resource_url=url,issuer_url=issuer)
    app = create_remote_app(factory,settings)
    server = uvicorn.Server(uvicorn.Config(app,log_level='critical',lifespan='on'))
    thread = threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True)
    thread.start()
    deadline = time.monotonic()+5
    while not server.started and thread.is_alive() and time.monotonic()<deadline:
        time.sleep(.01)
    assert server.started
    try:
        yield url
    finally:
        server.should_exit=True
        thread.join(5)
        sock.close()
        assert not thread.is_alive()


@pytest.fixture
def remote(migrated_database_url):
    engine=create_engine(migrated_database_url)
    factory=create_session_factory(engine)
    operator=OperatorV1(factory,allowed_actors=frozenset({'test-operator'}))
    with running_server(factory) as url:
        yield factory,operator,url
    engine.dispose()


def key(operator,subject,url,operations=None):
    owner=provision(operator,subject=subject,workspace=subject)
    from contitext.auth import GRANT_OPERATIONS
    token='ctx_'+subject*40
    result=operator.issue_credential(CredentialRequest(actor='test-operator',operation_id='key-'+subject,
        principal_id=owner.principal_id,name='Test',token=token,resource=url,
        workspace_ids={owner.workspace_id},operations=operations or GRANT_OPERATIONS,
        expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
    return owner,token,result


def test_real_remote_all_tools_cross_principal_and_revocation(remote):
    factory,operator,url=remote
    one,token1,credential=key(operator,'one',url)
    two,token2,_=key(operator,'two',url)
    async def use(token,workspace):
        async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token},trust_env=False) as http:
            async with streamable_http_client(url,http_client=http) as (read,write,_):
                async with ClientSession(read,write) as session:
                    await session.initialize()
                    catalog=await session.list_tools()
                    assert len(catalog.tools)==8
                    assert catalog.meta['io.contitext/principal_id']==str(one.principal_id if workspace=='one' else two.principal_id)
                    async def call(name,**args):
                        result=await session.call_tool(name,args)
                        assert not result.isError, result
                        return result.structuredContent
                    await call('project_create',project_id=workspace+'/research',display_name=workspace)
                    binding=await call('project_bind',project_id=workspace+'/research',scope_id='same',session_id='same')
                    assert binding['project_id']==workspace+'/research'
                    current=await call('project_current',scope_id='same')
                    assert current['principal_id']==str(one.principal_id if workspace=='one' else two.principal_id)
                    request=dict(project_id=workspace+'/research',scope_id='same',session_id='same',
                        agent_id=current['principal_id'],source_kind='test',source_id='same',idempotency_key='same')
                    event=await call('context_record',**request,event_kind='note',payload={'text':'searchable '+workspace})
                    assert (await call('context_record',**request,event_kind='note',payload={'text':'searchable '+workspace}))['event_id']==event['event_id']
                    await call('context_handoff',**{**request,'idempotency_key':'handoff'},summary=workspace,next_action='Continue')
                    assert (await call('context_get',project_id=workspace+'/research'))['latest_handoff']['payload']['summary']==workspace
                    assert (await call('context_search',project_id=workspace+'/research',query='searchable'))['results']
                    assert [p['project_id'] for p in (await call('project_list'))['projects']]==[workspace+'/research']
                    denied=await session.call_tool('context_get',{'project_id':('two' if workspace=='one' else 'one')+'/research'})
                    assert denied.isError
    async def run():
        await asyncio.gather(use(token1,'one'),use(token2,'two'))
    asyncio.run(run())
    with httpx.Client(trust_env=False) as http:
        operator.revoke_credential(RevokeRequest(actor='test-operator',operation_id='revoke',credential_id=credential['credential_id']))
        response=http.post(url,json={'jsonrpc':'2.0','id':1,'method':'tools/list'},headers={'Authorization':'Bearer '+token1,'Accept':'application/json, text/event-stream'})
        assert response.status_code==401


def test_auth_metadata_host_origin_body_and_resource_checks(remote):
    _,operator,url=remote
    with httpx.Client(trust_env=False) as http:
        from contitext import __version__
        version_url = url.replace('/mcp', '/version')
        version = http.get(version_url)
        assert version.status_code == 200 and version.json()['version'] == __version__
        assert set(version.json()) == {'version', 'protocols', 'compatibility'}
        assert 'principal_id' not in version.text and 'instance_id' not in version.text
        assert http.get(version_url, headers={'Host': 'attacker.example'}).status_code == 421
        response=http.post(url,json={})
        assert response.status_code==401 and 'resource_metadata=' in response.headers['www-authenticate']
        discovery=http.get(url.replace('/mcp','/.well-known/oauth-protected-resource/mcp'))
        assert discovery.status_code==200 and discovery.json()['resource']==url
        assert discovery.json()['authorization_servers']==['https://issuer.example']
        _,token,_=key(operator,'one','https://other.example/mcp')
        assert http.post(url,json={},headers={'Authorization':'Bearer '+token}).status_code==401
        assert http.post(url,json={},headers={'Host':'attacker.example'}).status_code==421
        assert http.post(url,json={},headers={'Origin':'https://attacker.example'}).status_code==403
        _,token,_=key(operator,'two',url)
        assert http.post(url,content=b'x'*262145,headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'}).status_code==413


@pytest.mark.parametrize("issuer",["https://issuer.example","https://issuer.example/"])
def test_introspection_claims_grant_binding_expiry_and_outage(remote,issuer):
    factory,operator,url=remote
    owner=provision(operator,issuer=issuer)
    grant=operator.grant(GrantRequest(actor='test-operator',operation_id='grant',identity_id=owner.identity_id,
        workspace_ids={owner.workspace_id},operations={'project_list'},expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
    claims={'active':True,'iss':issuer,'sub':'one','aud':url,'exp':int(time.time())+60,
        'scope':'contitext','contitext_grant_id':grant['grant_id']}
    settings=RemoteSettings(resource_url=url,issuer_url=issuer,
        introspection_url='https://issuer.example/introspect',introspection_client_id='resource',introspection_client_secret='test-only')
    async def run():
        async def handler(request):
            assert str(request.url)=='https://issuer.example/introspect'
            return httpx.Response(200,json=claims)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            verifier=RemoteVerifier(factory,settings,client)
            assert (await verifier.verify_token('opaque')).identity.principal_id==owner.principal_id
            for field,value in [('active','true'),('iss',issuer[:-1] if issuer.endswith('/') else issuer+'/'),('iss','https://other.example'),('sub','other'),('aud','https://other.example/mcp'),('exp',0),('contitext_grant_id','invalid')]:
                old=claims[field];claims[field]=value
                assert await verifier.verify_token('opaque') is None
                claims[field]=old
        async def unavailable(request):
            raise httpx.ConnectError('private verifier details')
        async with httpx.AsyncClient(transport=httpx.MockTransport(unavailable)) as client:
            assert await RemoteVerifier(factory,settings,client).verify_token('opaque') is None
    asyncio.run(run())


def test_remote_configuration_rejects_unsafe_urls():
    for url in ('http://public.example/mcp','https://user:secret@example.com/mcp','https://example.com/mcp?token=x','https://example.com/mcp\r\n'):
        with pytest.raises(ValueError):
            RemoteSettings(resource_url=url,issuer_url='https://issuer.example')


def test_http_export_rechecks_scope_acl_suspension_and_revocation(remote):
    from contitext.auth import PrincipalIdentity
    from contitext.repository import Repository
    from contitext.schemas import CreateProjectRequest, BindProjectRequest, RecordContextRequest
    from contitext.operator_v1 import SuspensionRequest
    factory,operator,url=remote
    one,token,credential=key(operator,'one',url)
    _,other,_=key(operator,'two',url)
    repo=Repository(factory,compatibility_workspace='')
    principal=PrincipalIdentity(one.principal_id,'One')
    repo.create_project(principal,CreateProjectRequest(project_id='one/research',display_name='One'))
    repo.bind_project(principal,BindProjectRequest(project_id='one/research',scope_id='s',session_id='s'))
    saved=repo.record_context(principal,RecordContextRequest(project_id='one/research',scope_id='s',session_id='s',
        agent_id=str(one.principal_id),source_kind='test',source_id='one',event_kind='note',payload={'text':'export'},idempotency_key='one'))
    endpoint=url.replace('/mcp','/v1/export/one/research')
    with httpx.Client(trust_env=False) as client:
        assert client.get(endpoint).status_code==401
        assert client.get(endpoint,headers={'Authorization':'Bearer '+other}).status_code==404
        response=client.get(endpoint,headers={'Authorization':'Bearer '+token})
        assert response.status_code==200, response.text
        assert response.json()['events'][0]['event_id']==str(saved.event_id)
        assert client.get(endpoint+'?cursor=invalid',headers={'Authorization':'Bearer '+token}).status_code==422
        operator.suspend(SuspensionRequest(actor='test-operator',operation_id='suspend-export',workspace_id=one.workspace_id,
            owner_principal_id=one.principal_id,suspended=True))
        assert client.get(endpoint,headers={'Authorization':'Bearer '+token}).status_code==404
        operator.revoke_credential(RevokeRequest(actor='test-operator',operation_id='revoke-export',credential_id=credential['credential_id']))
        assert client.get(endpoint,headers={'Authorization':'Bearer '+token}).status_code==401


def test_response_limit_counts_both_sdk_representations():
    from types import SimpleNamespace
    from uuid import uuid4
    from mcp import types
    from contitext.auth import PrincipalIdentity
    from contitext.mcp_server import create_mcp_server
    value=SimpleNamespace(model_dump=lambda **kw: {'summary':'x'*600000})
    service=SimpleNamespace(get_context=lambda *a,**kw: value)
    server=create_mcp_server(service,PrincipalIdentity(uuid4(),'Test'),run_in_threads=True)
    request=types.CallToolRequest(method='tools/call',params=types.CallToolRequestParams(
        name='context_get',arguments={'project_id':'test/project'}))
    response=asyncio.run(server._mcp_server.request_handlers[types.CallToolRequest](request)).root
    assert response.isError
    assert 'response_too_large' in response.content[0].text
    assert len(response.model_dump_json().encode())<1048576


@pytest.mark.parametrize('issuer',['https://issuer.example','https://issuer.example/'])
def test_metadata_preserves_exact_issuer_identifier(issuer, migrated_database_url):
    engine=create_engine(migrated_database_url)
    try:
        with running_server(create_session_factory(engine),issuer=issuer) as url:
            with httpx.Client(trust_env=False) as client:
                metadata=client.get(url.replace('/mcp','/.well-known/oauth-protected-resource/mcp'))
                assert metadata.status_code==200
                assert metadata.json()['authorization_servers']==[issuer]
    finally:
        engine.dispose()
    settings=RemoteSettings(resource_url='https://context.example/mcp',issuer_url=issuer,
        introspection_url='https://issuer.example/introspect/',introspection_client_id='test',introspection_client_secret='test')
    assert settings.issuer_url==issuer
    assert settings.introspection_url.endswith('/introspect/')


def test_stateless_client_version_enforcement_preserves_auth_and_legacy_hosts(remote):
    from contitext import __version__
    from contitext.models import Project
    from sqlalchemy import select
    factory, operator, url = remote
    _, token, _ = key(operator, 'versions', url)
    headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json, text/event-stream',
        'MCP-Protocol-Version': '2025-11-25'}
    init = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
        'protocolVersion': '2025-11-25', 'capabilities': {},
        'clientInfo': {'name': 'contitext-client', 'version': '0.8.0'}}}
    with httpx.Client(trust_env=False) as http:
        assert http.post(url, json=init).status_code == 401
        assert http.post(url, json=init, headers={**headers, 'Authorization': 'Bearer invalid'}).status_code == 401
        error = http.post(url, json=init, headers=headers).json()['error']
        assert error['data']['code'] == 'client_upgrade_required' and '0.9.0' in error['message']
        outdated = {**headers, 'Contitext-Client-Version': '0.8.0', 'Contitext-Connection-Protocol': '1'}
        write = {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
            'params': {'name': 'project_create', 'arguments': {'project_id': 'versions/not-created', 'display_name': 'Never created'}}}
        assert http.post(url, json=write, headers=outdated).json()['error']['data']['minimum_version'] == '0.9.0'
        with factory() as session:
            assert session.scalar(select(Project).where(Project.slug == 'not-created')) is None
        catalog = {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list', 'params': {}}
        compatible = {**outdated, 'Contitext-Client-Version': '0.10.0'}
        result = http.post(url, json=catalog, headers=compatible).json()['result']
        assert len(result['tools']) == 8
        assert result['_meta']['io.contitext/client_compatibility']['status'] == 'update_available'
        bad_protocol = {**compatible, 'Contitext-Client-Version': __version__, 'Contitext-Connection-Protocol': '2'}
        assert http.post(url, json=catalog, headers=bad_protocol).json()['error']['data']['protocol'] is True
        assert len(http.post(url, json=catalog, headers=headers).json()['result']['tools']) == 8


def test_http_handshake_refusal_reaches_client_with_local_upgrade_command(remote, tmp_path, monkeypatch):
    from dataclasses import replace
    import json
    from contitext import versioning as v
    from contitext.session_client import connect
    from contitext.connector import failures
    _, operator, url = remote
    _, token, _ = key(operator, 'future', url)
    credential = tmp_path / 'credential.json'
    credential.write_text(json.dumps({'token': token})); credential.chmod(0o600)
    monkeypatch.setattr(v, '__version__', '0.10.4')
    monkeypatch.setattr(v, 'POLICY', replace(v.POLICY, minimum_client='0.11.0'))
    monkeypatch.setattr(v, 'install_method', lambda: 'homebrew')
    async def run():
        with pytest.raises(Exception) as caught:
            async with connect({'url': url, 'credential_file': str(credential)}):
                pytest.fail('incompatible HTTP connection was accepted')
        errors = [e for e in failures(caught.value) if isinstance(e, v.CompatibilityError)]
        assert errors and errors[0].details['upgrade_command'] == 'brew upgrade contitext'
        assert '0.11.0' in str(errors[0])
    asyncio.run(run())


def test_database_credentials_work_without_an_external_issuer(migrated_database_url, monkeypatch):
    """A self-hosted HTTP /mcp needs no authorization server for ctx_ credentials."""
    monkeypatch.setenv('CONTITEXT_RESOURCE_URL', 'https://context.example/mcp')
    monkeypatch.delenv('CONTITEXT_ISSUER_URL', raising=False)
    assert RemoteSettings.from_env().issuer_url is None
    with pytest.raises(ValueError, match='CONTITEXT_ISSUER_URL'):
        RemoteSettings(resource_url='https://context.example/mcp', introspection_url='https://issuer.example/introspect',
                       introspection_client_id='resource', introspection_client_secret='test-only')
    engine = create_engine(migrated_database_url)
    factory = create_session_factory(engine)
    operator = OperatorV1(factory, allowed_actors=frozenset({'test-operator'}))
    try:
        with running_server(factory, issuer=None) as url:
            _, token, _ = key(operator, 'solo', url)
            with httpx.Client(trust_env=False) as http:
                discovery = http.get(url.replace('/mcp', '/.well-known/oauth-protected-resource/mcp'))
                assert discovery.status_code == 200 and 'authorization_servers' not in discovery.json()
                assert http.post(url, json={}).status_code == 401
            async def listed():
                async with httpx.AsyncClient(headers={'Authorization': 'Bearer ' + token}, trust_env=False) as client:
                    async with streamable_http_client(url, http_client=client) as (read, write, _):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            return (await session.call_tool('project_list', {})).isError
            assert asyncio.run(listed()) is False
    finally:
        engine.dispose()


def test_http_timeline_for_context_log_on_the_deployed_server(remote, tmp_path):
    # `contitext context log` reads this route on the server process deployments run.
    from contitext import context_cli
    from contitext.instance import instance_id
    from contitext.resolution import ResolutionError
    from contitext.auth import PrincipalIdentity
    from contitext.repository import Repository
    from contitext.schemas import CreateProjectRequest, BindProjectRequest, RecordContextRequest
    factory,operator,url=remote
    one,token,_=key(operator,'one',url)
    _,other,_=key(operator,'two',url)
    repo=Repository(factory,compatibility_workspace='')
    principal=PrincipalIdentity(one.principal_id,'One')
    repo.create_project(principal,CreateProjectRequest(project_id='one/research',display_name='One'))
    repo.bind_project(principal,BindProjectRequest(project_id='one/research',scope_id='s',session_id='s'))
    for n,kind in enumerate(('note','decision','note')):
        repo.record_context(principal,RecordContextRequest(project_id='one/research',scope_id='s',session_id='s',
            agent_id=str(one.principal_id),source_kind='test',source_id=f'e{n}',event_kind=kind,
            payload={'text':f'entry {n}'},idempotency_key=f'e{n}'))
    endpoint=url.replace('/mcp','/v1/projects/one/research/events')
    pins={'x-contitext-instance':str(instance_id(factory)),'x-contitext-principal':str(one.principal_id)}
    with httpx.Client(trust_env=False) as client:
        assert client.get(endpoint).status_code==401
        assert client.get(endpoint,headers={'Authorization':'Bearer '+other}).status_code==404
        page=client.get(endpoint+'?limit=2',headers={'Authorization':'Bearer '+token})
        assert page.status_code==200, page.text
        assert [e['payload']['text'] for e in page.json()['events']]==['entry 2','entry 1']
        assert {k:page.headers[k] for k in pins}==pins
        rest=client.get(endpoint,params={'cursor':page.json()['next_cursor']},headers={'Authorization':'Bearer '+token})
        assert [e['payload']['text'] for e in rest.json()['events']]==['entry 0']
        assert client.get(endpoint+'?cursor=invalid',headers={'Authorization':'Bearer '+token}).status_code==422
        assert client.get(endpoint+'?kind=status',headers={'Authorization':'Bearer '+token}).status_code==422
        wrong={'Authorization':'Bearer '+token,'x-contitext-principal':str(uuid4())}
        assert client.get(endpoint,headers=wrong).status_code==409
    credential=tmp_path/'token.json'
    credential.write_text(json.dumps({'token':token}))
    credential.chmod(0o600)
    profile={'url':url,'credential_file':str(credential),
             '_contitext':{'instance_id':pins['x-contitext-instance'],'principal_id':str(one.principal_id)}}
    decisions=context_cli.events(profile,'one/research',kinds=['decision'])
    assert [e['payload']['text'] for e in decisions['events']]==['entry 1']
    with pytest.raises(ResolutionError,match='identity did not match'):
        context_cli.events({**profile,'_contitext':{**profile['_contitext'],'principal_id':str(uuid4())}},'one/research')
