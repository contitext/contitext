from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy import create_engine, text

from contitext.admin import SeedACL, SeedDocument, SeedPrincipal, SeedProject, seed_database


def test_seed_is_idempotent_and_updates_metadata(migrated_database_url: str) -> None:
    principal_id = UUID("33333333-3333-4333-8333-333333333333")
    first = SeedDocument(
        projects=[SeedProject(id="alpha", display_name="Alpha", status="active")],
        principals=[SeedPrincipal(id=principal_id, name="Operator")],
        acls=[SeedACL(project_id="alpha", principal_id=principal_id, role="writer")],
    )
    assert seed_database(migrated_database_url, first) == {
        "projects": 1, "principals": 1, "acls": 1
    }
    updated = SeedDocument(
        projects=[SeedProject(id="alpha", display_name="Alpha Updated", status="paused")],
        principals=[SeedPrincipal(id=principal_id, name="Operator Updated")],
        acls=[SeedACL(project_id="alpha", principal_id=principal_id, role="owner")],
    )
    seed_database(migrated_database_url, updated)
    engine = create_engine(migrated_database_url)
    try:
        with engine.connect() as connection:
            assert connection.execute(text(
                "SELECT display_name, status FROM projects WHERE id=(SELECT id FROM projects WHERE workspace_id='00000000-0000-4000-8000-000000000001' AND slug='alpha')"
            )).one() == ("Alpha Updated", "paused")
            assert connection.execute(text(
                "SELECT name FROM principals WHERE id=:id"
            ), {"id": principal_id}).scalar_one() == "Operator Updated"
            assert connection.execute(text(
                "SELECT role FROM project_acl WHERE project_id=(SELECT id FROM projects WHERE workspace_id='00000000-0000-4000-8000-000000000001' AND slug='alpha') AND principal_id=:id"
            ), {"id": principal_id}).scalar_one() == "owner"
            assert connection.execute(text("SELECT count(*) FROM projects")).scalar_one() == 1
            assert connection.execute(text("SELECT count(*) FROM principals")).scalar_one() == 1
            assert connection.execute(text("SELECT count(*) FROM project_acl")).scalar_one() == 1
    finally:
        engine.dispose()


def test_seed_rejects_undeclared_references(migrated_database_url: str) -> None:
    principal_id = UUID("44444444-4444-4444-8444-444444444444")
    document = SeedDocument(
        projects=[],
        principals=[SeedPrincipal(id=principal_id, name="Operator")],
        acls=[SeedACL(project_id="missing", principal_id=principal_id, role="owner")],
    )
    with pytest.raises(ValueError, match="ACL project"):
        seed_database(migrated_database_url, document)


def test_a_new_workspace_starts_with_collaboration_permissions(migrated_database_url: str) -> None:
    from contitext.admin import SeedCredential, SeedMembership, SeedWorkspace
    person, other = UUID("55555555-5555-4555-8555-555555555555"), UUID("66666666-6666-4666-8666-666666666666")
    bounded = SeedCredential(principal_id=person, name="Initial local agent", token_sha256="a" * 64,
                             resource="https://example.test/mcp", workspaces=["home"],
                             operations=["context_get"], expires_in_days=30)
    seed_database(migrated_database_url, SeedDocument(
        principals=[SeedPrincipal(id=person, name="Owner", actor_kind="human"),
                    SeedPrincipal(id=other, name="Local", actor_kind="human")],
        workspaces=[SeedWorkspace(slug="home", display_name="Home"), SeedWorkspace(slug="local", display_name="Local")],
        memberships=[SeedMembership(workspace="home", principal_id=person, role="owner"),
                     SeedMembership(workspace="local", principal_id=other, role="owner")],
        credentials=[bounded, SeedCredential(principal_id=other, name="stdio", token_sha256="b" * 64)]))
    engine = create_engine(migrated_database_url)
    try:
        with engine.connect() as connection:
            policies = dict(connection.execute(text("SELECT slug, authorization_policy FROM workspaces")).all())
            assert policies["home"] == "collaboration-v1"
            # Its only credential is unbounded and would stop working, so it stays as it was.
            assert policies["local"] == "legacy-v1"
            assert connection.execute(text(
                "SELECT c.authorization_policy, c.classification_revision = p.classification_revision "
                "FROM credentials c JOIN principals p ON p.id = c.principal_id WHERE c.principal_id=:id"),
                {"id": person}).one() == ("collaboration-v1", True)
    finally:
        engine.dispose()
