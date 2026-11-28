"""Tests of the database engine setup."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import text

from alpheus.db.engine import create_db_engine


def test_sqlite_file_uses_write_ahead_log(tmp_path: Path) -> None:
    """Open a SQLite file in WAL mode, so reads do not wait for a collector's writes.

    :param tmp_path: Temporary folder of the test.
    """
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'sub' / 'feed.db').as_posix()}")
    try:
        with engine.connect() as connection:
            mode = connection.execute(text("PRAGMA journal_mode")).scalar()
    finally:
        engine.dispose()

    assert mode == "wal"
    assert (tmp_path / "sub").is_dir()


def test_memory_database_keeps_its_journal_mode() -> None:
    """Leave an in-memory database alone: it has no file for a write-ahead log."""
    engine = create_db_engine("sqlite://")
    try:
        with engine.connect() as connection:
            mode = connection.execute(text("PRAGMA journal_mode")).scalar()
    finally:
        engine.dispose()

    assert mode == "memory"
