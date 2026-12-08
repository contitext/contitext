#!/usr/bin/env python3
"""Exercise one candidate image with a disposable DB; never touch a supplied DB.

Requires Docker and the installed candidate wheel (official MCP/httpx client).
Creates unique containers/network, binds HTTP only to loopback, fences writers,
restores a dump into a second database, and removes only resources it created.
"""
import argparse
import asyncio
import json
import secrets
import socket
import subprocess
import time

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

SETUP = '''
import os
from datetime import datetime,timedelta,timezone
from sqlalchemy import create_engine,text
from contitext.db import create_session_factory
from contitext.database_roles import grant_runtime_access
from contitext.operator_v1 import OperatorV1,ProvisionRequest,CredentialRequest
from contitext.auth import GRANT_OPERATIONS
engine=create_engine(os.environ['DATABASE_URL'])
with engine.begin() as c:
    c.execute(text('REVOKE CREATE ON SCHEMA public FROM PUBLIC'))
    # A random hexadecimal disposable-test password, never operator input.
    password=os.environ['RUNTIME_PASSWORD']
    assert all(ch in '0123456789abcdef' for ch in password)
    c.execute(text("CREATE ROLE image_runtime LOGIN PASSWORD '"+password+"'"))
    grant_runtime_access(c,'image_runtime')
op=OperatorV1(create_session_factory(engine),allowed_actors=frozenset({'image-test'}))
owner=op.provision(ProvisionRequest(actor='image-test',operation_id='provision',issuer='https://issuer.example',
    subject='image-test',principal_name='Image test',workspace_slug='image-test',workspace_name='Image test'))
op.issue_credential(CredentialRequest(actor='image-test',operation_id='credential',principal_id=owner.principal_id,
    name='Image test',token=os.environ['TEST_TOKEN'],resource=os.environ['CONTITEXT_RESOURCE_URL'],
    workspace_ids={owner.workspace_id},operations=GRANT_OPERATIONS,expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
engine.dispose()
'''
INVENTORY = '''
import json,os
from contitext.upgrade import inspect_upgrade
report=inspect_upgrade(os.environ['DATABASE_URL'])
assert report['ok']
print(json.dumps(report['tables'],sort_keys=True))
'''


def run(*args, input=None, check=True):
    try:
        result = subprocess.run(args, input=input, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    except subprocess.TimeoutExpired:
        raise RuntimeError('candidate image step timed out: ' + ' '.join(args[:2])) from None
    if check and result.returncode:
        # Do not echo command arguments, environment, context or database logs.
        raise RuntimeError('candidate image step failed: ' + ' '.join(args[:2]))
    return result.stdout


def main(image, platform):
    from contitext.versioning import BUILD, RUNTIME_KEY
    image_info = json.loads(run('docker', 'image', 'inspect', image))[0]
    labels = image_info['Config']['Labels']
    prefix = 'contitext-image-test-' + secrets.token_hex(5)
    database, runtime = prefix + '-db', prefix + '-runtime'
    admin_password, runtime_password, token = secrets.token_hex(24), secrets.token_hex(24), 'ctx_' + secrets.token_hex(32)
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    url = f'http://127.0.0.1:{port}/mcp'
    admin_url = f'postgresql+psycopg://image_operator:{admin_password}@{database}:5432/core_test'
    runtime_url = f'postgresql+psycopg://image_runtime:{runtime_password}@{database}:5432/core_test'
    def execute(source, db_url, extra=()):
        return run('docker','run','--rm','-i','--platform',platform,'--network',prefix,
            '--env','DATABASE_URL='+db_url,*extra,'--entrypoint','python',image,'-',input=source.encode())
    def start(db_url):
        run('docker','run','-d','--name',runtime,'--platform',platform,'--network',prefix,
            '--read-only','--tmpfs','/tmp:rw,noexec,nosuid,size=16m','--cap-drop','ALL',
            '--security-opt','no-new-privileges','-p',f'127.0.0.1:{port}:8000',
            '--env','CONTITEXT_UPDATE_CHECK=0','--env','DATABASE_URL='+db_url,'--env','CONTITEXT_RESOURCE_URL='+url,
            '--env','CONTITEXT_ISSUER_URL=https://issuer.example',image)
        with httpx.Client(trust_env=False,timeout=2) as client:
            for _ in range(90):
                try:
                    if client.get(url.replace('/mcp','/health/ready')).status_code == 200:
                        build = client.get(url.replace('/mcp', '/version')).json()
                        assert build['version'] == labels['org.opencontainers.image.version'] == BUILD['version']
                        assert set(build) == {'version', 'protocols', 'compatibility'}
                        return
                except httpx.HTTPError:
                    pass
                time.sleep(.5)
        raise RuntimeError('candidate HTTP runtime did not become ready')
    async def smoke(write):
        async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token},trust_env=False) as http:
            async with streamable_http_client(url,http_client=http) as (read,send,_):
                async with ClientSession(read,send) as session:
                    initialized = await session.initialize()
                    assert initialized.serverInfo.version == BUILD['version']
                    catalog=await session.list_tools()
                    assert len(catalog.tools)==8
                    details = catalog.meta[RUNTIME_KEY]
                    assert details['commit'] == labels['org.opencontainers.image.revision'] == BUILD['commit']
                    assert details['built_at'] == BUILD['built_at'] and details['dirty'] is False
                    assert details['update']['status'] == 'disabled'
                    async def call(name,**args):
                        result=await session.call_tool(name,args)
                        assert not result.isError, 'candidate MCP call failed: '+name
                        return result.structuredContent
                    if write:
                        await call('project_create',project_id='image-test/research',display_name='Image test')
                        await call('project_bind',project_id='image-test/research',scope_id='image-test',session_id='image-test')
                        request=dict(project_id='image-test/research',scope_id='image-test',session_id='image-test',
                            agent_id=catalog.meta['io.contitext/principal_id'],source_kind='image-test',source_id='write',idempotency_key='write')
                        saved=await call('context_record',**request,event_kind='note',payload={'summary':'image migration restore test'})
                        assert (await call('context_record',**request,event_kind='note',payload={'summary':'image migration restore test'}))['event_id']==saved['event_id']
                        await call('context_handoff',**{**request,'idempotency_key':'handoff'},summary='Image test',next_action='Verify restore')
                    binding=await call('project_current',scope_id='image-test')
                    assert binding['project_id']=='image-test/research'
                    assert (await call('context_search',project_id='image-test/research',query='migration'))['results']
                    assert (await call('context_get',project_id='image-test/research'))['latest_handoff']
                    assert len((await call('project_list'))['projects'])==1
            response=await http.get(url.replace('/mcp','/v1/export/image-test/research'))
            assert response.status_code==200
            exported=response.json()
            assert len(exported['events'])==2 and exported['next_cursor'] is None
            return {'binding':binding,'export':exported}
    try:
        run('docker','network','create',prefix)
        run('docker','run','-d','--name',database,'--network',prefix,
            '--tmpfs','/var/lib/postgresql:rw,nosuid,size=256m',
            '--env','POSTGRES_USER=image_operator','--env','POSTGRES_PASSWORD='+admin_password,
            '--env','POSTGRES_DB=core_test','postgres:18-bookworm')
        for _ in range(90):
            result=subprocess.run(['docker','exec',database,'pg_isready','-U','image_operator','-d','core_test'],capture_output=True)
            if result.returncode==0:break
            time.sleep(.5)
        else:raise RuntimeError('disposable PostgreSQL did not become ready')
        run('docker','run','--rm','--platform',platform,'--network',prefix,'--env','DATABASE_URL='+admin_url,image,'server','upgrade')
        execute(SETUP,admin_url,('--env','RUNTIME_PASSWORD='+runtime_password,'--env','TEST_TOKEN='+token,'--env','CONTITEXT_RESOURCE_URL='+url))
        start(runtime_url)
        before=asyncio.run(smoke(True))
        run('docker','rm','-f',runtime)  # Fence the only runtime writer before backup.
        inventory=execute(INVENTORY,admin_url)
        dump=run('docker','exec',database,'pg_dump','-U','image_operator','-d','core_test','--format=custom')
        run('docker','exec',database,'createdb','-U','image_operator','core_restore')
        run('docker','exec','-i',database,'pg_restore','-U','image_operator','-d','core_restore','--exit-on-error',input=dump)
        assert execute(INVENTORY,admin_url.replace('/core_test','/core_restore'))==inventory
        start(runtime_url.replace('/core_test','/core_restore'))
        assert asyncio.run(smoke(False))==before
        print(json.dumps({'ok':True,'image':image,'platform':platform,'checks':['migration','runtime-role','eight-tools','idempotency','export','backup-restore']}))
    finally:
        run('docker','rm','-fv',runtime,database,check=False)
        run('docker','network','rm',prefix,check=False)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image')
    parser.add_argument('--platform',choices=['linux/amd64','linux/arm64'],required=True)
    args=parser.parse_args()
    main(args.image,args.platform)
