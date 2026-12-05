"""One project resolver for every transport and human-reading surface."""
from __future__ import annotations

from dataclasses import dataclass
import os
import re
from uuid import UUID

from sqlalchemy import select

from contitext.auth import GrantDeniedError, PrincipalIdentity, ProjectNotFoundError, ROLE_LEVEL, active_principal
from contitext.models import Principal, Project, ProjectACL, Workspace, WorkspaceMember, WorkspacePolicy

SLUG = r"[A-Za-z0-9][A-Za-z0-9._-]*"


def validate_slug(value: str) -> str:
    if not isinstance(value, str) or len(value) > 128 or not re.fullmatch(SLUG, value):
        raise ValueError("invalid slug: use 1–128 letters, digits, dots, underscores or hyphens, starting with a letter or digit")
    return value


def configured_workspace() -> str | None:
    value = os.environ.get("CONTITEXT_COMPATIBILITY_WORKSPACE", "").strip()
    return validate_slug(value) if value else None


@dataclass(frozen=True)
class ResolvedProject:
    project: Project
    workspace: Workspace
    role: str
    reference: str

    @property
    def id(self) -> UUID:
        return self.project.id


class ProjectResolver:
    def __init__(self, compatibility_workspace: str | None = None):
        # An empty string explicitly disables compatibility, including in tests.
        self.compatibility_workspace = (configured_workspace() if compatibility_workspace is None
                                        else validate_slug(compatibility_workspace) if compatibility_workspace else None)

    def split(self, reference: str) -> tuple[str, str]:
        parts = reference.split("/")
        if len(parts) == 1:
            if self.compatibility_workspace is None:
                raise ValueError("use workspace/project; bare IDs require CONTITEXT_COMPATIBILITY_WORKSPACE")
            parts.insert(0, self.compatibility_workspace)
        if len(parts) != 2:
            raise ValueError("use workspace/project")
        return validate_slug(parts[0]), validate_slug(parts[1])

    def reference(self, project: Project, workspace: Workspace) -> str:
        if workspace.slug == self.compatibility_workspace:
            return project.slug
        return f"{workspace.slug}/{project.slug}"

    @staticmethod
    def authorized(principal_id: UUID | PrincipalIdentity, *, operation='context_get'):
        identity = principal_id if isinstance(principal_id, PrincipalIdentity) else None
        principal_id = identity.principal_id if identity else principal_id
        from contitext.authority import project_authority
        allowed,role=project_authority(identity,operation)
        statement = (select(Project, Workspace, role).select_from(Project)
                .join(Workspace, Project.workspace_id == Workspace.id)
                .outerjoin(WorkspacePolicy,WorkspacePolicy.workspace_id == Workspace.id)
                .where(WorkspacePolicy.suspended_at.is_(None))
                .join(WorkspaceMember, (WorkspaceMember.workspace_id == Workspace.id)
                      & (WorkspaceMember.principal_id == principal_id))
                .join(ProjectACL, (ProjectACL.project_id == Project.id)
                      & (ProjectACL.principal_id == principal_id))
                .join(Principal,Principal.id==principal_id)
                .where(Principal.erased_at.is_(None), Principal.deletion_requested_at.is_(None),allowed))
        if identity is not None and identity.credential_kind == "config":
            statement = statement.where(Principal.config_revoked_at.is_(None))
        if identity is not None and identity.workspace_ids is not None:
            statement = statement.where(Workspace.id.in_(identity.workspace_ids))
        if identity is not None and identity.project_ids is not None:
            statement = statement.where(Project.id.in_(identity.project_ids))
        return statement

    def _resolve(self, session, principal_id, predicate, minimum_role, *, lock=True, operation='context_get'):
        if minimum_role not in ROLE_LEVEL:
            raise ValueError(f"unknown required role: {minimum_role}")
        actor_id = principal_id.principal_id if isinstance(principal_id, PrincipalIdentity) else principal_id
        active_principal(session, actor_id, required=False, lock=lock)
        statement = self.authorized(principal_id,operation=operation).where(predicate)
        if lock:
            # SHARE conflicts with both role updates and deletion. A revocation
            # waits for an already-authorized transaction; later calls fail closed.
            statement = statement.with_for_update(read=True, of=(Workspace, WorkspaceMember, ProjectACL))
        row = session.execute(statement).one_or_none()
        if row is None and isinstance(principal_id, PrincipalIdentity) and principal_id.authorization_policy == 'legacy-v1':
            # Give migration guidance only for a project this caller's current
            # independent grants actually expose; never reveal hidden names.
            probe = (select(Project.id).select_from(Project).join(Workspace)
                .outerjoin(WorkspacePolicy, WorkspacePolicy.workspace_id == Workspace.id)
                .join(WorkspaceMember, (WorkspaceMember.workspace_id == Workspace.id)
                      & (WorkspaceMember.principal_id == actor_id))
                .join(ProjectACL, (ProjectACL.project_id == Project.id) & (ProjectACL.principal_id == actor_id))
                .where(predicate, WorkspacePolicy.suspended_at.is_(None), Workspace.authorization_policy == 'collaboration-v1',
                    ProjectACL.membership_generation == WorkspaceMember.generation,
                    ProjectACL.role.in_([role for role, level in ROLE_LEVEL.items() if level >= ROLE_LEVEL[minimum_role]])))
            if principal_id.workspace_ids is not None:
                probe = probe.where(Workspace.id.in_(principal_id.workspace_ids))
            if principal_id.project_ids is not None:
                probe = probe.where(Project.id.in_(principal_id.project_ids))
            if session.scalar(probe) is not None:
                raise GrantDeniedError('collaboration migration required: replace this legacy credential')
        if row is None or ROLE_LEVEL[row[2]] < ROLE_LEVEL[minimum_role]:
            raise ProjectNotFoundError("project not found")
        project, workspace, role = row
        from contitext.lifecycle import require_available
        require_available(workspace, project, self.reference(project, workspace), write=operation in ('context_record', 'context_handoff'))
        if lock:
            from contitext.limits import admit
            admit(session,workspace.id)
        result = ResolvedProject(project, workspace, role, self.reference(project, workspace))
        from contitext.audit import authorized_target
        authorized_target(session, result)
        return result

    def resolve(self, session, principal_id: UUID, reference: str, minimum_role="reader", *, lock=True, operation='context_get'):
        workspace, slug = self.split(reference)
        return self._resolve(session, principal_id, (Workspace.slug == workspace) & (Project.slug == slug), minimum_role, lock=lock, operation=operation)

    def resolve_uuid(self, session, principal_id: UUID, project_id: UUID, minimum_role="reader", *, lock=True, operation='context_get'):
        return self._resolve(session, principal_id, Project.id == project_id, minimum_role, lock=lock, operation=operation)

    def workspace_for_creation(self, session, principal_id: UUID, reference: str):
        workspace_slug, project_slug = self.split(reference)
        identity = principal_id if isinstance(principal_id, PrincipalIdentity) else None
        principal_id = identity.principal_id if identity else principal_id
        active_principal(session, principal_id)
        from contitext.authority import creation_authority
        statement = select(Workspace).join(WorkspaceMember).join(Principal,Principal.id==principal_id).outerjoin(WorkspacePolicy,WorkspacePolicy.workspace_id == Workspace.id).where(
            WorkspacePolicy.suspended_at.is_(None),
            Workspace.lifecycle_state == 'active',
            Workspace.slug == workspace_slug, WorkspaceMember.principal_id == principal_id,
            creation_authority(identity),
        ).with_for_update(read=True, of=(Workspace,WorkspaceMember))
        if identity is not None and identity.credential_kind == "config":
            statement = statement.where(Principal.config_revoked_at.is_(None))
        if identity is not None and identity.workspace_ids is not None:
            statement = statement.where(Workspace.id.in_(identity.workspace_ids))
        row = session.execute(statement).scalar_one_or_none()
        if row is None and identity is not None and identity.authorization_policy == 'legacy-v1':
            probe = select(Workspace.id).join(WorkspaceMember).outerjoin(WorkspacePolicy).where(
                Workspace.slug == workspace_slug, Workspace.authorization_policy == 'collaboration-v1',
                WorkspaceMember.principal_id == principal_id, WorkspacePolicy.suspended_at.is_(None))
            if identity.workspace_ids is not None:
                probe = probe.where(Workspace.id.in_(identity.workspace_ids))
            if session.scalar(probe) is not None:
                raise GrantDeniedError('collaboration migration required: replace this legacy credential')
        if row is None:
            raise ProjectNotFoundError("project not found")
        from contitext.limits import admit
        admit(session,row.id)
        return row, project_slug
