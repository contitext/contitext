"""Account erasure preserves shared history and fences all supported authority."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from threading import Event
from uuid import UUID, uuid4

from alembic import command
import pytest
from sqlalchemy import create_engine, delete, select, text

from contitext.auth import AuthenticationError, PrincipalIdentity, TokenStore, active_principal
from contitext.config import Settings
from contitext.credentials import DatabaseTokenStore, import_config, issue, rotate
from contitext.db import create_session_factory
from contitext.erasure import (ErasureTarget, ErasureRequest, ExternalIdentityConfirmation,
    ErasureConflictError, ErasureDependencyError)
from contitext.models import (Principal, ExternalIdentity, ExternalGrant, Credential,
    ContextEvent, OperatorOperation, ProjectACL, WorkspaceMember, ScopeBinding)
from contitext.operator_v1 import OperatorV1, CredentialRequest, GrantRequest, resolve_external_grant
from contitext.portable import export_project
from contitext.reader import snapshot
from contitext.repository import Repository, IdempotencyConflictError
from contitext.schemas import BindProjectRequest, CreateProjectRequest, RecordContextRequest
from contitext.workspaces import change_membership, create_workspace
from test_hosting_identity import provision
from test_migrations import alembic_config

KEY = b'synthetic-erasure-key-for-tests-only-32-bytes'


@pytest.fixture
def erasure(migrated_database_url):
    engine = create_engine(migrated_database_url)
    factory = create_session_factory(engine)
    operator = OperatorV1(factory, allowed_actors=frozenset({'test-operator'}), erasure_key=KEY)
    alice = provision(operator, subject='alice', workspace='team')
    bob = provision(operator, subject='bob-private-subject', workspace='bob')
    a, b = PrincipalIdentity(alice.principal_id, 'Alice'), PrincipalIdentity(bob.principal_id, 'Bob private name')
    repo = Repository(factory, compatibility_workspace='')
    repo.create_project(a, CreateProjectRequest(project_id='team/shared', display_name='Shared'))
    with factory.begin() as session:
        from contitext.models import Project
        project = session.scalar(select(Project).where(Project.slug == 'shared'))
        session.add(WorkspaceMember(workspace_id=alice.workspace_id, principal_id=b.principal_id, role='member'))
        session.add(ProjectACL(project_id=project.id, principal_id=b.principal_id, role='writer'))
    repo.bind_project(b, BindProjectRequest(project_id='team/shared', scope_id='bob-scope', session_id='session'))
    event = repo.record_context(b, RecordContextRequest(project_id='team/shared', scope_id='bob-scope',
        session_id='session', agent_id='synthetic-agent', source_kind='test', source_id='shared-event',
        event_kind='note', payload={'summary':'Keep this shared work'}, idempotency_key='shared-event'))
    yield engine, factory, operator, alice, bob, a, b, repo, event
    engine.dispose()


def detach(factory, principal):
    # Test setup represents separately authorized transfer/removal. Erasure must
    # never perform these mutations on the caller's behalf.
    with factory.begin() as session:
        session.execute(delete(ProjectACL).where(ProjectACL.principal_id == principal))
        session.execute(delete(WorkspaceMember).where(WorkspaceMember.principal_id == principal))


def request_for(operator, bob, *, operation='erase-bob', revision=None, **changes):
    preview = operator.preview_erasure(ErasureTarget(actor='test-operator', principal_id=bob.principal_id))
    data = dict(actor='test-operator', operation_id=operation, principal_id=bob.principal_id,
                expected_revision=revision or preview.revision,
                expected_identities=(ExternalIdentityConfirmation(issuer='https://issuer.example', subject='bob-private-subject'),),
                expected_dormant_project_ids=frozenset(preview.dormant_project_ids))
    data.update(changes)
    return ErasureRequest(**data)


def test_shared_history_erasure_retry_and_no_personal_receipts(erasure):
    engine, factory, op, alice, bob, a, b, repo, event = erasure
    token = 'ctx_' + 'test-only-private-credential-' * 3
    credential = op.issue_credential(CredentialRequest(actor='test-operator', operation_id='credential',
        principal_id=b.principal_id, name='Bob private credential label', token=token,
        workspace_ids={alice.workspace_id}, operations={'context_get','project_list'},
        resource='https://core.example/mcp', expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
    external = op.grant(GrantRequest(actor='test-operator', operation_id='external', identity_id=bob.identity_id,
        workspace_ids={alice.workspace_id}, operations={'context_get'}, expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
    before = DatabaseTokenStore(factory).resolve(token)
    static = TokenStore.from_json(json.dumps({token:{'principal_id':str(b.principal_id),'name':'Bob private name'}}))
    resolver = Settings(engine.url.render_as_string(hide_password=False), static).credential_resolver(factory)
    assert resolver.resolve(token).principal_id == b.principal_id
    detach(factory, b.principal_id)
    request = request_for(op, bob)
    result = op.erase_identity(request)
    assert result == op.erase_identity(request)
    assert result.erased and result.principal_id == b.principal_id
    with factory() as session:
        principal = session.get(Principal,b.principal_id)
        assert principal.name == 'Erased principal' and principal.erased_at is not None
        retained=session.get(ContextEvent,event.event_id)
        assert retained.payload == {'summary':'Keep this shared work'}
        assert retained.authentication['principal_id']==str(b.principal_id)
        from contitext.models import OperationAudit
        audits=[{column.name:str(getattr(row,column.name)) for column in row.__table__.columns} for row in session.scalars(select(OperationAudit))]
        assert not any(value in json.dumps(audits) for value in ('Bob private','bob-private-subject','Keep this shared work'))
        assert session.get(ExternalIdentity,bob.identity_id) is None
        assert session.get(ExternalGrant,UUID(external['grant_id'])) is None
        assert session.get(ScopeBinding,(b.principal_id,'bob-scope')) is None
        c = session.get(Credential,UUID(credential['credential_id']))
        assert c.revoked_at and c.name == 'Erased principal' and c.operations == []
        receipts = [r.result for r in session.scalars(select(OperatorOperation))]
        assert 'Bob private' not in json.dumps(receipts) and 'bob-private-subject' not in json.dumps(receipts)
    # Other members retain both their event reference and full content.
    assert export_project(factory,a,'team/shared')['events'][0]['event_id'] == str(event.event_id)
    for call in [lambda: DatabaseTokenStore(factory).resolve(token), lambda: resolver.resolve(token),
                 lambda: repo.list_projects(before), lambda: repo.current_project(b,'bob-scope'),
                 lambda: repo.get_context(b,'team/shared'), lambda: export_project(factory,b,'team/shared'),
                 lambda: snapshot(engine,b),
                 lambda: resolve_external_grant(factory,issuer='https://issuer.example',subject='bob-private-subject',grant_id=UUID(external['grant_id']))]:
        with pytest.raises(AuthenticationError):call()
    with pytest.raises(IdempotencyConflictError):
        op.erase_identity(request.model_copy(update={'local_only':True}))
    with pytest.raises(ErasureConflictError,match='already erased'):
        op.erase_identity(request.model_copy(update={'operation_id':'new-operation'}))


def test_confirmations_dependencies_and_preview_changes(erasure):
    _, factory, op, alice, bob, a, b, repo, event = erasure
    blocked = request_for(op,bob)
    preview = op.preview_erasure(ErasureTarget(actor='test-operator',principal_id=b.principal_id))
    assert {x.kind for x in preview.dependencies} == {'workspace_membership','project_grant'}
    with pytest.raises(ErasureDependencyError):op.erase_identity(blocked)
    detach(factory,b.principal_id)
    with pytest.raises(ErasureConflictError):op.erase_identity(blocked)
    request = request_for(op,bob)
    wrong = ExternalIdentityConfirmation(issuer='https://issuer.example',subject='wrong')
    with pytest.raises(ErasureConflictError):op.erase_identity(request.model_copy(update={'expected_identities':(wrong,)}))
    with factory.begin() as session:
        issue(session,b.principal_id,'Issued after preview')
    with pytest.raises(ErasureConflictError):op.erase_identity(request)
    with factory() as session:
        assert session.get(Principal,b.principal_id).erased_at is None
        assert session.get(ContextEvent,event.event_id) is not None
        assert session.get(OperatorOperation,('test-operator','erase-bob')) is None
    assert op.erase_identity(request_for(op,bob)).erased


def test_dormant_grants_need_exact_confirmation_and_owner_blocks(erasure):
    _,factory,op,alice,bob,a,b,repo,event=erasure
    with factory.begin() as session:
        session.execute(delete(WorkspaceMember).where(WorkspaceMember.principal_id==b.principal_id))
    request=request_for(op,bob)
    assert request.expected_dormant_project_ids
    with pytest.raises(ErasureConflictError):
        op.erase_identity(request.model_copy(update={'expected_dormant_project_ids':frozenset()}))
    with factory.begin() as session:
        grant=session.scalar(select(ProjectACL).where(ProjectACL.principal_id==b.principal_id))
        grant.role='owner'
    with pytest.raises(ErasureDependencyError):op.erase_identity(request_for(op,bob))
    with factory.begin() as session:
        session.scalar(select(ProjectACL).where(ProjectACL.principal_id==b.principal_id)).role='reader'
    assert op.erase_identity(request_for(op,bob)).erased
    with factory() as session:
        assert session.scalar(select(ProjectACL).where(ProjectACL.principal_id==b.principal_id)) is None


def test_local_identity_explicit_confirmation_and_disabled_interface(erasure):
    _,factory,op,*_=erasure
    identifier=uuid4()
    with factory.begin() as session:session.add(Principal(id=identifier,name='Local only'))
    target=ErasureTarget(actor='test-operator',principal_id=identifier)
    with pytest.raises(ValueError,match='erasure_key'):
        OperatorV1(factory,allowed_actors=frozenset({'test-operator'})).preview_erasure(target)
    with pytest.raises(AuthenticationError):op.preview_erasure(target.model_copy(update={'actor':'tenant'}))
    preview=op.preview_erasure(target)
    with pytest.raises(ValueError):
        ErasureRequest(**target.model_dump(),operation_id='local',expected_revision=preview.revision)
    request=ErasureRequest(**target.model_dump(),operation_id='local',expected_revision=preview.revision,local_only=True)
    assert op.erase_identity(request)==op.erase_identity(request)


def test_no_revival_through_issuance_import_membership_or_provision_retry(erasure):
    _,factory,op,alice,bob,a,b,repo,event=erasure
    # Capture a separately identified provisioning receipt before erasure.
    previous=provision(op,subject='bob-private-subject',workspace='bob',operation_id='repeat-provision')
    with factory.begin() as session:
        credential,token=issue(session,b.principal_id,'Before erase')
        cid=credential.id
    detach(factory,b.principal_id)
    op.erase_identity(request_for(op,bob))
    for mutate in [lambda s:issue(s,b.principal_id,'Must fail'),lambda s:rotate(s,cid),
                   lambda s:import_config(s,json.dumps({token:{'principal_id':str(b.principal_id),'name':'Bob'}})),
                   lambda s:create_workspace(s,'revived','No',b.principal_id),
                   lambda s:change_membership(s,'team',a.principal_id,b.principal_id,'member')]:
        with pytest.raises(AuthenticationError):
            with factory.begin() as session:mutate(session)
    with pytest.raises(AuthenticationError):
        provision(op,subject='bob-private-subject',workspace='bob',operation_id='repeat-provision')
    fresh=provision(op,subject='bob-private-subject',workspace='new-bob',operation_id='new-provision')
    assert fresh.principal_id != previous.principal_id
    assert repo.list_projects(PrincipalIdentity(fresh.principal_id,'New')).projects==[]


def test_lost_acknowledgement_retry_and_transaction_failure(erasure,monkeypatch):
    _,factory,op,alice,bob,a,b,repo,event=erasure
    detach(factory,b.principal_id)
    request=request_for(op,bob)
    # Failure while adding the receipt must roll back every deletion/update.
    from sqlalchemy import event as sa_event
    def reject_receipt(session,flush_context,instances):
        if any(isinstance(x,OperatorOperation) and x.action=='erase_identity' for x in session.new):
            raise RuntimeError('synthetic storage failure')
    sa_event.listen(factory.class_,'before_flush',reject_receipt)
    try:
        with pytest.raises(RuntimeError,match='synthetic'):op.erase_identity(request)
    finally:sa_event.remove(factory.class_,'before_flush',reject_receipt)
    with factory() as session:
        assert session.get(Principal,b.principal_id).erased_at is None
        assert session.get(ExternalIdentity,bob.identity_id) is not None
    op.erase_identity(request)  # Simulate a committed result lost before the caller receives it.
    reconnect=OperatorV1(factory,allowed_actors=frozenset({'test-operator'}),erasure_key=KEY)
    assert reconnect.erase_identity(request).erased
    with factory() as session:
        assert len(list(session.scalars(select(OperatorOperation).where(OperatorOperation.action=='erase_identity'))))==1


def test_concurrent_issue_invalidates_preview_or_cannot_follow_erasure(erasure):
    _,factory,op,alice,bob,a,b,repo,event=erasure
    detach(factory,b.principal_id)
    request=request_for(op,bob)
    held,release=Event(),Event()
    def issuing():
        with factory.begin() as session:
            active_principal(session,b.principal_id)
            held.set()
            assert release.wait(5)
            issue(session,b.principal_id,'Concurrent credential')
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer=pool.submit(issuing)
        assert held.wait(5)
        eraser=pool.submit(op.erase_identity,request)
        release.set();writer.result(timeout=5)
        with pytest.raises(ErasureConflictError):eraser.result(timeout=5)
    op.erase_identity(request_for(op,bob))
    with pytest.raises(AuthenticationError):
        with factory.begin() as session:issue(session,b.principal_id,'Late credential')


def test_additive_upgrade_preserves_snapshot_and_tombstone_blocks_downgrade(migrated_database_url):
    # Seed the actual old schema. Newly authenticated history must never be
    # deleted simply to manufacture a downgrade fixture.
    from contitext.upgrade import inspect_upgrade
    config=alembic_config()
    command.downgrade(config,'0006_hosting_policy')
    principal_id=uuid4()
    engine=create_engine(migrated_database_url)
    try:
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO principals(id,name) VALUES (:id,'Old local principal')"), {'id':principal_id})
        before=inspect_upgrade(migrated_database_url)
        assert before['ok']
        command.upgrade(config,'head')
        after=inspect_upgrade(migrated_database_url)
        assert after['tables']==before['tables']
        factory=create_session_factory(engine)
        operator=OperatorV1(factory,allowed_actors={'test-operator'},erasure_key=KEY)
        preview=operator.preview_erasure(ErasureTarget(actor='test-operator',principal_id=principal_id))
        operator.erase_identity(ErasureRequest(actor='test-operator',operation_id='old-erasure',principal_id=principal_id,
            expected_revision=preview.revision,local_only=True,expected_dormant_project_ids=frozenset()))
        with pytest.raises(RuntimeError,match='audit history|erased identities|lifecycle purge or erasure'):
            command.downgrade(config,'0006_hosting_policy')
    finally:
        engine.dispose()


@pytest.mark.parametrize('auth_mode',['config','database'])
def test_open_stdio_and_http_sessions_reject_erased_identity(erasure,monkeypatch,auth_mode):
    import asyncio
    import os
    import sys
    from fastapi.testclient import TestClient
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from contitext.api import create_app
    engine,factory,op,alice,bob,a,b,repo,event=erasure
    with factory.begin() as session:_,token=issue(session,b.principal_id,'Session credential')
    monkeypatch.setenv('DATABASE_URL',engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv('CONTITEXT_AUTH_MODE',auth_mode)
    monkeypatch.setenv('CONTITEXT_AUTH_TOKENS',json.dumps({token:{'principal_id':str(b.principal_id),'name':'Bob'}}))
    monkeypatch.setenv('CONTITEXT_MCP_TOKEN',token)
    app=create_app()
    async def scenario(http):
        params=StdioServerParameters(command=sys.executable,args=['-m','contitext.cli','mcp'],env=dict(os.environ))
        async with stdio_client(params) as (read,write):
            async with ClientSession(read,write) as client:
                await client.initialize()
                assert not (await client.call_tool('project_list',{})).isError
                headers={'Authorization':'Bearer '+token}
                assert http.get('/v1/projects',headers=headers).status_code==200
                detach(factory,b.principal_id)
                op.erase_identity(request_for(op,bob))
                assert http.get('/v1/projects',headers=headers).status_code==401
                cases={
                    'project_list':{},'project_create':{'project_id':'team/new','display_name':'New'},
                    'project_current':{'scope_id':'bob-scope'},'context_get':{'project_id':'team/shared'},
                    'context_search':{'project_id':'team/shared','query':'shared'},
                    'project_bind':{'project_id':'team/shared','scope_id':'bob-scope','session_id':'session'},
                    'context_record':{'project_id':'team/shared','scope_id':'bob-scope','session_id':'session',
                        'agent_id':'agent','source_kind':'test','source_id':'late','event_kind':'note','payload':{},'idempotency_key':'late'},
                    'context_handoff':{'project_id':'team/shared','scope_id':'bob-scope','session_id':'session',
                        'agent_id':'agent','source_kind':'test','source_id':'late','summary':'Late','next_action':'No','idempotency_key':'late-handoff'},
                }
                for name,args in cases.items():
                    result=await client.call_tool(name,args)
                    assert result.isError,name
                    assert token not in str(result)
    try:
        with TestClient(app) as http:asyncio.run(scenario(http))
    finally:app.state.engine.dispose()


def test_restore_replays_independent_deletion_intent_before_reopening(erasure,tmp_path):
    from contitext.models import Base
    engine,factory,op,alice,bob,a,b,repo,event=erasure
    with factory.begin() as session:_,token=issue(session,b.principal_id,'Backup credential')
    detach(factory,b.principal_id)
    request=request_for(op,bob)
    # Private deletion intent is outside the logical database backup.
    ledger=tmp_path/'independent-deletions.json'
    body=request.model_dump(mode='json')
    body['expected_identities']=[{'issuer':x.issuer,'subject':x.subject.get_secret_value()} for x in request.expected_identities]
    ledger.write_text(json.dumps(body));ledger.chmod(0o600)
    with engine.connect() as connection:
        backup=[(table,[dict(row) for row in connection.execute(select(table)).mappings()])
                for table in Base.metadata.sorted_tables]
    op.erase_identity(request)
    with pytest.raises(AuthenticationError):DatabaseTokenStore(factory).resolve(token)
    # Restore all Core-owned tables into this disposable, quarantined database.
    # No live client is admitted before independently replaying the deletion.
    with engine.begin() as connection:
        for table,_ in reversed(backup):connection.execute(delete(table))
        for table,rows in backup:
            if rows:connection.execute(table.insert(),rows)
    replay=ErasureRequest.model_validate_json(ledger.read_text())
    assert op.erase_identity(replay)==op.erase_identity(replay)
    with pytest.raises(AuthenticationError):DatabaseTokenStore(factory).resolve(token)
    assert export_project(factory,a,'team/shared')['events'][0]['event_id']==str(event.event_id)


def test_erasure_serializes_with_provisioning_and_concurrent_retries(erasure,monkeypatch):
    import contitext.erasure as implementation
    _,factory,op,alice,bob,a,b,repo,event=erasure
    detach(factory,b.principal_id)
    request=request_for(op,bob)
    locked,release=Event(),Event()
    original=implementation._inventory
    def pause(session,principal,key):
        result=original(session,principal,key)
        locked.set()
        assert release.wait(5)
        return result
    monkeypatch.setattr(implementation,'_inventory',pause)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first=pool.submit(op.erase_identity,request)
        assert locked.wait(5)
        retry=pool.submit(op.erase_identity,request)
        provisioning=pool.submit(provision,op,subject='bob-private-subject',workspace='fresh-bob')
        release.set()
        assert first.result(timeout=5)==retry.result(timeout=5)
        fresh=provisioning.result(timeout=5)
    assert fresh.principal_id!=b.principal_id
    with factory() as session:
        assert session.get(Principal,b.principal_id).erased_at is not None
        assert session.get(ContextEvent,event.event_id) is not None


def test_seed_cannot_relabel_or_regrant_erased_identity(erasure):
    from contitext.admin import seed_database,SeedDocument,SeedPrincipal
    engine,factory,op,alice,bob,a,b,repo,event=erasure
    detach(factory,b.principal_id)
    op.erase_identity(request_for(op,bob))
    with pytest.raises(AuthenticationError):
        seed_database(engine.url.render_as_string(hide_password=False),
                      SeedDocument(principals=[SeedPrincipal(id=b.principal_id,name='Revived name')]))
    with factory() as session:
        assert session.get(Principal,b.principal_id).name=='Erased principal'


def test_existing_remote_http_client_rejects_erased_credential(erasure):
    import asyncio
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from test_remote_mcp import running_server
    _,factory,op,alice,bob,a,b,repo,event=erasure
    with running_server(factory) as url:
        token='ctx_'+'remote-erasure-test-'*3
        op.issue_credential(CredentialRequest(actor='test-operator',operation_id='remote-key',
            principal_id=b.principal_id,name='Remote test',token=token,resource=url,
            workspace_ids={alice.workspace_id},operations={'project_list'},
            expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
        async def scenario():
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token},trust_env=False) as http:
                async with streamable_http_client(url,http_client=http) as (read,write,get_session_id):
                    async with ClientSession(read,write) as session:
                        await session.initialize()
                        assert not (await session.call_tool('project_list',{})).isError
                        detach(factory,b.principal_id)
                        op.erase_identity(request_for(op,bob))
                        headers={'Accept':'application/json, text/event-stream'}
                        if get_session_id():headers['Mcp-Session-Id']=get_session_id()
                        response=await http.post(url,headers=headers,json={'jsonrpc':'2.0','id':99,'method':'tools/list'})
                        assert response.status_code==401
                        assert token not in response.text
        asyncio.run(scenario())


@pytest.mark.parametrize('auth_mode',['config','database'])
def test_reader_marks_existing_copy_stale_after_erasure(erasure,monkeypatch,tmp_path,capsys,auth_mode):
    from types import SimpleNamespace
    from contitext import reader
    engine,factory,op,alice,bob,a,b,repo,event=erasure
    with factory.begin() as session:_,token=issue(session,b.principal_id,'Reader')
    monkeypatch.setenv('DATABASE_URL',engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv('CONTITEXT_AUTH_MODE',auth_mode)
    monkeypatch.setenv('CONTITEXT_AUTH_TOKENS',json.dumps({token:{'principal_id':str(b.principal_id),'name':'Bob'}}))
    monkeypatch.setenv('CONTITEXT_MCP_TOKEN',token)
    sleeps=[]
    def sleep(_):
        if sleeps:raise KeyboardInterrupt
        sleeps.append(True)
        detach(factory,b.principal_id)
        op.erase_identity(request_for(op,bob))
    monkeypatch.setattr(reader.time,'sleep',sleep)
    output=tmp_path/'reader'
    assert reader.run(SimpleNamespace(output=output,watch=10,project=None,json=True))==0
    outcomes=[json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [x['status'] for x in outcomes]==['ok','error']
    assert 'Refresh failed' in (output/'SYNC-STATUS.md').read_text()
    assert 'Keep this shared work' in (output/reader.project_filename('team/shared')).read_text()
