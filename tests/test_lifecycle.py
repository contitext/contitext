"""Lifecycle authorization, atomic state changes and reversible trash."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from contitext.auth import AuthenticationError, GrantDeniedError, ProjectNotFoundError
from contitext.credentials import DatabaseTokenStore, issue
from contitext.lifecycle import Change, LifecycleUnavailable, LifecycleV1
from contitext.management_v1 import ManagementConflictError, OwnershipDependencyError
from contitext.models import Credential, Principal, Project, Workspace, WorkspaceMember, OperationAudit, CoreInstance
from contitext.schemas import BindProjectRequest, RecordContextRequest
from test_actors import actors, OPS, RESOURCE


def managed(actors, name='human', *, operations=None):
    ids, factory, repo, credential = actors
    with factory.begin() as session:
        row, token = issue(session, ids[name], 'Human management', expires_at=datetime.now(timezone.utc)+timedelta(hours=1),
            workspace_ids=[ids['workspace']], operations=operations or OPS|{'project_archive','project_delete','workspace_delete','account_delete'},
            resource=RESOURCE, authorization_policy='collaboration-v1', purpose='human_management')
    return DatabaseTokenStore(factory, resource=RESOURCE).resolve(token), token


def change(api, identity, reference, action, *, workspace=False, remove_members=False, operation_id=None):
    operation = 'workspace_delete' if workspace else 'project_archive' if action in ('archive','unarchive') else 'project_delete'
    state = api.preview(identity, reference, workspace=workspace, operation=operation)
    request = Change(operation_id=operation_id or uuid4(), expected_revision=state['lifecycle_revision'],
        expected_membership_revision=state['membership_revision'], expected_access_revision=state['access_revision'],
        confirm=reference, purge_confirm=reference, remove_members=remove_members)
    return api.change(identity, reference, action, request, workspace=workspace), request


def record(repo, identity, key='event'):
    repo.bind_project(identity, BindProjectRequest(project_id='team/project', scope_id='scope', session_id='session'))
    return repo.record_context(identity, RecordContextRequest(project_id='team/project',scope_id='scope',session_id='session',
        agent_id='test',source_kind='test',source_id=key,event_kind='note',payload={'text':'preserved'},idempotency_key=key))


def test_archive_reads_writes_lists_binding_and_unarchive(actors):
    ids, factory, repo, credential = actors
    human, _ = managed(actors); api = LifecycleV1(factory)
    record(repo, human)
    change(api, human, 'team/project', 'archive')
    assert [p.project_id for p in repo.list_projects(human).projects] == ['team/second']
    assert api.projects(human)['archived_hidden'] == 1
    assert api.projects(human, archived=True)['projects'][0:]
    assert repo.get_context(human, 'team/project')
    repo.bind_project(human, BindProjectRequest(project_id='team/project', scope_id='scope', session_id='session'))
    assert repo.current_project(human, 'scope').project_id == 'team/project'
    with pytest.raises(LifecycleUnavailable, match='archived and read-only'):
        record(repo, human, 'blocked')
    change(api, human, 'team/project', 'unarchive')
    record(repo, human, 'after')
    with factory() as session:
        audit = session.scalar(select(OperationAudit).where(OperationAudit.operation == 'project_archive'))
        assert audit.lifecycle_operation_id is not None


def test_delete_denies_existing_binding_reserves_slug_restores_archived_state(actors):
    ids, factory, repo, credential = actors
    human, _ = managed(actors); api = LifecycleV1(factory)
    reader, _, _ = credential('reader')
    repo.bind_project(reader, BindProjectRequest(project_id='team/project', scope_id='scope', session_id='session'))
    change(api, human, 'team/project', 'archive')
    result, request = change(api, human, 'team/project', 'delete')
    assert api.change(human,'team/project','delete',request) == result
    with pytest.raises(LifecycleUnavailable, match='was deleted on'):
        repo.current_project(reader, 'scope')
    with pytest.raises(LifecycleUnavailable): repo.get_context(reader, 'team/project')
    assert not repo.list_projects(reader).projects or all(p.project_id!='team/project' for p in repo.list_projects(reader).projects)
    assert api.projects(human, trash=True)['projects'][0]['project_id'] == 'team/project'
    change(api, human, 'team/project', 'restore')
    with factory() as session:
        assert session.get(Project, ids['project']).lifecycle_state == 'archived'
        assert session.get(Project, ids['project']).id == ids['project']
    assert repo.current_project(reader,'scope').project_id == 'team/project'


def test_workspace_overlay_does_not_resurrect_old_trash(actors):
    ids, factory, repo, credential = actors
    human, _ = managed(actors); api = LifecycleV1(factory)
    change(api, human, 'team/project', 'delete')
    with pytest.raises(OwnershipDependencyError): change(api,human,'team','delete',workspace=True)
    change(api,human,'team','delete',workspace=True,remove_members=True)
    assert repo.list_projects(human).projects == []
    with pytest.raises(LifecycleUnavailable): repo.get_context(human,'team/second')
    change(api,human,'team','restore',workspace=True)
    assert [p.project_id for p in repo.list_projects(human).projects] == ['team/second']
    with factory() as session: assert session.get(Project,ids['project']).lifecycle_state == 'deleted'


def test_destructive_grants_are_never_implicit_or_delegated(actors):
    ids, factory, repo, credential = actors; api = LifecycleV1(factory)
    for name in ('human','agent','service'):
        caller,_,_=credential(name)
        with pytest.raises(GrantDeniedError): api.preview(caller,'team/project')
    with factory.begin() as session:
        with pytest.raises(ValueError, match='human_management'):
            issue(session,ids['human'],'Context key',workspace_ids=[ids['workspace']],operations={'project_delete'},
                expires_at=datetime.now(timezone.utc)+timedelta(hours=1),resource=RESOURCE,authorization_policy='collaboration-v1')
    reader,_=managed(actors,'reader')
    with pytest.raises(ProjectNotFoundError):api.preview(reader,'team/project')


def test_purge_second_confirmation_cascades_and_fences_downgrade(actors):
    ids,factory,repo,credential=actors;human,_=managed(actors);api=LifecycleV1(factory)
    record(repo,human)
    change(api,human,'team/project','delete')
    state=api.preview(human,'team/project')
    request=Change(operation_id=uuid4(),expected_revision=state['lifecycle_revision'],
        expected_membership_revision=state['membership_revision'],expected_access_revision=state['access_revision'],confirm='team/project')
    with pytest.raises(ValueError,match='second'):api.change(human,'team/project','purge',request)
    request=request.model_copy(update={'purge_confirm':'team/project'})
    result=api.change(human,'team/project','purge',request)
    assert api.change(human,'team/project','purge',request)==result
    with factory() as session:
        assert session.get(Project,ids['project']) is None
        assert session.get(CoreInstance,1).lifecycle_irreversible
        assert session.scalar(select(OperationAudit).where(OperationAudit.lifecycle_operation_id==request.operation_id))


def test_stale_preview_and_revoked_live_credential_fail(actors):
    ids,factory,repo,credential=actors;human,_=managed(actors);api=LifecycleV1(factory)
    state=api.preview(human,'team/project')
    request=Change(operation_id=uuid4(),expected_revision=state['lifecycle_revision'],
        expected_membership_revision=state['membership_revision'],expected_access_revision=state['access_revision'],confirm='team/project')
    change(api,human,'team/project','archive')
    with pytest.raises(ManagementConflictError):api.change(human,'team/project','delete',request)
    with factory() as session:
        assert session.scalar(select(OperationAudit).where(OperationAudit.lifecycle_operation_id==request.operation_id, OperationAudit.outcome!='success'))
    with factory.begin() as session:session.get(Credential,human.credential_id).revoked_at=datetime.now(timezone.utc)
    with pytest.raises(GrantDeniedError):api.preview(human,'team/project')


def test_markdown_reader_excludes_trash_but_keeps_archives(actors):
    from contitext.reader import snapshot
    ids,factory,repo,_=actors
    human,_=managed(actors,operations=OPS|{'export','project_archive','project_delete'})
    api=LifecycleV1(factory)
    change(api,human,'team/project','archive')
    engine=factory.kw['bind']
    assert {p['id'] for p in snapshot(engine,human)}=={'team/project','team/second'}
    change(api,human,'team/project','delete')
    assert {p['id'] for p in snapshot(engine,human)}=={'team/second'}
    with pytest.raises(LifecycleUnavailable):snapshot(engine,human,['team/project'])


def test_runtime_role_can_purge_and_request_account_deletion_without_audit_delete(actors,migrated_database_url):
    from sqlalchemy import create_engine,text
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import DBAPIError
    from contitext.database_roles import grant_runtime_access
    from contitext.db import create_session_factory
    from contitext.account_deletion import AccountRequest, request_deletion
    ids,factory,repo,_=actors
    human,_=managed(actors);other,_=managed(actors,'other')
    role='lifecycle_runtime_'+uuid4().hex[:12];runtime=None
    engine=create_engine(migrated_database_url)
    try:
        with engine.begin() as connection:
            connection.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD 'synthetic-test-only' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT"))
            grant_runtime_access(connection,role)
        runtime=create_engine(make_url(migrated_database_url).set(username=role,password='synthetic-test-only'))
        restricted=LifecycleV1(create_session_factory(runtime),erasure_key=b'012-erasure-stable-test-key-32-bytes')
        record(repo,human)
        change(restricted,human,'team/project','archive')
        change(restricted,human,'team/project','delete')
        change(restricted,human,'team/project','purge')
        request_deletion(restricted,other,AccountRequest(operation_id=uuid4(),confirm=other.principal_id))
        change(restricted,human,'team','delete',workspace=True,remove_members=True)
        change(restricted,human,'team','purge',workspace=True)
        with runtime.begin() as connection:
            with pytest.raises(DBAPIError):connection.execute(text('DELETE FROM operation_audit'))
        with factory() as session:
            assert session.get(Workspace,ids['workspace']) is None
            assert session.scalar(select(OperationAudit).where(OperationAudit.operation=='workspace_purge'))
    finally:
        if runtime:runtime.dispose()
        with engine.begin() as connection:
            connection.execute(text(f'DROP OWNED BY {role}'));connection.execute(text(f'DROP ROLE {role}'))
        engine.dispose()


def test_suspension_hides_trash_metadata_and_blocks_restore(actors):
    from contitext.models import WorkspacePolicy
    ids,factory,repo,_=actors;human,_=managed(actors);api=LifecycleV1(factory)
    change(api,human,'team/project','delete')
    assert api.projects(human,trash=True)['projects']
    with factory.begin() as session:
        policy=session.get(WorkspacePolicy,ids['workspace'])
        if policy is None:
            policy=WorkspacePolicy(workspace_id=ids['workspace'],limits={});session.add(policy)
        policy.suspended_at=datetime.now(timezone.utc)
    assert api.projects(human,trash=True)['projects']==[]
    with pytest.raises(ProjectNotFoundError):change(api,human,'team/project','restore')
