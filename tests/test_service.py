import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from contitext import service
from contitext.auth import authenticate
from contitext.db import transaction
from contitext.errors import Conflict, Forbidden, Invalid, NotFound, Unauthorized
from contitext.models import AuditEntry, Event, Invitation, Project, User


def do(factory, fn, *args, **kwargs):
    with transaction(factory) as session:
        return fn(session, *args, **kwargs)


def test_create_list_and_short_names(factory, people):
    people.add("ann"), people.add("bob")
    ann, bob = people.caller("ann"), people.caller("bob")
    created = do(factory, service.create_project, ann, "contitext", "Contitext")
    assert created["project"] == "contitext" and created["full_name"] == "ann/contitext"
    with pytest.raises(Conflict):
        do(factory, service.create_project, ann, "contitext")
    do(factory, service.create_project, bob, "contitext")
    do(factory, service.share, ann, "contitext", "bob", "writer")
    # bob's own project wins for the short name; ann's is ann/contitext to him.
    assert do(factory, service.status, bob, "contitext")["full_name"] == "bob/contitext"
    assert do(factory, service.status, bob, "ann/contitext")["project"] == "ann/contitext"
    assert [p["project"] for p in do(factory, service.list_projects, bob)] == ["contitext", "ann/contitext"]


def test_ambiguous_short_name_lists_choices(factory, people):
    for h in ("ann", "bob", "cat"):
        people.add(h)
    ann, bob, cat = (people.caller(h) for h in ("ann", "bob", "cat"))
    for owner in (ann, bob):
        do(factory, service.create_project, owner, "site")
        do(factory, service.share, owner, "site", "cat", "reader")
    with pytest.raises(Conflict) as error:
        do(factory, service.status, cat, "site")
    assert error.value.details["choices"] == ["ann/site", "bob/site"]


def test_roles_and_scopes(factory, people):
    people.add("ann"), people.add("bob")
    ann = people.caller("ann")
    do(factory, service.create_project, ann, "p")
    do(factory, service.share, ann, "p", "bob", "reader")
    bob = people.caller("bob", "context")
    assert do(factory, service.status, bob, "ann/p")["role"] == "reader"
    with pytest.raises(Forbidden):
        do(factory, service.record, bob, "ann/p", "note", "hi")
    with pytest.raises(Forbidden):  # context tokens cannot delete or share
        do(factory, service.delete_project, people.caller("ann", "context"), "p")
    with pytest.raises(Forbidden):
        do(factory, service.share, people.caller("ann", "context"), "p", "bob", "writer")
    do(factory, service.unshare, ann, "p", "bob")
    with pytest.raises(NotFound):
        do(factory, service.status, bob, "ann/p")


def test_record_handoff_status_search_events(factory, people):
    people.add("ann")
    ann = people.caller("ann", "context")
    do(factory, service.create_project, ann, "p")
    do(factory, service.record, ann, "p", "decision", "Use PostgreSQL 18")
    do(factory, service.handoff, ann, "p", "Schema done", "Write the API", completed=["schema"], blockers=[])
    do(factory, service.record, ann, "p", "question", "Which port?")
    again = do(factory, service.record, ann, "p", "note", "once", idempotency_key="k1")
    assert do(factory, service.record, ann, "p", "note", "once", idempotency_key="k1")["id"] == again["id"]
    status = do(factory, service.status, ann, "p")
    assert status["latest_handoff"]["payload"]["next_action"] == "Write the API"
    assert [e["payload"]["text"] for e in status["since_handoff"]] == ["Which port?", "once"]
    assert status["recent_decisions"][0]["payload"]["text"] == "Use PostgreSQL 18"
    assert status["events"] == 4
    assert [e["kind"] for e in do(factory, service.search, ann, "p", "postgresql 18")] == ["decision"]
    page = do(factory, service.events, ann, "p", limit=3)
    assert len(page["events"]) == 3 and page["next"]
    assert len(do(factory, service.events, ann, "p", limit=3, before=page["next"])["events"]) == 1
    with pytest.raises(Invalid):
        do(factory, service.record, ann, "p", "handoff", "use context_handoff")


def test_workspace_binding(factory, people):
    people.add("ann")
    ann = people.caller("ann", "context")
    assert do(factory, service.workspace_status, ann, "/home/ann/w1")["bound"] is False
    do(factory, service.create_project, ann, "p")
    do(factory, service.use, ann, "/home/ann/w1", "p")
    assert do(factory, service.workspace_status, ann, "/home/ann/w1")["full_name"] == "ann/p"
    assert do(factory, service.project_for, ann, "/home/ann/w1", None) == "ann/p"
    with pytest.raises(Invalid):
        do(factory, service.project_for, ann, "/home/ann/w2", None)
    # A project name is not a folder; Windows paths and conversation ids are fine.
    for wrong in ("p", "~/site"):
        with pytest.raises(Invalid):
            do(factory, service.use, ann, wrong, "p")
    for right in ("C:\\work\\site", "codex:7f3a9c2e"):
        do(factory, service.use, ann, right, "p")


def test_project_per_connection_without_a_folder(factory, people):
    people.add("ann")
    chat, other = people.caller("ann", "context"), people.caller("ann", "manage")
    for name in ("p", "q"):
        do(factory, service.create_project, chat, name)
    do(factory, service.use, chat, None, "p")
    do(factory, service.use, chat, "/home/ann/w1", "q")
    # A new conversation of this connection, and only of this one; folders keep their own.
    for blank in (None, "", "  "):
        assert do(factory, service.workspace_status, chat, blank)["full_name"] == "ann/p"
    assert do(factory, service.project_for, chat, "/home/ann/w1", None) == "ann/q"
    assert do(factory, service.workspace_status, other, None)["bound"] is False
    do(factory, service.use, chat, None, "q")
    assert do(factory, service.workspace_status, chat, None)["full_name"] == "ann/q"
    # Reading and writing take the project itself: other conversations may use another.
    for blank in (None, "", "  "):
        with pytest.raises(Invalid, match="say which project"):
            do(factory, service.project_for, chat, blank, None)
    assert do(factory, service.project_for, chat, None, "p") == "p"


def test_archive_trash_restore_purge(factory, people):
    people.add("ann")
    ann = people.caller("ann")
    do(factory, service.create_project, ann, "p")
    do(factory, service.use, ann, "claude:c1", "p")
    do(factory, service.set_archived, ann, "p", True)
    with pytest.raises(Forbidden):
        do(factory, service.record, ann, "p", "note", "x")
    assert do(factory, service.list_projects, ann) == []
    assert len(do(factory, service.list_projects, ann, archived=True)) == 1
    do(factory, service.set_archived, ann, "p", False)
    deleted = do(factory, service.delete_project, ann, "p")
    assert deleted["state"] == "deleted" and deleted["purge_after"]
    assert do(factory, service.workspace_status, ann, "claude:c1")["bound"] is False
    with pytest.raises(NotFound):
        do(factory, service.status, ann, "p")
    assert [p["project"] for p in do(factory, service.list_projects, ann, trash=True)] == ["p"]
    do(factory, service.restore_project, ann, "p")
    do(factory, service.delete_project, ann, "p")
    with transaction(factory) as session:
        session.execute(update(Project).values(purge_after=service.now() - timedelta(seconds=1)))
    assert do(factory, service.purge_expired) == 1
    assert do(factory, service.list_projects, ann, trash=True) == []


def test_tokens_limited_to_projects_and_revocation(factory, people):
    from contitext.auth import authenticate
    people.add("ann")
    ann = people.caller("ann")
    do(factory, service.create_project, ann, "a")
    do(factory, service.create_project, ann, "b")
    token = do(factory, service.create_token, ann, "laptop", "context", projects=["a"])
    limited = do(factory, authenticate, token["token"])
    assert [p["project"] for p in do(factory, service.list_projects, limited)] == ["a"]
    with pytest.raises(NotFound):
        do(factory, service.status, limited, "b")
    with pytest.raises(Forbidden):
        do(factory, service.create_project, limited, "c")
    assert do(factory, service.rename_token, ann, token["id"], " Codex  on hub-1 ")["name"] == "Codex on hub-1"
    with pytest.raises(Invalid):
        do(factory, service.rename_token, ann, token["id"], "  ")
    with pytest.raises(NotFound):
        do(factory, service.rename_token, people.caller(people.add("bob")), token["id"], "x")
    do(factory, service.revoke_token, ann, token["id"])
    with pytest.raises(Unauthorized):
        do(factory, authenticate, token["token"])


def test_export_import_roundtrip(factory, people):
    people.add("ann"), people.add("bob")
    ann = people.caller("ann")
    do(factory, service.create_project, ann, "p", "P")
    do(factory, service.record, ann, "p", "note", "first")
    do(factory, service.handoff, ann, "p", "s", "n")
    lines = do(factory, lambda s, c, r: list(service.export(s, c, r)), ann, "p")
    bob = people.caller("bob")
    result = do(factory, service.import_project, bob, lines)
    assert result["full_name"] == "bob/p" and result["imported_events"] == 2
    original = json.loads(lines[0])["project"]["created_at"]
    mine = {p["project"]: p for p in do(factory, service.list_projects, bob)}
    assert mine["p"]["created_at"] == original
    status = do(factory, service.status, bob, "p")
    assert status["latest_handoff"]["author"] == "Ann" and status["latest_handoff"]["imported"]
    with pytest.raises(Conflict):
        do(factory, service.import_project, bob, lines)
    assert do(factory, service.import_project, bob, lines, name="p2")["imported_events"] == 2


def test_delete_account_keeps_entries_elsewhere(factory, people):
    people.add("ann"), people.add("bob")
    ann, bob = people.caller("ann"), people.caller("bob")
    do(factory, service.create_project, ann, "shared")
    do(factory, service.share, ann, "shared", "bob", "writer")
    do(factory, service.create_project, bob, "mine")
    do(factory, service.record, bob, "ann/shared", "note", "from bob")
    with pytest.raises(Invalid):
        do(factory, service.delete_account, bob, "nope")
    assert do(factory, service.delete_account, bob, "bob") == {"deleted": "bob", "projects_erased": 1}
    entry = do(factory, service.status, ann, "shared")["since_handoff"][0]
    assert entry["author"] == "Bob"


def test_admin_users_and_tokens(factory, people):
    people.add("root", admin=True)
    admin = people.caller("root", "admin")
    user = do(factory, service.create_user, admin, "Jessy Wang", email="jessy@example.com", subject="kc|1")
    assert user["user"] == "jessy"
    assert do(factory, service.create_user, admin, "Other", subject="kc|1")["id"] == user["id"]
    assert do(factory, service.create_user, admin, "J", email="jessy@example.org")["user"] == "jessy-2"
    token = do(factory, service.admin_issue, admin, user["id"], "panel", "manage", expires_seconds=600)
    assert token["scope"] == "manage" and token["expires_at"]
    with pytest.raises(Forbidden):
        do(factory, service.find_users, people.caller("root", "manage"))
    with pytest.raises(Forbidden):
        do(factory, service.admin_issue, admin, user["id"], "x", "admin")


def test_account_limits(factory, people, monkeypatch):
    people.add("ann")
    people.add("bob")
    ann, bob = people.caller("ann"), people.caller("bob")
    monkeypatch.setenv("CONTITEXT_MAX_PROJECTS", "2")
    for name in ("p", "q"):
        do(factory, service.create_project, ann, name)
    do(factory, service.delete_project, ann, "q")
    with pytest.raises(Forbidden, match="at most 2 projects"):
        do(factory, service.create_project, ann, "r")
    do(factory, service.create_project, bob, "mine")

    # Random text, so compression does not hide the size.
    big = lambda: secrets.token_hex(30_000)
    do(factory, service.share, ann, "p", "bob", "writer")
    monkeypatch.setenv("CONTITEXT_MAX_STORAGE_MB", "1")
    with pytest.raises(Forbidden, match="full"):
        for _ in range(20):
            do(factory, service.record, bob, "ann/p", "note", big())
    kept = len(do(factory, service.events, ann, "p", limit=200)["events"])
    assert 5 < kept < 20
    with pytest.raises(Forbidden, match="full"):
        do(factory, service.record, ann, "p", "note", "one more " + big())
    do(factory, service.record, bob, "mine", "note", "the owner's account counts, not the writer's")
    exported = do(factory, lambda s, c: list(service.export(s, c, "p")), ann)
    monkeypatch.setenv("CONTITEXT_MAX_STORAGE_MB", "0")
    do(factory, service.import_project, bob, exported, name="copy")


def test_suspended_account(factory, people):
    people.add("ann")
    with transaction(factory) as session:
        user = session.scalar(select(User).where(User.handle == "ann"))
        assert service.set_suspended(session, user, True)["suspended"] is True
    for scope in ("context", "manage"):
        with pytest.raises(Forbidden, match="suspended"):
            people.caller("ann", scope)
    people.add("root", admin=True)
    with transaction(factory) as session, pytest.raises(Forbidden, match="suspended"):
        authenticate(session, people.tokens["root"]["admin"], str(user.id))
    with transaction(factory) as session:
        service.set_suspended(session, session.get(User, user.id), False)
    assert people.caller("ann").handle == "ann"


def test_invitation_lets_one_person_in(factory, people):
    ann, bob, cat = (people.caller(people.add(h)) for h in ("ann", "bob", "cat"))
    do(factory, service.create_project, ann, "atlas", "Atlas")
    made = do(factory, service.invite, ann, "atlas", "reader")
    code = made.pop("code")
    assert do(factory, service.invitations, ann, "atlas") == [made]  # the code is shown only once

    seen = do(factory, service.preview_invitation, bob, code)
    assert (seen["project"], seen["owner_name"], seen["role"], seen["member"]) == ("ann/atlas", "Ann", "reader", None)
    with pytest.raises(NotFound):  # looking is not joining
        do(factory, service.status, bob, "ann/atlas")

    # A member who opens the link keeps their role and does not use it up.
    assert do(factory, service.accept_invitation, ann, code)["role"] == "owner"
    joined = do(factory, service.accept_invitation, bob, code)
    assert (joined["project"], joined["role"]) == ("ann/atlas", "reader")
    assert do(factory, service.status, bob, "ann/atlas")["role"] == "reader"
    assert do(factory, service.invitations, ann, "atlas") == []

    for person in (cat, bob):  # used up, also for the one who used it
        with pytest.raises(NotFound, match="no longer works"):
            do(factory, service.accept_invitation, person, code)
    do(factory, service.unshare, ann, "atlas", "bob")
    with pytest.raises(NotFound):
        do(factory, service.accept_invitation, bob, code)
    with transaction(factory) as session:
        entries = session.scalars(select(AuditEntry).where(AuditEntry.action.in_(("project.invite", "project.join")))).all()
        assert [e.user_id for e in entries] == [ann.user_id, bob.user_id]
        assert code not in str([e.detail for e in entries])


def test_invitations_that_do_not_work(factory, people):
    ann, bob = (people.caller(people.add(h)) for h in ("ann", "bob"))
    do(factory, service.create_project, ann, "atlas")
    invite = lambda role="writer": do(factory, service.invite, ann, "atlas", role)

    def refused(code):
        with pytest.raises(NotFound) as error:
            do(factory, service.preview_invitation, bob, code)
        with pytest.raises(NotFound):
            do(factory, service.accept_invitation, bob, code)
        return error.value.message

    cancelled = invite()
    do(factory, service.cancel_invitation, ann, "atlas", cancelled["id"])
    expired = invite()
    with transaction(factory) as session:
        session.execute(update(Invitation).values(expires_at=service.now() - timedelta(seconds=1)))
    assert do(factory, service.invitations, ann, "atlas") == []
    assert refused("wrong") == refused("") == refused(cancelled["code"]) == refused(expired["code"])
    do(factory, service.purge_expired)
    with transaction(factory) as session:
        assert session.scalar(select(Invitation)) is None

    # In the trash it does not work; restored, it does again.
    waiting = invite()
    do(factory, service.delete_project, ann, "atlas")
    assert refused(waiting["code"]) == refused("wrong")
    do(factory, service.restore_project, ann, "atlas")
    assert do(factory, service.accept_invitation, bob, waiting["code"])["role"] == "writer"


def test_who_may_invite(factory, people):
    ann, bob, cat = (people.caller(people.add(h)) for h in ("ann", "bob", "cat"))
    do(factory, service.create_project, ann, "atlas")
    do(factory, service.share, ann, "atlas", "bob", "writer")
    made = do(factory, service.invite, ann, "atlas", "reader")
    for error, person, ref in ((Forbidden, bob, "ann/atlas"), (NotFound, cat, "ann/atlas"),
                               (Forbidden, people.caller("ann", "context"), "atlas")):
        for fn, args in ((service.invite, ("reader",)), (service.invitations, ()),
                         (service.cancel_invitation, (made["id"],))):
            with pytest.raises(error):
                do(factory, fn, person, ref, *args)
    with pytest.raises(Forbidden):  # agents do not join projects either
        do(factory, service.accept_invitation, people.caller("cat", "context"), made["code"])
    with pytest.raises(Invalid):
        do(factory, service.invite, ann, "atlas", "owner")
    # Another project's owner cannot cancel it.
    do(factory, service.create_project, cat, "own")
    with pytest.raises(NotFound):
        do(factory, service.cancel_invitation, cat, "own", made["id"])
    for _ in range(service.MAX_INVITATIONS - 1):
        do(factory, service.invite, ann, "atlas", "reader")
    with pytest.raises(Conflict):
        do(factory, service.invite, ann, "atlas", "reader")


def test_two_people_use_one_invitation_at_once(factory, people):
    ann = people.caller(people.add("ann"))
    guests = [people.caller(people.add(f"guest{n}")) for n in range(6)]
    do(factory, service.create_project, ann, "atlas")
    code = do(factory, service.invite, ann, "atlas", "writer")["code"]

    def join(guest):
        try:
            return do(factory, service.accept_invitation, guest, code)["role"]
        except NotFound:
            return None

    with ThreadPoolExecutor(6) as pool:
        assert sorted(filter(None, pool.map(join, guests))) == ["writer"]
    assert len(do(factory, service.members, ann, "atlas")) == 2
