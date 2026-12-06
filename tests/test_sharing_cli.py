"""Named remote CLI exercises real HTTP management and uncertain outcomes."""
import asyncio
from contextlib import contextmanager
from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select,func

from contitext.cli import main
from contitext.connections import enroll,entry_for,select_default
from contitext.credentials import issue,DatabaseTokenStore
from contitext.instance import instance_id
from contitext.management_v1 import ManagementV1,ProjectAccessChange
from contitext.models import ManagementOperation,ProjectACL
from test_actors import actors
from test_connections import private_json
from test_management import MANAGE,access_request
from test_remote_mcp import running_server


@contextmanager
def enrolled(actors,tmp_path):
    ids,factory,repo,credential=actors
    registry=tmp_path/'connections.json'
    with running_server(factory) as url:
        identities={}
        for name in ('human','other'):
            with factory.begin() as session:
                _,token=issue(session,ids[name],'Test',expires_at=datetime.now(timezone.utc)+timedelta(hours=1),
                    workspace_ids={ids['workspace']},operations=MANAGE,resource=url,authorization_policy='collaboration-v1')
            identities[name]=DatabaseTokenStore(factory,resource=url).resolve(token)
            secret=private_json(tmp_path/(name+'-token.json'),{'token':token})
            source=private_json(tmp_path/(name+'-source.json'),{'url':url,'credential_file':str(secret)})
            asyncio.run(enroll(registry,name,source,str(instance_id(factory)),str(ids[name])))
        yield ids,factory,registry,identities


def flags(request):
    return ['--operation-id',str(request.operation_id),'--expect-membership-revision',str(request.expected_membership_revision),
        '--expect-access-revision',str(request.expected_access_revision),'--expect-member-generation',str(request.expected_membership_generation)]


def test_named_sharing_cli_uses_exact_account_and_never_local_database(actors,tmp_path,capsys,monkeypatch):
    with enrolled(actors,tmp_path) as (ids,factory,registry,identities):
        monkeypatch.setenv('DATABASE_URL','postgresql://invalid@127.0.0.1:1/do-not-connect')
        select_default(registry,'other')
        prefix=['--connections-file',str(registry),'sharing']
        main(['--json', *prefix,'project','list','team/project'])
        result=json.loads(capsys.readouterr().out)
        assert result['principal_id']==str(ids['other']) and result['connection']=='other'
        with pytest.raises(SystemExit):main(['--json', *prefix,'workspace','list','team'])
        assert 'unavailable' in json.loads(capsys.readouterr().out)['error']
        main(['--json', *prefix,'workspace','list','team','--connection','human'])
        assert json.loads(capsys.readouterr().out)['principal_id']==str(ids['human'])
        api=ManagementV1(factory)
        request=access_request(api.access(identities['other'],'team/project'),ids['reader'],'writer')
        command=[*prefix,'project','grant','team/project',str(ids['reader']),'--role','writer',*flags(request)]
        main(['--json', *command]);receipt=json.loads(capsys.readouterr().out)['result']
        main(['--json', *command]);assert json.loads(capsys.readouterr().out)['result']==receipt
        with factory() as session:assert session.get(ProjectACL,(ids['project'],ids['reader'])).role=='writer'
        with pytest.raises(SystemExit):main(['--json', '--local-operator',*prefix,'project','list','team/project'])
        assert 'remote human connection' in json.loads(capsys.readouterr().out)['error']


@pytest.mark.parametrize('fault',['lost_ack','wrong_response_identity'])
def test_cli_lost_response_keeps_one_operation_and_reconciles_exact_receipt(actors,tmp_path,capsys,monkeypatch,fault):
    from contitext import sharing_cli
    with enrolled(actors,tmp_path) as (ids,factory,registry,identities):
        api=ManagementV1(factory)
        request=access_request(api.access(identities['human'],'team/project'),ids['reader'],'writer')
        command=['--connections-file',str(registry),'sharing','project','grant','team/project',str(ids['reader']),
            '--connection','human','--role','writer',*flags(request)]
        calls=[];lost=[True]
        def transport(http_request):
            calls.append(http_request)
            parsed=ProjectAccessChange.model_validate_json(http_request.content)
            result=api.change_access(identities['human'],'team/project',parsed)
            if lost[0] and fault=='lost_ack':raise httpx.ReadError('synthetic lost acknowledgement')
            return httpx.Response(200,json=result.model_dump(mode='json'),headers={
                'x-contitext-instance':str(uuid4() if lost[0] else instance_id(factory)),'x-contitext-principal':str(ids['human'])})
        real_client=httpx.Client
        monkeypatch.setattr(sharing_cli.httpx,'Client',lambda **kwargs:real_client(transport=httpx.MockTransport(transport),**kwargs))
        with pytest.raises(SystemExit):main(['--json', *command])
        assert 'outcome may be unknown' in json.loads(capsys.readouterr().out)['error'] and len(calls)==1
        with factory() as session:
            assert session.get(ProjectACL,(ids['project'],ids['reader'])).role=='writer'
            assert session.scalar(select(func.count()).select_from(ManagementOperation))==1
        lost[0]=False
        main(['--json', *command])
        assert json.loads(capsys.readouterr().out)['result']['operation_id']==str(request.operation_id)
        assert len(calls)==2
        with factory() as session:assert session.scalar(select(func.count()).select_from(ManagementOperation))==1


def test_cli_rejects_stdio_without_launching_it_or_falling_back(actors,tmp_path,capsys):
    with enrolled(actors,tmp_path) as (ids,factory,registry,identities):
        _,entry,_=entry_for(registry,'human')
        path=Path(entry['profile']);data=json.loads(path.read_text())
        data['transport']={'command':'must-not-launch-this-command','args':[]}
        private_json(path,data)
        with pytest.raises(SystemExit):main(['--connections-file',str(registry),'sharing','project','list','team/project','--connection','human'])
        assert 'stdio connection has no management route' in capsys.readouterr().err


@pytest.mark.parametrize('when',['before_preflight','after_preflight'])
def test_cli_identity_changed_before_send_cannot_mutate(actors,tmp_path,capsys,monkeypatch,when):
    from contitext.models import CoreInstance
    with enrolled(actors,tmp_path) as (ids,factory,registry,identities):
        api=ManagementV1(factory)
        request=access_request(api.access(identities['human'],'team/project'),ids['reader'],'writer')
        if when=='before_preflight':
            with factory.begin() as session:session.get(CoreInstance,1).instance_id=uuid4()
        else:
            from contitext import sharing_cli
            original=sharing_cli.inspect_profile
            async def changed_after_handshake(*args,**kwargs):
                result=await original(*args,**kwargs)
                with factory.begin() as session:session.get(CoreInstance,1).instance_id=uuid4()
                return result
            monkeypatch.setattr(sharing_cli,'inspect_profile',changed_after_handshake)
        with pytest.raises(SystemExit):main(['--connections-file',str(registry),'sharing','project','grant','team/project',str(ids['reader']),
            '--connection','human','--role','writer',*flags(request)])
        capsys.readouterr()
        with factory() as session:
            assert session.get(ProjectACL,(ids['project'],ids['reader'])).role=='reader'
            assert session.scalar(select(func.count()).select_from(ManagementOperation))==0
