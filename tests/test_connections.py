"""Named profiles never infer an instance, account or project from a label."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from alembic import command
from mcp import types
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from contitext.cli import main
from contitext.connections import (catalog_identity, client_config, enroll, entry_for, list_connections,
    load_registry, rename, selected_for_cli, select_default)
from contitext.db import create_session_factory
from contitext.instance import instance_id
from contitext.models import CoreInstance
from contitext.operator_v1 import OperatorV1, CredentialRequest
from contitext.repository import Repository
from contitext.auth import PrincipalIdentity, GRANT_OPERATIONS
from contitext.resolution import ResolutionError, connection_key, load_connection
from contitext.schemas import CreateProjectRequest
from contitext.session_client import ConnectionIdentityError, call, connect, verify_connection
from test_hosting_identity import provision
from test_migrations import alembic_config
from test_remote_mcp import running_server


def private_json(path, data):
    path.write_text(json.dumps(data)); path.chmod(0o600)
    return path


@contextmanager
def peer_factory(database_url, monkeypatch):
    url = make_url(database_url)
    database = 'contitext_connection_peer_test_' + uuid4().hex[:12]
    admin = create_engine(url.set(database='postgres'), isolation_level='AUTOCOMMIT',
                          connect_args={'client_encoding': 'utf8'})
    peer = None
    with admin.connect() as connection:
        connection.execute(text('CREATE DATABASE ' + database + " TEMPLATE template0 ENCODING 'UTF8'"))
    try:
        peer_url = url.set(database=database).render_as_string(hide_password=False)
        with monkeypatch.context() as environment:
            environment.setenv('CONTITEXT_TEST_DATABASE_URL', peer_url)
            command.upgrade(alembic_config(), 'head')
        peer = create_engine(peer_url)
        yield create_session_factory(peer)
    finally:
        if peer is not None: peer.dispose()
        with admin.connect() as connection:
            connection.execute(text('DROP DATABASE ' + database + ' WITH (FORCE)'))
        admin.dispose()


def endpoint(factory, url, directory, label):
    operator = OperatorV1(factory, allowed_actors=frozenset({'test-operator'}))
    owner = provision(operator, subject='alice', workspace='team')
    principal = PrincipalIdentity(owner.principal_id, 'Alice')
    Repository(factory, compatibility_workspace='').create_project(principal,
        CreateProjectRequest(project_id='team/website', display_name=label))
    token = 'ctx_' + uuid4().hex + uuid4().hex
    operator.issue_credential(CredentialRequest(actor='test-operator', operation_id='credential',
        principal_id=owner.principal_id, name='Test credential', token=token, resource=url,
        workspace_ids={owner.workspace_id}, operations=GRANT_OPERATIONS,
        expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
    secret = private_json(directory/(label+'-token.json'), {'token':token})
    source = private_json(directory/(label+'-source.json'), {'url':url, 'credential_file':str(secret)})
    return source, owner


def test_concurrent_instances_default_rename_and_remote_cli_do_not_rebind(migrated_database_url,monkeypatch,tmp_path,capsys):
    engine = create_engine(migrated_database_url)
    factory = create_session_factory(engine)
    registry = tmp_path/'connections.json'
    try:
        with peer_factory(migrated_database_url,monkeypatch) as peer:
            with running_server(factory) as first_url, running_server(peer) as second_url:
                first_source, first_owner = endpoint(factory,first_url,tmp_path,'Private')
                second_source, second_owner = endpoint(peer,second_url,tmp_path,'Hosted')
                first_id, second_id = instance_id(factory), instance_id(peer)
                assert first_id != second_id
                async def scenario():
                    await enroll(registry,'private',first_source,str(first_id),str(first_owner.principal_id))
                    await enroll(registry,'hosted',second_source,str(second_id),str(second_owner.principal_id))
                    _, old_entry, private = entry_for(registry,'private')
                    _, _, hosted = entry_for(registry,'hosted')
                    key = connection_key(private)
                    async with connect(private) as p, connect(hosted) as h:
                        await call(p,'project_bind',{'project_id':'team/website','scope_id':'same-chat','session_id':'session'})
                        select_default(registry,'hosted')
                        rename(registry,'private','work')
                        assert entry_for(registry,'work')[1]['profile']==old_entry['profile']
                        assert connection_key(entry_for(registry,'work')[2])==key
                        assert (await call(p,'project_current',{'scope_id':'same-chat'}))['project_id']=='team/website'
                        assert (await h.call_tool('project_current',{'scope_id':'same-chat'})).isError
                        result=await call(p,'context_record',{'project_id':'team/website','scope_id':'same-chat','session_id':'session',
                            'agent_id':'test','source_kind':'test','source_id':'one','event_kind':'note',
                            'payload':{'summary':'Only private'},'idempotency_key':'same-key'})
                        assert result['principal_id']==str(first_owner.principal_id)
                        assert (await call(h,'context_search',{'project_id':'team/website','query':'Only private'}))['results']==[]
                    return private,hosted
                private,hosted=asyncio.run(scenario())
                # Remote commands do not require or fall back to the local DB.
                monkeypatch.setenv('DATABASE_URL','postgresql://invalid@127.0.0.1:1/do-not-connect')
                main(['--json', '--connections-file',str(registry),'project','list','--connection','work'])
                listed=json.loads(capsys.readouterr().out)
                assert listed['instance_id']==str(first_id) and listed['projects'][0]['display_name']=='Private'
                main(['--json', '--connections-file',str(registry),'project','create','team/remote-created','--name','Created'])
                created=json.loads(capsys.readouterr().out)
                assert created['instance_id']==str(second_id) and created['project_id']=='team/remote-created'
                with pytest.raises(SystemExit) as error:
                    main(['--json', '--connections-file',str(registry),'workspace','list'])
                assert error.value.code==2 and '--local-operator' in json.loads(capsys.readouterr().out)['error']
                with pytest.raises(SystemExit):
                    main(['--json', '--connections-file',str(registry),'project','list','--connection','missing'])
                assert 'registered connection' in json.loads(capsys.readouterr().out)['error']
                config=client_config(registry)
                assert set(config['mcpServers'])=={'contitext-work','contitext-hosted'}
                assert list_connections(registry)['connections'][0]['default'] is True
                assert registry.stat().st_mode & 0o777 == 0o600
                # A profile edit cannot replace the enrolled account invisibly.
                profile_path=Path(entry_for(registry,'work')[1]['profile'])
                data=json.loads(profile_path.read_text());data['identity']['principal_id']=str(second_owner.principal_id)
                private_json(profile_path,data)
                with pytest.raises(ResolutionError,match='identity changed'):entry_for(registry,'work')
    finally:engine.dispose()


def test_exact_confirmation_and_instance_metadata_survive_restart(migrated_database_url,tmp_path):
    engine=create_engine(migrated_database_url);factory=create_session_factory(engine)
    registry=tmp_path/'connections.json'
    try:
        expected=instance_id(factory)
        restarted=create_engine(migrated_database_url)
        try:
            assert instance_id(create_session_factory(restarted))==expected
        finally:
            restarted.dispose()
        with running_server(factory) as url:
            source,owner=endpoint(factory,url,tmp_path,'One')
            with pytest.raises(ResolutionError,match='confirmation'):
                asyncio.run(enroll(registry,'private',source,str(uuid4()),str(owner.principal_id)))
            assert not registry.exists()
            asyncio.run(enroll(registry,'private',source,str(expected),str(owner.principal_id)))
            _,_,profile=entry_for(registry,'private')
            assert load_connection(source)=={k:v for k,v in profile.items() if not k.startswith('_contitext')}
            assert '_contitext' not in load_connection(source)
            with pytest.raises(ResolutionError,match='unavailable'):
                asyncio.run(enroll(registry,'private',source,str(expected),str(owner.principal_id)))
            assert len(load_registry(registry)['connections'])==1
    finally:engine.dispose()


def test_pinned_sessions_reject_changed_or_missing_identity_before_calls():
    class Client:
        def __init__(self,meta):self.meta=meta
        async def list_tools(self):return types.ListToolsResult(tools=[],_meta=self.meta)
    instance,principal=str(uuid4()),str(uuid4())
    profile={'_contitext':{'connection_id':str(uuid4()),'instance_id':instance,'principal_id':principal}}
    metadata={'io.contitext/instance_id':instance,'io.contitext/principal_id':principal,'io.contitext/connection_protocol':1}
    asyncio.run(verify_connection(Client(metadata),profile))
    for changed in [dict(metadata,**{'io.contitext/instance_id':str(uuid4())}),
                    dict(metadata,**{'io.contitext/principal_id':str(uuid4())}),
                    {'io.contitext/principal_id':principal}]:
        with pytest.raises(ConnectionIdentityError):asyncio.run(verify_connection(Client(changed),profile))
    assert catalog_identity(types.ListToolsResult(tools=[],_meta={'io.contitext/principal_id':principal}))['verified'] is False
    with pytest.raises(ResolutionError):catalog_identity(types.ListToolsResult(tools=[],_meta={**metadata,'io.contitext/connection_protocol':True}))
    # Legacy profiles do not invent an instance UUID or require new metadata.
    asyncio.run(verify_connection(Client({}),{'command':'synthetic'}))


def test_registry_permissions_validation_and_cli_default_are_explicit(tmp_path):
    registry=tmp_path/'connections.json'
    assert list_connections(registry)=={'connections':[]}
    args=SimpleNamespace(connections_file=registry,local_operator=False,connection=None)
    assert selected_for_cli(args) is None
    with pytest.raises(ResolutionError):selected_for_cli(SimpleNamespace(**{**vars(args),'connection':'missing'}))
    private_json(registry,{'version':1,'default':None,'connections':{}})
    registry.chmod(0o644)
    with pytest.raises(ResolutionError):load_registry(registry)
    registry.chmod(0o600)
    alias=tmp_path/'alias.json';alias.symlink_to(registry)
    with pytest.raises(ResolutionError):load_registry(alias)
    private_json(registry,{'version':1,'default':str(uuid4()),'connections':{}})
    with pytest.raises(ResolutionError,match='default'):load_registry(registry)
    profile=private_json(tmp_path/'bad-profile.json',{'version':2,'identity':{},'transport':[]})
    with pytest.raises(ResolutionError):load_connection(profile)


def test_instance_change_is_detected_by_upgrade_inventory(migrated_database_url,tmp_path,monkeypatch,capsys):
    from contitext.upgrade import inspect_upgrade,write_snapshot,compare_snapshot
    before=inspect_upgrade(migrated_database_url)
    baseline=tmp_path/'before.json';write_snapshot(before,baseline)
    assert before['instance_id']
    monkeypatch.setenv('DATABASE_URL',migrated_database_url)
    main(['--json', '--local-operator','instance','show'])
    assert json.loads(capsys.readouterr().out)['instance_id']==before['instance_id']
    with pytest.raises(SystemExit):
        main(['--json', '--local-operator','instance','fork','--expect-instance',str(uuid4())])
    assert 'no identity changed' in json.loads(capsys.readouterr().out)['error']
    assert inspect_upgrade(migrated_database_url)['instance_id']==before['instance_id']
    main(['--json', '--local-operator','instance','fork','--expect-instance',before['instance_id']])
    changed=json.loads(capsys.readouterr().out)['instance_id']
    after=inspect_upgrade(migrated_database_url)
    assert changed==after['instance_id'] and changed!=before['instance_id']
    compare_snapshot(after,baseline)
    assert not after['comparison']['matches'] and after['comparison']['different']==['instance_id']


def test_supervised_stdio_hook_verifies_enrolled_identity(migrated_database_url,monkeypatch,tmp_path):
    import sys
    import contitext
    from test_cli import cli, BIN_DIR
    from contitext.hook_transport import hook_connection
    from contitext.connector import failures
    monkeypatch.setenv('DATABASE_URL',migrated_database_url)
    server=tmp_path/'hook-server.env'
    initialized=cli('--json','init','--project','demo','--output',str(server),cwd=tmp_path)
    assert initialized.returncode==0
    assert cli('--env-file',str(server),'admin','seed','--if-empty',cwd=tmp_path).returncode==0
    engine=create_engine(migrated_database_url)
    try:
        # The supervised transport deliberately does not inherit PYTHONPATH.
        # Point this source test explicitly at the candidate package; installed
        # launcher acceptance separately runs with the packaged interpreter.
        launcher=tmp_path/'candidate.py'
        launcher.write_text('import sys\nsys.path.insert(0,'+repr(str(Path(contitext.__file__).parents[1]))+')\n'
                            'from contitext.cli import main\nmain()\n')
        profile={'command':sys.executable,'args':[str(launcher),'--env-file',str(server),'mcp'],
                 '_contitext':{'connection_id':str(uuid4()),
                 'instance_id':str(instance_id(create_session_factory(engine))),
                 'principal_id':json.loads(initialized.stdout)['principal_id']}}
        async def scenario():
            async with hook_connection(profile) as client:
                assert not (await client.call_tool('project_list',{})).isError
            profile['_contitext']['instance_id']=str(uuid4())
            with pytest.raises(Exception) as error:
                async with hook_connection(profile):
                    pytest.fail('unverified hook session must not be yielded')
            assert any(isinstance(item,ConnectionIdentityError) for item in failures(error.value))
        asyncio.run(scenario())
    finally:engine.dispose()
