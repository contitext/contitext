from __future__ import annotations

from workspace_fixtures import seed_members


from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from contitext.auth import PrincipalIdentity, ProjectNotFoundError
from contitext.db import create_session_factory
from contitext.repository import Repository
from contitext.schemas import BindProjectRequest, HandoffRequest, RecordContextRequest, RecordEventKind
from contitext.service import ContextService


def build_service(database_url: str):
    engine = create_engine(database_url)
    principal = PrincipalIdentity(uuid4(), "Search User")
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO projects (slug, workspace_id, display_name, status) VALUES ('alpha', '00000000-0000-4000-8000-000000000001','Alpha','active'),('beta', '00000000-0000-4000-8000-000000000001','Beta','paused')"))
        connection.execute(text("INSERT INTO principals (id,name) VALUES (:id,'Search User')"), {"id": principal.principal_id})
        seed_members(connection)
        connection.execute(text("INSERT INTO project_acl (project_id,principal_id,role) VALUES ((SELECT id FROM projects WHERE workspace_id='00000000-0000-4000-8000-000000000001' AND slug='alpha'),:id,'writer'),((SELECT id FROM projects WHERE workspace_id='00000000-0000-4000-8000-000000000001' AND slug='beta'),:id,'writer')"), {"id": principal.principal_id})
    return engine, principal, ContextService(Repository(create_session_factory(engine)))


def record(service, principal, project, kind, text_value, key, **extra):
    service.bind_project(principal, BindProjectRequest(project_id=project, scope_id="scope", session_id="session"))
    return service.record_context(principal, RecordContextRequest(
        project_id=project, scope_id="scope", session_id="session", agent_id="agent",
        source_kind="test", source_id=f"source:{key}", event_kind=kind,
        payload={"text": text_value, **extra}, idempotency_key=key,
    ))


def test_hydration_is_bounded_and_in_fixed_startup_order(migrated_database_url: str) -> None:
    engine, principal, service = build_service(migrated_database_url)
    try:
        record(service, principal, "alpha", RecordEventKind.checkpoint, "current status", "s")
        record(service, principal, "alpha", RecordEventKind.question, "open", "q1")
        record(service, principal, "alpha", RecordEventKind.question, "closed", "q2", resolved=True)
        record(service, principal, "alpha", RecordEventKind.decision, "decision", "d")
        service.create_handoff(principal, HandoffRequest(
            project_id="alpha", scope_id="scope", session_id="session", agent_id="agent",
            source_kind="test", source_id="source:h", summary="handoff",
            next_action="continue", idempotency_key="h",
        ))
        context = service.get_context(principal, "alpha")
        assert list(context.model_dump()) == ["overview", "status", "unresolved_questions", "recent_decisions", "latest_handoff"]
        assert context.overview.model_dump() == {"project_id": "alpha", "display_name": "Alpha", "status": "active"}
        assert context.status.payload["text"] == "current status"
        assert [item.payload["text"] for item in context.unresolved_questions] == ["open"]
        assert [item.payload["text"] for item in context.recent_decisions] == ["decision"]
        assert context.latest_handoff is not None
        assert context.latest_handoff.payload["summary"] == "handoff"
    finally:
        engine.dispose()


def test_search_ranking_pagination_and_project_isolation(migrated_database_url: str) -> None:
    engine, principal, service = build_service(migrated_database_url)
    try:
        record(service, principal, "alpha", RecordEventKind.note, "needle needle needle", "a1")
        record(service, principal, "alpha", RecordEventKind.note, "needle once", "a2")
        record(service, principal, "beta", RecordEventKind.note, "needle beta secret", "b1")
        first = service.search_context(principal, "alpha", "needle", limit=1)
        assert first.total_count == 2
        assert len(first.results) == 1 and first.next_cursor
        assert first.results[0].event.project_id == "alpha"
        second = service.search_context(principal, "alpha", "needle", limit=1, cursor=first.next_cursor)
        assert second.total_count == 2
        assert len(second.results) == 1
        assert second.results[0].event.event_id != first.results[0].event.event_id
        assert second.next_cursor is None
        assert service.search_context(principal, "alpha", "absent").model_dump() == {
            "query": "absent", "results": [], "total_count": 0, "next_cursor": None,
        }
    finally:
        engine.dispose()


def test_search_unknown_and_unauthorized_are_indistinguishable(migrated_database_url: str) -> None:
    engine, principal, service = build_service(migrated_database_url)
    denied = PrincipalIdentity(uuid4(), "Denied")
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO principals (id,name) VALUES (:id,'Denied')"), {"id": denied.principal_id})
        seed_members(connection)
    try:
        failures = []
        for project in ("alpha", "missing"):
            with pytest.raises(ProjectNotFoundError) as caught:
                service.get_context(denied, project)
            failures.append((type(caught.value), str(caught.value)))
        assert failures[0] == failures[1]
        search_failures = []
        for project in ("alpha", "missing"):
            with pytest.raises(ProjectNotFoundError) as caught:
                service.search_context(denied, project, "needle")
            search_failures.append((type(caught.value), str(caught.value)))
        assert search_failures[0] == search_failures[1]
    finally:
        engine.dispose()


def test_search_cursor_validation(migrated_database_url: str) -> None:
    engine, principal, service = build_service(migrated_database_url)
    try:
        with pytest.raises(ValueError, match="invalid search cursor"):
            service.search_context(principal, "alpha", "needle", cursor="not-a-cursor")
    finally:
        engine.dispose()


def test_search_retains_native_authentication_and_ignores_payload_origin(migrated_database_url: str) -> None:
    engine, principal, service = build_service(migrated_database_url)
    try:
        saved = record(service, principal, 'alpha', RecordEventKind.checkpoint,
            'native attribution needle', 'native', provenance='imported',
            origin={'source_instance_id': str(uuid4())})
        result = service.search_context(principal, 'alpha', 'needle').results[0].event
        assert result == saved == service.get_context(principal, 'alpha').status
        assert result.provenance == 'authenticated'
        assert result.authentication is not None
        assert result.origin is None
    finally:
        engine.dispose()


def test_event_timeline_is_newest_first_paged_filtered_and_isolated(migrated_database_url: str) -> None:
    engine, principal, service = build_service(migrated_database_url)
    try:
        for index in range(3):
            record(service, principal, "alpha", RecordEventKind.note, f"note {index}", f"n{index}")
        record(service, principal, "alpha", RecordEventKind.decision, "chosen", "d")
        record(service, principal, "beta", RecordEventKind.note, "beta only", "b")
        first = service.list_events(principal, "alpha", limit=3)
        assert [e.payload["text"] for e in first.events] == ["chosen", "note 2", "note 1"]
        assert first.events[0].project_id == "alpha" and first.next_cursor
        second = service.list_events(principal, "alpha", limit=3, cursor=first.next_cursor)
        assert [e.payload["text"] for e in second.events] == ["note 0"] and second.next_cursor is None
        decisions = service.list_events(principal, "alpha", kinds=["decision"])
        assert [e.payload["text"] for e in decisions.events] == ["chosen"]
        # A cursor belongs to its own listing.
        with pytest.raises(ValueError, match="invalid event cursor"):
            service.list_events(principal, "alpha", kinds=["note"], cursor=first.next_cursor)
        with pytest.raises(ValueError, match="between 1 and 100"):
            service.list_events(principal, "alpha", limit=101)
        stranger = PrincipalIdentity(uuid4(), "Stranger")
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO principals (id,name) VALUES (:id,'Stranger')"), {"id": stranger.principal_id})
        with pytest.raises(ProjectNotFoundError):
            service.list_events(stranger, "alpha")
    finally:
        engine.dispose()
