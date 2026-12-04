"""Authentication evidence is server-derived, atomic, private and bounded."""
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text

from contitext import audit
from contitext.auth import ProjectNotFoundError
from contitext.models import AuditPolicy, ContextEvent, OperationAudit, Principal, ProjectACL
from contitext.schemas import BindProjectRequest, RecordContextRequest
from test_actors import actors


def write_request(key='record'):
    return RecordContextRequest(project_id='team/project',scope_id='audit',session_id='audit',
        agent_id='forged-human',source_kind='forged-client',source_id='private-label',
        event_kind='note',payload={'text':'private context'},idempotency_key=key)


def bound_actor(actors):
    ids,factory,repo,credential=actors
    identity,key,_=credential('agent')
    repo.bind_project(identity,BindProjectRequest(project_id='team/project',scope_id='audit',session_id='audit'))
    return ids,factory,repo,identity,key


def test_event_and_operation_attribution_ignore_caller_labels_and_retry_preserves_first_proof(actors):
    ids,factory,repo,identity,key=bound_actor(actors)
    request=write_request()
    result=repo.record_context(identity,request)
    proof=result.authentication
    assert result.provenance=='authenticated'
    assert proof.principal_id==ids['agent'] and proof.actor_kind=='agent'
    assert proof.sponsor_principal_id==ids['human'] and proof.credential_id==key
    assert proof.delegation_id==ids['delegation'] and proof.credential_kind=='database'
    assert proof.credential_policy==proof.workspace_policy=='collaboration-v1'
    assert proof.operation=='context_record' and proof.outcome=='success'
    assert repo.record_context(identity,request).authentication==proof
    with factory() as session:
        rows=list(session.scalars(select(OperationAudit).where(OperationAudit.operation=='context_record')))
        assert len(rows)==2
        assert rows[0].principal_id==ids['agent'] and rows[0].sponsor_principal_id==ids['human']
        assert rows[0].event_id==result.event_id
        for row in rows:
            values={c.name:str(getattr(row,c.name)) for c in row.__table__.columns}
            assert not any(secret in str(values) for secret in ('forged-human','private-label','private context'))


def test_missing_audit_rolls_back_context_and_audit_retry_remains_safe(actors,monkeypatch):
    ids,factory,repo,identity,key=bound_actor(actors)
    original=audit.append
    def unavailable(*args,**kwargs):
        raise audit.AuditUnavailableError('synthetic audit failure')
    monkeypatch.setattr(audit,'append',unavailable)
    with pytest.raises(audit.AuditUnavailableError): repo.record_context(identity,write_request('failed'))
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(ContextEvent))==0
    monkeypatch.setattr(audit,'append',original)
    assert repo.record_context(identity,write_request('failed')).authentication is not None


def test_historical_event_stays_explicitly_unverified_after_read_and_idempotent_retry(actors):
    ids,factory,repo,identity,key=bound_actor(actors)
    request=write_request('legacy')
    with factory.begin() as session:
        event=ContextEvent(event_id=uuid4(),project_id=ids['project'],principal_id=ids['agent'],scope_id='audit',session_id='audit',
            agent_id=request.agent_id,source_kind=request.source_kind,source_id=request.source_id,
            event_kind='note',payload=request.payload,idempotency_key=request.idempotency_key)
        session.add(event)
        event_id=event.event_id
    replay=repo.record_context(identity,request)
    assert replay.event_id==event_id and replay.authentication is None and replay.provenance=='legacy_caller_supplied'
    result=repo.search_context(identity,'team/project','private')
    assert result.results[0].event.provenance=='legacy_caller_supplied'
    with factory() as session: assert session.get(ContextEvent,event_id).authentication is None


def test_denials_have_no_unvalidated_targets_and_database_enforces_retention_and_capacity(actors):
    ids,factory,repo,identity,key=bound_actor(actors)
    with factory.begin() as session:
        policy=session.get(AuditPolicy,1)
        policy.security_max_records=3
        policy.security_retention_days=1
    for index in range(6):
        with pytest.raises(ProjectNotFoundError): repo.get_context(identity,'team/private-unknown-'+str(index))
    with factory() as session:
        rows=list(session.scalars(select(OperationAudit).where(OperationAudit.visibility=='security')))
        assert len(rows)==3
        assert all(row.outcome=='denied' and row.workspace_id is None and row.project_id is None and row.event_id is None for row in rows)
        assert all(row.principal_id==ids['agent'] for row in rows)
    with factory.begin() as session:
        session.execute(text("UPDATE operation_audit SET created_at=clock_timestamp()-interval '2 days' WHERE visibility='security'"))
        assert session.scalar(text('SELECT public.contitext_prune_security_audit(false)'))==3
        assert session.scalar(select(func.count()).select_from(OperationAudit).where(OperationAudit.visibility=='security'))==0


def test_permission_views_separate_project_workspace_and_security_authority(actors):
    from contitext.audit_views import AuditReader, AuditOperatorV1
    from contitext.auth import GrantDeniedError
    from test_actors import OPS
    ids,factory,repo,credential=actors
    human,_,_=credential('human',ops=OPS|{'audit_project','audit_workspace'})
    other,_,_=credential('other',ops=OPS|{'audit_project','audit_workspace'})
    reader,_,_=credential('reader',ops=OPS|{'audit_project','audit_workspace'})
    with factory.begin() as session:
        audit.operator_success(session,'project_grant',actor='test-operator',workspace_id=ids['workspace'],project_id=ids['project'],visibility='project',subject_principal_id=ids['reader'],new_role='reader')
        audit.operator_success(session,'workspace_grant',actor='test-operator',workspace_id=ids['workspace'],visibility='workspace',subject_principal_id=ids['reader'],new_role='member')
        audit.denied(factory,None,'authenticate')
    view=AuditReader(factory)
    assert [row.operation for row in view.project(human,'team/project').records]==['project_grant']
    assert [row.operation for row in view.workspace(human,'team').records]==['workspace_grant']
    # This member owns a project but has no workspace ownership.
    assert view.project(other,'team/project').records
    with pytest.raises(ProjectNotFoundError): view.workspace(other,'team')
    with pytest.raises(ProjectNotFoundError): view.project(reader,'team/project')
    with factory.begin() as session:
        session.delete(session.get(ProjectACL,(ids['project'],ids['human'])))
    with pytest.raises(ProjectNotFoundError): view.project(human,'team/project')
    # Workspace ownership cannot expose project audit after the project grant is gone.
    assert view.workspace(human,'team').records
    security=AuditOperatorV1(factory,allowed_actors={'security-reader'})
    from contitext.auth import AuthenticationError
    with pytest.raises(AuthenticationError): security.security(actor=str(ids['human']))
    assert all(row.visibility=='security' for row in security.security(actor='security-reader').records)
    from contitext.operator_v1 import Operation
    with pytest.raises(AuthenticationError):security.prune(Operation(actor='security-reader',operation_id='not-maintenance'))
    assert not hasattr(security,'provision')


def test_operator_mutation_and_audit_commit_together_and_sponsor_acceptance_attributes_human(actors,monkeypatch):
    from contitext.collaboration_v1 import ClassificationRequest, DelegationAcceptance
    from test_actors import OPS,operator
    ids,factory,repo,credential=actors
    with factory() as session: revision=session.get(Principal,ids['other']).classification_revision
    request=ClassificationRequest(actor='test-operator',operation_id='audited-classify',principal_id=ids['other'],expected_revision=revision,actor_kind='human',reviewed=True)
    original=audit.append
    def unavailable(*args,**kwargs): raise audit.AuditUnavailableError('synthetic failure')
    monkeypatch.setattr(audit,'append',unavailable)
    with pytest.raises(audit.AuditUnavailableError): operator(factory).classify(request)
    with factory() as session: assert session.get(Principal,ids['other']).classification_revision==revision
    monkeypatch.setattr(audit,'append',original)
    operator(factory).classify(request)
    sponsor,_,_=credential('other',ops=OPS|{'actor_manage'})
    operator(factory).accept_delegation(DelegationAcceptance(actor='test-operator',operation_id='accept-audit',principal_id=ids['agent'],sponsor_principal_id=ids['other'],expected_delegation_id=ids['delegation'],workspace_ids={ids['workspace']},project_ids={ids['project']},operations=OPS,accepted=True),sponsor=sponsor)
    with factory() as session:
        row=session.scalar(select(OperationAudit).where(OperationAudit.operation=='collaboration.accept_delegation'))
        assert row.principal_id==ids['other'] and row.actor_kind=='human' and row.operator_reference is not None
        assert row.subject_principal_id==ids['agent']


def test_rest_correlation_and_validation_audit_are_server_derived(actors,caplog):
    import logging
    from fastapi.testclient import TestClient
    from contitext.api import create_app
    from contitext.credentials import DatabaseTokenStore
    from contitext.service import ContextService
    from test_actors import RESOURCE
    ids,factory,repo,credential=actors
    identity,key,token=credential('agent')
    client=TestClient(create_app(service=ContextService(repo),token_store=DatabaseTokenStore(factory,resource=RESOURCE)))
    headers={'Authorization':'Bearer '+token,'x-request-id':'forged-private-request-label'}
    client.put('/v1/scopes/audit/binding',headers=headers,json={'project_id':'team/project','session_id':'audit'})
    body=write_request().model_dump(mode='json');body.pop('project_id')
    with caplog.at_level(logging.INFO,logger='contitext.http'):
        result=client.post('/v1/projects/team/project/events',headers=headers,json=body)
        invalid=client.post('/v1/projects/team/private-target/events',headers=headers,json={})
    assert result.status_code==201 and invalid.status_code==422
    correlation_id=UUID(result.headers['x-request-id'])
    assert result.json()['authentication']['correlation_id']==str(correlation_id)
    with factory() as session:
        rows=list(session.scalars(select(OperationAudit).where(OperationAudit.correlation_id==correlation_id)))
        assert len(rows)==1 and rows[0].credential_id==key
        failures=list(session.scalars(select(OperationAudit).where(OperationAudit.correlation_id==UUID(invalid.headers['x-request-id']))))
        assert len(failures)==1 and failures[0].outcome=='error' and failures[0].project_id is None
    records=[r.__dict__ for r in caplog.records if r.name=='contitext.http']
    assert records and not any(value in str(records) for value in ('private-target','forged-private-request-label',token))


def test_rest_audit_views_require_independent_current_authority(actors):
    from fastapi.testclient import TestClient
    from contitext.api import create_app
    from contitext.credentials import DatabaseTokenStore
    from contitext.service import ContextService
    from test_actors import OPS,RESOURCE
    ids,factory,repo,credential=actors
    human,_,token=credential('human',ops=OPS|{'audit_project','audit_workspace'})
    _,_,reader_token=credential('reader',ops=OPS|{'audit_project','audit_workspace'})
    _,_,agent_token=credential('agent')
    with factory.begin() as session:
        audit.permission_success(session,'project_grant',workspace_id=ids['workspace'],project_id=ids['project'],visibility='project',subject_principal_id=ids['reader'],new_role='reader')
    client=TestClient(create_app(service=ContextService(repo),token_store=DatabaseTokenStore(factory,resource=RESOURCE)))
    url='/v1/audit/projects/team/project'
    assert client.get(url,headers={'Authorization':'Bearer '+token}).json()['records'][0]['operation']=='project_grant'
    assert client.get(url,headers={'Authorization':'Bearer '+reader_token}).status_code==404
    assert client.get(url,headers={'Authorization':'Bearer '+agent_token}).status_code==403
    assert client.get('/v1/audit/security',headers={'Authorization':'Bearer '+token}).status_code==404
    with factory.begin() as session:
        session.delete(session.get(ProjectACL,(ids['project'],ids['human'])))
    assert client.get(url,headers={'Authorization':'Bearer '+token}).status_code==404
    assert client.get('/v1/audit/workspaces/team',headers={'Authorization':'Bearer '+token}).status_code==200


def test_security_policy_revision_prune_and_concurrent_capacity(actors):
    from concurrent.futures import ThreadPoolExecutor
    from contitext.audit_views import AuditOperatorV1,SecurityPolicyRequest
    from contitext.operator_v1 import Operation
    ids,factory,repo,credential=actors
    operator=AuditOperatorV1(factory,allowed_actors={'security-reader'},management_actors={'security-reader'})
    policy=operator.policy(actor='security-reader')
    request=SecurityPolicyRequest(actor='security-reader',operation_id='finite-policy',expected_updated_at=policy.updated_at,
        security_retention_days=1,security_max_records=4)
    changed=operator.configure(request)
    assert changed.security_max_records==4
    assert operator.configure(request)==changed
    with pytest.raises(ValueError,match='policy changed'):
        operator.configure(request.model_copy(update={'operation_id':'stale-policy'}))
    with ThreadPoolExecutor(max_workers=8) as workers:
        list(workers.map(lambda _:audit.denied(factory,None,'authenticate'),range(32)))
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(OperationAudit).where(OperationAudit.visibility=='security'))==4
    with factory.begin() as session:
        session.execute(text("UPDATE operation_audit SET created_at=clock_timestamp()-interval '2 days' WHERE visibility='security'"))
    assert operator.security(actor='security-reader').records==[]
    operator.prune(Operation(actor='security-reader',operation_id='scheduled-prune'))
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(OperationAudit).where(OperationAudit.created_at<datetime.now(timezone.utc)-timedelta(days=1)))==0
        assert session.get(AuditPolicy,1).last_pruned_at>=changed.last_pruned_at


@pytest.mark.parametrize('mutation',['bind','create','permission'])
def test_audit_failure_rolls_back_other_mutations(actors,monkeypatch,mutation):
    from contitext.models import Project,ScopeBinding,WorkspaceMember
    from contitext.schemas import CreateProjectRequest
    from contitext.workspaces import change_membership
    from test_actors import OPS
    ids,factory,repo,credential=actors
    human,_,_=credential('human',ops=OPS|{'project_create'})
    def unavailable(*args,**kwargs):raise audit.AuditUnavailableError('synthetic failure')
    monkeypatch.setattr(audit,'append',unavailable)
    with pytest.raises(audit.AuditUnavailableError):
        if mutation=='bind':
            repo.bind_project(human,BindProjectRequest(project_id='team/project',scope_id='rollback',session_id='rollback'))
        elif mutation=='create':
            repo.create_project(human,CreateProjectRequest(project_id='team/rollback',display_name='Rollback'))
        else:
            with factory.begin() as session:
                change_membership(session,'team',ids['human'],ids['other'],'owner')
    with factory() as session:
        assert session.get(ScopeBinding,(ids['human'],'rollback')) is None
        assert session.scalar(select(Project).where(Project.slug=='rollback')) is None
        assert session.get(WorkspaceMember,(ids['workspace'],ids['other'])).role=='member'


def test_upgrade_retains_old_event_provenance_and_detects_permission_audit_loss(migrated_database_url,tmp_path):
    from alembic import command
    from sqlalchemy import create_engine
    from contitext.db import create_session_factory
    from contitext.upgrade import inspect_upgrade,compare_snapshot,write_snapshot
    from test_migrations import alembic_config
    config=alembic_config()
    command.downgrade(config,'0009_collaboration_actors')
    engine=create_engine(migrated_database_url)
    owner,project,event=[uuid4() for _ in range(3)]
    workspace=UUID('00000000-0000-4000-8000-000000000001')
    try:
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO principals(id,name) VALUES (:id,'Historic name')"),{'id':owner})
            connection.execute(text("INSERT INTO projects(id,workspace_id,slug,display_name,status) VALUES (:id,:workspace,'old','Old','active')"),{'id':project,'workspace':workspace})
            connection.execute(text("""INSERT INTO context_events(event_id,project_id,principal_id,scope_id,session_id,agent_id,source_kind,source_id,event_kind,payload,idempotency_key)
                VALUES (:id,:project,:owner,'s','s','historic-label','test','old','note','{}','old')"""),{'id':event,'project':project,'owner':owner})
        before=inspect_upgrade(migrated_database_url);baseline=tmp_path/'old.json';write_snapshot(before,baseline)
        command.upgrade(config,'head')
        after=inspect_upgrade(migrated_database_url);compare_snapshot(after,baseline)
        assert after['comparison']['matches']
        factory=create_session_factory(engine)
        with factory.begin() as session:
            assert session.get(ContextEvent,event).authentication is None
            audit.permission_success(session,'project_grant',workspace_id=workspace,project_id=project,visibility='project',subject_principal_id=owner,new_role='owner')
        path=tmp_path/'audited.json';write_snapshot(inspect_upgrade(migrated_database_url),path)
        audit.denied(factory,None,'authenticate')
        healthy=inspect_upgrade(migrated_database_url);compare_snapshot(healthy,path)
        assert healthy['comparison']['matches']  # Bounded security churn is expected.
        with engine.begin() as connection:connection.execute(text("DELETE FROM operation_audit WHERE visibility='project'"))
        damaged=inspect_upgrade(migrated_database_url);compare_snapshot(damaged,path)
        assert damaged['comparison']['different']==['audit']
        with pytest.raises(RuntimeError,match='audit evidence'):command.downgrade(config,'0009_collaboration_actors')
    finally:
        engine.dispose()
