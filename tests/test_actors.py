"""Independent actor authority against PostgreSQL, including already-open identities."""
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, delete, select

from contitext.auth import AuthenticationError, GrantDeniedError, PrincipalIdentity, ProjectNotFoundError
from contitext.credentials import DatabaseTokenStore, issue, revoke, rotate
from contitext.db import create_session_factory
from contitext.models import ActorDelegation, Credential, Principal, Project, ProjectACL, Workspace, WorkspaceMember
from contitext.repository import Repository
from contitext.schemas import BindProjectRequest, CreateProjectRequest

RESOURCE='https://core.example/mcp'
OPS={'project_list','project_bind','project_current','context_get','context_search','context_record','context_handoff'}


@pytest.fixture
def actors(migrated_database_url):
    engine=create_engine(migrated_database_url)
    factory=create_session_factory(engine)
    ids={key:uuid4() for key in ('human','agent','service','reader','other','workspace','project','second','delegation','service_delegation')}
    with factory.begin() as session:
        for name in ('human','agent','service','reader','other'):
            kind={'agent':'agent','service':'service_account'}.get(name,'human')
            session.add(Principal(id=ids[name],name=name,actor_kind=kind))
        session.add(Workspace(id=ids['workspace'],slug='team',display_name='Team',authorization_policy='collaboration-v1'))
        session.flush()
        for name in ('human','agent','service','reader','other'):
            member=WorkspaceMember(workspace_id=ids['workspace'],principal_id=ids[name],role='owner' if name=='human' else 'member')
            session.add(member)
        for name in ('project','second'):
            session.add(Project(id=ids[name],workspace_id=ids['workspace'],slug=name,display_name=name,status='active'))
        session.flush()
        for name in ('human','agent','service','reader','other'):
            member=session.get(WorkspaceMember,(ids['workspace'],ids[name]))
            for project in ('project','second'):
                session.add(ProjectACL(project_id=ids[project],principal_id=ids[name],role='reader' if name=='reader' else 'owner',membership_generation=member.generation))
        for name in ('agent','service'):
            session.add(ActorDelegation(id=ids['delegation' if name=='agent' else 'service_delegation'],actor_principal_id=ids[name],sponsor_principal_id=ids['human'],workspace_ids=[str(ids['workspace'])],project_ids=[str(ids['project'])],operations=sorted(OPS)))
    def credential(name,*,projects=None,ops=None,legacy=False):
        with factory.begin() as session:
            row,token=issue(session,ids[name],name,expires_at=datetime.now(timezone.utc)+timedelta(hours=1),
                workspace_ids=[ids['workspace']],operations=ops or OPS,resource=RESOURCE,
                authorization_policy='legacy-v1' if legacy else 'collaboration-v1',
                project_ids=projects if projects is not None else ([ids['project']] if name in ('agent','service') and not legacy else None),
                delegation_id=ids['delegation' if name=='agent' else 'service_delegation'] if name in ('agent','service') and not legacy else None)
            identifier=row.id
        return DatabaseTokenStore(factory,resource=RESOURCE).resolve(token),identifier,token
    yield ids,factory,Repository(factory),credential
    engine.dispose()


def test_independent_project_bounds_and_sponsor_role_intersection(actors):
    ids,factory,repo,credential=actors
    actor,_,_=credential('agent')
    assert [p.project_id for p in repo.list_projects(actor,limit=1).projects]==['team/project']
    assert repo.list_projects(actor,limit=1).next_cursor is None
    repo.bind_project(actor,BindProjectRequest(project_id='team/project',scope_id='actor',session_id='session'))
    with pytest.raises(ProjectNotFoundError):
        repo.get_context(actor,'team/second')
    with factory.begin() as session:
        session.get(ProjectACL,(ids['project'],ids['human'])).role='reader'
    assert repo.list_projects(actor).projects[0].role=='reader'
    with factory.begin() as session:
        session.delete(session.get(ProjectACL,(ids['project'],ids['agent'])))
    assert repo.list_projects(actor).projects==[]


@pytest.mark.parametrize('change',['credential','delegation','sponsor_membership','sponsor_acl','actor_membership','actor_classification','resource'])
def test_next_call_rechecks_current_authority_on_resolved_identity(actors,change):
    ids,factory,repo,credential=actors
    actor,credential_id,_=credential('agent')
    assert repo.list_projects(actor).projects
    with factory.begin() as session:
        if change=='credential': revoke(session,credential_id)
        elif change=='delegation': session.get(ActorDelegation,ids['delegation']).revoked_at=datetime.now(timezone.utc)
        elif change=='sponsor_membership': session.delete(session.get(WorkspaceMember,(ids['workspace'],ids['human'])))
        elif change=='sponsor_acl': session.delete(session.get(ProjectACL,(ids['project'],ids['human'])))
        elif change=='actor_membership': session.delete(session.get(WorkspaceMember,(ids['workspace'],ids['agent'])))
        elif change=='actor_classification': session.get(Principal,ids['agent']).classification_revision=uuid4()
        else: session.get(Credential,credential_id).resource='https://different.example/mcp'
    assert repo.list_projects(actor).projects==[]


def test_strict_workspace_refuses_legacy_keys_without_changing_other_legacy_authority(actors):
    ids,factory,repo,credential=actors
    legacy,_,_=credential('human',legacy=True)
    assert repo.list_projects(legacy).projects==[]
    with factory.begin() as session:
        session.get(Workspace,ids['workspace']).authorization_policy='legacy-v1'
    assert len(repo.list_projects(legacy).projects)==2
    # A strict actor key remains bounded even in a legacy workspace.
    actor,_,_=credential('agent')
    assert len(repo.list_projects(actor).projects)==1


def test_membership_readmission_does_not_reactivate_dormant_grants(actors):
    ids,factory,repo,credential=actors
    actor,_,_=credential('agent')
    with factory.begin() as session:
        session.delete(session.get(WorkspaceMember,(ids['workspace'],ids['agent'])))
    with factory.begin() as session:
        session.add(WorkspaceMember(workspace_id=ids['workspace'],principal_id=ids['agent'],role='member'))
    assert repo.list_projects(actor).projects==[]


def test_rotation_preserves_bounds_and_delegates_cannot_request_human_operations(actors):
    ids,factory,repo,credential=actors
    actor,key,token=credential('service')
    with factory.begin() as session:
        replacement,new_token=rotate(session,key)
        assert replacement.project_ids==[str(ids['project'])]
        assert replacement.delegation_id==ids['service_delegation']
        assert replacement.authorization_policy=='collaboration-v1'
    resolver=DatabaseTokenStore(factory,resource=RESOURCE)
    with pytest.raises(AuthenticationError): resolver.resolve(token)
    assert len(repo.list_projects(resolver.resolve(new_token)).projects)==1
    for operation in ('export','project_create','credential_manage','actor_manage','policy_manage'):
        with pytest.raises(ValueError): credential('agent',ops={operation})
    with pytest.raises(GrantDeniedError):
        repo.create_project(actor,CreateProjectRequest(project_id='team/nope',display_name='No'))
    with pytest.raises(AuthenticationError): DatabaseTokenStore(factory).resolve(new_token)
    with pytest.raises(AuthenticationError): DatabaseTokenStore(factory,resource='https://different.example/mcp').resolve(new_token)


def operator(factory):
    from contitext.collaboration_v1 import CollaborationOperatorV1
    return CollaborationOperatorV1(factory,allowed_actors={'test-operator'},revision_key=b'synthetic-revision-key-only-32-bytes',erasure_key=b'synthetic-erasure-key-only-32-bytes')


def test_export_requires_current_human_writer_and_creation_is_human_only(actors):
    from contitext.namespaces import ProjectResolver
    ids,factory,repo,credential=actors
    reader,_,_=credential('reader',ops=OPS|{'export','project_create'})
    human,_,_=credential('human',ops=OPS|{'export','project_create'})
    with factory.begin() as session:
        with pytest.raises(ProjectNotFoundError): ProjectResolver().resolve(session,reader,'team/project',operation='export')
        assert ProjectResolver().resolve(session,human,'team/project',operation='export').role=='owner'
    created=repo.create_project(human,CreateProjectRequest(project_id='team/new-project',display_name='Created'))
    assert created.role=='owner'
    assert any(p.project_id=='team/new-project' for p in repo.list_projects(human).projects)


def test_reviewed_classification_invalidates_strict_keys_without_relabeling_old_events(actors):
    from contitext.collaboration_v1 import ClassificationRequest
    ids,factory,repo,credential=actors
    human,_,_=credential('other')
    with factory() as session: revision=session.get(Principal,ids['other']).classification_revision
    request=ClassificationRequest(actor='test-operator',operation_id='classification',principal_id=ids['other'],expected_revision=revision,actor_kind='human',reviewed=True)
    result=operator(factory).classify(request)
    assert result['classification_revision']!=str(revision)
    assert operator(factory).classify(request)==result
    assert repo.list_projects(human).projects==[]
    assert len(repo.list_projects(credential('other')[0]).projects)==2


def test_sponsor_transfer_requires_verified_acceptance_revokes_keys_and_retry_rechecks(actors):
    from contitext.collaboration_v1 import DelegationAcceptance
    ids,factory,repo,credential=actors
    old_actor,key,_=credential('agent')
    sponsor,sponsor_key,_=credential('other',ops=OPS|{'actor_manage'})
    request=DelegationAcceptance(actor='test-operator',operation_id='transfer',principal_id=ids['agent'],sponsor_principal_id=ids['other'],expected_delegation_id=ids['delegation'],workspace_ids={ids['workspace']},project_ids={ids['project']},operations=OPS,accepted=True)
    with pytest.raises(AuthenticationError): operator(factory).accept_delegation(request,sponsor=credential('human',ops=OPS|{'actor_manage'})[0])
    assert repo.list_projects(old_actor).projects
    result=operator(factory).accept_delegation(request,sponsor=sponsor)
    assert operator(factory).accept_delegation(request,sponsor=sponsor)==result
    assert repo.list_projects(old_actor).projects==[]
    with factory.begin() as session:
        assert session.get(Credential,key).revoked_at is not None
        _,token=issue(session,ids['agent'],'Replacement',expires_at=datetime.now(timezone.utc)+timedelta(hours=1),
            workspace_ids={ids['workspace']},project_ids={ids['project']},operations=OPS,resource=RESOURCE,
            authorization_policy='collaboration-v1',delegation_id=UUID(result['delegation_id']))
    assert repo.list_projects(DatabaseTokenStore(factory,resource=RESOURCE).resolve(token)).projects
    with factory.begin() as session: revoke(session,sponsor_key)
    with pytest.raises(GrantDeniedError): operator(factory).accept_delegation(request,sponsor=sponsor)


def test_policy_preview_discloses_losses_blocks_missing_replacements_and_fences_changes(actors):
    from contitext.collaboration_v1 import PolicyTarget, PolicyActivation, PolicyConflictError
    ids,factory,repo,credential=actors
    with factory.begin() as session: session.get(Workspace,ids['workspace']).authorization_policy='legacy-v1'
    op=operator(factory)
    target=PolicyTarget(actor='test-operator',workspace_id=ids['workspace'])
    first=op.preview_policy(target)
    assert any(b['reason']=='replacement_credential_required' for b in first['blockers'])
    assert first['export_losses']
    with pytest.raises(ValueError,match='blockers'):
        op.activate_policy(PolicyActivation(actor='test-operator',operation_id='activate',workspace_id=ids['workspace'],expected_revision=first['revision'],accepted_losses=True))
    for name in ('human','other','reader','agent','service'): credential(name)
    ready=op.preview_policy(target)
    assert ready['blockers']==[]
    old,_,_=credential('human',legacy=True)
    with pytest.raises(PolicyConflictError):
        op.activate_policy(PolicyActivation(actor='test-operator',operation_id='activate',workspace_id=ids['workspace'],expected_revision=ready['revision'],accepted_losses=True))
    ready=op.preview_policy(target)
    activation=PolicyActivation(actor='test-operator',operation_id='activate',workspace_id=ids['workspace'],expected_revision=ready['revision'],accepted_losses=True)
    assert len(repo.list_projects(old).projects)==2
    result=op.activate_policy(activation)
    assert result['authorization_policy']=='collaboration-v1'
    assert op.activate_policy(activation)==result
    assert repo.list_projects(old).projects==[]
    assert len(repo.list_projects(credential('human')[0]).projects)==2


def test_aware_provisioning_defaults_strict_and_external_grant_is_bounded(migrated_database_url):
    from contitext.collaboration_v1 import HumanProvisionRequest, CollaborationGrantRequest
    from contitext.operator_v1 import OperatorV1, ProvisionRequest, resolve_external_grant
    engine=create_engine(migrated_database_url); factory=create_session_factory(engine)
    try:
        op=operator(factory)
        request=HumanProvisionRequest(actor='test-operator',operation_id='enroll',issuer='https://issuer.example',subject='verified-subject',principal_name='Human',workspace_slug='strict',workspace_name='Strict',actor_kind='human',reviewed=True)
        result=op.provision_human(request)
        assert result['authorization_policy']=='collaboration-v1'
        grant=op.grant_collaboration(CollaborationGrantRequest(actor='test-operator',operation_id='grant',identity_id=result['identity_id'],workspace_ids={result['workspace_id']},operations={'project_create','project_list'},expires_at=datetime.now(timezone.utc)+timedelta(hours=1),classification_revision=result['classification_revision'],resource=RESOURCE))
        identity=resolve_external_grant(factory,issuer=request.issuer,subject=request.subject,grant_id=UUID(grant['grant_id']),resource=RESOURCE)
        Repository(factory).create_project(identity,CreateProjectRequest(project_id='strict/project',display_name='Project'))
        assert len(Repository(factory).list_projects(identity).projects)==1
        with pytest.raises(AuthenticationError): resolve_external_grant(factory,issuer=request.issuer,subject=request.subject,grant_id=UUID(grant['grant_id']),resource='https://wrong.example/mcp')
        legacy=OperatorV1(factory,allowed_actors={'test-operator'}).provision(ProvisionRequest(actor='test-operator',operation_id='legacy',issuer=request.issuer,subject='old',principal_name='Legacy',workspace_slug='old',workspace_name='Old'))
        with factory() as session:
            assert session.get(Workspace,legacy.workspace_id).authorization_policy=='legacy-v1'
            assert session.get(Principal,legacy.principal_id).actor_kind=='legacy'
        with pytest.raises(ValueError,match='classification'):
            op.provision_human(request.model_copy(update={'operation_id':'cannot-infer','subject':'old','workspace_slug':'new'}))
    finally: engine.dispose()


def test_legacy_project_failure_explains_migration_without_revealing_hidden_names(actors):
    ids,factory,repo,credential=actors
    legacy,_,_=credential('human',legacy=True,ops=OPS|{'project_create'})
    with pytest.raises(GrantDeniedError,match='migration required'):
        repo.create_project(legacy,CreateProjectRequest(project_id='team/uncreated',display_name='Uncreated'))
    with pytest.raises(GrantDeniedError,match='migration required'): repo.get_context(legacy,'team/project')
    with pytest.raises(ProjectNotFoundError): repo.get_context(legacy,'team/hidden')


def test_active_sponsorship_blocks_erasure_and_revoked_metadata_is_scrubbed(actors):
    from contitext.collaboration_v1 import DelegationRevocation
    from contitext.erasure import ErasureTarget, ErasureRequest, ErasureDependencyError
    ids,factory,repo,credential=actors
    credential('agent');credential('service')
    with factory.begin() as session:
        session.execute(delete(ProjectACL).where(ProjectACL.principal_id==ids['human']))
        session.execute(delete(WorkspaceMember).where(WorkspaceMember.principal_id==ids['human']))
    op=operator(factory)
    def erase_request():
        preview=op.preview_erasure(ErasureTarget(actor='test-operator',principal_id=ids['human']))
        return ErasureRequest(actor='test-operator',operation_id='erase-sponsor',principal_id=ids['human'],expected_revision=preview.revision,local_only=True)
    with pytest.raises(ErasureDependencyError): op.erase_identity(erase_request())
    for name,key in (('agent','delegation'),('service','service_delegation')):
        op.revoke_delegation(DelegationRevocation(actor='test-operator',operation_id='revoke-'+name,principal_id=ids[name],delegation_id=ids[key]))
    assert op.erase_identity(erase_request()).erased
    with factory() as session:
        for delegation in session.scalars(select(ActorDelegation)):
            assert delegation.workspace_ids==delegation.project_ids==delegation.operations==[]


def test_real_http_open_session_rechecks_sponsor_and_never_trusts_agent_label(actors):
    import asyncio
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from test_remote_mcp import running_server
    ids,factory,repo,credential=actors
    with running_server(factory) as url:
        with factory.begin() as session:
            _,token=issue(session,ids['agent'],'HTTP agent',expires_at=datetime.now(timezone.utc)+timedelta(hours=1),
                workspace_ids={ids['workspace']},project_ids={ids['project']},operations=OPS,resource=url,
                authorization_policy='collaboration-v1',delegation_id=ids['delegation'])
        async def run():
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token},trust_env=False) as http:
                async with streamable_http_client(url,http_client=http) as (read,write,_):
                    async with ClientSession(read,write) as client:
                        await client.initialize()
                        assert len((await client.list_tools()).tools)==8
                        bound=await client.call_tool('project_bind',{'project_id':'team/project','scope_id':'http','session_id':'http'})
                        assert not bound.isError
                        request={'project_id':'team/project','scope_id':'http','session_id':'http','agent_id':str(ids['human']),
                            'source_kind':'test','source_id':'spoofed-human','event_kind':'note','payload':{'summary':'Allowed as agent'},'idempotency_key':'http-one'}
                        event=await client.call_tool('context_record',request)
                        assert not event.isError
                        proof=event.structuredContent['authentication']
                        assert proof['principal_id']==str(ids['agent']) and proof['actor_kind']=='agent'
                        assert proof['sponsor_principal_id']==str(ids['human'])
                        assert event.meta['io.contitext/correlation_id']==proof['correlation_id']
                        with factory.begin() as session:
                            session.get(ProjectACL,(ids['project'],ids['human'])).role='reader'
                        denied=await client.call_tool('context_record',{**request,'idempotency_key':'http-two'})
                        assert denied.isError
                        assert not (await client.call_tool('context_get',{'project_id':'team/project'})).isError
                        with factory.begin() as session:
                            session.delete(session.get(WorkspaceMember,(ids['workspace'],ids['human'])))
                        assert (await client.call_tool('context_get',{'project_id':'team/project'})).isError
        asyncio.run(run())


def test_schema_upgrade_preserves_legacy_policy_and_snapshot_and_refuses_unsafe_downgrade(migrated_database_url,tmp_path):
    from alembic import command
    from sqlalchemy import text
    from test_migrations import alembic_config
    from contitext.upgrade import inspect_upgrade, write_snapshot, compare_snapshot
    config=alembic_config()
    command.downgrade(config,'0008_instance_identity')
    engine=create_engine(migrated_database_url)
    principal=uuid4()
    workspace=UUID('00000000-0000-4000-8000-000000000001')
    try:
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO principals(id,name) VALUES (:id,'Unclassified')"),{'id':principal})
            connection.execute(text("INSERT INTO workspace_members(workspace_id,principal_id,role) VALUES (:workspace,:principal,'owner')"),{'workspace':workspace,'principal':principal})
        baseline=tmp_path/'before.json'
        write_snapshot(inspect_upgrade(migrated_database_url),baseline)
        command.upgrade(config,'head')
        after=inspect_upgrade(migrated_database_url)
        compare_snapshot(after,baseline)
        assert after['ok'] and after['comparison']['matches']
        with engine.begin() as connection:
            assert connection.scalar(text('SELECT actor_kind FROM principals'))=='legacy'
            assert connection.scalar(text('SELECT authorization_policy FROM workspaces'))=='legacy-v1'
            connection.execute(text("UPDATE principals SET actor_kind='human'"))
        changed=inspect_upgrade(migrated_database_url)
        compare_snapshot(changed,baseline)
        assert not changed['ok']
        with pytest.raises(RuntimeError,match='authorization boundaries'): command.downgrade(config,'0008_instance_identity')
    finally: engine.dispose()


def test_authorized_in_flight_write_may_finish_but_next_write_observes_revocation(actors,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from contitext.schemas import RecordContextRequest
    ids,factory,repo,credential=actors
    actor,_,_=credential('agent')
    repo.bind_project(actor,BindProjectRequest(project_id='team/project',scope_id='race',session_id='race'))
    request=RecordContextRequest(project_id='team/project',scope_id='race',session_id='race',agent_id='caller-label',
        source_kind='test',source_id='inflight',event_kind='note',payload={'text':'Already authorized'},idempotency_key='race-one')
    authorized,proceed=Event(),Event()
    original=repo.resolver.resolve
    def gated(*args,**kwargs):
        result=original(*args,**kwargs)
        authorized.set()
        assert proceed.wait(5)
        return result
    monkeypatch.setattr(repo.resolver,'resolve',gated)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(repo.record_context,actor,request)
        try:
            assert authorized.wait(5)
            with factory.begin() as session:
                session.get(ProjectACL,(ids['project'],ids['human'])).role='reader'
        finally: proceed.set()
        assert future.result(timeout=5).payload==request.payload
    monkeypatch.setattr(repo.resolver,'resolve',original)
    with pytest.raises(ProjectNotFoundError): repo.record_context(actor,request.model_copy(update={'idempotency_key':'race-two'}))


def test_external_agent_grant_has_same_live_delegation_boundary(actors):
    from contitext.collaboration_v1 import CollaborationGrantRequest
    from contitext.models import ExternalIdentity
    from contitext.operator_v1 import resolve_external_grant
    ids,factory,repo,credential=actors
    with factory.begin() as session:
        external=ExternalIdentity(id=uuid4(),issuer='https://issuer.example',subject='agent-subject',principal_id=ids['agent'])
        session.add(external)
        identity_id=external.id
        revision=session.get(Principal,ids['agent']).classification_revision
    grant=operator(factory).grant_collaboration(CollaborationGrantRequest(actor='test-operator',operation_id='agent-external',
        identity_id=identity_id,workspace_ids={ids['workspace']},project_ids={ids['project']},operations=OPS,
        expires_at=datetime.now(timezone.utc)+timedelta(hours=1),classification_revision=revision,resource=RESOURCE,delegation_id=ids['delegation']))
    identity=resolve_external_grant(factory,issuer='https://issuer.example',subject='agent-subject',grant_id=UUID(grant['grant_id']),resource=RESOURCE)
    assert [p.project_id for p in repo.list_projects(identity).projects]==['team/project']
    with factory.begin() as session:
        session.get(ActorDelegation,ids['delegation']).revoked_at=datetime.now(timezone.utc)
    assert repo.list_projects(identity).projects==[]


def test_preview_does_not_count_credential_for_a_replaced_delegation(actors):
    from contitext.collaboration_v1 import PolicyTarget
    ids,factory,repo,credential=actors
    for name in ('human','other','reader','agent','service'): credential(name)
    with factory.begin() as session:
        session.get(Workspace,ids['workspace']).authorization_policy='legacy-v1'
        old=session.get(ActorDelegation,ids['delegation'])
        old.revoked_at=datetime.now(timezone.utc)
        session.flush()
        session.add(ActorDelegation(id=uuid4(),actor_principal_id=ids['agent'],sponsor_principal_id=ids['human'],
            workspace_ids=old.workspace_ids,project_ids=old.project_ids,operations=old.operations))
    preview=operator(factory).preview_policy(PolicyTarget(actor='test-operator',workspace_id=ids['workspace']))
    assert {'principal_id':str(ids['agent']),'reason':'replacement_credential_required'} in preview['blockers']
