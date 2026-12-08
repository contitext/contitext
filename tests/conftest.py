"""Shared PostgreSQL fixtures for Contitext tests."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from contitext.config import ConfigurationError, Settings

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def no_automatic_update_network(monkeypatch, tmp_path_factory):
    """Tests never query public release services; update tests opt in with a fake transport.

    Per-user Contitext state is also isolated so a developer's own connections,
    defaults and pending writes can never influence (or be changed by) a test.
    """
    monkeypatch.setenv('CONTITEXT_UPDATE_CHECK', '0')
    monkeypatch.setenv('CONTITEXT_HOME', str(tmp_path_factory.mktemp('contitext-home')))
    # SDK stdio children otherwise inherit only HOME/PATH and lose the test opt-out.
    import mcp.client.stdio as stdio
    monkeypatch.setattr(stdio, 'DEFAULT_INHERITED_ENV_VARS', [
        *stdio.DEFAULT_INHERITED_ENV_VARS, 'CONTITEXT_UPDATE_CHECK', 'CONTITEXT_HOME'])


@pytest.fixture(scope="session")
def test_database_url() -> str:
    try:
        return Settings.from_env(testing=True).database_url
    except ConfigurationError as exc:
        pytest.fail(str(exc), pytrace=False)
        raise AssertionError("unreachable") from exc


@pytest.fixture(scope="session")
def postgres_available(test_database_url: str) -> None:
    engine = create_engine(test_database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            version = connection.execute(text("show server_version_num")).scalar_one()
            if int(version) < 160000:
                pytest.fail("Contitext tests require PostgreSQL 16 or newer", pytrace=False)
    except OperationalError as exc:
        pytest.fail(f"dedicated Contitext test PostgreSQL is unavailable: {exc}", pytrace=False)
    finally:
        engine.dispose()


@pytest.fixture
def migrated_database_url(
    test_database_url: str,
    postgres_available: None,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    monkeypatch.setenv("CONTITEXT_COMPATIBILITY_WORKSPACE", "legacy")
    engine = create_engine(test_database_url)
    try:
        with engine.begin() as connection:
            connection.execute(text("DROP SCHEMA public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
    finally:
        engine.dispose()

    monkeypatch.setenv("CONTITEXT_TEST_DATABASE_URL", test_database_url)
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(REPO_ROOT / "src" / "contitext" / "migrations"))
    command.upgrade(config, "head")
    return test_database_url


@pytest.fixture
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("DATABASE_URL", "CONTITEXT_TEST_DATABASE_URL", "CONTITEXT_AUTH_TOKENS"):
        monkeypatch.delenv(key, raising=False)


def database_tokens(database_url: str, tokens: dict | str) -> None:
    """Register bearer tokens as database credentials for tests.

    ``tokens`` uses the former token-map shape ``{token: {principal_id, name}}``.
    Missing principals are provisioned first; existing principals keep their name.
    """
    import hashlib
    import json
    from uuid import UUID
    from sqlalchemy.dialects.postgresql import insert
    from contitext.credentials import import_hash
    from contitext.db import create_database_engine, create_session_factory
    from contitext.models import Principal
    mapping = json.loads(tokens) if isinstance(tokens, str) else tokens
    engine = create_database_engine(database_url)
    try:
        with create_session_factory(engine).begin() as session:
            for token, details in mapping.items():
                principal_id = UUID(str(details["principal_id"]))
                session.execute(insert(Principal).values(id=principal_id, name=details["name"]).on_conflict_do_nothing())
                session.flush()
                import_hash(session, hashlib.sha256(token.encode()).hexdigest(), principal_id, "Test credential")
    finally:
        engine.dispose()
