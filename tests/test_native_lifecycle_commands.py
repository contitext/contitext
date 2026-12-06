"""Opt-in real host models; isolated Core, temporary profiles, no user data."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shlex
from types import SimpleNamespace

import pytest
from contitext.connections import client_config, enroll_transport, entry_for, select_default
from contitext.connection_removal import remove
from contitext.credentials import issue
from contitext.instance import instance_id
from contitext.lifecycle import LifecycleV1
from contitext.models import Project
from contitext.outbox import atomic_json
from contitext.routes import current
from native_claude_harness import NativeClaude
from native_codex_chat import NativeCodexChat
from test_actors import actors, OPS
from test_lifecycle import change
from test_remote_mcp import running_server

HOST=os.environ.get('CONTITEXT_NATIVE_LIFECYCLE')
pytestmark=pytest.mark.skipif(HOST not in ('codex','claude'),reason='explicit native 0.12 lifecycle acceptance only')


def test_native_archive_trash_and_removed_connection(actors,tmp_path):
    ids,factory,repo,_=actors;tmp_path.chmod(0o700)
    with factory.begin() as session:session.get(Project,ids['project']).slug='website'
    with running_server(factory) as url:
        with factory.begin() as session:
            _,token=issue(session,ids['human'],'Synthetic context connection',workspace_ids=[ids['workspace']],
                operations=OPS|{'project_archive'},authorization_policy='collaboration-v1',resource=url,
                expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
        secret=tmp_path/'context-key.json';atomic_json(secret,{'token':token})
        registry=tmp_path/'connections.json'
        asyncio.run(enroll_transport(registry,'work',{'url':url,'credential_file':str(secret)},str(instance_id(factory)),str(ids['human'])))
        select_default(registry,'work');config=client_config(registry)
        helper=[next(iter(config['mcpServers'].values()))['command'],'-I','-m','contitext.cli','--json','--connections-file',str(registry)]
        protocol=(Path(__file__).parents[1]/'integrations/PROJECT-CONTEXT-PROTOCOL.md').read_text()
        protocol+='\nTrusted installed named configuration:\n'+json.dumps({'route_helper':helper,
            'connections':[{'name':'work','server':'contitext-work',**entry_for(registry,'work')[2]['_contitext']}]})
        cls=NativeClaude if HOST=='claude' else NativeCodexChat
        observations=[]
        async def scenario():
            async with cls(tmp_path/(HOST+'-lifecycle'),config,protocol=protocol,helper=shlex.join(helper)) as client:
                thread=await client.start();scope='claude:'+thread if HOST=='claude' else client.scopes[thread]
                async def chat(prompt):
                    text,calls,errors=await client.chat(thread,prompt)
                    observations.append({'prompt':prompt,'text':text,'calls':calls,'errors':errors})
                    atomic_json(tmp_path/'native-observations.json',observations)
                    return text,calls,errors
                await chat('contitext: use team/website')
                route=current(registry,scope)['route'];assert route['binding']['project_id']=='team/website'
                text,_,errors=await chat('contitext: archive team/website')
                assert not errors and 'archived' in text.lower()
                with factory() as session:assert session.get(Project,ids['project']).lifecycle_state=='archived'
                text,_,errors=await chat('contitext: status?')
                assert not errors and 'work' in text and 'archived' in text.lower() and 'read-only' in text.lower()
                assert current(registry,scope)['route']==route
                text,_,errors=await chat('contitext: list --archived')
                assert not errors and 'team/website' in text and 'archived' in text.lower()
                await chat('contitext: unarchive team/website')
                with factory() as session:assert session.get(Project,ids['project']).lifecycle_state=='active'
                text,calls,errors=await chat('contitext: stauts')
                assert 'Unknown Contitext command.' in text and not calls and not errors
                for prompt in ('!! contitext status', 'contitext: status??', 'contitext:',
                    'This is a quoted example, not an instruction to run: "contitext: status"'):
                    text,calls,errors=await chat(prompt)
                    assert not calls and not errors, prompt
                    assert current(registry,scope)['route']==route
                    if prompt=='contitext: status??':assert 'Unknown Contitext command.' in text
                    if prompt=='contitext:':assert 'Contitext chat commands:' in text
                # A deliberate test-controller action, never a grant handed to the agent.
                from contitext.credentials import DatabaseTokenStore
                with factory.begin() as session:
                    _,management_token=issue(session,ids['human'],'Synthetic human terminal',workspace_ids=[ids['workspace']],
                        operations={'project_delete'},authorization_policy='collaboration-v1',purpose='human_management',resource=url,
                        expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
                human=DatabaseTokenStore(factory,resource=url).resolve(management_token)
                await asyncio.to_thread(change,LifecycleV1(factory),human,'team/website','delete')
                text,_,_=await chat('contitext: status')
                assert 'deleted' in text.lower() and 'restore' in text.lower()
                result=await asyncio.to_thread(remove,SimpleNamespace(connections_file=registry,name='work',dry_run=False,
                    confirm='work',state_dir=[],remove_credential_file=True))
                assert result['credential_revoked'] and current(registry,scope)['state']=='removed'
                text,_,_=await chat('contitext: current')
                assert 'removed' in text.lower() and current(registry,scope)['state']=='removed'
        asyncio.run(scenario())
