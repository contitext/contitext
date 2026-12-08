"""Authenticated human sharing, independent of trusted operator administration."""
from __future__ import annotations

import base64
from datetime import datetime
import hashlib
import json
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.orm import aliased

from contitext.actors import require_human_operation
from contitext.audit import audited, success, transaction
from contitext.auth import AuthenticationError, GrantDeniedError, ProjectNotFoundError, active_principal
from contitext.models import (ManagementOperation, Principal, Project, ProjectACL,
                             Workspace, WorkspaceMember)
from contitext.namespaces import ProjectResolver, validate_slug
from contitext.repository import IdempotencyConflictError


class ManagementConflictError(ValueError):
    """A reviewed revision or recipient generation changed."""


class OwnershipDependencyError(ValueError):
    """Generic dependency without disclosing unauthorized project identifiers."""


class Request(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    operation_id: UUID
    expected_membership_revision: UUID


class MembershipChange(Request):
    principal_id: UUID
    role: Literal['member', 'owner'] | None


class ProjectAccessChange(Request):
    principal_id: UUID
    expected_access_revision: UUID
    expected_membership_generation: UUID
    role: Literal['reader', 'writer', 'owner'] | None


class ProjectLeave(Request):
    expected_access_revision: UUID


class ProjectRename(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    display_name: str = Field(min_length=1, max_length=256)

    @field_validator('display_name')
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip() or any(ord(c) < 32 for c in value):
            raise ValueError('display_name must be a single non-blank line')
        return value


class ProjectRenamed(BaseModel):
    """Setting the same name again is a no-op, so retries need no operation record."""
    project_id: str
    display_name: str
    previous_display_name: str
    changed: bool


class Receipt(BaseModel):
    """Historical applied result, never a claim of continuing authorization."""
    operation_id: UUID
    workspace_id: UUID
    project_id: UUID | None
    subject_principal_id: UUID
    previous_role: str | None
    applied_role: str | None
    membership_generation: UUID | None
    applied_membership_revision: UUID
    applied_access_revision: UUID | None


class Member(BaseModel):
    principal_id: UUID
    actor_kind: str
    role: str
    membership_generation: UUID
    name: str | None = None


class Person(BaseModel):
    """An account found by exact name, for choosing whom to share with."""
    principal_id: UUID
    name: str
    actor_kind: str
    workspace_role: str | None
    created_at: datetime | None = None


class People(BaseModel):
    workspace_id: UUID
    people: list[Person]


class Recipient(BaseModel):
    principal_id: UUID
    membership_generation: UUID


class AccessState(BaseModel):
    workspace_id: UUID
    project_id: UUID | None
    membership_revision: UUID
    access_revision: UUID | None
    members: list[Member]
    recipient: Recipient | None = None
    next_cursor: str | None = None


class CollaborationPolicyRequired(GrantDeniedError):
    """The workspace or credential predates collaboration permissions; an operator switches it on the server."""


def _strict(identity, operation):
    identity.require_operation(operation)
    if identity.authorization_policy != 'collaboration-v1':
        raise CollaborationPolicyRequired('current human collaboration authority is required')


def _policy(workspace):
    if workspace.authorization_policy != 'collaboration-v1':
        raise CollaborationPolicyRequired(f'workspace {workspace.slug} needs collaboration permissions')


def _lock_principals(session, identity, target=None):
    # Preserve principal-before-resource lock order without revealing whether an
    # unapproved target exists. Validate the target only after caller authority.
    ids={identity.principal_id}
    if target is not None: ids.add(target)
    rows={row.id:row for row in session.scalars(select(Principal).where(Principal.id.in_(ids))
        .order_by(Principal.id).with_for_update(read=True))}
    actor=rows.get(identity.principal_id)
    if actor is None or actor.erased_at is not None or actor.deletion_requested_at is not None:
        raise AuthenticationError('principal is not active')
    return rows


def _page(rows, *, viewer, workspace, project, limit, cursor):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('management page size must be between 1 and 100')
    scope=[str(viewer),str(workspace.id),str(project.id) if project else None,
        str(workspace.membership_revision),str(project.access_revision) if project else None]
    if cursor:
        try:
            if len(cursor)>2048: raise ValueError
            value=json.loads(base64.b64decode(cursor+'='*(-len(cursor)%4),altchars=b'-_',validate=True))
            after=UUID(value['after'])
            if value['scope']!=scope: raise ValueError
        except (ValueError,TypeError,KeyError,AttributeError):
            raise ManagementConflictError('management cursor expired; read the current state') from None
        rows=rows.where(Principal.id>after)
    return rows.order_by(Principal.id).limit(limit+1),scope


def _state(session, identity, workspace, project, *, limit, cursor, recipient=None):
    rows=select(Principal.id,Principal.actor_kind,WorkspaceMember.role,WorkspaceMember.generation,Principal.name).select_from(WorkspaceMember).join(Principal)
    rows=rows.where(WorkspaceMember.workspace_id==workspace.id,Principal.erased_at.is_(None))
    if project:
        rows=rows.join(ProjectACL,(ProjectACL.principal_id==Principal.id)&(ProjectACL.project_id==project.id)
            &(ProjectACL.membership_generation==WorkspaceMember.generation))
        rows=rows.with_only_columns(Principal.id,Principal.actor_kind,ProjectACL.role,WorkspaceMember.generation,Principal.name)
    statement,scope=_page(rows,viewer=identity.principal_id,workspace=workspace,project=project,limit=limit,cursor=cursor)
    values=session.execute(statement).all()
    next_cursor=None
    if len(values)>limit:
        next_cursor=base64.urlsafe_b64encode(json.dumps({'scope':scope,'after':str(values[limit-1][0])}).encode()).decode().rstrip('=')
    return AccessState(workspace_id=workspace.id,project_id=project.id if project else None,
        membership_revision=workspace.membership_revision,access_revision=project.access_revision if project else None,
        members=[Member(principal_id=p,actor_kind=k,role=r,membership_generation=g,name=n) for p,k,r,g,n in values[:limit]],
        recipient=recipient,next_cursor=next_cursor)


class ManagementV1:
    def __init__(self, session_factory, *, writer_fence_file=None):
        import os
        from pathlib import Path
        fence=writer_fence_file or os.environ.get('CONTITEXT_WRITER_FENCE_FILE')
        self._writer_fence_file=Path(fence) if fence else None
        self._session_factory=session_factory
        self.resolver=ProjectResolver(compatibility_workspace='')

    def _workspace(self, session, identity, slug, operation, *, mutate=False, owner=True):
        slug=validate_slug(slug)
        statement=select(Workspace).join(WorkspaceMember).where(Workspace.slug==slug,
            WorkspaceMember.principal_id==identity.principal_id)
        if owner: statement=statement.where(WorkspaceMember.role=='owner')
        # A preliminary probe avoids taking resource locks for unknown targets.
        workspace=session.scalar(statement)
        if workspace is None: raise ProjectNotFoundError('workspace not found')
        session.execute(select(Workspace.id).where(Workspace.id==workspace.id)
            .with_for_update(read=not mutate)).scalar_one()
        session.refresh(workspace)
        member=session.scalar(select(WorkspaceMember).where(WorkspaceMember.workspace_id==workspace.id,
            WorkspaceMember.principal_id==identity.principal_id).execution_options(populate_existing=True))
        if member is None or (owner and member.role!='owner'): raise ProjectNotFoundError('workspace not found')
        require_human_operation(session,identity,{workspace.id},operation)
        if workspace.lifecycle_state != 'active': raise ProjectNotFoundError('workspace not found')
        _policy(workspace)
        session.info['contitext_audit_target']={'workspace_id':workspace.id}
        session.info['contitext_audit_workspace_policy']=workspace.authorization_policy
        return workspace

    def _project(self, session, identity, reference, operation, *, mutate=False, owner=True):
        minimum='owner' if owner else 'reader'
        preliminary=self.resolver.resolve(session,identity,reference,minimum,lock=False,operation=operation)
        session.execute(select(Workspace.id).where(Workspace.id==preliminary.workspace.id)
            .with_for_update(read=not mutate)).scalar_one()
        # Lock first, then reauthorize against committed current ACL/membership.
        session.expire_all()
        resolved=self.resolver.resolve(session,identity,reference,minimum,operation=operation)
        _policy(resolved.workspace)
        return resolved.workspace,resolved.project

    @audited('management.members')
    def members(self, identity, workspace, *, limit=100, cursor=None):
        _strict(identity,'workspace_manage')
        with transaction(self._session_factory,identity,'management.members') as session:
            _lock_principals(session,identity)
            target=self._workspace(session,identity,workspace,'workspace_manage')
            return _state(session,identity,target,None,limit=limit,cursor=cursor)

    @audited('management.access')
    def access(self, identity, project, *, recipient_id=None, limit=100, cursor=None):
        _strict(identity,'project_manage')
        with transaction(self._session_factory,identity,'management.access') as session:
            _lock_principals(session,identity)
            workspace,target=self._project(session,identity,project,'project_manage')
            recipient=None
            if recipient_id is not None:
                recipient_id=UUID(str(recipient_id))
                member=session.scalar(select(WorkspaceMember).join(Principal).where(
                    WorkspaceMember.workspace_id==workspace.id,WorkspaceMember.principal_id==recipient_id,
                    Principal.erased_at.is_(None)))
                if member is None: raise ManagementConflictError('recipient must be an active workspace member')
                recipient=Recipient(principal_id=recipient_id,membership_generation=member.generation)
            return _state(session,identity,workspace,target,limit=limit,cursor=cursor,recipient=recipient)

    @audited('management.people')
    def people(self, identity, workspace, *, name):
        """Active accounts with exactly this name; only workspace owners may ask."""
        _strict(identity,'workspace_manage')
        if not isinstance(name,str) or not name.strip() or len(name)>256 or '\n' in name:
            raise ValueError('name must be a non-empty single line')
        with transaction(self._session_factory,identity,'management.people') as session:
            _lock_principals(session,identity)
            target=self._workspace(session,identity,workspace,'workspace_manage')
            rows=session.execute(select(Principal.id,Principal.name,Principal.actor_kind,WorkspaceMember.role,Principal.created_at)
                .outerjoin(WorkspaceMember,(WorkspaceMember.principal_id==Principal.id)&(WorkspaceMember.workspace_id==target.id))
                .where(Principal.name==name.strip(),Principal.erased_at.is_(None),Principal.deletion_requested_at.is_(None),
                       Principal.actor_kind.in_(('human','agent')))
                .order_by(Principal.id).limit(10)).all()
            return People(workspace_id=target.id,people=[Person(principal_id=p,name=n,actor_kind=k,workspace_role=r,created_at=c)
                                                        for p,n,k,r,c in rows])

    @audited('management.workspace_self')
    def workspace_self(self, identity, workspace):
        _strict(identity,'workspace_leave')
        with transaction(self._session_factory,identity,'management.workspace_self') as session:
            _lock_principals(session,identity)
            target=self._workspace(session,identity,workspace,'workspace_leave',owner=False)
            member=session.get(WorkspaceMember,(target.id,identity.principal_id))
            return AccessState(workspace_id=target.id,project_id=None,membership_revision=target.membership_revision,
                access_revision=None,members=[Member(principal_id=identity.principal_id,actor_kind='human',
                    role=member.role,membership_generation=member.generation)])

    @audited('management.project_self')
    def project_self(self, identity, project):
        _strict(identity,'project_leave')
        with transaction(self._session_factory,identity,'management.project_self') as session:
            _lock_principals(session,identity)
            workspace,target=self._project(session,identity,project,'project_leave',owner=False)
            member=session.get(WorkspaceMember,(workspace.id,identity.principal_id))
            acl=session.get(ProjectACL,(target.id,identity.principal_id))
            return AccessState(workspace_id=workspace.id,project_id=target.id,membership_revision=workspace.membership_revision,
                access_revision=target.access_revision,members=[Member(principal_id=identity.principal_id,actor_kind='human',
                    role=acl.role,membership_generation=member.generation)])

    def _run(self, identity, action, reference, request, authorize, execute):
        if self._writer_fence_file is not None and self._writer_fence_file.exists():
            from contitext.service import WriterFencedError
            raise WriterFencedError('sharing writers are fenced for database maintenance')
        target_id=getattr(request,'principal_id',identity.principal_id)
        fingerprint=hashlib.sha256(json.dumps({'action':action,'reference':reference,
            'request':request.model_dump(mode='json')},sort_keys=True,separators=(',',':')).encode()).hexdigest()
        with self._session_factory.begin() as session:
            principals=_lock_principals(session,identity,target_id)
            workspace,project=authorize(session)
            session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {'key':'contitext:management:'+str(identity.principal_id)+':'+str(request.operation_id)})
            prior=session.get(ManagementOperation,(identity.principal_id,request.operation_id))
            targets={'workspace_id':workspace.id,'project_id':project.id if project else None,
                     'visibility':'project' if project else 'workspace'}
            if prior is not None:
                if prior.action!=action or prior.request_hash!=fingerprint:
                    raise IdempotencyConflictError('operation ID already used for a different request')
                success(session,identity,'management.'+action+'_retry',**targets)
                return Receipt.model_validate(prior.result)
            if workspace.membership_revision!=request.expected_membership_revision:
                raise ManagementConflictError('workspace membership changed; review current state')
            if project is not None and project.access_revision!=request.expected_access_revision:
                raise ManagementConflictError('project access changed; review current state')
            target=principals.get(target_id)
            if target is None or target.erased_at is not None:
                raise ManagementConflictError('recipient is not an active enrolled principal')
            previous,role,generation=execute(session,workspace,project,target)
            session.flush()
            session.refresh(workspace)
            if project is not None:session.refresh(project)
            result=Receipt(operation_id=request.operation_id,workspace_id=workspace.id,
                project_id=project.id if project else None,subject_principal_id=target.id,
                previous_role=previous,applied_role=role,membership_generation=generation,
                applied_membership_revision=workspace.membership_revision,
                applied_access_revision=project.access_revision if project else None)
            session.add(ManagementOperation(principal_id=identity.principal_id,operation_id=request.operation_id,
                workspace_id=workspace.id,project_id=project.id if project else None,subject_principal_id=target.id,
                action=action,request_hash=fingerprint,result=result.model_dump(mode='json')))
            success(session,identity,'management.'+action,**targets,subject_principal_id=target.id,
                previous_role=previous,new_role=role,
                authorization_revision=project.access_revision if project else workspace.membership_revision)
            return result

    @staticmethod
    def _other_workspace_owner(session,workspace,target):
        return session.scalar(select(WorkspaceMember.principal_id).join(Principal).where(
            WorkspaceMember.workspace_id==workspace.id,WorkspaceMember.principal_id!=target.id,
            WorkspaceMember.role=='owner',Principal.actor_kind=='human',Principal.erased_at.is_(None)).limit(1)) is not None

    @staticmethod
    def _sole_projects(session,workspace,target):
        other_acl=aliased(ProjectACL);other_member=aliased(WorkspaceMember);other=aliased(Principal)
        other_owner=select(other_acl.principal_id).select_from(other_acl).join(other,other.id==other_acl.principal_id).join(
            other_member,(other_member.principal_id==other.id)&(other_member.workspace_id==workspace.id)).where(
            other_acl.project_id==Project.id,other_acl.principal_id!=target.id,other_acl.role=='owner',
            other_acl.membership_generation==other_member.generation,other.actor_kind=='human',other.erased_at.is_(None)).exists()
        return session.scalar(select(Project.id).join(ProjectACL).join(WorkspaceMember,
            (WorkspaceMember.workspace_id==Project.workspace_id)&(WorkspaceMember.principal_id==target.id)).where(
            Project.workspace_id==workspace.id,ProjectACL.principal_id==target.id,ProjectACL.role=='owner',
            ProjectACL.membership_generation==WorkspaceMember.generation,~other_owner).limit(1)) is not None

    def _membership(self,session,workspace,target,role):
        existing=session.get(WorkspaceMember,(workspace.id,target.id))
        previous=existing.role if existing else None
        if role=='owner' and target.actor_kind!='human':
            raise ManagementConflictError('workspace ownership requires an enrolled human')
        if role is not None and target.actor_kind=='legacy':
            raise ManagementConflictError('review actor classification before workspace admission')
        if previous=='owner' and role!='owner' and not self._other_workspace_owner(session,workspace,target):
            raise OwnershipDependencyError('transfer workspace ownership before leaving or removing its last owner')
        if role is None and target.actor_kind=='human' and self._sole_projects(session,workspace,target):
            raise OwnershipDependencyError('transfer project ownership before removing this membership')
        if role is None:
            if existing:session.delete(existing)
            return previous,None,None
        if existing is None:
            existing=WorkspaceMember(workspace_id=workspace.id,principal_id=target.id,role=role)
            session.add(existing)
        else:existing.role=role
        session.flush()
        return previous,role,existing.generation

    @audited('management.membership')
    def change_member(self, identity, workspace, request: MembershipChange):
        _strict(identity,'workspace_manage')
        def authorize(session):return self._workspace(session,identity,workspace,'workspace_manage',mutate=True),None
        return self._run(identity,'membership',workspace,request,authorize,
            lambda session,w,p,target:self._membership(session,w,target,request.role))

    @audited('management.workspace_leave')
    def leave_workspace(self, identity, workspace, request: Request):
        _strict(identity,'workspace_leave')
        def authorize(session):return self._workspace(session,identity,workspace,'workspace_leave',mutate=True,owner=False),None
        return self._run(identity,'workspace_leave',workspace,request,authorize,
            lambda session,w,p,target:self._membership(session,w,target,None))

    @staticmethod
    def _project_grant(session,workspace,project,target,role,expected_generation):
        member=session.get(WorkspaceMember,(workspace.id,target.id))
        if member is None or member.generation!=expected_generation:
            raise ManagementConflictError('recipient membership changed; obtain fresh approval')
        existing=session.get(ProjectACL,(project.id,target.id))
        previous=existing.role if existing and existing.membership_generation==member.generation else None
        if role=='owner' and target.actor_kind!='human':
            raise ManagementConflictError('project ownership requires an enrolled human')
        if previous=='owner' and role!='owner' and target.actor_kind=='human':
            other=session.scalar(select(ProjectACL.principal_id).join(Principal).join(WorkspaceMember,
                (WorkspaceMember.principal_id==Principal.id)&(WorkspaceMember.workspace_id==workspace.id)).where(
                ProjectACL.project_id==project.id,ProjectACL.principal_id!=target.id,ProjectACL.role=='owner',
                ProjectACL.membership_generation==WorkspaceMember.generation,
                Principal.actor_kind=='human',Principal.erased_at.is_(None)).limit(1))
            if other is None:raise OwnershipDependencyError('transfer project ownership before leaving or removing its last owner')
        if role is None:
            if existing:session.delete(existing)
        elif existing is None:
            session.add(ProjectACL(project_id=project.id,principal_id=target.id,role=role,membership_generation=member.generation))
        else:
            existing.role=role;existing.membership_generation=member.generation
        return previous,role,member.generation

    @audited('management.project_access')
    def change_access(self, identity, project, request: ProjectAccessChange):
        _strict(identity,'project_manage')
        def authorize(session):return self._project(session,identity,project,'project_manage',mutate=True)
        return self._run(identity,'project_access',project,request,authorize,
            lambda session,w,p,target:self._project_grant(session,w,p,target,request.role,request.expected_membership_generation))

    @audited('management.project_leave')
    def leave_project(self, identity, project, request: ProjectLeave):
        _strict(identity,'project_leave')
        def authorize(session):return self._project(session,identity,project,'project_leave',mutate=True,owner=False)
        def execute(session,w,p,target):
            member=session.get(WorkspaceMember,(w.id,target.id))
            return self._project_grant(session,w,p,target,None,member.generation)
        return self._run(identity,'project_leave',project,request,authorize,execute)

    @audited('management.project_rename')
    def rename_project(self, identity, project, request: ProjectRename):
        """Change a project's display name; owners only, never its reference or history."""
        _strict(identity,'project_manage')
        if self._writer_fence_file is not None and self._writer_fence_file.exists():
            from contitext.service import WriterFencedError
            raise WriterFencedError('writers are fenced for database maintenance')
        with self._session_factory.begin() as session:
            _lock_principals(session,identity)
            workspace,target=self._project(session,identity,project,'project_manage',mutate=True)
            session.execute(select(Project.id).where(Project.id==target.id).with_for_update()).scalar_one()
            session.refresh(target)
            if target.lifecycle_state!='active':
                raise ManagementConflictError('archived projects are read-only; unarchive the project first')
            previous=target.display_name
            if previous!=request.display_name:
                target.display_name=request.display_name
                success(session,identity,'management.project_rename',workspace_id=workspace.id,
                        project_id=target.id,visibility='project')
            return ProjectRenamed(project_id=f'{workspace.slug}/{target.slug}',display_name=request.display_name,
                                  previous_display_name=previous,changed=previous!=request.display_name)
