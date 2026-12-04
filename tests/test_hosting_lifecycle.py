from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text

from contitext.auth import PrincipalIdentity, ProjectNotFoundError
from contitext.db import create_session_factory
from contitext.limits import Limits, ResourceLimitError, admit
from contitext.models import Workspace, WorkspaceMember, ContextEvent, ScopeBinding, Principal, WorkspaceUsage
from contitext.operator_v1 import (OperatorV1, PolicyRequest, SuspensionRequest, PurgeRequest, WorkspaceRequest,
    CredentialRequest)
from contitext.portable import export_project
from contitext.repository import Repository
from contitext.schemas import BindProjectRequest, CreateProjectRequest, RecordContextRequest
from test_hosting_identity import provision


@pytest.fixture
def lifecycle(migrated_database_url):
    engine=create_engine(migrated_database_url)
    factory=create_session_factory(engine)
    operator=OperatorV1(factory,allowed_actors=frozenset({'test-operator'}))
    owner=provision(operator)
    principal=PrincipalIdentity(owner.principal_id,'One')
    repo=Repository(factory,compatibility_workspace='')
    repo.create_project(principal,CreateProjectRequest(project_id='one/research',display_name='One'))
    repo.bind_project(principal,BindProjectRequest(project_id='one/research',scope_id='same',session_id='same'))
    yield factory,operator,owner,principal,repo
    engine.dispose()


def base(owner):
    return dict(actor='test-operator',operation_id=str(uuid4()),workspace_id=owner.workspace_id,owner_principal_id=owner.principal_id)


def event(principal,key,project='one/research'):
    return RecordContextRequest(project_id=project,scope_id='same',session_id='same',agent_id=str(principal.principal_id),
        source_kind='test',source_id=key,event_kind='note',payload={'summary':key,'nested':{'unicode':'Å'}},idempotency_key=key)


def test_concurrent_event_limits_and_idempotent_storage_accounting(lifecycle):
    factory,operator,owner,principal,repo=lifecycle
    operator.set_policy(PolicyRequest(**base(owner),limits=Limits(max_events=3)))
    def write(index):
        try:return repo.record_context(principal,event(principal,str(index)))
        except ResourceLimitError:return None
    with ThreadPoolExecutor(max_workers=6) as workers:
        results=list(workers.map(write,range(12)))
    committed=[r for r in results if r]
    assert len(committed)==3
    first=committed[0]
    assert repo.record_context(principal,event(principal,first.idempotency_key)).event_id==first.event_id
    usage=operator.usage(WorkspaceRequest(**base(owner)))
    assert usage['events']==3 and usage['storage_bytes']>0
    assert 'summary' not in json.dumps(usage)


def test_rate_and_concurrency_limits_are_shared_across_sessions(lifecycle):
    factory,operator,owner,principal,repo=lifecycle
    operator.set_policy(PolicyRequest(**base(owner),limits=Limits(requests_per_minute=1,concurrent_requests=1)))
    with factory.begin() as session:session.execute(text('DELETE FROM workspace_usage'))
    repo.get_context(principal,'one/research')
    with pytest.raises(ResourceLimitError,match='rate_limit'):
        Repository(factory,compatibility_workspace='').get_context(principal,'one/research')
    with factory.begin() as session:session.execute(text('DELETE FROM workspace_usage'))
    with factory.begin() as held:
        admit(held,owner.workspace_id)
        with factory.begin() as other:
            with pytest.raises(ResourceLimitError,match='concurrency'):
                admit(other,owner.workspace_id)


def test_suspension_and_purge_preserve_other_workspaces_shared_principal(lifecycle):
    factory,operator,owner,principal,repo=lifecycle
    second=provision(operator,workspace='two')
    repo.create_project(principal,CreateProjectRequest(project_id='two/research',display_name='Two'))
    saved=repo.record_context(principal,event(principal,'one'))
    repo.bind_project(principal,BindProjectRequest(project_id='two/research',scope_id='two',session_id='s'))
    repo.record_context(principal,event(principal,'two','two/research').model_copy(update={'scope_id':'two'}))
    operator.suspend(SuspensionRequest(**base(owner),suspended=True))
    with pytest.raises(ProjectNotFoundError):repo.get_context(principal,'one/research')
    assert [p.project_id for p in repo.list_projects(principal).projects]==['two/research']
    assert repo.get_context(principal,'two/research').overview.display_name=='Two'
    request=PurgeRequest(**base(owner),expected_workspace_slug='one')
    receipt=operator.purge(request)
    assert operator.purge(request)==receipt
    with factory() as session:
        assert session.get(Workspace,owner.workspace_id) is None
        assert session.get(Workspace,second.workspace_id) is not None
        assert session.get(Principal,principal.principal_id) is not None
        assert session.get(ContextEvent,saved.event_id) is None
        assert session.get(ScopeBinding,(principal.principal_id,'same')) is None
        assert session.get(ScopeBinding,(principal.principal_id,'two')) is not None
        assert len(list(session.scalars(select(ContextEvent))))==1
        from contitext.models import OperationAudit
        assert not list(session.scalars(select(OperationAudit).where(OperationAudit.workspace_id==owner.workspace_id)))
        assert list(session.scalars(select(OperationAudit).where(OperationAudit.workspace_id==second.workspace_id)))


def test_portable_export_all_events_provenance_and_cursor_isolation(lifecycle):
    factory,operator,owner,principal,repo=lifecycle
    recorded=[repo.record_context(principal,event(principal,str(i))) for i in range(5)]
    page=export_project(factory,principal,'one/research',limit=2)
    assert page['format']=='contitext-portable-v1'
    # An append after the first page belongs to the next export, not this snapshot.
    repo.record_context(principal,event(principal,'later'))
    events=page['events']
    cursor=page['next_cursor']
    while cursor:
        page=export_project(factory,principal,'one/research',limit=2,cursor=cursor)
        events+=page['events'];cursor=page['next_cursor']
    assert [e['event_id'] for e in events]==[str(e.event_id) for e in recorded]
    assert all(e['source_kind']=='test' and e['session_id']=='same' and e['idempotency_key'] for e in events)
    assert 'token_hash' not in json.dumps(page)
    assert all(e['provenance']=='authenticated' and e['authentication']['credential_kind']=='config' for e in events)
    assert all(e['authentication']['credential_id'] is None for e in events)
    with pytest.raises(ValueError):export_project(factory,principal,'one/research',cursor='bad')
    stranger=PrincipalIdentity(uuid4(),'Stranger')
    with pytest.raises(ProjectNotFoundError):export_project(factory,stranger,'one/research')


def test_project_and_event_byte_limits_and_owner_confirmation(lifecycle):
    factory,operator,owner,principal,repo=lifecycle
    operator.set_policy(PolicyRequest(**base(owner),limits=Limits(max_projects=1,max_event_bytes=10)))
    with pytest.raises(ResourceLimitError,match='project_limit'):
        repo.create_project(principal,CreateProjectRequest(project_id='one/second',display_name='Denied'))
    with pytest.raises(ResourceLimitError,match='event_size'):
        repo.record_context(principal,event(principal,'large'))
    with pytest.raises(ValueError,match='confirmation'):
        operator.purge(PurgeRequest(**base(owner),expected_workspace_slug='other'))
    with pytest.raises(ValueError,match='owner'):
        operator.suspend(SuspensionRequest(**{**base(owner),'owner_principal_id':uuid4()},suspended=True))
    assert repo.get_context(principal,'one/research').overview.display_name=='One'


def test_growth_limit_holds_across_independent_processes(lifecycle):
    import os
    import subprocess
    import sys
    factory,operator,owner,principal,repo=lifecycle
    operator.set_policy(PolicyRequest(**base(owner),limits=Limits(max_events=1)))
    program='''import os,sys
from uuid import UUID
from sqlalchemy import create_engine
from contitext.db import create_session_factory
from contitext.auth import PrincipalIdentity
from contitext.repository import Repository
from contitext.schemas import RecordContextRequest
from contitext.limits import ResourceLimitError
engine=create_engine(os.environ['CONTITEXT_TEST_DATABASE_URL'])
p=PrincipalIdentity(UUID(sys.argv[1]),'Test')
try:
 Repository(create_session_factory(engine),compatibility_workspace='').record_context(p,RecordContextRequest(
  project_id='one/research',scope_id='same',session_id='same',agent_id=str(p.principal_id),source_kind='test',
  source_id=sys.argv[2],event_kind='note',payload={'summary':'concurrent'},idempotency_key=sys.argv[2]))
 print('saved')
except ResourceLimitError: print('limited')
finally: engine.dispose()
'''
    def execute(index):
        result=subprocess.run([sys.executable,'-c',program,str(principal.principal_id),str(index)],
            env=os.environ.copy(),capture_output=True,text=True,timeout=15,check=True)
        return result.stdout.strip()
    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(execute,range(2)))==['limited','saved']


def test_storage_budget_includes_provenance_and_purge_restricts_shared_credentials(lifecycle):
    from contitext.credentials import DatabaseTokenStore
    factory,operator,owner,principal,repo=lifecycle
    second=provision(operator,workspace='two')
    token='ctx_'+'shared-credential-'*4
    operator.issue_credential(CredentialRequest(actor='test-operator',operation_id='key',principal_id=principal.principal_id,
        name='Shared',token=token,resource='https://core.example/mcp',workspace_ids={owner.workspace_id,second.workspace_id},
        operations={'project_list'},expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
    operator.set_policy(PolicyRequest(**base(owner),limits=Limits(max_storage_bytes=1000)))
    with pytest.raises(ResourceLimitError,match='storage_limit'):
        repo.record_context(principal,event(principal,'small').model_copy(update={'source_id':'large provenance'*1000}))
    operator.purge(PurgeRequest(**base(owner),expected_workspace_slug='one'))
    identity=DatabaseTokenStore(factory).resolve(token)
    assert identity.workspace_ids==frozenset({second.workspace_id})


def test_runtime_role_can_use_core_but_cannot_administer_credentials(lifecycle,migrated_database_url):
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import DBAPIError
    from contitext.database_roles import grant_runtime_access,require_runtime_role
    factory,operator,owner,principal,repo=lifecycle
    admin=create_engine(migrated_database_url)
    role='core_test_runtime_'+uuid4().hex[:12]
    runtime=None
    try:
        with admin.begin() as connection:
            connection.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD 'synthetic-test-only' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT"))
            grant_runtime_access(connection,role)
        runtime=create_engine(make_url(migrated_database_url).set(username=role,password='synthetic-test-only'))
        require_runtime_role(runtime)
        restricted=Repository(create_session_factory(runtime),compatibility_workspace='')
        assert restricted.get_context(principal,'one/research').overview.display_name=='One'
        assert restricted.record_context(principal,event(principal,'runtime')).idempotency_key=='runtime'
        from contitext.audit import denied
        with admin.begin() as connection:
            connection.execute(text('UPDATE audit_policy SET security_max_records=2'))
        for _ in range(5):denied(create_session_factory(runtime),None,'authenticate')
        with runtime.connect() as connection:
            assert connection.scalar(text("SELECT count(*) FROM operation_audit WHERE visibility='security'"))==2
        with runtime.begin() as connection:
            with pytest.raises(DBAPIError):connection.execute(text('DELETE FROM credentials'))
        for forbidden in ('DELETE FROM operation_audit', 'UPDATE audit_policy SET security_max_records=1'):
            with runtime.begin() as connection:
                with pytest.raises(DBAPIError): connection.execute(text(forbidden))
        with pytest.raises(ValueError):require_runtime_role(admin)
    finally:
        if runtime:runtime.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP OWNED BY {role}'))
            connection.execute(text(f'DROP ROLE {role}'))
        admin.dispose()


def test_large_legacy_event_exports_completely_as_bounded_fragments(lifecycle):
    factory,operator,owner,principal,repo=lifecycle
    recorded=repo.record_context(principal,event(principal,'legacy-large'))
    payload={'text':'Long legacy data Å '*20000}
    # Historical data predates the new event limit; do not truncate it on upgrade.
    with factory.begin() as session:
        session.execute(text('UPDATE context_events SET payload=CAST(:payload AS jsonb) WHERE event_id=:id'),
            {'payload':json.dumps(payload),'id':recorded.event_id})
    bounded=Repository(factory,compatibility_workspace='',max_event_read_bytes=262144)
    with pytest.raises(ResourceLimitError,match='use_export'):
        bounded.get_context(principal,'one/research')
    cursor=None;pieces=[];offset=0
    while True:
        page=export_project(factory,principal,'one/research',cursor=cursor)
        assert len(json.dumps(page).encode())<1048576
        for fragment in page['event_fragments']:
            assert fragment['offset']==offset
            pieces.append(fragment['text']);offset+=len(fragment['text'])
        cursor=page['next_cursor']
        if not cursor:break
    restored=json.loads(''.join(pieces))
    assert restored['event_id']==str(recorded.event_id) and restored['payload']==payload


def test_busy_workspace_does_not_block_an_unrelated_authorized_workspace(lifecycle):
    import time
    factory,operator,owner,principal,repo=lifecycle
    other=provision(operator,subject='other',workspace='other')
    other_principal=PrincipalIdentity(other.principal_id,'Other')
    repo.create_project(other_principal,CreateProjectRequest(project_id='other/research',display_name='Other'))
    operator.set_policy(PolicyRequest(**base(owner),limits=Limits(concurrent_requests=1)))
    with factory.begin() as held:
        admit(held,owner.workspace_id)
        def rejected(_):
            with pytest.raises(ResourceLimitError,match='concurrency'):
                repo.get_context(principal,'one/research')
        started=time.monotonic()
        with ThreadPoolExecutor(max_workers=4) as workers:
            attempts=[workers.submit(rejected,index) for index in range(16)]
            response=workers.submit(repo.get_context,other_principal,'other/research').result(timeout=5)
            for attempt in attempts:attempt.result(timeout=5)
        assert response.overview.display_name=='Other'
        assert time.monotonic()-started<5
