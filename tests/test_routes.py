"""Conversation routes are explicit, durable and independent of CLI aliases."""
import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine

from contitext.connections import enroll, entry_for, rename, select_default
from contitext.connector import Connector, RecoveryPolicy
from contitext.db import create_session_factory
from contitext.instance import instance_id
from contitext.routes import current, select, RouteError
from contitext.session_client import call, connect
from test_connections import peer_factory, endpoint, private_json
from test_connector import eventually
from test_remote_mcp import running_server


@pytest.fixture
def pair(migrated_database_url,monkeypatch,tmp_path):
    engine=create_engine(migrated_database_url)
    factory=create_session_factory(engine)
    registry=tmp_path/'connections.json'
    try:
        with peer_factory(migrated_database_url,monkeypatch) as peer:
            with running_server(factory) as first, running_server(peer) as second:
                source,a=endpoint(factory,first,tmp_path,'Private')
                other,b=endpoint(peer,second,tmp_path,'Hosted')
                asyncio.run(enroll(registry,'private',source,str(instance_id(factory)),str(a.principal_id)))
                asyncio.run(enroll(registry,'hosted',other,str(instance_id(peer)),str(b.principal_id)))
                yield registry,entry_for(registry,'private')[2],entry_for(registry,'hosted')[2]
    finally:engine.dispose()


def handoff(tmp_path,route):
    b=route['binding']
    return private_json(tmp_path/'handoff.json',{
        'project_id':b['project_id'],'scope_id':b['scope_id'],'session_id':'session',
        'agent_id':b['principal_id'],'source_kind':'test','source_id':'switch-work',
        'summary':'Finished on original instance','next_action':'Continue on selected instance',
        'completed':[],'current':[],'blockers':[],'idempotency_key':'switch-handoff',
        'expected_binding_updated_at':b['updated_at']})


def test_explicit_selection_default_rename_guards_and_old_handoff(pair,tmp_path):
    registry,private,hosted=pair
    async def scenario():
        assert current(registry,'chat')['route'] is None
        select_default(registry,'hosted')
        chosen=await select(registry,None,'default-chat','session','team/website','unbound')
        assert chosen['connection']=='hosted' and chosen['selection_source']=='default'
        assert chosen['notice']=='Using default connection hosted'
        assert current(registry,'chat')['route'] is None
        first=await select(registry,'private','chat','session','team/website','unbound')
        route=first['route']
        assert first['context']['overview']['project_id']=='team/website'
        rename(registry,'private','work')
        assert current(registry,'chat')['route']==route
        policy=RecoveryPolicy(connect_timeout=2,request_timeout=2,heartbeat_interval=.1,retry_delays=(.05,))
        async with Connector(private,policy=policy) as p, Connector(hosted,policy=policy) as h:
            await eventually(lambda:p.client is not None and h.client is not None)
            args={'project_id':'team/website','route_scope_id':'chat'}
            assert not (await p.call('context_get',args)).isError
            assert (await h.call('context_get',args)).isError
            assert (await p.call('context_get',{'project_id':'team/website'})).isError
            assert (await p.call('project_bind',{'scope_id':'chat','session_id':'s','project_id':'team/website'})).isError
            with pytest.raises(RouteError,match='unsaved'):
                await select(registry,'hosted','chat','session','team/website',route['revision'])
            assert current(registry,'chat')['route']==route
            result=await select(registry,'hosted','chat','session','team/website',route['revision'],handoff=handoff(tmp_path,route))
            assert result['previous_handoff_event_id']
            assert result['route']['identity']==hosted['_contitext']
            assert (await p.call('context_get',args)).isError
            assert not (await h.call('context_get',args)).isError
            request={'project_id':'team/website','scope_id':'chat','session_id':'session',
                     'agent_id':'untrusted-label','source_kind':'test','source_id':'after-switch',
                     'event_kind':'note','payload':{'summary':'Only new target'},'idempotency_key':'after-switch'}
            assert (await p.call('context_record',request)).isError
            assert not (await h.call('context_record',request)).isError
        async with connect(private) as old:
            context=await call(old,'context_get',{'project_id':'team/website'})
            assert context['latest_handoff']['event_id']==result['previous_handoff_event_id']
            assert (await call(old,'context_search',{'project_id':'team/website','query':'Only new target'}))['results']==[]
        with pytest.raises(RouteError,match='changed'):
            await select(registry,'work','chat','session','team/website',route['revision'],no_unsaved_work=True)
    asyncio.run(scenario())


def test_destination_read_failure_preserves_route_and_exposes_created_binding(pair,monkeypatch):
    import contitext.routes as implementation
    registry,private,hosted=pair
    async def scenario():
        initial=await select(registry,'private','chat','session','team/website','unbound')
        route=initial['route']
        original=implementation.call
        reads=0
        async def fail_after_bind(client,name,args):
            nonlocal reads
            if name=='context_get':
                reads+=1
                if reads==2:raise ConnectionError('synthetic response loss')
            return await original(client,name,args)
        monkeypatch.setattr(implementation,'call',fail_after_bind)
        with pytest.raises(RouteError) as error:
            await select(registry,'hosted','chat','session','team/website',route['revision'],no_unsaved_work=True)
        import json
        outcome=json.loads(str(error.value))
        assert outcome['route_unchanged'] and outcome['phase']=='target_read'
        assert outcome['target_binding']['project_id']=='team/website'
        assert current(registry,'chat')['route']==route
        async with connect(hosted) as client:
            assert await call(client,'project_current',{'scope_id':'chat'})==outcome['target_binding']
        monkeypatch.setattr(implementation,'call',original)
        retried=await select(registry,'hosted','chat','session','team/website',route['revision'],no_unsaved_work=True)
        assert retried['route']['binding']==outcome['target_binding']
    asyncio.run(scenario())


def test_lost_handoff_ack_reconciles_only_on_original_target(pair,monkeypatch,tmp_path):
    import contitext.routes as implementation
    registry,private,hosted=pair
    async def scenario():
        route=(await select(registry,'private','chat','session','team/website','unbound'))['route']
        request=handoff(tmp_path,route)
        original=implementation.call
        event=None
        async def lose_ack(client,name,args):
            nonlocal event
            result=await original(client,name,args)
            if name=='context_handoff':
                event=result['event_id']
                raise ConnectionError('synthetic lost acknowledgement')
            return result
        monkeypatch.setattr(implementation,'call',lose_ack)
        with pytest.raises(RouteError,match='old_handoff'):
            await select(registry,'hosted','chat','session','team/website',route['revision'],handoff=request)
        assert event and current(registry,'chat')['route']==route
        async with connect(hosted) as client:
            assert (await client.call_tool('project_current',{'scope_id':'chat'})).isError
        monkeypatch.setattr(implementation,'call',original)
        result=await select(registry,'hosted','chat','session','team/website',route['revision'],handoff=request)
        assert result['previous_handoff_event_id']==event
    asyncio.run(scenario())


def test_external_binding_change_blocks_writes_until_explicit_refresh(pair):
    registry,private,hosted=pair
    async def scenario():
        route=(await select(registry,'private','chat','session','team/website','unbound'))['route']
        async with connect(private) as client:
            changed=await call(client,'project_bind',{'scope_id':'chat','session_id':'new-session','project_id':'team/website'})
            assert changed != route['binding']
        async with Connector(private,policy=RecoveryPolicy(retry_delays=(.05,))) as bridge:
            await eventually(lambda:bridge.client is not None)
            args={'project_id':'team/website','scope_id':'chat','session_id':'session',
                  'agent_id':'test','source_kind':'test','source_id':'late','event_kind':'note',
                  'payload':{},'idempotency_key':'late'}
            assert (await bridge.call('context_record',args)).isError
            refreshed=await select(registry,'private','chat','session','team/website',route['revision'],no_unsaved_work=True)
            assert refreshed['route']['binding']==changed
            assert not (await bridge.call('context_record',args)).isError
    asyncio.run(scenario())


def legacy_candidates(tmp_path,profile,binding,count=2):
    from types import SimpleNamespace
    from contitext.outbox import remember,stage
    legacy_path=private_json(tmp_path/'legacy.json',{k:v for k,v in profile.items() if not k.startswith('_contitext')})
    directory=tmp_path/'outbox';directory.mkdir(mode=0o700)
    args=SimpleNamespace(connection=legacy_path,state_dir=directory,client='codex',task_id=None)
    legacy={k:v for k,v in profile.items() if not k.startswith('_contitext')}
    remember(args,legacy,binding)
    for number in range(count):
        stage(args,{'hook_event_name':'Stop','session_id':'migration',
                    'last_assistant_message':'Original work '+str(number),'turn_id':str(number)})
    return args,legacy


def test_explicit_state_migration_preserves_exact_requests_and_blocks_legacy_delivery(pair,tmp_path):
    import json
    from contitext.outbox import flush
    from contitext.state_migration import migrate,blocked
    registry,private,hosted=pair
    async def scenario():
        route=(await select(registry,'private','codex:migration','migration','team/website','unbound'))['route']
        args,legacy=legacy_candidates(tmp_path,private,route['binding'])
        before=[json.loads(p.read_text()) for p in args.state_dir.glob('*.pending.json')]
        result=await migrate(registry,'private',args.connection,args.state_dir,'codex:migration',route['binding']['updated_at'])
        assert result['migrated']==2 and result['unresolved']==0
        after=[json.loads(p.read_text()) for p in args.state_dir.glob('*.pending.json')]
        assert sorted(x['request']['idempotency_key'] for x in before)==sorted(x['request']['idempotency_key'] for x in after)
        assert sorted(json.dumps(x['request'],sort_keys=True) for x in before)==sorted(json.dumps(x['request'],sort_keys=True) for x in after)
        assert blocked(args.state_dir,legacy,'codex:migration') and not blocked(args.state_dir,private,'codex:migration')
        async with connect(legacy) as old, connect(private) as new:
            assert await flush(old,args,legacy,route['binding'])==0
            assert await flush(new,args,private,route['binding'])==2
            assert await flush(new,args,private,route['binding'])==0
        assert (await migrate(registry,'private',args.connection,args.state_dir,'codex:migration',route['binding']['updated_at']))['migrated']==2
    asyncio.run(scenario())


def test_interrupted_state_migration_blocks_both_sides_until_exact_resume(pair,tmp_path,monkeypatch):
    import json
    import contitext.state_migration as migration
    from contitext.outbox import flush
    registry,private,hosted=pair
    async def scenario():
        route=(await select(registry,'private','codex:migration','migration','team/website','unbound'))['route']
        args,legacy=legacy_candidates(tmp_path,private,route['binding'])
        requests=sorted(json.dumps(json.loads(p.read_text())['request'],sort_keys=True) for p in args.state_dir.glob('*.pending.json'))
        original=migration.atomic_json
        copies=0
        def interrupt(path,value):
            nonlocal copies
            if path.name.endswith('.pending.json'):
                copies+=1
                if copies==2:raise OSError('synthetic interrupted migration')
            return original(path,value)
        monkeypatch.setattr(migration,'atomic_json',interrupt)
        with pytest.raises(ValueError,match='cannot complete state migration'):
            await migration.migrate(registry,'private',args.connection,args.state_dir,'codex:migration',route['binding']['updated_at'])
        assert migration.blocked(args.state_dir,legacy,'codex:migration')
        assert migration.blocked(args.state_dir,private,'codex:migration')
        async with connect(private) as client:
            assert await flush(client,args,private,route['binding'])==0
        monkeypatch.setattr(migration,'atomic_json',original)
        result=await migration.migrate(registry,'private',args.connection,args.state_dir,'codex:migration',route['binding']['updated_at'])
        assert result['migrated']==2
        assert sorted(json.dumps(json.loads(p.read_text())['request'],sort_keys=True) for p in args.state_dir.glob('*.pending.json'))==requests
        assert not migration.blocked(args.state_dir,private,'codex:migration')
    asyncio.run(scenario())


def test_state_migration_rejects_another_instance_and_stale_revision_without_mutation(pair,tmp_path):
    from contitext.state_migration import migrate
    registry,private,hosted=pair
    async def scenario():
        route=(await select(registry,'private','codex:migration','migration','team/website','unbound'))['route']
        args,legacy=legacy_candidates(tmp_path,private,route['binding'])
        before={p.name:p.read_bytes() for p in args.state_dir.iterdir()}
        with pytest.raises(Exception):
            await migrate(registry,'hosted',args.connection,args.state_dir,'codex:migration',route['binding']['updated_at'])
        assert {p.name:p.read_bytes() for p in args.state_dir.iterdir()}==before
        with pytest.raises(Exception):
            await migrate(registry,'private',args.connection,args.state_dir,'codex:migration','stale')
        assert {p.name:p.read_bytes() for p in args.state_dir.iterdir()}==before
    asyncio.run(scenario())


def test_lifecycle_uses_saved_route_after_switch_and_captures_without_old_cache(pair,tmp_path):
    import json
    from types import SimpleNamespace
    from contitext.hooks import session_start,progress_event
    from contitext.outbox import stage
    registry,private,hosted=pair
    directory=tmp_path/'hook-state';directory.mkdir(mode=0o700)
    args=SimpleNamespace(client='codex',connection=Path(private['_contitext_path']),
        state_dir=directory,mappings=tmp_path/'unused-mappings.json',max_bytes=12000,task_id=None)
    event={'hook_event_name':'SessionStart','session_id':'hook','source':'startup','cwd':str(tmp_path)}
    async def scenario():
        selected=await select(registry,'private','codex:hook','hook','team/website','unbound')
        hydrated=await session_start(args,event)
        assert private['_contitext']['instance_id'] in hydrated['hookSpecificOutput']['additionalContext']
        await select(registry,'hosted','codex:hook','hook','team/website',selected['route']['revision'],no_unsaved_work=True)
        candidate={'hook_event_name':'Stop','session_id':'hook','last_assistant_message':'Saved on new route','turn_id':'one'}
        staged=stage(args,candidate)
        assert json.loads(staged.read_text())['binding']['principal_id']==hosted['_contitext']['principal_id']
        await progress_event(args,candidate)
        assert not staged.exists()
        hydrated=await session_start(args,event)
        assert hosted['_contitext']['instance_id'] in hydrated['hookSpecificOutput']['additionalContext']
        async with connect(private) as old,connect(hosted) as new:
            assert (await call(old,'context_get',{'project_id':'team/website'}))['status'] is None
            context=await call(new,'context_get',{'project_id':'team/website','token_budget':4000})
            assert context['context']['progress_candidates'][0]['payload']['summary']=='Saved on new route'
    asyncio.run(scenario())


def test_migration_copies_mappings_and_keeps_stale_candidates_blocked(pair,tmp_path):
    import json
    from copy import deepcopy
    from contitext.resolution import connection_key,load_mappings
    from contitext.state_migration import migrate,blocked
    registry,private,hosted=pair
    async def scenario():
        route=(await select(registry,'private','codex:migration','migration','team/website','unbound'))['route']
        args,legacy=legacy_candidates(tmp_path,private,route['binding'],count=1)
        candidate=json.loads(next(args.state_dir.glob('*.pending.json')).read_text())
        stale=deepcopy(candidate);stale['binding']['updated_at']='2020-01-01T00:00:00Z'
        stale['request']['expected_binding_updated_at']='2020-01-01T00:00:00Z'
        stale['request']['idempotency_key']='original-stale-key'
        stale_path=private_json(args.state_dir/'stale.pending.json',stale)
        stale_bytes=stale_path.read_bytes()
        source=private_json(tmp_path/'old-mappings.json',{'version':1,'connection':connection_key(legacy),
            'mappings':[{'kind':'directory','match':str(tmp_path),'project':'team/website'}]})
        source_bytes=source.read_bytes();output=tmp_path/'new-mappings.json'
        result=await migrate(registry,'private',args.connection,args.state_dir,'codex:migration',route['binding']['updated_at'],
                             mappings=source,output_mappings=output)
        assert result['migrated']==1 and result['unresolved']==1
        assert stale_path.read_bytes()==stale_bytes and source.read_bytes()==source_bytes
        assert load_mappings(output,private)['mappings']==load_mappings(source,legacy)['mappings']
        assert blocked(args.state_dir,legacy,'codex:migration')
    asyncio.run(scenario())


def test_route_publication_fault_reports_observed_state(pair,monkeypatch):
    import json
    import contitext.routes as implementation
    registry,private,hosted=pair
    async def scenario():
        original=implementation.atomic_json
        def after_replace(path,value):
            original(path,value)
            raise OSError('synthetic directory fsync failure')
        monkeypatch.setattr(implementation,'atomic_json',after_replace)
        with pytest.raises(RouteError) as error:
            await select(registry,'private','chat','session','team/website','unbound')
        outcome=json.loads(str(error.value))
        assert outcome['phase']=='publish_route' and outcome['route_unchanged'] is False
        assert outcome['outcome_may_be_unknown']
        assert current(registry,'chat')['revision']==outcome['observed_revision']
    asyncio.run(scenario())


def test_concurrent_route_selection_cannot_bind_the_other_target(pair,monkeypatch):
    import contitext.routes as implementation
    registry,private,hosted=pair
    async def scenario():
        entered,release=asyncio.Event(),asyncio.Event()
        original=implementation.call
        async def wait_before_read(client,name,args):
            if name=='context_get' and not entered.is_set():
                entered.set();await release.wait()
            return await original(client,name,args)
        monkeypatch.setattr(implementation,'call',wait_before_read)
        pending=asyncio.create_task(select(registry,'private','chat','session','team/website','unbound'))
        await asyncio.wait_for(entered.wait(),5)
        try:
            with pytest.raises(ValueError,match='lock'):
                await select(registry,'hosted','chat','session','team/website','unbound')
        finally:release.set()
        selected=await pending
        assert selected['route']['identity']==private['_contitext']
        async with connect(hosted) as client:
            assert (await client.call_tool('project_current',{'scope_id':'chat'})).isError
    asyncio.run(scenario())
