"""Regression evidence for the final 0.12 review findings."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from contitext.account_deletion import AccountRequest, CancelAccountRequest, request_deletion
from contitext.auth import AuthenticationError, GrantDeniedError
from contitext.credentials import DatabaseTokenStore, issue
from contitext.lifecycle import LifecycleV1
from contitext.maintenance import maintain
from contitext.models import AccountDeletion, ExternalIdentity, Project, Principal
from contitext.operator_v1 import OperatorV1
from contitext.resolution import ResolutionError
from test_actors import actors, RESOURCE, OPS
from test_lifecycle import managed, change
from test_account_deletion import KEY
from test_connection_selection import registry_with


def due(actors, name='other'):
    _, factory, _, _ = actors
    identity, token = managed(actors, name)
    operation = uuid4()
    request_deletion(LifecycleV1(factory, erasure_key=KEY), identity,
        AccountRequest(operation_id=operation, confirm=identity.principal_id))
    with factory.begin() as session:
        session.get(AccountDeletion, operation).execute_after = datetime.now(timezone.utc)-timedelta(days=1)
    return operation, identity, token


def request(operation, identity, key):
    return CancelAccountRequest(actor='test', operation_id=key, principal_id=identity.principal_id, deletion_id=operation)


def test_blocked_identity_change_can_cancel_after_deadline_without_restoring_credentials(actors):
    _, factory, _, _ = actors
    operation, identity, token = due(actors)
    with factory.begin() as session:
        session.add(ExternalIdentity(id=uuid4(), principal_id=identity.principal_id, issuer='https://new.example', subject='changed'))
    assert maintain(factory, erasure_key=KEY)['accounts_blocked'] == 1
    operator = OperatorV1(factory, allowed_actors={'test'}, erasure_key=KEY)
    retry = operator.retry_account_deletion(request(operation, identity, 'retry'))
    assert retry['state'] == 'blocked'
    assert operator.retry_account_deletion(request(operation, identity, 'retry')) == retry
    observed = operator.inspect_account_deletion(request(operation, identity, 'inspect'))
    assert observed['last_error'].startswith('identity confirmation changed')
    result = operator.cancel_account_deletion(request(operation, identity, 'cancel'))
    assert result['state'] == 'cancelled' and not result['credentials_restored']
    assert operator.cancel_account_deletion(request(operation, identity, 'cancel')) == result
    with pytest.raises(AuthenticationError): DatabaseTokenStore(factory, resource=RESOURCE).resolve(token)
    with factory() as session: assert session.get(Principal, identity.principal_id).deletion_requested_at is None


def test_operator_retry_keeps_frozen_intent_and_reconciles_completed_request(actors):
    _, factory, _, _ = actors
    operation, identity, _ = due(actors)
    with factory.begin() as session: session.get(AccountDeletion, operation).state = 'blocked'
    operator = OperatorV1(factory, allowed_actors={'test'}, erasure_key=KEY)
    result = operator.retry_account_deletion(request(operation, identity, 'retry'))
    assert result['state'] == 'completed'
    assert operator.retry_account_deletion(request(operation, identity, 'retry')) == result
    with factory() as session:
        from contitext.models import OperationAudit
        rows=list(session.scalars(select(OperationAudit).where(OperationAudit.operation=='account_deletion_retry')))
        assert rows and all(row.lifecycle_operation_id==operation for row in rows)
    with pytest.raises(ValueError): operator.cancel_account_deletion(request(operation, identity, 'late-cancel'))


def test_failed_purge_rolls_back_and_next_run_advances_past_failed_batch(actors, monkeypatch):
    ids, factory, repo, _ = actors
    identity, _ = managed(actors)
    api = LifecycleV1(factory)
    for reference in ('team/project', 'team/second'): change(api, identity, reference, 'delete')
    with factory.begin() as session:
        for row in session.scalars(select(Project)): row.purge_after = datetime.now(timezone.utc)-timedelta(days=1)
    first, second = sorted([ids['project'], ids['second']])
    import contitext.maintenance as module
    original = module.purge_project
    def fail(session, target):
        if target.id == first:
            target.display_name = 'must roll back'
            session.flush()
            raise ValueError('sensitive payload must not reach logs')
        original(session, target)
    monkeypatch.setattr(module, 'purge_project', fail)
    one = maintain(factory, limit=1)
    assert len(one['errors']) == 1 and one['projects_purged'] == 0
    assert 'sensitive' not in json.dumps(one)
    two = maintain(factory, limit=1)
    assert two['projects_purged'] == 1 and not two['errors']
    with factory() as session:
        assert session.get(Project, second) is None
        assert session.get(Project, first).display_name != 'must roll back'
    assert len(maintain(factory, limit=1)['errors']) == 1  # failed item revisited, not dropped


def test_failed_account_does_not_block_other_due_account(actors, monkeypatch):
    _, factory, _, _ = actors
    one, _, _ = due(actors, 'other')
    two, _, _ = due(actors, 'reader')
    first, second = sorted([one, two])
    import contitext.account_deletion as module
    original = module.execute_due
    def fail(session, identifier, key):
        if identifier == first: raise ValueError('private incident')
        return original(session, identifier, key)
    monkeypatch.setattr(module, 'execute_due', fail)
    result = maintain(factory, erasure_key=KEY)
    assert result['accounts_deleted'] == 1 and len(result['errors']) == 1
    with factory() as session:
        assert session.get(AccountDeletion, first).state == 'pending'
        assert session.get(AccountDeletion, second).state == 'completed'


@pytest.mark.parametrize('alias', [False, True])
@pytest.mark.parametrize('machine', [False, True])
@pytest.mark.parametrize('errors,blocked', [([], 0), (['failure'], 0), ([], 2), (['failure'], 2)])
def test_maintenance_output_and_exit_signal_partial_failure(monkeypatch, capsys, alias, machine, errors, blocked):
    from contitext.cli import main
    result = {'imports_expired': 0, 'accounts_deleted': 0, 'accounts_blocked': blocked, 'errors': errors}
    monkeypatch.setattr('contitext.server_cli.run', lambda args: result)
    # The 0.12 spelling still runs, with a note on stderr.
    argv = ['maintenance', '--local-operator'] if alias else ['server', 'maintenance']
    argv += ['--json'] if machine else []
    if errors or blocked:
        with pytest.raises(SystemExit) as error: main(argv)
        assert error.value.code == 1
    else: main(argv)
    output = capsys.readouterr()
    if alias:
        assert 'is now `contitext server maintenance`' in output.err
        output = type(output)(output.out, output.err.split('\n', 1)[1])
    if machine:
        assert json.loads(output.out) == result and not output.err
    elif errors or blocked:
        assert ': FAILED' in output.err and ': OK' not in output.err and not output.out
    else: assert ': OK' in output.out


def test_management_duration_and_server_context_boundaries(actors):
    from fastapi.testclient import TestClient
    from contitext.api import create_app
    from contitext.service import ContextService
    from contitext.mcp_server import create_mcp_server
    ids, factory, repo, _ = actors
    identity, token = managed(actors)
    with factory.begin() as session:
        with pytest.raises(ValueError, match='24 hours'):
            issue(session, ids['human'], 'too long', workspace_ids=[ids['workspace']], operations=OPS|{'project_delete'},
                purpose='human_management', authorization_policy='collaboration-v1', resource=RESOURCE,
                expires_at=datetime.now(timezone.utc)+timedelta(hours=25))
    with pytest.raises(GrantDeniedError): create_mcp_server(ContextService(repo), identity)
    with TestClient(create_app(service=ContextService(repo), token_store=DatabaseTokenStore(factory,resource=RESOURCE))) as client:
        headers={'Authorization':'Bearer '+token}
        assert client.get('/v1/projects',headers=headers).status_code == 403
        response=client.get('/v1/management/identity',headers=headers)
        assert response.status_code==200 and response.json()['purpose']=='human_management'
        assert client.get('/v1/management/identity').status_code==401
        assert client.get('/v1/management/identity',headers={**headers,'x-contitext-instance':str(uuid4())}).status_code==409


def test_invalid_new_name_legacy_registry_recovers_without_identity_changes(tmp_path, monkeypatch):
    from contitext.connections import enroll_transport, load_registry, rename, _write
    registry = registry_with(tmp_path, monkeypatch, ('team',))
    value = load_registry(registry); entry=value['connections'].pop('team'); value['connections']['-team']=entry;_write(registry,value)
    assert load_registry(registry)['connections']['-team'] == entry
    with pytest.raises(ResolutionError, match='hyphen'): rename(registry, '-team', '-new')
    rename(registry, '-team', 'recovered')
    assert load_registry(registry)['connections']['recovered'] == entry
    with pytest.raises(ResolutionError, match='hyphen'):
        asyncio.run(enroll_transport(registry,'-new',{'command':'/bin/true'},str(uuid4()),str(uuid4())))


@pytest.mark.parametrize('bad', [{}, {'projects':[{}]}, {'projects':[None]}, {'projects':None}])
def test_list_all_malformed_peer_does_not_hide_healthy_peer(tmp_path, monkeypatch, bad):
    from contitext.connections import all_projects
    registry = registry_with(tmp_path, monkeypatch, ('bad','healthy'))
    from contitext.connections import entry_for
    bad_id=entry_for(registry,'bad')[2]['_contitext']['connection_id']
    async def result(args, profile):
        return bad if profile['_contitext']['connection_id']==bad_id else {'projects':[{'project_id':'team/project'}]}
    monkeypatch.setattr('contitext.connections.remote_project',result)
    groups=asyncio.run(all_projects(SimpleNamespace(connections_file=registry)))['connections']
    assert groups[0]['status']=='unavailable'
    assert groups[1]['status']=='ok' and groups[1]['projects'][0]['project_id']=='team/project'


def test_management_enrollment_never_uses_mcp_and_cannot_be_installed_for_agents(actors, tmp_path):
    import httpx
    from contitext.connections import enroll_transport, entry_for, client_config, select_default, resolve_selection
    from contitext.instance import instance_id
    from contitext.management_identity import inspect_management
    from contitext.outbox import atomic_json
    from test_remote_mcp import running_server
    ids,factory,_,_=actors
    tmp_path.chmod(0o700)
    with running_server(factory) as url:
        with factory.begin() as session:
            _,token=issue(session,ids['human'],'Management',workspace_ids=[ids['workspace']],operations=OPS|{'project_delete'},
                authorization_policy='collaboration-v1',purpose='human_management',resource=url,
                expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
        headers={'Authorization':'Bearer '+token,'Accept':'application/json, text/event-stream'}
        with httpx.Client(trust_env=False) as client:
            for method in ('GET','POST','DELETE'):
                response=client.request(method,url,headers=headers,json={'jsonrpc':'2.0','id':1,'method':'initialize','params':{}} if method=='POST' else None)
                assert response.status_code==403
        secret=tmp_path/'management.json';atomic_json(secret,{'token':token})
        registry=tmp_path/'connections.json'
        asyncio.run(enroll_transport(registry,'management',{'url':url,'credential_file':str(secret)},str(instance_id(factory)),str(ids['human']),management=True))
        profile=entry_for(registry,'management')[2]
        assert asyncio.run(inspect_management(profile))['principal_id']==str(ids['human'])
        assert client_config(registry)=={'mcpServers':{}}
        with pytest.raises(ResolutionError): client_config(registry,'management')
        with pytest.raises(ResolutionError): select_default(registry,'management')
        with pytest.raises(ResolutionError): resolve_selection(registry,'management')
        assert resolve_selection(registry,'management',include_management=True)[0][0]=='management'
        wrong={**profile,'_contitext':{**profile['_contitext'],'instance_id':str(uuid4())}}
        with pytest.raises(ResolutionError): asyncio.run(inspect_management(wrong))


def test_external_management_grants_and_rotation_enforce_maximum_lifetime(actors):
    from contitext.collaboration_v1 import CollaborationGrantRequest
    from contitext.credentials import rotate
    from test_actors import operator
    ids,factory,_,_=actors
    external=uuid4()
    with factory.begin() as session:
        principal=session.get(Principal,ids['human'])
        revision=principal.classification_revision
        session.add(ExternalIdentity(id=external,principal_id=principal.id,issuer='https://issuer.example',subject='human'))
    request=CollaborationGrantRequest(actor='test-operator',operation_id='external-management',identity_id=external,
        workspace_ids={ids['workspace']},operations={'project_delete'},purpose='human_management',
        classification_revision=revision,resource=RESOURCE,expires_at=datetime.now(timezone.utc)+timedelta(hours=25))
    with pytest.raises(ValueError,match='24 hours'): operator(factory).grant_collaboration(request)
    identity,_=managed(actors)
    with factory.begin() as session:
        with pytest.raises(ValueError,match='24 hours'):
            rotate(session,identity.credential_id,expires_at=datetime.now(timezone.utc)+timedelta(hours=25))
    with factory() as session:
        from contitext.models import Credential
        assert session.get(Credential,identity.credential_id).revoked_at is None


def test_more_failures_than_batch_capacity_do_not_starve_later_projects(actors, monkeypatch):
    from uuid import UUID
    ids,factory,_,_=actors
    with factory.begin() as session:
        for n in range(1,5):
            session.add(Project(id=UUID(int=n),workspace_id=ids['workspace'],slug=f'trash-{n}',display_name='Synthetic',status='active',
                lifecycle_state='deleted',purge_after=datetime.now(timezone.utc)-timedelta(days=1)))
    import contitext.maintenance as module
    original=module.purge_project
    def fail(session,row):
        if row.id.int in (1,2): raise ValueError('synthetic failure')
        original(session,row)
    monkeypatch.setattr(module,'purge_project',fail)
    results=[maintain(factory,limit=1) for _ in range(4)]
    assert [x['projects_purged'] for x in results]==[0,0,1,1]
    assert [len(x['errors']) for x in results]==[1,1,0,0]
    with factory() as session:
        assert session.get(Project,UUID(int=1)) and session.get(Project,UUID(int=2))
        assert session.get(Project,UUID(int=3)) is None and session.get(Project,UUID(int=4)) is None
