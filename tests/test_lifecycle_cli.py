"""Real named HTTP connection, explicit terminal confirmation and saved retries."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
import json
import pytest
from contitext.connections import enroll_transport, entry_for, remote_project
from contitext.credentials import issue
from contitext.instance import instance_id
from contitext.lifecycle_cli import run
from contitext.models import Project
from contitext.resolution import ResolutionError
from contitext.routes import select as select_route, lifecycle_helper, current
from contitext.outbox import atomic_json
from test_actors import actors, OPS
from test_remote_mcp import running_server


def test_terminal_and_route_helper_over_real_remote_mcp(actors,tmp_path):
    ids,factory,repo,_=actors;tmp_path.chmod(0o700)
    with running_server(factory) as url:
        with factory.begin() as session:
            row,token=issue(session,ids['human'],'Lifecycle terminal',workspace_ids=[ids['workspace']],
                operations=OPS|{'project_archive','project_delete'},authorization_policy='collaboration-v1',
                purpose='human_management',resource=url,expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
        management_secret=tmp_path/'management.json';atomic_json(management_secret,{'token':token})
        with factory.begin() as session:
            _,token=issue(session,ids['human'],'Agent context',workspace_ids=[ids['workspace']],
                operations=OPS|{'project_archive'},authorization_policy='collaboration-v1',
                resource=url,expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
        secret=tmp_path/'credential.json';atomic_json(secret,{'token':token})
        registry=tmp_path/'connections.json'
        asyncio.run(enroll_transport(registry,'work',{'url':url,'credential_file':str(secret)},str(instance_id(factory)),str(ids['human'])))
        asyncio.run(enroll_transport(registry,'management',{'url':url,'credential_file':str(management_secret)},str(instance_id(factory)),str(ids['human']), management=True))
        profile=entry_for(registry,'work')[2]
        selected=asyncio.run(select_route(registry,'work','scope','session','team/project','unbound'))
        original_route=selected['route']
        args=SimpleNamespace(connections_file=registry,scope_id='scope',route_action='archive',connection=None,project='team/project')
        result=lifecycle_helper(args)
        assert result['lifecycle_state']=='archived'
        assert current(registry,'scope')['route']==original_route
        listing=asyncio.run(remote_project(SimpleNamespace(action='list',archived=False),profile))
        assert listing['archived_hidden']==1 and all(p['project_id']!='team/project' for p in listing['projects'])
        listing=asyncio.run(remote_project(SimpleNamespace(action='list',archived=True),profile))
        assert next(p for p in listing['projects'] if p['project_id']=='team/project')['lifecycle_state']=='archived'
        state=lifecycle_helper(SimpleNamespace(connections_file=registry,scope_id='scope',route_action='state'))
        assert state['read_only']
        delete=SimpleNamespace(command='project',action='delete',reference='team/project',connection='management',connections_file=registry,lifecycle=True,
            local_operator=False,dry_run=True,confirm=None,purge_confirm=None,operation_id=uuid4(),remove_members=False,resume_operation=None)
        assert run(delete)['lifecycle_state']=='archived'
        delete.dry_run=False
        with pytest.raises(ResolutionError,match='without a question'):run(delete)
        delete.confirm='team/project'
        result=run(delete)
        assert result['lifecycle_state']=='deleted'
        delete.resume_operation=delete.operation_id
        assert run(delete)['operation_id']==result['operation_id']
        saved=json.loads((tmp_path/'lifecycle-requests'/(str(delete.operation_id)+'.json')).read_text())
        assert saved['request']['confirm']=='team/project'
