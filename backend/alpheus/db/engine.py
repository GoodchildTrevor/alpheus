"""Database engine, session factory and schema creation."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from alpheus.db.models import Base, Event, EventItem

logger = logging.getLogger(__name__)


def create_db_engine(database_url: str) -> Engine:
    """Create the SQLAlchemy engine.

    For a SQLite file the parent folder is created, because SQLite does not create it, and
    every connection uses write-ahead logging (see :func:`_use_write_ahead_log`).

    :param database_url: SQLAlchemy database URL. It may contain a password and is never
        logged.
    :return: Engine bound to the database.
    """
    url = make_url(database_url)
    sqlite_file = (
        url.get_backend_name() == "sqlite" and bool(url.database) and url.database != ":memory:"
    )
    if sqlite_file:
        Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, pool_pre_ping=True)
    if sqlite_file:
        event.listen(engine, "connect", _use_write_ahead_log)
    return engine


def _use_write_ahead_log(dbapi_connection: Any, _connection_record: Any) -> None:
    """Switch a SQLite connection to write-ahead logging.

    In this mode the API keeps reading while a collector writes, instead of failing with
    "database is locked". The mode is stored in the file, so repeating it is cheap.

    :param dbapi_connection: New DB-API connection.
    :param _connection_record: SQLAlchemy connection record, not used.
    """
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
    finally:
        cursor.close()


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create the session factory.

    Objects stay readable after a commit, so API handlers can return them.

    :param engine: Engine the sessions use.
    :return: Factory of sessions.
    """
    return sessionmaker(bind=engine, expire_on_commit=False)


def init_db(engine: Engine) -> None:
    """Create the tables that do not exist yet.

    :param engine: Engine bound to the target database.
    """
    _drop_events_without_autoincrement(engine)
    Base.metadata.create_all(engine)


def _drop_events_without_autoincrement(engine: Engine) -> None:
    """Drop the events tables once if they were created without AUTOINCREMENT.

    SQLite cannot add AUTOINCREMENT to a table, so the tables are made again. Events are
    derived data: the next events update builds them from the stored vectors. The reader's
    changes (posts taken out, posts added to events) live in other tables and stay.

    :param engine: Engine bound to the target database.
    """
    if engine.dialect.name != "sqlite":
        return
    with engine.begin() as connection:
        table_sql = connection.execute(
            text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :name"),
            {"name": Event.__tablename__},
        ).scalar()
        if table_sql is None or "AUTOINCREMENT" in table_sql.upper():
            return
        logger.warning(
            "The events tables are made again with AUTOINCREMENT ids; "
            "the next events update fills them"
        )
        EventItem.__table__.drop(connection)
        Event.__table__.drop(connection)
