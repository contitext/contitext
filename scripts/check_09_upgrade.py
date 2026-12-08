#!/usr/bin/env python3
"""Rehearse a published 0.9.x/0.10.x -> installed candidate upgrade on an EMPTY test DB.

DATABASE_URL must identify a disposable database ending in _test. The script
refuses existing tables and never drops a database or changes a live policy.
"""
import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID, uuid4

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url


def run(python, *arguments):
    subprocess.run([str(python), '-I', *arguments], check=True, timeout=90)


def seed(directory, version):
    from contitext import __version__
    from contitext.auth import PrincipalIdentity, GRANT_OPERATIONS
    from contitext.credentials import issue
    from contitext.db import create_session_factory
    from contitext.models import Principal, WorkspaceMember, ProjectACL
    from contitext.operator_v1 import OperatorV1, ProvisionRequest, GrantRequest
    from contitext.repository import Repository
    from contitext.schemas import CreateProjectRequest, BindProjectRequest, RecordContextRequest, HandoffRequest
    from contitext.upgrade import inspect_upgrade, write_snapshot
    assert __version__ == version
    engine = create_engine(os.environ['DATABASE_URL'])
    assert not inspect(engine).get_table_names(), 'Upgrade rehearsal requires an empty disposable database'
    # The seed runs under the published baseline, whose CLI spells it `migrate`.
    run(sys.executable, '-m', 'contitext.cli', 'migrate')
    factory = create_session_factory(engine)
    op = OperatorV1(factory, allowed_actors={'upgrade-acceptance'})
    owner = op.provision(ProvisionRequest(actor='upgrade-acceptance', operation_id='provision',
        issuer='https://synthetic.example', subject='upgrade-subject', principal_name='Original owner',
        workspace_slug='team', workspace_name='Team'))
    identity = PrincipalIdentity(owner.principal_id, 'Original owner')
    repo = Repository(factory, compatibility_workspace='')
    project = repo.create_project(identity, CreateProjectRequest(project_id='team/project', display_name='Original project'))
    binding = repo.bind_project(identity, BindProjectRequest(project_id='team/project', scope_id='original-scope', session_id='original-session'))
    base = dict(project_id='team/project', scope_id='original-scope', session_id='original-session',
                agent_id='historical-caller-label', source_kind='upgrade', source_id='original')
    events = []
    for kind in ('note', 'decision', 'question', 'checkpoint'):
        event = repo.record_context(identity, RecordContextRequest(**base, event_kind=kind,
            payload={'summary': 'Original '+kind+' Å'}, idempotency_key='original-'+kind))
        events.append(str(event.event_id))
    from contitext.service import ContextService
    event = ContextService(repo).create_handoff(identity, HandoffRequest(**base, summary='Original handoff',
        next_action='Continue', idempotency_key='original-handoff'))
    events.append(str(event.event_id))
    reader = uuid4()
    with factory.begin() as session:
        from contitext.models import Project
        project_uuid = session.scalar(select(Project.id))
        session.add(Principal(id=reader, name='Original reader'))
        session.flush()
        session.add(WorkspaceMember(workspace_id=owner.workspace_id, principal_id=reader, role='member'))
        session.add(ProjectACL(project_id=project_uuid, principal_id=reader, role='reader'))
        _, token = issue(session, owner.principal_id, 'Original credential',
            expires_at=datetime.now(timezone.utc)+timedelta(hours=1),
            workspace_ids={owner.workspace_id}, operations=GRANT_OPERATIONS)
        _, reader_token = issue(session, reader, 'Original reader credential',
            expires_at=datetime.now(timezone.utc)+timedelta(hours=1),
            workspace_ids={owner.workspace_id}, operations={'context_get', 'export'})
    op.grant(GrantRequest(actor='upgrade-acceptance', operation_id='external-grant', identity_id=owner.identity_id,
        workspace_ids={owner.workspace_id}, operations={'project_list'}, expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
    state = {'baseline': version, 'owner': str(owner.principal_id), 'reader': str(reader),
             'workspace': str(owner.workspace_id), 'project': str(project_uuid),
             'binding': binding.model_dump(mode='json'), 'events': events,
             'token': token, 'reader_token': reader_token}
    with factory() as session:
        from contitext.models import ContextEvent
        state['authentication'] = {str(row.event_id): getattr(row, 'authentication', None) for row in session.scalars(select(ContextEvent))}
    path = directory/'state.json'
    path.write_text(json.dumps(state)); path.chmod(0o600)
    write_snapshot(inspect_upgrade(os.environ['DATABASE_URL']), directory/'before.json')
    engine.dispose()


def verify(directory):
    from contitext.credentials import DatabaseTokenStore
    from contitext.db import create_session_factory
    from contitext.models import ContextEvent, Principal, Project, Workspace
    from contitext.namespaces import ProjectResolver
    from contitext.repository import Repository
    from contitext.upgrade import inspect_upgrade, compare_snapshot
    run(sys.executable, '-m', 'contitext.cli', 'server', 'upgrade')
    after = inspect_upgrade(os.environ['DATABASE_URL'])
    compare_snapshot(after, directory/'before.json')
    assert after['ok'] and after['comparison']['matches'], after['comparison']
    state = json.loads((directory/'state.json').read_text())
    engine = create_engine(os.environ['DATABASE_URL'])
    factory = create_session_factory(engine)
    store = DatabaseTokenStore(factory)
    owner = store.resolve(state['token'])
    reader = store.resolve(state['reader_token'])
    repo = Repository(factory, compatibility_workspace='')
    assert repo.current_project(owner, 'original-scope').model_dump(mode='json') == state['binding']
    assert repo.get_context(reader, 'team/project').latest_handoff.payload['summary'] == 'Original handoff'
    with factory() as session:
        assert session.get(Workspace, UUID(state['workspace'])).authorization_policy == 'legacy-v1'
        assert session.get(Principal, UUID(state['owner'])).actor_kind == 'legacy'
        assert session.get(Project, UUID(state['project'])).slug == 'project'
        assert ProjectResolver().resolve(session, reader, 'team/project', operation='export').role == 'reader'
        events = list(session.scalars(select(ContextEvent)))
        assert {str(event.event_id) for event in events} == set(state['events'])
        assert {str(event.event_id):event.authentication for event in events} == state['authentication']
    async def single_profile():
        from contitext.connector import Connector
        # The unchanged 0.9 transport format, with no named-profile enrollment.
        profile = {'command': sys.executable, 'args': ['-I', '-m', 'contitext.cli', 'mcp'], 'env': {
            'DATABASE_URL': os.environ['DATABASE_URL'], 'CONTITEXT_AUTH_MODE': 'database',
            'CONTITEXT_MCP_TOKEN': state['token'], 'CONTITEXT_COMPATIBILITY_WORKSPACE': ''}}
        async with Connector(profile) as connector:
            async with asyncio.timeout(20):
                while connector.client is None:
                    await asyncio.sleep(.05)
            current = await connector.call('project_current', {'scope_id': 'original-scope'})
            assert not current.isError and current.structuredContent == state['binding']
            history = await connector.call('context_get', {'project_id': 'team/project'})
            assert not history.isError and history.structuredContent['latest_handoff']['event_id'] == state['events'][-1]
    asyncio.run(single_profile())
    # The second migration is idempotent and does not opt anyone into collaboration.
    run(sys.executable, '-m', 'contitext.cli', 'server', 'upgrade')
    repeated = inspect_upgrade(os.environ['DATABASE_URL'])
    compare_snapshot(repeated, directory/'before.json')
    assert repeated['ok'] and repeated['comparison']['matches']
    engine.dispose()
    result = {'baseline': state['baseline'], 'logical_integrity': True, 'events_preserved': len(events),
              'binding_preserved': True, 'legacy_policy_and_reader_export_preserved': True,
              'historical_authentication_not_backfilled': True, 'single_profile_connector': True}
    (directory/'report.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-python', type=Path)
    parser.add_argument('--baseline', choices=['0.9.0', '0.9.1', '0.10.0', '0.10.4', '0.11.0'], required=True)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--seed', action='store_true')
    args = parser.parse_args()
    url = make_url(os.environ['DATABASE_URL'])
    if not url.database or not url.database.endswith('_test'):
        raise SystemExit('Only a disposable database ending in _test is accepted')
    args.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.seed:
        seed(args.directory, args.baseline)
    else:
        if not args.baseline_python or not args.baseline_python.is_absolute():
            raise SystemExit('--baseline-python must name an isolated installed baseline interpreter')
        run(args.baseline_python, str(Path(__file__).resolve()), '--seed', '--baseline', args.baseline,
            '--directory', str(args.directory.resolve()))
        verify(args.directory)
