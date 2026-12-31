"""Everything Contitext does, independent of MCP, REST or the terminal.

Every function takes a database session and the authenticated caller. Access is
one rule: the caller's token scope allows the action, the token is not limited
to other projects, and the caller is a member of the project with a role high
enough for it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import re
import secrets
from typing import Iterable, Iterator
from uuid import UUID, uuid4

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from contitext import ranking
from contitext.auth import Caller, digest, issue
from contitext.errors import Conflict, Forbidden, Invalid, NotFound
from contitext.models import AuditEntry, Binding, Event, Invitation, Member, Project, Token, User

ROLES = {"reader": 1, "writer": 2, "owner": 3}
RECORD_KINDS = ("note", "decision", "question", "checkpoint")
KINDS = (*RECORD_KINDS, "handoff")
TRASH_DAYS = 30
INVITATION_DAYS = 7
MAX_INVITATIONS = 20
MAX_PAYLOAD_BYTES = 64 * 1024
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
HANDLE = re.compile(r"[a-z0-9][a-z0-9-]{0,38}")
EXPORT_FORMAT = "contitext-project-v1"


def _limit(name: str) -> int | None:
    """An account limit set by whoever runs the server; unset or 0 means none."""
    return int(os.environ.get(name) or 0) or None


def _check_storage(session: Session, owner_id: UUID) -> None:
    """What an account's projects hold together, the trash included, against CONTITEXT_MAX_STORAGE_MB."""
    limit = _limit("CONTITEXT_MAX_STORAGE_MB")
    if limit is None:
        return
    used = session.scalar(select(func.coalesce(func.sum(
        func.pg_column_size(Event.payload) + func.pg_column_size(Event.text)), 0))
        .join(Project, Project.id == Event.project_id).where(Project.owner_id == owner_id))
    if used > limit * 1024 * 1024:
        raise Forbidden(f"the project owner's account is full ({limit} MB); delete a project to make room, "
                        "which counts once it leaves the trash")


def now() -> datetime:
    return datetime.now(timezone.utc)


def _audit(session: Session, caller: Caller | None, action: str, target: str | None = None, **detail) -> None:
    session.add(AuditEntry(user_id=caller.user_id if caller else None, token_id=caller.token_id if caller else None,
                           action=action, target=target, detail=detail or None))


# ---------------------------------------------------------------- references

def _split(reference: str) -> tuple[str | None, str]:
    reference = (reference or "").strip()
    owner, _, name = reference.rpartition("/")
    if owner and not HANDLE.fullmatch(owner) or not NAME.fullmatch(name):
        raise Invalid(f"not a project name: {reference!r}. Use NAME or OWNER/NAME "
                      "(lower-case letters, digits, '.', '_' and '-').")
    return owner or None, name


def reference(project: Project, owner_handle: str, caller: Caller) -> str:
    """How the caller names this project: just NAME for their own, OWNER/NAME otherwise."""
    return project.name if project.owner_id == caller.user_id else f"{owner_handle}/{project.name}"


def _visible(caller: Caller, *, states=("active", "archived")):
    query = (select(Project, Member.role, User.handle)
             .join(Member, (Member.project_id == Project.id) & (Member.user_id == caller.user_id))
             .join(User, User.id == Project.owner_id)
             .where(Project.state.in_(states)))
    if caller.project_ids is not None:
        query = query.where(Project.id.in_(caller.project_ids))
    return query


def resolve(session: Session, caller: Caller, ref: str, *, role: str = "reader",
            states=("active", "archived"), lock: bool = False) -> tuple[Project, str, str]:
    """The project the caller means, its owner's handle and the caller's role."""
    owner, name = _split(ref)
    query = _visible(caller, states=states).where(Project.name == name)
    if owner:
        query = query.where(User.handle == owner)
    if lock:
        query = query.with_for_update(of=Project)
    rows = session.execute(query).all()
    if not owner and len(rows) > 1:
        own = [row for row in rows if row[0].owner_id == caller.user_id]
        if own:
            rows = own
        else:
            choices = sorted(f"{handle}/{project.name}" for project, _, handle in rows)
            raise Conflict(f"{name!r} matches several projects; say which: {', '.join(choices)}",
                           choices=choices)
    if not rows:
        raise NotFound(f"no project {ref!r} that you can use")
    project, member_role, handle = rows[0]
    if ROLES[member_role] < ROLES[role]:
        raise Forbidden(f"you are a {member_role} of {ref!r}; this needs {role}")
    return project, handle, member_role


def describe(project: Project, handle: str, role: str, caller: Caller) -> dict:
    return {"project": reference(project, handle, caller), "full_name": f"{handle}/{project.name}",
            "display_name": project.display_name, "owner": handle, "role": role, "state": project.state,
            "created_at": project.created_at.isoformat() if project.created_at else None,
            "purge_after": project.purge_after.isoformat() if project.purge_after else None}


# ------------------------------------------------------------------ projects

def list_projects(session: Session, caller: Caller, *, archived: bool = False, trash: bool = False) -> list[dict]:
    caller.require("context")
    states = ("deleted",) if trash else ("active", "archived") if archived else ("active",)
    query = _visible(caller, states=states).order_by(User.handle != caller.handle, User.handle, Project.name)
    if trash:
        query = query.where(Project.owner_id == caller.user_id)
    return [describe(p, h, r, caller) for p, r, h in session.execute(query)]


def create_project(session: Session, caller: Caller, name: str, display_name: str | None = None) -> dict:
    caller.require("context")
    if caller.project_ids is not None:
        raise Forbidden("this token is limited to some projects and cannot create new ones")
    owner, name = _split(name)
    if owner and owner != caller.handle:
        raise Forbidden("you can only create projects under your own name")
    exists = session.scalar(select(Project).where(Project.owner_id == caller.user_id, Project.name == name))
    if exists is not None:
        where = " (it is in the trash; restore it or pick another name)" if exists.state == "deleted" else ""
        raise Conflict(f"you already have a project named {name!r}{where}")
    limit = _limit("CONTITEXT_MAX_PROJECTS")
    if limit is not None:
        owned = session.scalar(select(func.count()).select_from(Project).where(Project.owner_id == caller.user_id))
        if owned >= limit:
            raise Forbidden(f"an account can have at most {limit} projects, including archived ones and the trash")
    project = Project(owner_id=caller.user_id, name=name, display_name=(display_name or name).strip() or name)
    session.add(project)
    session.flush()
    session.add(Member(project_id=project.id, user_id=caller.user_id, role="owner"))
    _audit(session, caller, "project.create", f"{caller.handle}/{name}")
    session.flush()
    return describe(project, caller.handle, "owner", caller)


def rename(session: Session, caller: Caller, ref: str, display_name: str) -> dict:
    caller.require("manage")
    project, handle, role = resolve(session, caller, ref, role="owner", lock=True)
    if not display_name.strip():
        raise Invalid("the display name cannot be empty")
    project.display_name = display_name.strip()
    _audit(session, caller, "project.rename", f"{handle}/{project.name}", display_name=project.display_name)
    return describe(project, handle, role, caller)


def set_archived(session: Session, caller: Caller, ref: str, archived: bool) -> dict:
    """Archived projects are read-only and hidden from the default list. Reversible."""
    caller.require("context")
    project, handle, role = resolve(session, caller, ref, role="owner", lock=True)
    target = "archived" if archived else "active"
    if project.state != target:
        project.state, project.state_changed_at = target, now()
        _audit(session, caller, "project.archive" if archived else "project.unarchive", f"{handle}/{project.name}")
    return describe(project, handle, role, caller)


def delete_project(session: Session, caller: Caller, ref: str) -> dict:
    """Move a project to the trash; it is erased after TRASH_DAYS unless restored."""
    caller.require("manage")
    project, handle, role = resolve(session, caller, ref, role="owner", lock=True)
    project.state, project.state_changed_at = "deleted", now()
    project.purge_after = now() + timedelta(days=TRASH_DAYS)
    session.execute(delete(Binding).where(Binding.project_id == project.id))
    _audit(session, caller, "project.delete", f"{handle}/{project.name}")
    return describe(project, handle, role, caller)


def restore_project(session: Session, caller: Caller, ref: str) -> dict:
    caller.require("manage")
    project, handle, role = resolve(session, caller, ref, role="owner", states=("deleted",), lock=True)
    project.state, project.state_changed_at, project.purge_after = "active", now(), None
    _audit(session, caller, "project.restore", f"{handle}/{project.name}")
    return describe(project, handle, role, caller)


def purge_expired(session: Session) -> int:
    """Erase projects whose time in the trash is over, and expired invitations."""
    session.execute(delete(Invitation).where(Invitation.expires_at <= now()))
    gone = session.execute(select(Project.id, User.handle, Project.name).join(User, User.id == Project.owner_id)
                           .where(Project.state == "deleted", Project.purge_after <= now())).all()
    for project_id, handle, name in gone:
        session.execute(delete(Project).where(Project.id == project_id))
        _audit(session, None, "project.purge", f"{handle}/{name}")
    return len(gone)


# ------------------------------------------------------------------- sharing

def members(session: Session, caller: Caller, ref: str) -> list[dict]:
    caller.require("context")
    project, _, _ = resolve(session, caller, ref)
    rows = session.execute(select(User.handle, User.name, Member.role).join(Member, Member.user_id == User.id)
                           .where(Member.project_id == project.id)
                           .order_by(Member.role != "owner", User.handle))
    return [{"user": h, "name": n, "role": r} for h, n, r in rows]


def share(session: Session, caller: Caller, ref: str, handle: str, role: str) -> list[dict]:
    caller.require("manage")
    if role not in ("writer", "reader"):
        raise Invalid("role must be writer or reader")
    project, owner, _ = resolve(session, caller, ref, role="owner", lock=True)
    user = session.scalar(select(User).where(User.handle == handle))
    if user is None:
        raise NotFound(f"no user {handle!r} on this server")
    if user.id == project.owner_id:
        raise Invalid("the owner is always a member")
    session.execute(insert(Member).values(project_id=project.id, user_id=user.id, role=role)
                    .on_conflict_do_update(index_elements=["project_id", "user_id"], set_={"role": role}))
    _audit(session, caller, "project.share", f"{owner}/{project.name}", user=handle, role=role)
    return members(session, caller, ref)


def unshare(session: Session, caller: Caller, ref: str, handle: str) -> list[dict]:
    caller.require("manage")
    project, owner, _ = resolve(session, caller, ref, role="owner", lock=True)
    user = session.scalar(select(User).where(User.handle == handle))
    if user is None or user.id == project.owner_id:
        raise Invalid(f"{handle!r} is not a member you can remove")
    session.execute(delete(Member).where(Member.project_id == project.id, Member.user_id == user.id))
    session.execute(delete(Binding).where(Binding.project_id == project.id, Binding.user_id == user.id))
    _audit(session, caller, "project.unshare", f"{owner}/{project.name}", user=handle)
    return members(session, caller, ref)


def leave(session: Session, caller: Caller, ref: str) -> None:
    caller.require("context")
    project, owner, role = resolve(session, caller, ref)
    if role == "owner":
        raise Invalid("the owner cannot leave; delete the project instead")
    session.execute(delete(Member).where(Member.project_id == project.id, Member.user_id == caller.user_id))
    session.execute(delete(Binding).where(Binding.project_id == project.id, Binding.user_id == caller.user_id))
    _audit(session, caller, "project.leave", f"{owner}/{project.name}")


# --------------------------------------------------------------- invitations

def _invitation_dict(invitation: Invitation) -> dict:
    return {"id": str(invitation.id), "role": invitation.role, "created_at": invitation.created_at.isoformat(),
            "expires_at": invitation.expires_at.isoformat()}


def invitations(session: Session, caller: Caller, ref: str) -> list[dict]:
    """Invitations that can still be used. Their codes are not kept."""
    caller.require("manage")
    project, _, _ = resolve(session, caller, ref, role="owner")
    return [_invitation_dict(i) for i in session.scalars(
        select(Invitation).where(Invitation.project_id == project.id, Invitation.expires_at > now())
        .order_by(Invitation.created_at))]


def invite(session: Session, caller: Caller, ref: str, role: str) -> dict:
    """A code that lets one person join the project. It is only returned here."""
    caller.require("manage")
    if role not in ("writer", "reader"):
        raise Invalid("role must be writer or reader")
    project, owner, _ = resolve(session, caller, ref, role="owner", lock=True)
    if len(invitations(session, caller, ref)) >= MAX_INVITATIONS:
        raise Conflict(f"this project has {MAX_INVITATIONS} unused invitations; cancel one first")
    code = secrets.token_urlsafe(32)
    invitation = Invitation(project_id=project.id, code_hash=digest(code), role=role,
                            expires_at=now() + timedelta(days=INVITATION_DAYS))
    session.add(invitation)
    session.flush()
    _audit(session, caller, "project.invite", f"{owner}/{project.name}", invitation=str(invitation.id), role=role)
    return {**_invitation_dict(invitation), "code": code}


def cancel_invitation(session: Session, caller: Caller, ref: str, invitation_id: UUID) -> None:
    caller.require("manage")
    project, owner, _ = resolve(session, caller, ref, role="owner")
    invitation = session.scalar(select(Invitation).where(Invitation.id == invitation_id,
                                                         Invitation.project_id == project.id).with_for_update())
    if invitation is None:
        raise NotFound("no such invitation; it may have been used")
    session.delete(invitation)
    _audit(session, caller, "project.invite.cancel", f"{owner}/{project.name}", invitation=str(invitation_id))


def _invited(session: Session, caller: Caller, code: str, *, lock: bool = False):
    """What a code leads to. Every code that does not work gets the same answer."""
    caller.require("manage")
    query = (select(Invitation, Project, User)
             .join(Project, Project.id == Invitation.project_id).join(User, User.id == Project.owner_id)
             .where(Invitation.code_hash == digest(code), Invitation.expires_at > now(), Project.state != "deleted"))
    if lock:  # of two people using the same code at once, the second finds it gone
        query = query.with_for_update(of=Invitation)
    row = session.execute(query).one_or_none()
    if row is None:
        raise NotFound("this invitation no longer works; ask for a new one")
    invitation, project, owner = row
    role = session.scalar(select(Member.role).where(Member.project_id == project.id, Member.user_id == caller.user_id))
    return invitation, project, owner, role


def preview_invitation(session: Session, caller: Caller, code: str) -> dict:
    """What the caller is invited to; ``member`` is their role if they already are one."""
    invitation, project, owner, role = _invited(session, caller, code)
    return {"project": f"{owner.handle}/{project.name}", "display_name": project.display_name,
            "owner": owner.handle, "owner_name": owner.name, "role": invitation.role,
            "expires_at": invitation.expires_at.isoformat(), "member": role}


def accept_invitation(session: Session, caller: Caller, code: str) -> dict:
    """Join the project. For a member this changes nothing and the code stays usable."""
    invitation, project, owner, role = _invited(session, caller, code, lock=True)
    if role is None:
        role = invitation.role
        session.add(Member(project_id=project.id, user_id=caller.user_id, role=role))
        session.delete(invitation)
        _audit(session, caller, "project.join", f"{owner.handle}/{project.name}", invitation=str(invitation.id),
               role=role)
        session.flush()
    return describe(project, owner.handle, role, caller)


# ------------------------------------------------------------------- context

def _flatten(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(_flatten(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return "\n".join(_flatten(v) for v in value)
    return "" if value is None else str(value)


def _text(payload: dict) -> str:
    """What is searched: everything but the links to other entries."""
    return _flatten({k: v for k, v in payload.items() if k != "replaces"})


def event_dict(event: Event) -> dict:
    return {"id": str(event.id), "kind": event.kind, "payload": event.payload, "author": event.author_name,
            "agent": event.agent, "created_at": event.created_at.isoformat(), "imported": event.imported}


def _write(session: Session, caller: Caller, project: Project, owner: str, kind: str, payload: dict, *,
           agent=None, session_id=None, workspace=None, idempotency_key=None) -> dict:
    full_name = f"{owner}/{project.name}"  # in the answer, so that a wrong project is noticed
    if project.state != "active":
        raise Forbidden(f"project {project.name!r} is archived and read-only; unarchive it to write")
    if len(json.dumps(payload, ensure_ascii=False).encode()) > MAX_PAYLOAD_BYTES:
        raise Invalid(f"an entry can be at most {MAX_PAYLOAD_BYTES // 1024} KiB")
    if idempotency_key:
        existing = session.scalar(select(Event).where(Event.project_id == project.id,
                                                      Event.idempotency_key == idempotency_key))
        if existing is not None:
            return {"project": full_name, **event_dict(existing), "duplicate": True}
    event = Event(project_id=project.id, kind=kind, payload=payload, text=_text(payload),
                  search=ranking.vector(_text(payload)),
                  author_id=caller.user_id, author_name=caller.name, token_id=caller.token_id,
                  agent=agent, session_id=session_id, workspace=workspace,
                  idempotency_key=idempotency_key or None)
    session.add(event)
    session.flush()
    _check_storage(session, project.owner_id)
    session.refresh(event)
    return {"project": full_name, **event_dict(event)}


def record(session: Session, caller: Caller, ref: str, kind: str, text: str, *, details: dict | None = None,
           replaces: Iterable[str] | None = None, **origin) -> dict:
    """Write an entry. A decision's answer names older decisions like it, for the writer to
    say whether it replaces them (``replaces``, now or later with ``replace``)."""
    caller.require("context")
    if kind not in RECORD_KINDS:
        raise Invalid(f"kind must be one of {', '.join(RECORD_KINDS)}")
    if not (text or "").strip():
        raise Invalid("text cannot be empty")
    if details is not None and not isinstance(details, dict):
        raise Invalid("details must be an object")
    project, owner, _ = resolve(session, caller, ref, role="writer")
    older = _replaceable(session, project, replaces or ())
    similar = kind == "decision" and [short(e) for e in ranking.alike(
        session, project.id, text, Event.kind == "decision", *_current(session, project.id, older))]
    written = _write(session, caller, project, owner, kind,
                     {"text": text.strip(), **({"details": details} if details else {}),
                      **({"replaces": older} if older else {})}, **origin)
    return {**written, **({"similar_decisions": similar} if similar and not written.get("duplicate") else {})}


def _entry(session: Session, project: Project, entry: str) -> Event | None:
    try:
        event = session.get(Event, UUID(str(entry)))
    except ValueError:
        return None
    return event if event is not None and event.project_id == project.id else None


def _replaceable(session: Session, project: Project, ids: Iterable[str], by: Event | None = None) -> list[str]:
    """Check the entries that ``by``, or a new entry, replaces."""
    found = []
    for given in ids:
        event = _entry(session, project, given)
        if event is None:
            raise NotFound(f"no entry {given} in this project")
        if event.kind == "handoff":
            raise Invalid("a handoff is not replaced; the latest one counts")
        if by is not None and event.seq >= by.seq:
            raise Invalid("an entry can only replace older ones")
        found.append(str(event.id))
    return list(dict.fromkeys(found))


def _replaced(session: Session, project_id: UUID) -> dict[str, str]:
    """Entries that no longer count, each with the entry that replaced it."""
    rows = session.execute(select(Event.id, Event.payload["replaces"]).where(
        Event.project_id == project_id, Event.payload.has_key("replaces")).order_by(Event.seq))
    return {old: str(new) for new, ids in rows if isinstance(ids, list) for old in ids if isinstance(old, str)}


def _current(session: Session, project_id: UUID, also: Iterable[str] = ()) -> list:
    """The condition that leaves out entries that no longer count."""
    gone = {*_replaced(session, project_id), *also}
    return [Event.id.not_in([UUID(old) for old in gone])] if gone else []


def replace(session: Session, caller: Caller, ref: str, entry: str, replaces: Iterable[str]) -> dict:
    """Say which older entries an entry replaces. They stay in the timeline, but no longer
    come up in the project's context or in searches. The list is set as given; [] undoes it."""
    caller.require("context")
    project, owner, _ = resolve(session, caller, ref, role="writer")
    if project.state != "active":
        raise Forbidden(f"project {project.name!r} is archived and read-only; unarchive it to write")
    event = _entry(session, project, entry)
    if event is None:
        raise NotFound(f"no entry {entry} in this project")
    older = _replaceable(session, project, replaces, event)
    payload = {k: v for k, v in event.payload.items() if k != "replaces"}
    event.payload = {**payload, "replaces": older} if older else payload
    _audit(session, caller, "entry.replace", f"{owner}/{project.name}", entry=str(event.id), replaces=older)
    session.flush()
    return {"project": f"{owner}/{project.name}", **event_dict(event)}


def handoff(session: Session, caller: Caller, ref: str, summary: str, next_action: str, *,
            completed: Iterable[str] = (), current: Iterable[str] = (), blockers: Iterable[str] = (),
            **origin) -> dict:
    caller.require("context")
    if not (summary or "").strip() or not (next_action or "").strip():
        raise Invalid("a handoff needs a summary and a next action")
    lists = {"completed": list(completed or ()), "current": list(current or ()), "blockers": list(blockers or ())}
    if any(not isinstance(item, str) for items in lists.values() for item in items):
        raise Invalid("completed, current and blockers are lists of text")
    project, owner, _ = resolve(session, caller, ref, role="writer")
    return _write(session, caller, project, owner, "handoff",
                  {"summary": summary.strip(), "next_action": next_action.strip(), **lists}, **origin)


def _kinds(kinds: Iterable[str]) -> list[str]:
    bad = set(kinds) - set(KINDS)
    if bad:
        raise Invalid(f"unknown kind: {', '.join(sorted(bad))}")
    return list(kinds)


def events(session: Session, caller: Caller, ref: str, *, limit: int = 20, before: int | None = None,
           kinds: Iterable[str] | None = None) -> dict:
    """The timeline, newest first. ``next`` continues it."""
    caller.require("context")
    if not 1 <= limit <= 200:
        raise Invalid("limit must be between 1 and 200")
    project, _, _ = resolve(session, caller, ref)
    query = select(Event).where(Event.project_id == project.id).order_by(Event.seq.desc()).limit(limit + 1)
    if before is not None:
        query = query.where(Event.seq < before)
    if kinds:
        query = query.where(Event.kind.in_(_kinds(kinds)))
    rows = list(session.scalars(query))
    more = len(rows) > limit
    rows = rows[:limit]
    return {"events": _marked(session, project, rows), "next": rows[-1].seq if more else None}


def _marked(session: Session, project: Project, rows: Iterable[Event]) -> list[dict]:
    """Whole entries, the replaced ones with what replaced them."""
    gone = _replaced(session, project.id)
    return [{**event_dict(e), **({"replaced_by": gone[str(e.id)]} if str(e.id) in gone else {})} for e in rows]


def search(session: Session, caller: Caller, ref: str, query: str, *, limit: int = 20,
           kinds: Iterable[str] | None = None, since: str | None = None, replaced: bool = False) -> list[dict]:
    """Entries that have any of the words, the most relevant first; without replaced ones,
    unless asked for. An entry's id finds that entry."""
    caller.require("context")
    query = (query or "").strip()
    if not query:
        raise Invalid("search needs some words")
    project, _, _ = resolve(session, caller, ref)
    if (event := _entry(session, project, query)) is not None:
        return _marked(session, project, [event])
    conditions = [] if replaced else _current(session, project.id)
    if kinds:
        conditions.append(Event.kind.in_(_kinds(kinds)))
    if since:
        try:
            start = datetime.fromisoformat(since)
        except ValueError:
            raise Invalid("since must be a date, such as 2026-12-01") from None
        conditions.append(Event.created_at >= (start if start.tzinfo else start.replace(tzinfo=timezone.utc)))
    return _marked(session, project, ranking.rank(session, project.id, query, *conditions,
                                                  limit=max(1, min(limit, 50))))


def context(session: Session, caller: Caller, project: Project, handle: str, role: str) -> dict:
    """What an agent needs to pick up a project: the latest handoff, what happened since, and
    the decisions and questions that still count."""
    entries = select(Event).where(Event.project_id == project.id).order_by(Event.seq.desc())
    current = entries.where(*_current(session, project.id))
    latest = session.scalar(entries.where(Event.kind == "handoff").limit(1))
    since = current.where(Event.kind != "handoff")
    if latest is not None:
        since = since.where(Event.seq > latest.seq)
    total = session.scalar(select(func.count()).select_from(Event).where(Event.project_id == project.id))

    def newest(query, limit):
        return [event_dict(e) for e in session.scalars(query.limit(limit))]
    return {**describe(project, handle, role, caller), "events": total,
            "latest_handoff": event_dict(latest) if latest else None,
            "since_handoff": newest(since, 30)[::-1],
            "recent_decisions": newest(current.where(Event.kind == "decision"), 10),
            "open_questions": newest(current.where(Event.kind == "question"), 5)}


# Agents pay for everything they read, so over MCP they get the start of an entry and
# fetch the whole one by its id. People and scripts (/v1) get whole entries.

SHORT = 200  # characters of an entry in a project's context
WHOLE = 600  # an entry found by a search is not shortened up to this
MAX_CONTEXT = 10_000  # characters, all together; what Claude Code accepts from a start hook
MAX_HANDOFF = 4_800


def _cut(text: str, size: int) -> str:
    return text if len(text) <= size else text[:size - 1].rstrip() + "…"


def short(event: dict | Event, size: int = SHORT) -> dict:
    """The start of an entry, and its id to get the rest."""
    e = event if isinstance(event, dict) else event_dict(event)
    payload = e["payload"]
    text = _text(payload)
    main = payload.get("text") if e["kind"] != "handoff" else payload.get("summary")
    return {"id": e["id"], "kind": e["kind"], "text": _cut(text if len(text) <= size else str(main or text), size),
            "by": e["agent"] or e["author"], "at": e["created_at"][:16],
            **({"shortened": True} if len(text) > size else {}),
            **({"replaced_by": e["replaced_by"]} if "replaced_by" in e else {})}


def found(entries: list[dict], query: str) -> list[dict]:
    """Search results for an agent: long entries as their start and the part that matches."""
    if len(entries) == 1 and entries[0]["id"] == query.strip().lower():
        return entries
    results = []
    for e in entries:
        result = short(e, WHOLE)
        if "shortened" in result:
            result["text"] = _cut(result["text"], SHORT)
            result["match"] = ranking.excerpt(_text(e["payload"]), query)
        results.append(result)
    return results


def _short_handoff(event: dict) -> dict:
    """A handoff within MAX_HANDOFF: what comes next first, what was done last."""
    left, payload, whole = MAX_HANDOFF, {}, True
    for key in ("next_action", "summary", "blockers", "current", "completed"):
        value = event["payload"].get(key)
        kept = []
        for item in value if isinstance(value, list) else [value or ""]:
            cut = _cut(item, max(left, 0)) if left > 1 else ""
            whole = whole and cut == item
            left -= len(cut)
            if cut:
                kept.append(cut)
        payload[key] = kept if isinstance(value, list) else "".join(kept)
    return {**event, "payload": payload, **({} if whole else {"shortened": True})}


def brief(project: dict) -> dict:
    """A project's context for an agent, within MAX_CONTEXT."""
    if "latest_handoff" not in project:  # nothing selected
        return project
    since = [short(e) for e in reversed(project["since_handoff"])]
    seen = {e["id"] for e in since}
    lists = {"since_handoff": since,
             "recent_decisions": [short(e) for e in project["recent_decisions"] if e["id"] not in seen],
             "open_questions": [short(e) for e in project["open_questions"] if e["id"] not in seen]}
    handoff = project["latest_handoff"]
    result = {**project, **lists, "latest_handoff": handoff and _short_handoff(handoff)}
    left_out = 0
    while len(json.dumps(result, ensure_ascii=False)) > MAX_CONTEXT and any(lists.values()):
        max(lists.values(), key=len).pop()  # the oldest of the longest list
        left_out += 1
    since.reverse()
    if left_out:
        result["left_out"] = f"{left_out} more entries; find them with context_search"
    return result


def status(session: Session, caller: Caller, ref: str) -> dict:
    caller.require("context")
    project, handle, role = resolve(session, caller, ref)
    return context(session, caller, project, handle, role)


# ---------------------------------------------------------------- workspaces
# A workspace is where an agent or the terminal works: the folder's absolute path,
# or, for an agent without one (a web or phone app), its connection. Every agent and
# terminal of the same person in the same folder works on the same project. A
# connection has many conversations, which may work on different projects, and does
# not say which one is asking. So its choice is only where a new conversation starts:
# reading and writing there takes the project itself. AGENT:ID, one conversation, is
# what agents were told to send before 0.20.2.

WORKSPACE = re.compile(r"(/|[A-Za-z]:[\\/]|\\\\)|[A-Za-z][\w.-]*:\S+$")


def workspace_key(caller: Caller, workspace: str | None) -> str:
    """The folder, or this connection when there is none."""
    workspace = (workspace or "").strip()
    return workspace or f"connection:{caller.token_id}"


def use(session: Session, caller: Caller, workspace: str | None, ref: str, *, session_id: str | None = None) -> dict:
    """Select the project a workspace works on, and return its context."""
    caller.require("context")
    workspace = workspace_key(caller, workspace)
    if not WORKSPACE.match(workspace):
        raise Invalid("workspace must be the absolute path of the folder you work in, not a project name; "
                      "leave it out only if you have no folder")
    project, handle, role = resolve(session, caller, ref)
    session.execute(insert(Binding).values(user_id=caller.user_id, workspace=workspace,
                                           project_id=project.id, session_id=session_id)
                    .on_conflict_do_update(index_elements=["user_id", "workspace"],
                                           set_={"project_id": project.id, "session_id": session_id,
                                                 "updated_at": func.now()}))
    return {**context(session, caller, project, handle, role), **_for_conversation(workspace, handle, project.name)}


def _for_conversation(workspace: str, handle: str, name: str) -> dict:
    """What an agent without a folder must do to stay on this project."""
    if not workspace.startswith("connection:"):
        return {}
    return {"note": f'In this conversation, pass project="{handle}/{name}" in every later call. '
                    "Other conversations may work on other projects."}


def bound(session: Session, caller: Caller, workspace: str | None) -> str | None:
    """The full name of the workspace's project, or None."""
    caller.require("context")
    row = session.execute(select(Project, User.handle).join(Binding, Binding.project_id == Project.id)
                          .join(User, User.id == Project.owner_id)
                          .where(Binding.user_id == caller.user_id, Binding.workspace == workspace_key(caller, workspace))
                          ).one_or_none()
    return f"{row[1]}/{row[0].name}" if row else None


def workspace_status(session: Session, caller: Caller, workspace: str | None) -> dict:
    full = bound(session, caller, workspace)
    if full is None:
        where = "in this folder" if (workspace or "").strip() else "for this connection"
        return {"bound": False, "message": f"No project is selected {where}. "
                "List them with project_list and select one with project_use."}
    try:
        return {"bound": True, **status(session, caller, full),
                **_for_conversation(workspace_key(caller, workspace), *full.split("/", 1))}
    except (NotFound, Forbidden):
        return {"bound": False, "message": f"The project selected earlier ({full}) is no longer available to you."}


def project_for(session: Session, caller: Caller, workspace: str | None, ref: str | None) -> str:
    """An explicit project wins; otherwise the workspace's project."""
    if ref:
        return ref
    if not (workspace or "").strip():
        raise Invalid("say which project: pass project, the one this conversation works on (project_status "
                      "tells you if it has none yet); if you work in a folder of the user's, pass its "
                      "absolute path as workspace instead")
    full = bound(session, caller, workspace)
    if full is None:
        raise Invalid("no project selected in this folder; select one with project_use")
    return full


# -------------------------------------------------------------------- tokens

def list_tokens(session: Session, caller: Caller) -> list[dict]:
    caller.require("manage")
    rows = session.scalars(select(Token).where(Token.user_id == caller.user_id).order_by(Token.created_at))
    return [token_dict(t) for t in rows]


def token_dict(token: Token) -> dict:
    return {"id": str(token.id), "name": token.name, "scope": token.scope,
            "projects": [str(p) for p in token.project_ids] if token.project_ids is not None else None,
            "created_at": token.created_at.isoformat() if token.created_at else None,
            "expires_at": token.expires_at.isoformat() if token.expires_at else None,
            "revoked_at": token.revoked_at.isoformat() if token.revoked_at else None,
            "last_used_at": token.last_used_at.isoformat() if token.last_used_at else None}


def create_token(session: Session, caller: Caller, name: str, scope: str = "context", *,
                 projects: Iterable[str] | None = None, expires_days: int | None = None) -> dict:
    caller.require("manage")
    if scope not in ("context", "manage"):
        raise Invalid("scope must be context or manage")
    project_ids = None
    if projects is not None:
        project_ids = [resolve(session, caller, ref)[0].id for ref in projects]
    if expires_days is not None and expires_days < 1:
        raise Invalid("expiry must be at least one day")
    user = session.get(User, caller.user_id)
    token, secret = issue(session, user, name, scope, project_ids=project_ids,
                          expires_at=now() + timedelta(days=expires_days) if expires_days else None)
    _audit(session, caller, "token.create", str(token.id), name=token.name, scope=scope)
    return {**token_dict(token), "token": secret}


def _own_token(session: Session, caller: Caller, token_id: str) -> Token:
    try:
        token = session.get(Token, UUID(token_id))
    except ValueError:
        token = None
    if token is None or token.user_id != caller.user_id:
        raise NotFound("no such token")
    return token


def rename_token(session: Session, caller: Caller, token_id: str, name: str) -> dict:
    """Give a token a name that says which agent and computer it is."""
    caller.require("manage")
    name = " ".join(name.split())
    if not 1 <= len(name) <= 100:
        raise Invalid("a token name is 1 to 100 characters")
    token = _own_token(session, caller, token_id)
    token.name = name
    _audit(session, caller, "token.rename", str(token.id), name=name)
    return token_dict(token)


def revoke_token(session: Session, caller: Caller, token_id: str) -> dict:
    """Revoke one of your tokens. Any token may revoke itself (signing out)."""
    if token_id != str(caller.token_id):
        caller.require("manage")
    token = _own_token(session, caller, token_id)
    if token.revoked_at is None:
        token.revoked_at = now()
        _audit(session, caller, "token.revoke", str(token.id))
    return token_dict(token)


# ------------------------------------------------------------------- account

def me(session: Session, caller: Caller) -> dict:
    return {"user": caller.handle, "name": caller.name, "scope": caller.scope, "admin": caller.is_admin,
            "token_id": str(caller.token_id) if caller.token_id else None}


def delete_account(session: Session, caller: Caller, confirm: str) -> dict:
    """Erase the account: its projects (with all their entries), tokens and memberships.

    Entries it wrote in other people's projects stay, under its name."""
    caller.require("manage")
    if confirm != caller.handle:
        raise Invalid(f"to delete the account, confirm with its user name: {caller.handle}")
    return _delete_user(session, caller, caller.user_id)


def _delete_user(session: Session, caller: Caller | None, user_id: UUID) -> dict:
    user = session.get(User, user_id)
    if user is None:
        raise NotFound("no such user")
    owned = session.scalar(select(func.count()).select_from(Project).where(Project.owner_id == user_id))
    handle = user.handle
    _audit(session, caller, "user.delete", handle, projects=owned)
    session.delete(user)
    session.flush()
    return {"deleted": handle, "projects_erased": owned}


# --------------------------------------------------------------------- admin

def set_suspended(session: Session, user: User, suspended: bool) -> dict:
    """Stop or let an account be used again. Its data and tokens stay."""
    if suspended != (user.suspended_at is not None):
        user.suspended_at = now() if suspended else None
        _audit(session, None, "user.suspend" if suspended else "user.resume", user.handle)
        session.flush()
    return user_dict(user)


def find_users(session: Session, caller: Caller, *, subject: str | None = None, handle: str | None = None) -> list[dict]:
    caller.require("admin")
    query = select(User).order_by(User.created_at)
    if subject:
        query = query.where(User.subject == subject)
    if handle:
        query = query.where(User.handle == handle)
    return [user_dict(u) for u in session.scalars(query)]


def user_dict(user: User) -> dict:
    return {"id": str(user.id), "user": user.handle, "name": user.name, "email": user.email,
            "subject": user.subject, "admin": user.is_admin, "suspended": user.suspended_at is not None,
            "created_at": user.created_at.isoformat() if user.created_at else None}


def _free_handle(session: Session, wanted: str) -> str:
    base = re.sub(r"[^a-z0-9-]+", "-", wanted.lower()).strip("-")[:32] or "user"
    if not base[0].isalnum():
        base = "u" + base
    handle, n = base, 1
    while session.scalar(select(User.id).where(User.handle == handle)) is not None:
        n += 1
        handle = f"{base}-{n}"
    return handle


def create_user(session: Session, caller: Caller | None, name: str, *, handle: str | None = None,
                email: str | None = None, subject: str | None = None, admin: bool = False) -> dict:
    """Create a user, or return the existing one with the same login subject."""
    if caller is not None:
        caller.require("admin")
    if subject:
        existing = session.scalar(select(User).where(User.subject == subject))
        if existing is not None:
            return user_dict(existing)
    if not (name or "").strip():
        raise Invalid("a user needs a name")
    if handle:
        if not HANDLE.fullmatch(handle):
            raise Invalid("a user name is 1-39 lower-case letters, digits or '-'")
        if session.scalar(select(User.id).where(User.handle == handle)) is not None:
            raise Conflict(f"user name {handle!r} is taken")
    else:
        handle = _free_handle(session, (email or "").split("@")[0] or name)
    user = User(handle=handle, name=name.strip(), email=email or None, subject=subject or None, is_admin=admin)
    session.add(user)
    session.flush()
    _audit(session, caller, "user.create", handle)
    return user_dict(user)


def admin_issue(session: Session, caller: Caller | None, user_id: str, name: str, scope: str, *,
                expires_seconds: int | None = None) -> dict:
    if caller is not None:
        caller.require("admin")
    user = session.get(User, UUID(user_id))
    if user is None:
        raise NotFound("no such user")
    token, secret = issue(session, user, name, scope,
                          expires_at=now() + timedelta(seconds=expires_seconds) if expires_seconds else None)
    _audit(session, caller, "token.create", str(token.id), user=user.handle, scope=scope)
    return {**token_dict(token), "token": secret}


def admin_delete_user(session: Session, caller: Caller, user_id: str) -> dict:
    caller.require("admin")
    return _delete_user(session, caller, UUID(user_id))


# ---------------------------------------------------------- export / import

def export(session: Session, caller: Caller, ref: str) -> Iterator[str]:
    """One JSON object per line: the project, then every entry oldest first."""
    caller.require("context")
    project, handle, _ = resolve(session, caller, ref)
    yield json.dumps({"format": EXPORT_FORMAT, "project": {
        "name": project.name, "display_name": project.display_name, "owner": handle, "state": project.state,
        "created_at": project.created_at.isoformat()}}, ensure_ascii=False) + "\n"
    last = -1
    while True:
        batch = list(session.scalars(select(Event).where(Event.project_id == project.id, Event.seq > last)
                                     .order_by(Event.seq).limit(500)))
        if not batch:
            return
        for e in batch:
            yield json.dumps({"id": str(e.id), "kind": e.kind, "payload": e.payload, "author": e.author_name,
                              "agent": e.agent, "session_id": e.session_id, "idempotency_key": e.idempotency_key,
                              "created_at": e.created_at.isoformat()}, ensure_ascii=False) + "\n"
        last = batch[-1].seq


def import_project(session: Session, caller: Caller, lines: Iterable[str], *, name: str | None = None) -> dict:
    """Create a new project from an export. Entries keep their author names and times."""
    caller.require("manage")
    lines = iter(lines)
    try:
        header = json.loads(next(lines))
    except (StopIteration, ValueError):
        raise Invalid("not a Contitext export: the first line must be the project") from None
    if not isinstance(header, dict) or header.get("format") != EXPORT_FORMAT:
        raise Invalid(f"not a {EXPORT_FORMAT} export")
    meta = header.get("project") or {}
    created = create_project(session, caller, name or meta.get("name", ""), meta.get("display_name"))
    project, _, _ = resolve(session, caller, created["project"])
    try:
        project.created_at = datetime.fromisoformat(meta["created_at"])
    except (KeyError, TypeError, ValueError):
        pass
    count, ids = 0, {}
    for number, line in enumerate(lines, start=2):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            kind, payload = item["kind"], item["payload"]
            created_at = datetime.fromisoformat(item["created_at"])
        except (ValueError, KeyError, TypeError):
            raise Invalid(f"line {number} is not an entry") from None
        if kind not in KINDS or not isinstance(payload, dict) or created_at.tzinfo is None:
            raise Invalid(f"line {number} is not an entry")
        event_id = item.get("id")
        try:
            event_id = UUID(event_id) if event_id else uuid4()
        except ValueError:
            event_id = uuid4()
        if session.get(Event, event_id) is not None:
            event_id = uuid4()
        ids[str(item.get("id"))] = str(event_id)
        if isinstance(payload.get("replaces"), list):  # links follow entries that got a new id
            payload["replaces"] = [ids[old] for old in payload["replaces"] if isinstance(old, str) and old in ids]
        session.add(Event(id=event_id, project_id=project.id, kind=kind, payload=payload, text=_text(payload),
                          search=ranking.vector(_text(payload)),
                          author_id=None, author_name=str(item.get("author") or "unknown"),
                          agent=item.get("agent"), session_id=item.get("session_id"),
                          idempotency_key=item.get("idempotency_key"), imported=True, created_at=created_at))
        count += 1
        if count % 500 == 0:
            session.flush()
    if meta.get("state") == "archived":
        project.state, project.state_changed_at = "archived", now()
    _audit(session, caller, "project.import", created["full_name"], events=count)
    session.flush()
    _check_storage(session, project.owner_id)
    return {**created, "state": project.state, "imported_events": count}
