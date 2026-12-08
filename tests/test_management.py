"""Authorized sharing rechecks current roles and serializes ownership changes."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import select,func

from contitext import audit
from contitext.auth import GrantDeniedError,ProjectNotFoundError
from contitext.management_v1 import (ManagementV1,MembershipChange,ProjectAccessChange,ProjectLeave,Request,
    ManagementConflictError,OwnershipDependencyError,AccessState)
from contitext.models import Principal,ProjectACL,WorkspaceMember,ManagementOperation,Workspace,Project,OperationAudit
from contitext.repository import IdempotencyConflictError
from contitext.resolution import ResolutionError
from test_actors import actors,OPS

MANAGE=OPS|{'project_manage','workspace_manage','workspace_leave','project_leave'}


def identities(actors):
    ids,factory,repo,credential=actors
    human,_,_=credential('human',ops=MANAGE)
    other,_,_=credential('other',ops=MANAGE)
    return ids,factory,repo,credential,ManagementV1(factory),human,other


def member_request(state,target,role):
    return MembershipChange(operation_id=uuid4(),expected_membership_revision=state.membership_revision,
        principal_id=target,role=role)


def access_request(state,target,role):
    generation=state.recipient.membership_generation if state.recipient else next(m.membership_generation for m in state.members if m.principal_id==target)
    return ProjectAccessChange(operation_id=uuid4(),expected_membership_revision=state.membership_revision,
        expected_access_revision=state.access_revision,expected_membership_generation=generation,principal_id=target,role=role)


def test_membership_and_project_grant_require_independent_authorities(actors):
    ids,factory,repo,credential,api,human,other=identities(actors)
    with pytest.raises(ProjectNotFoundError):api.members(other,'team')
    newcomer=uuid4()
    with factory.begin() as session:session.add(Principal(id=newcomer,name='New person',actor_kind='human'))
    with pytest.raises(ManagementConflictError):api.access(other,'team/project',recipient_id=newcomer)
    approved=api.change_member(human,'team',member_request(api.members(human,'team'),newcomer,'member'))
    assert approved.applied_role=='member'
    with factory() as session:assert session.get(ProjectACL,(ids['project'],newcomer)) is None
    state=api.access(other,'team/project',recipient_id=newcomer)
    receipt=api.change_access(other,'team/project',access_request(state,newcomer,'reader'))
    assert receipt.applied_role=='reader' and receipt.subject_principal_id==newcomer
    with factory() as session:
        assert session.get(ProjectACL,(ids['second'],newcomer)) is None
        assert session.scalar(select(OperationAudit).where(OperationAudit.operation=='management.project_access')).principal_id==ids['other']


def test_workspace_owner_cannot_discover_or_grant_unowned_project(actors):
    ids,factory,repo,credential,api,human,other=identities(actors)
    with factory.begin() as session:session.delete(session.get(ProjectACL,(ids['project'],ids['human'])))
    assert api.members(human,'team').members
    with pytest.raises(ProjectNotFoundError):api.access(human,'team/project')
    with pytest.raises(ProjectNotFoundError):api.access(human,'team/nonexistent')
    assert api.access(other,'team/project').members


def test_exact_retries_conflict_on_changed_target_and_recheck_owner_revocation(actors):
    ids,factory,repo,credential,api,human,other=identities(actors)
    state=api.access(other,'team/project')
    request=access_request(state,ids['reader'],'writer')
    receipt=api.change_access(other,'team/project',request)
    assert api.change_access(other,'team/project',request)==receipt
    with pytest.raises(IdempotencyConflictError):
        api.change_access(other,'team/project',request.model_copy(update={'role':'owner'}))
    with factory.begin() as session:session.get(ProjectACL,(ids['project'],ids['other'])).role='reader'
    with pytest.raises(ProjectNotFoundError):api.change_access(other,'team/project',request)


def test_member_readmission_never_restores_project_grant_or_old_invitation(actors):
    ids,factory,repo,credential,api,human,other=identities(actors)
    old=api.access(other,'team/project')
    stale=access_request(old,ids['reader'],'writer')
    api.change_member(human,'team',member_request(api.members(human,'team'),ids['reader'],None))
    api.change_member(human,'team',member_request(api.members(human,'team'),ids['reader'],'member'))
    reader,_,_=credential('reader')
    assert repo.list_projects(reader).projects==[]
    with pytest.raises(ManagementConflictError):api.change_access(other,'team/project',stale)
    state=api.access(other,'team/project',recipient_id=ids['reader'])
    assert state.recipient.membership_generation!=stale.expected_membership_generation
    with pytest.raises(ManagementConflictError):
        api.change_access(other,'team/project',stale.model_copy(update={
            'expected_membership_revision':state.membership_revision,'expected_access_revision':state.access_revision}))
    api.change_access(other,'team/project',access_request(state,ids['reader'],'reader'))
    assert [p.project_id for p in repo.list_projects(reader).projects]==['team/project']


def test_last_workspace_and_project_owners_cannot_be_removed(actors):
    ids,factory,repo,credential,api,human,other=identities(actors)
    with pytest.raises(OwnershipDependencyError):
        api.change_member(human,'team',member_request(api.members(human,'team'),ids['human'],None))
    state=api.access(human,'team/project')
    api.change_access(human,'team/project',access_request(state,ids['other'],'reader'))
    state=api.access(human,'team/project')
    with pytest.raises(OwnershipDependencyError):api.change_access(human,'team/project',access_request(state,ids['human'],None))
    # A second workspace owner still cannot remove a sole project owner's membership.
    api.change_member(human,'team',member_request(api.members(human,'team'),ids['other'],'owner'))
    with pytest.raises(OwnershipDependencyError,match='transfer project'):
        api.change_member(other,'team',member_request(api.members(other,'team'),ids['human'],None))


@pytest.mark.parametrize('kind',['workspace','project'])
def test_concurrent_owner_removals_leave_a_human_owner(actors,kind):
    ids,factory,repo,credential,api,human,other=identities(actors)
    if kind=='workspace':
        api.change_member(human,'team',member_request(api.members(human,'team'),ids['other'],'owner'))
        state=api.members(human,'team')
        requests=[member_request(state,ids[name],'member') for name in ('other','human')]
        method=lambda identity,request:api.change_member(identity,'team',request)
    else:
        state=api.access(human,'team/project')
        requests=[access_request(state,ids[name],'reader') for name in ('other','human')]
        method=lambda identity,request:api.change_access(identity,'team/project',request)
    def run(args):
        try:return method(*args)
        except (ManagementConflictError,ProjectNotFoundError,OwnershipDependencyError):return None
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(run,[(human,requests[0]),(other,requests[1])]))
    assert sum(r is not None for r in results)==1
    with factory() as session:
        if kind=='workspace':count=session.scalar(select(func.count()).select_from(WorkspaceMember).where(WorkspaceMember.workspace_id==ids['workspace'],WorkspaceMember.role=='owner'))
        else:count=session.scalar(select(func.count()).select_from(ProjectACL).where(ProjectACL.project_id==ids['project'],ProjectACL.principal_id.in_([ids['human'],ids['other']]),ProjectACL.role=='owner'))
        assert count==1


def test_stale_trusted_grant_and_membership_updates_invalidate_approved_revisions(actors):
    ids,factory,repo,credential,api,human,other=identities(actors)
    state=api.access(human,'team/project');request=access_request(state,ids['reader'],'writer')
    with factory.begin() as session:session.get(ProjectACL,(ids['project'],ids['other'])).role='writer'
    with pytest.raises(ManagementConflictError):api.change_access(human,'team/project',request)
    state=api.members(human,'team');request=member_request(state,ids['reader'],'member')
    with factory.begin() as session:session.get(WorkspaceMember,(ids['workspace'],ids['other'])).role='owner'
    with pytest.raises(ManagementConflictError):api.change_member(human,'team',request)


def test_audit_failure_rolls_back_grant_revision_and_retry_receipt(actors,monkeypatch):
    ids,factory,repo,credential,api,human,other=identities(actors)
    state=api.access(other,'team/project');request=access_request(state,ids['reader'],'writer')
    def unavailable(*args,**kwargs):raise audit.AuditUnavailableError('synthetic failure')
    monkeypatch.setattr(audit,'append',unavailable)
    with pytest.raises(audit.AuditUnavailableError):api.change_access(other,'team/project',request)
    with factory() as session:
        assert session.get(Project,ids['project']).access_revision==state.access_revision
        assert session.get(ProjectACL,(ids['project'],ids['reader'])).role=='reader'
        assert session.get(ManagementOperation,(ids['other'],request.operation_id)) is None


def test_delegates_legacy_keys_and_caller_selected_identity_cannot_manage(actors):
    ids,factory,repo,credential,api,human,other=identities(actors)
    agent,_,_=credential('agent')
    legacy,_,_=credential('human',legacy=True)
    for caller in (agent,legacy):
        with pytest.raises(GrantDeniedError):api.members(caller,'team')
        with pytest.raises(GrantDeniedError):api.access(caller,'team/project')
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        MembershipChange.model_validate({**member_request(api.members(human,'team'),ids['reader'],'owner').model_dump(),
            'actor':str(ids['human'])})


def test_pagination_is_owner_scoped_and_revision_bound(actors):
    ids,factory,repo,credential,api,human,other=identities(actors)
    first=api.access(human,'team/project',limit=1)
    assert first.next_cursor
    with pytest.raises(ManagementConflictError):api.access(other,'team/project',limit=1,cursor=first.next_cursor)
    second=api.access(human,'team/project',limit=1,cursor=first.next_cursor)
    assert second.members[0].principal_id!=first.members[0].principal_id
    api.change_access(human,'team/project',access_request(api.access(human,'team/project'),ids['reader'],'writer'))
    with pytest.raises(ManagementConflictError):api.access(human,'team/project',limit=1,cursor=first.next_cursor)


def test_member_self_views_and_leave_do_not_expose_other_members(actors):
    ids,factory,repo,credential,api,human,other=identities(actors)
    reader,_,_=credential('reader',ops=MANAGE)
    own=api.project_self(reader,'team/project')
    assert [m.principal_id for m in own.members]==[ids['reader']]
    api.leave_project(reader,'team/project',ProjectLeave(operation_id=uuid4(),
        expected_membership_revision=own.membership_revision,expected_access_revision=own.access_revision))
    assert [p.project_id for p in repo.list_projects(reader).projects]==['team/second']
    own=api.workspace_self(reader,'team')
    assert [m.principal_id for m in own.members]==[ids['reader']]
    api.leave_workspace(reader,'team',Request(operation_id=uuid4(),expected_membership_revision=own.membership_revision))
    assert repo.list_projects(reader).projects==[]
    with pytest.raises(ProjectNotFoundError):api.workspace_self(reader,'team')


def test_strict_dormant_owner_erasure_preserves_pseudonymous_management_receipts(actors):
    from contitext.erasure import ErasureTarget,ErasureRequest
    from test_actors import operator
    ids,factory,repo,credential,api,human,other=identities(actors)
    # Both projects retain their human owner. Leaving invalidates the other
    # human's old owner rows without silently granting them on readmission.
    changed=api.change_member(human,'team',member_request(api.members(human,'team'),ids['other'],None))
    op=operator(factory)
    preview=op.preview_erasure(ErasureTarget(actor='test-operator',principal_id=ids['other']))
    assert not preview.dependencies and set(preview.dormant_project_ids)=={ids['project'],ids['second']}
    op.erase_identity(ErasureRequest(actor='test-operator',operation_id='erase-departed-owner',principal_id=ids['other'],
        expected_revision=preview.revision,local_only=True,expected_dormant_project_ids=frozenset(preview.dormant_project_ids)))
    with factory() as session:
        assert session.get(Principal,ids['other']).name=='Erased principal'
        receipt=session.get(ManagementOperation,(ids['human'],changed.operation_id))
        assert receipt.subject_principal_id==ids['other'] and 'name' not in receipt.result
        assert session.get(ProjectACL,(ids['project'],ids['human'])).role=='owner'


def test_rest_management_uses_verified_identity_exact_pins_and_writer_fence(actors,tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from contitext.api import create_app
    from contitext.credentials import DatabaseTokenStore
    from contitext.service import ContextService
    from test_actors import RESOURCE
    ids,factory,repo,credential,api,human,other=identities(actors)
    _,_,token=credential('human',ops=MANAGE)
    client=TestClient(create_app(service=ContextService(repo),token_store=DatabaseTokenStore(factory,resource=RESOURCE)))
    headers={'Authorization':'Bearer '+token}
    path='/v1/management/projects/team/project/access'
    state=client.get(path,headers=headers)
    assert state.status_code==200,state.text
    pins={key:state.headers[key] for key in ('x-contitext-instance','x-contitext-principal')}
    assert pins['x-contitext-principal']==str(ids['human'])
    request=access_request(api.access(human,'team/project'),ids['reader'],'writer').model_dump(mode='json')
    assert client.put(path,headers={**headers,**pins,'x-contitext-instance':str(uuid4())},json=request).status_code==409
    assert client.put(path,headers=headers,json={**request,'actor':str(ids['other'])}).status_code==422
    assert client.put(path,headers={**headers,**pins},json=request).status_code==200
    with factory() as session:assert session.get(ProjectACL,(ids['project'],ids['reader'])).role=='writer'
    fence=tmp_path/'maintenance';fence.touch();monkeypatch.setenv('CONTITEXT_WRITER_FENCE_FILE',str(fence))
    assert client.put(path,headers=headers,json=request).status_code==503


def test_real_remote_http_management_and_audit_with_current_bearer_authority(actors):
    from datetime import datetime,timedelta,timezone
    import httpx
    from contitext.credentials import issue
    from test_remote_mcp import running_server
    ids,factory,repo,credential,api,human,other=identities(actors)
    with running_server(factory) as url:
        with factory.begin() as session:
            _,token=issue(session,ids['human'],'Management',expires_at=datetime.now(timezone.utc)+timedelta(hours=1),
                workspace_ids={ids['workspace']},operations=MANAGE|{'audit_project','audit_workspace'},resource=url,
                authorization_policy='collaboration-v1')
        with httpx.Client(base_url=url.removesuffix('/mcp'),headers={'Authorization':'Bearer '+token},trust_env=False) as http:
            result=http.get('/v1/management/workspaces/team/members')
            assert result.status_code==200,result.text
            assert result.json()['workspace_id']==str(ids['workspace'])
            path='/v1/management/projects/team/project/access'
            state=AccessState.model_validate(http.get(path).json())
            result=http.put(path,json=access_request(state,ids['reader'],'writer').model_dump(mode='json'))
            assert result.status_code==200,result.text
            records=http.get('/v1/audit/projects/team/project')
            assert records.status_code==200,records.text
            assert any(r['operation']=='management.project_access' for r in records.json()['records'])
            with factory.begin() as session:session.get(ProjectACL,(ids['project'],ids['human'])).role='reader'
            assert http.get(path).status_code==404
            assert http.get('/v1/audit/projects/team/project').status_code==404
            assert http.get('/v1/management/workspaces/team/members').status_code==200


def test_runtime_role_can_manage_only_through_explicit_api_checks(actors,migrated_database_url):
    from sqlalchemy import create_engine,text
    from sqlalchemy.engine import make_url
    from contitext.database_roles import grant_runtime_access
    from contitext.db import create_session_factory
    ids,factory,repo,credential,api,human,other=identities(actors)
    role='sharing_runtime_'+uuid4().hex[:12];runtime=None
    engine=create_engine(migrated_database_url)
    try:
        with engine.begin() as connection:
            connection.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD 'synthetic-test-only' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT"))
            grant_runtime_access(connection,role)
        runtime=create_engine(make_url(migrated_database_url).set(username=role,password='synthetic-test-only'))
        restricted=ManagementV1(create_session_factory(runtime))
        state=restricted.access(other,'team/project')
        assert restricted.change_access(other,'team/project',access_request(state,ids['reader'],'writer')).applied_role=='writer'
        state=restricted.members(human,'team')
        assert restricted.change_member(human,'team',member_request(state,ids['reader'],'member')).applied_role=='member'
        with pytest.raises(ProjectNotFoundError):restricted.members(other,'team')
    finally:
        if runtime:runtime.dispose()
        with engine.begin() as connection:
            connection.execute(text(f'DROP OWNED BY {role}'));connection.execute(text(f'DROP ROLE {role}'))
        engine.dispose()


def test_owner_renames_a_project_and_only_its_display_name_changes(actors):
    from contitext.management_v1 import ProjectRename
    ids,factory,repo,credential,api,human,other=identities(actors)
    renamed=api.rename_project(human,'team/project',ProjectRename(display_name='Launch plan'))
    assert renamed.changed and renamed.project_id=='team/project' and renamed.display_name=='Launch plan'
    again=api.rename_project(human,'team/project',ProjectRename(display_name='Launch plan'))
    assert not again.changed and again.previous_display_name=='Launch plan'
    reader,_,_=credential('reader',ops=MANAGE)
    with pytest.raises((ProjectNotFoundError,GrantDeniedError)):
        api.rename_project(reader,'team/project',ProjectRename(display_name='Taken over'))
    with factory() as session:
        project=session.get(Project,ids['project'])
        assert (project.slug,project.display_name)==('project','Launch plan')
        assert session.scalar(select(func.count()).select_from(OperationAudit).where(
            OperationAudit.operation=='management.project_rename',OperationAudit.outcome=='success'))==1
    with factory.begin() as session:
        session.get(Project,ids['project']).lifecycle_state='archived'
    with pytest.raises(ManagementConflictError,match='read-only'):
        api.rename_project(human,'team/project',ProjectRename(display_name='Archived'))
    for bad in ('   ','two\nlines','x'*257):
        with pytest.raises(ValueError):
            ProjectRename(display_name=bad)


def test_rename_over_http_needs_a_management_credential(actors):
    from datetime import datetime,timedelta,timezone
    import httpx
    from contitext.credentials import issue
    from test_remote_mcp import running_server
    ids,factory,repo,credential,api,human,other=identities(actors)
    with running_server(factory) as url:
        tokens={}
        with factory.begin() as session:
            for purpose,ops in (('management',MANAGE),('agent',OPS)):
                _,tokens[purpose]=issue(session,ids['human'],purpose,expires_at=datetime.now(timezone.utc)+timedelta(hours=1),
                    workspace_ids={ids['workspace']},operations=ops,resource=url,authorization_policy='collaboration-v1')
        path='/v1/management/projects/team/project/name'
        with httpx.Client(base_url=url.removesuffix('/mcp'),trust_env=False) as http:
            denied=http.put(path,json={'display_name':'Nope'},headers={'Authorization':'Bearer '+tokens['agent']})
            assert denied.status_code==403 and denied.json()=={'error':'insufficient_scope'}
            result=http.put(path,json={'display_name':'Renamed'},headers={'Authorization':'Bearer '+tokens['management']})
            assert result.status_code==200,result.text
            assert result.json()=={'project_id':'team/project','display_name':'Renamed','previous_display_name':'project','changed':True}
            assert http.put(path,json={'display_name':'Renamed','extra':1},
                            headers={'Authorization':'Bearer '+tokens['management']}).status_code==422


def test_owner_finds_people_by_exact_name_and_member_lists_carry_names(actors):
    from datetime import datetime,timezone
    ids,factory,repo,credential,api,human,other=identities(actors)
    alice,twin,gone,leaving=uuid4(),uuid4(),uuid4(),uuid4()
    with factory.begin() as session:
        session.add_all([Principal(id=alice,name='Alice',actor_kind='human'),
                         Principal(id=twin,name='Twin',actor_kind='human'),Principal(id=uuid4(),name='Twin',actor_kind='agent'),
                         Principal(id=gone,name='Gone',actor_kind='human',erased_at=datetime.now(timezone.utc)),
                         Principal(id=leaving,name='Leaving',actor_kind='human',deletion_requested_at=datetime.now(timezone.utc),
                                   deletion_execute_after=datetime.now(timezone.utc),deletion_request_id=uuid4())])
    found=api.people(human,'team',name='Alice').people
    assert [(p.principal_id,p.name,p.workspace_role) for p in found]==[(alice,'Alice',None)]
    assert len(api.people(human,'team',name='Twin').people)==2
    assert api.people(human,'team',name='alice').people==[]  # Exact, case-sensitive.
    assert api.people(human,'team',name='Gone').people==[] and api.people(human,'team',name='Leaving').people==[]
    with pytest.raises(ValueError):api.people(human,'team',name=' ')
    with pytest.raises(ProjectNotFoundError):api.people(other,'team',name='Alice')  # Only workspace owners ask.
    api.change_member(human,'team',member_request(api.members(human,'team'),alice,'member'))
    assert api.people(human,'team',name='Alice').people[0].workspace_role=='member'
    names={m.principal_id:m.name for m in api.members(human,'team').members}
    assert names[alice]=='Alice' and names[ids['human']]
    assert all(m.name for m in api.access(human,'team/project').members)


def test_people_lookup_over_http_takes_only_a_name(actors):
    from fastapi.testclient import TestClient
    from contitext.api import create_app
    from contitext.credentials import DatabaseTokenStore
    from contitext.service import ContextService
    from test_actors import RESOURCE
    ids,factory,repo,credential,api,human,other=identities(actors)
    _,_,token=credential('human',ops=MANAGE)
    client=TestClient(create_app(service=ContextService(repo),token_store=DatabaseTokenStore(factory,resource=RESOURCE)))
    headers={'Authorization':'Bearer '+token}
    path='/v1/management/workspaces/team/people'
    with factory() as session:name=session.get(Principal,ids['reader']).name
    found=client.get(path,headers=headers,params={'name':name})
    assert found.status_code==200 and found.headers['x-contitext-principal']==str(ids['human'])
    assert [p['principal_id'] for p in found.json()['people']]==[str(ids['reader'])]
    assert client.get(path,headers=headers).status_code==422
    assert client.get(path,headers=headers,params={'name':name,'limit':5}).status_code==422


def test_share_session_against_a_real_server_by_name(actors,tmp_path):
    """`contitext share` end to end: name lookup, admission, grant, list and removal."""
    from datetime import datetime,timedelta,timezone
    import json
    from contitext.credentials import issue
    from contitext.instance import instance_id
    from contitext.lifecycle_cli import Remote
    from contitext.share_cli import Session
    from test_remote_mcp import running_server
    ids,factory,repo,credential,api,human,other=identities(actors)
    newcomer=uuid4()
    with factory.begin() as session:session.add(Principal(id=newcomer,name='Newcomer',actor_kind='human'))
    with running_server(factory) as url:
        with factory.begin() as session:
            _,token=issue(session,ids['human'],'management',expires_at=datetime.now(timezone.utc)+timedelta(hours=1),
                workspace_ids={ids['workspace']},operations=MANAGE,resource=url,authorization_policy='collaboration-v1')
        file=tmp_path/'admin.json';file.write_text(json.dumps({'token':token}));file.chmod(0o600)
        profile={'url':url,'credential_file':str(file),
                 '_contitext':{'instance_id':str(instance_id(factory)),'principal_id':str(ids['human'])}}
        share=Session(Remote(profile),'team','team/project','hub',me=str(ids['human']))
        with pytest.raises(ResolutionError,match='Newcomer is not in workspace team'):
            share.add('Newcomer','reader')
        added=share.add('Newcomer','reader',add_member=True)
        assert added=={'user':'Newcomer','role':'reader','previous_role':None,'added_to_workspace':True}
        assert share.add('Newcomer','writer')['previous_role']=='reader'
        listed={m['name']:m['role'] for m in share.list()['members']}
        assert listed['Newcomer']=='writer'
        assert share.remove('Newcomer')['previous_role']=='writer'
        with factory() as session:
            assert session.get(ProjectACL,(ids['project'],newcomer)) is None
            assert session.get(WorkspaceMember,(ids['workspace'],newcomer)).role=='member'


def test_import_sends_its_requests_with_the_paired_management_credential(actors,tmp_path):
    """Agent credentials lack project_import; the paired management credential imports."""
    from datetime import datetime,timedelta,timezone
    import json
    from contitext.actors import COLLABORATION_OPERATIONS
    from contitext.credentials import issue
    from contitext.instance import instance_id
    from contitext.package_cli import PortabilityError, Remote, import_one
    from contitext.server_setup import AGENT_OPERATIONS
    from test_package_cli import args
    from test_packages import package
    from test_remote_mcp import running_server
    ids,factory,*_=identities(actors)
    path,_=package(tmp_path)
    with running_server(factory) as url:
        expires=datetime.now(timezone.utc)+timedelta(hours=1)
        with factory.begin() as session:
            _,agent=issue(session,ids['human'],'Agent',expires_at=expires,workspace_ids={ids['workspace']},
                operations=AGENT_OPERATIONS,resource=url,authorization_policy='collaboration-v1')
            _,admin=issue(session,ids['human'],'Management',expires_at=expires,workspace_ids={ids['workspace']},
                operations=sorted(COLLABORATION_OPERATIONS),resource=url,authorization_policy='collaboration-v1',
                purpose='human_management')
        def profile(name,token):
            file=tmp_path/f'{name}.json';file.write_text(json.dumps({'token':token}));file.chmod(0o600)
            return {'url':url,'credential_file':str(file),
                    '_contitext':{'instance_id':str(instance_id(factory)),'principal_id':str(ids['human'])}}
        alone=Remote('hub',profile('agent',agent))
        try:
            with pytest.raises(PortabilityError,match='403: insufficient_scope'):
                import_one(alone,path,args(tmp_path/'a'),'team/refused')
        finally:
            alone.close()
        paired=Remote('hub',profile('agent',agent),profile('admin',admin))
        try:
            options=args(tmp_path/'b');options.wait=30
            result=import_one(paired,path,options,'team/imported')
        finally:
            paired.close()
    assert result['state']=='completed'
    with factory() as session:
        assert session.scalar(select(Project).where(Project.slug=='imported')) is not None
