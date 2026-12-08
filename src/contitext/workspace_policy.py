"""Switch a self-hosted workspace to collaboration permissions, so sharing and renaming work.

Workspaces created before 0.13 (and by `server install` until 0.13) use the
legacy-v1 policy. Collaboration-v1 is what sharing, renaming and per-person
roles require. In a collaboration workspace every credential must itself be a
collaboration credential, so the switch converts, in the same transaction, each
member's credential that is already bounded the way a collaboration credential
must be (service URL, workspaces, operations, expiry). Their tokens stay the
same, so existing connections keep working. Credentials without those bounds
(and every agent's own pre-0.13 credential) stop working in this workspace;
the preview lists them.
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select, text

from contitext.authority import STRICT
from contitext.models import ActorDelegation, Credential, Principal, Project, ProjectACL, Workspace, WorkspaceMember


def _convertible(credential, principal, workspace_id, now):
    return (principal.actor_kind == "human" and credential.authorization_policy != STRICT
            and credential.purpose in {"context", "human_management"} and credential.revoked_at is None
            and credential.expires_at is not None and credential.expires_at > now
            and bool(credential.resource) and bool(credential.operations)
            and str(workspace_id) in (credential.workspace_ids or ())
            and credential.delegation_id is None and credential.project_ids is None)


def plan(session, workspace) -> dict:
    """What switching `workspace` would do, and what stops it; changes nothing."""
    now = datetime.now(timezone.utc)
    members = list(session.scalars(select(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace.id)))
    people = {p.id: p for p in session.scalars(select(Principal).where(Principal.id.in_([m.principal_id for m in members])))}
    blockers, convert, stop = [], [], []
    sponsors = {d.actor_principal_id: d.sponsor_principal_id for d in session.scalars(
        select(ActorDelegation).where(ActorDelegation.workspace_ids.contains([str(workspace.id)]),
                                      ActorDelegation.revoked_at.is_(None)))
        if d.sponsor_principal_id in people and people[d.sponsor_principal_id].actor_kind == "human"}
    for member in members:
        person = people[member.principal_id]
        if person.actor_kind == "legacy":
            shown = f'"{person.name}"' if " " in person.name else person.name
            blockers.append(f"{person.name} is an account from before 0.13; say whether it is a person: "
                            f"contitext server user classify {shown} --human (or --agent)")
            continue
        if person.actor_kind != "human" and person.id not in sponsors:
            blockers.append(f"{person.name} is not a person and no person in this workspace sponsors it; "
                            "remove it from the workspace first")
            continue
        for credential in session.scalars(select(Credential).where(Credential.principal_id == person.id,
                                                                   Credential.revoked_at.is_(None))):
            if credential.authorization_policy == STRICT:
                continue
            if credential.expires_at is not None and credential.expires_at <= now:
                continue
            row = {"credential_id": str(credential.id), "user": person.name, "label": credential.name}
            (convert if _convertible(credential, person, workspace.id, now) else stop).append(row)
    if any(m.role == "owner" and people[m.principal_id].actor_kind != "human" for m in members):
        blockers.append("only people can own the workspace")
    if not any(m.role == "owner" and people[m.principal_id].actor_kind == "human" for m in members):
        humans = [people[m.principal_id].name for m in members if people[m.principal_id].actor_kind in {"human", "legacy"}]
        who = (f'"{humans[0]}"' if " " in humans[0] else humans[0]) if len(humans) == 1 else "NAME"
        blockers.append(f"the workspace needs a person as its owner: contitext server user add {who} --existing "
                        f"--workspace {workspace.slug} --role owner")
    for project in session.scalars(select(Project).where(Project.workspace_id == workspace.id,
                                                         Project.lifecycle_state != "purged")):
        owners = session.scalars(select(ProjectACL.principal_id).where(ProjectACL.project_id == project.id,
                                                                       ProjectACL.role == "owner"))
        if not any(o in people and people[o].actor_kind == "human" for o in owners):
            blockers.append(f"project {project.slug} needs a person in this workspace as its owner")
    return {"workspace": workspace.slug, "policy": workspace.authorization_policy,
            "credentials_converted": convert, "credentials_stopped": stop, "blockers": blockers}


def apply_plan(session, workspace, result):
    """Convert the planned credentials and switch the workspace, in the caller's transaction."""
    from contitext.audit import permission_success
    for row in result["credentials_converted"]:
        credential = session.get(Credential, row["credential_id"])
        credential.authorization_policy = STRICT
        credential.classification_revision = session.get(Principal, credential.principal_id).classification_revision
    session.execute(text("""UPDATE project_acl a SET membership_generation=m.generation
        FROM projects p, workspace_members m WHERE a.project_id=p.id AND p.workspace_id=:workspace
        AND m.workspace_id=p.workspace_id AND m.principal_id=a.principal_id"""), {"workspace": workspace.id})
    workspace.authorization_policy, workspace.authorization_revision = STRICT, uuid4()
    permission_success(session, "workspace_policy_switch", workspace_id=workspace.id, visibility="workspace")
    result["policy"] = STRICT


def switch(factory, slug=None, *, apply=False) -> dict:
    """Plan (or, with apply, perform) the switch for one workspace or every legacy one."""
    with factory.begin() as session:
        if apply:
            # Like policy activation: hold authority tables still while they change; reads continue.
            session.execute(text("SET LOCAL lock_timeout = '5s'"))
            session.execute(text("LOCK TABLE principals, workspaces, workspace_members, projects, project_acl, "
                                 "credentials IN SHARE ROW EXCLUSIVE MODE"))
        query = select(Workspace).where(Workspace.lifecycle_state == "active").order_by(Workspace.slug)
        if slug:
            query = query.where(Workspace.slug == slug)
        workspaces = list(session.scalars(query))
        if slug and not workspaces:
            raise ValueError(f"no active workspace named {slug}; see: contitext server user list")
        results = [plan(session, w) for w in workspaces if w.authorization_policy != STRICT]
        current = [w.slug for w in workspaces if w.authorization_policy == STRICT]
        if apply:
            blocked = [r for r in results if r["blockers"]]
            if blocked:
                raise ValueError("nothing changed: " + "; ".join(f"{r['workspace']}: {b}" for r in blocked for b in r["blockers"]))
            for result, workspace in zip(results, [w for w in workspaces if w.authorization_policy != STRICT]):
                apply_plan(session, workspace, result)
        return {"workspaces": results, "already_collaboration": current, "applied": apply}
