import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from contitext import service
from contitext.api import create_app
from contitext.auth import Caller, caller_for
from contitext.db import engine_for, session_factory, transaction, upgrade
from contitext.models import Base, Token, User

ADMIN_URL = os.environ.get("CONTITEXT_TEST_DATABASE_URL",
                           "postgresql+psycopg://contitext:test-only@127.0.0.1:55439/contitext_test")
TEST_DB = "contitext_v020_test"


@pytest.fixture(scope="session")
def database_url():
    base, _, _ = ADMIN_URL.rpartition("/")
    admin = create_engine(base + "/postgres", isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)"))
        connection.execute(text(f"CREATE DATABASE {TEST_DB}"))
    admin.dispose()
    url = f"{base}/{TEST_DB}"
    upgrade(url)
    return url


@pytest.fixture
def factory(database_url):
    engine = engine_for(database_url)
    with engine.begin() as connection:
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
        connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    yield session_factory(engine)
    engine.dispose()


class People:
    """Users with one token per scope; `people.tokens['ann']['context']` is the secret."""

    def __init__(self, factory):
        self.factory = factory
        self.tokens = {}

    def add(self, handle, *, admin=False):
        with transaction(self.factory) as session:
            user = service.create_user(session, None, handle.title(), handle=handle, admin=admin)
            self.tokens[handle] = {scope: service.admin_issue(session, None, user["id"], scope, scope)["token"]
                                   for scope in (("context", "manage", "admin") if admin else ("context", "manage"))}
        return handle

    def caller(self, handle, scope="manage") -> Caller:
        from contitext.auth import authenticate
        with transaction(self.factory) as session:
            return authenticate(session, self.tokens[handle][scope])


@pytest.fixture
def people(factory):
    return People(factory)


@pytest.fixture
def client(factory):
    with TestClient(create_app(factory, purge=False)) as test_client:
        yield test_client


def auth(token):
    return {"Authorization": f"Bearer {token}"}
