"""SQLAlchemy engine and transaction helpers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker


def create_database_engine(database_url: str) -> Engine:
    return create_engine(database_url, pool_pre_ping=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


class SchemaCheckError(RuntimeError):
    """Safe local startup diagnostic; never includes SQL, credentials or a URL."""


def require_current_schema(engine: Engine) -> None:
    """Fail before credentials/instance queries can touch a mismatched schema."""
    from pathlib import Path
    from contitext import migrations
    expected = migrations.HEAD_REVISION
    try:
        with engine.connect() as connection, connection.begin():
            connection.execute(text('SET TRANSACTION READ ONLY'))
            exists = connection.execute(text("SELECT to_regclass('alembic_version')")).scalar_one()
            revisions = connection.execute(text('SELECT version_num FROM alembic_version')).scalars().all() if exists else []
    except SQLAlchemyError:
        raise SchemaCheckError('Cannot verify database schema; check connectivity and run contitext server status.') from None
    if revisions == [expected]:
        return
    known = {path.stem for path in (Path(migrations.__file__).parent / 'versions').glob('*.py')}
    if not revisions or len(revisions) == 1 and revisions[0] in known:
        raise SchemaCheckError('Database schema is behind; run contitext server upgrade (it backs up first) before restarting MCP. See the upgrade guide for this Core version.')
    raise SchemaCheckError('Database schema does not match this Core version; use a compatible Core release and its upgrade guide. Do not downgrade the database.')


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    with factory.begin() as session:
        yield session
