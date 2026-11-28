"""Shared fixtures: an in-memory database and key store, an API test client, skipped pauses."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import keyring.core
import pytest
from factories import MemoryKeyring
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from alpheus.api.app import create_app
from alpheus.collection import loop_timing
from alpheus.db.engine import create_session_factory, init_db


@pytest.fixture(autouse=True)
def memory_keyring(monkeypatch: pytest.MonkeyPatch) -> MemoryKeyring:
    """Replace the operating system's credential store in every test.

    Without this, a test of the command line would read the owner's real keys.

    :param monkeypatch: Pytest helper that restores the real store afterwards.
    :return: The in-memory store, empty at the start of the test.
    """
    store = MemoryKeyring()
    monkeypatch.setattr(keyring.core, "get_keyring", lambda: store)
    return store


@pytest.fixture()
def session_factory() -> Iterator[sessionmaker[Session]]:
    """Provide a session factory bound to a fresh in-memory SQLite database.

    One shared connection is used, because every new connection to ``sqlite://`` would
    open its own empty database.

    :return: Iterator that yields the session factory.
    """
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    init_db(engine)
    yield create_session_factory(engine)
    engine.dispose()


@pytest.fixture()
def api_client(session_factory: sessionmaker[Session]) -> Iterator[TestClient]:
    """Provide an HTTP client for the API bound to the test database.

    :param session_factory: Session factory of the test database.
    :return: Iterator that yields the client.
    """
    with TestClient(create_app(session_factory)) as client:
        yield client


@pytest.fixture()
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace ``asyncio.sleep`` so collector tests do not wait.

    :param monkeypatch: Pytest helper that restores the real function afterwards.
    :return: List that receives every requested pause, in seconds.
    """
    pauses: list[float] = []

    async def record_pause(seconds: float) -> None:
        """Remember the requested pause instead of waiting.

        :param seconds: Requested pause.
        """
        pauses.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", record_pause)
    return pauses


@pytest.fixture()
def fake_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace the wall clock of the collector pauses with one the test moves by hand.

    :param monkeypatch: Pytest helper that restores the real clock afterwards.
    :return: One-item list with the current time in seconds; add to it to move the clock.
    """
    now = [1_000_000.0]
    monkeypatch.setattr(loop_timing, "wall_clock", lambda: now[0])
    return now
