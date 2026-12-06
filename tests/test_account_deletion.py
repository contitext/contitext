"""Deletion requests revoke immediately and reuse the existing erasure contract."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest
from sqlalchemy import delete, select
from contitext.account_deletion import AccountRequest, CancelAccountRequest, preview, request_deletion
from contitext.auth import AuthenticationError
from contitext.credentials import DatabaseTokenStore
from contitext.lifecycle import LifecycleV1
from contitext.management_v1 import OwnershipDependencyError, ManagementConflictError
from contitext.maintenance import maintain
from contitext.models import AccountDeletion, Credential, Principal, ProjectACL, WorkspaceMember, ContextEvent, Workspace, CoreInstance
from contitext.operator_v1 import OperatorV1
from test_lifecycle import managed, change, record
from test_actors import actors, RESOURCE
KEY=b'012-test-stable-erasure-key-32-bytes'


def detach_ownership(factory, ids, name='other'):
    with factory.begin() as session:
        for acl in session.scalars(select(ProjectACL).where(ProjectACL.principal_id==ids[name])):acl.role='writer'


def test_request_revokes_live_identity_and_cancel_does_not_revive_keys(actors):
    ids,factory,repo,_=actors
    identity,token=managed(actors,'other');api=LifecycleV1(factory,erasure_key=KEY)
    assert not preview(api,identity)['blockers']
    record(repo,identity)
    operation=uuid4()
    request_deletion(api,identity,AccountRequest(operation_id=operation,confirm=identity.principal_id))
    with pytest.raises(AuthenticationError):DatabaseTokenStore(factory,resource=RESOURCE).resolve(token)
    with pytest.raises(AuthenticationError):repo.list_projects(identity)
    operator=OperatorV1(factory,allowed_actors={'test'},erasure_key=KEY)
    result=operator.cancel_account_deletion(CancelAccountRequest(actor='test',operation_id='cancel-1',principal_id=identity.principal_id,deletion_id=operation))
    assert result['credentials_restored'] is False
    with pytest.raises(AuthenticationError):DatabaseTokenStore(factory,resource=RESOURCE).resolve(token)
    fresh,_=managed(actors,'other')
    assert repo.list_projects(fresh).projects


def test_owner_dependency_and_explicit_identity_confirmation(actors):
    ids,factory,repo,_=actors
    identity,_=managed(actors);api=LifecycleV1(factory,erasure_key=KEY)
    assert preview(api,identity)['blockers']
    with pytest.raises(OwnershipDependencyError):request_deletion(api,identity,AccountRequest(operation_id=uuid4(),confirm=identity.principal_id))
    with pytest.raises(ValueError):request_deletion(api,identity,AccountRequest(operation_id=uuid4(),confirm=uuid4()))
    with factory() as session:assert session.get(Principal,identity.principal_id).deletion_requested_at is None


def test_maintenance_erases_identity_but_preserves_other_owners_events(actors):
    ids,factory,repo,_=actors
    identity,_=managed(actors,'other');api=LifecycleV1(factory,erasure_key=KEY)
    event=record(repo,identity)
    operation=uuid4();request_deletion(api,identity,AccountRequest(operation_id=operation,confirm=identity.principal_id))
    assert maintain(factory,erasure_key=KEY)['accounts_deleted']==0
    with factory.begin() as session:
        row=session.get(AccountDeletion,operation);row.execute_after=datetime.now(timezone.utc)-timedelta(seconds=1)
    result=maintain(factory,erasure_key=KEY)
    assert result['accounts_deleted']==1
    with factory() as session:
        assert session.get(Principal,identity.principal_id).erased_at
        assert session.get(Principal,identity.principal_id).name=='Erased principal'
        assert session.get(ContextEvent,event.event_id).payload=={'text':'preserved'}
        assert session.get(Workspace,ids['workspace'])
        assert session.get(AccountDeletion,operation).state=='completed'
        assert session.get(CoreInstance,1).lifecycle_irreversible
    assert maintain(factory,erasure_key=KEY)['accounts_deleted']==0


def test_expiry_purges_only_due_trash_and_keeps_children_when_workspace_trashed(actors):
    ids,factory,repo,_=actors;identity,_=managed(actors);api=LifecycleV1(factory)
    change(api,identity,'team/project','delete')
    with factory.begin() as session:
        from contitext.models import Project
        session.get(Project,ids['project']).purge_after=datetime.now(timezone.utc)-timedelta(seconds=1)
    change(api,identity,'team','delete',workspace=True,remove_members=True)
    assert maintain(factory)['projects_purged']==0
    with factory.begin() as session:session.get(Workspace,ids['workspace']).purge_after=datetime.now(timezone.utc)-timedelta(seconds=1)
    assert maintain(factory)['workspaces_purged']==1
    with factory() as session:assert session.get(Workspace,ids['workspace']) is None
