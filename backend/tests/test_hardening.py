"""Tests of the fixes from the backend review: media folder, Saved in folders, collector
logs and the proxy port that changes on every start of the proxy app."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import psutil
import pytest
from factories import BASE_TIME, add_item, add_source
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.api.app import create_app
from alpheus.collection import runner
from alpheus.db.engine import create_db_engine, init_db
from alpheus.db.models import Base, Event, FeedItemState, MutedItem
from alpheus.events.grouping import EventPost, _same_vector_size, rebuild_events
from alpheus.exceptions import ConfigError
from alpheus.feed.item_state import mark_items_read, set_item_state
from alpheus.feed.search import index_missing
from alpheus.settings import Settings
from alpheus.telegram import client as telegram_client
from alpheus.telegram import proxy_port


def test_media_mount_serves_only_telegram_previews(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Serve Telegram previews, but no other file of the media folder.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Media folder set to a folder that also holds secrets.
    """
    (tmp_path / "telegram.session").write_bytes(b"secret")
    (tmp_path / "tg" / "1").mkdir(parents=True)
    (tmp_path / "tg" / "1" / "2.jpg").write_bytes(b"jpeg")

    with TestClient(create_app(session_factory, media_dir=tmp_path)) as client:
        secret = client.get("/api/media/telegram.session")
        preview = client.get("/api/media/tg/1/2.jpg")

    assert secret.status_code == 404
    assert (preview.status_code, preview.content) == (200, b"jpeg")


def test_saved_inside_a_folder_shows_saved_muted_posts(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Show a saved muted post in a folder's Saved view, as the common Saved view does.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        item_id = add_item(session, source, "1", text="Итоги розыгрыша призов").id
        source_id = source.id
    index_missing(session_factory)
    folder = api_client.post("/api/folders", json={"name": "Keep"}).json()
    api_client.put(f"/api/folders/{folder['id']}/sources/{source_id}")
    api_client.put(f"/api/items/{item_id}/state", json={"is_saved": True})
    api_client.post("/api/muted-words", json={"phrase": "розыгрыш"})

    def texts(view: str) -> list[str]:
        params = {"folder_id": folder["id"], "view": view}
        return [item["text"] for item in api_client.get("/api/feed", params=params).json()["items"]]

    assert texts(config.FEED_VIEW_ALL) == []
    assert texts(config.FEED_VIEW_SAVED) == ["Итоги розыгрыша призов"]


def test_a_stopped_collector_is_logged_while_the_other_runs(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log a collector's error at once, not only when every collector has ended.

    :param session_factory: Session factory of the test database.
    :param monkeypatch: Pytest helper used to replace the collectors.
    :param caplog: Pytest helper that captures log records.
    """
    seen_while_running: list[bool] = []

    async def failing(*_args: Any, **_kwargs: Any) -> None:
        """Stop at once like a collector with a broken setting.

        :raises ConfigError: Always.
        """
        raise ConfigError("broken proxy")

    async def running(*_args: Any, **_kwargs: Any) -> None:
        """Run a little and record whether the other collector's end is logged by now."""
        for _ in range(5):
            await asyncio.sleep(0)
        seen_while_running.append("The telegram collector stopped: broken proxy" in caplog.text)

    monkeypatch.setattr(runner.telegram_collector, "run_collector", failing)
    monkeypatch.setattr(runner.vk_collector, "run_collector", running)
    settings = Settings(database_url="sqlite://")

    with caplog.at_level("ERROR", logger=runner.logger.name):
        all_ok = asyncio.run(
            runner.run_collectors(
                settings, session_factory, [config.PLATFORM_TELEGRAM, config.PLATFORM_VK]
            )
        )

    assert seen_while_running == [True]
    assert all_ok is False


def _fake_process(name: str, *addresses: tuple[str, int]) -> SimpleNamespace:
    """Build a stand-in for a psutil process that listens on the given addresses.

    :param name: Process name.
    :param addresses: Listening addresses as (ip, port).
    :return: The stand-in.
    """
    listening = [
        SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip=ip, port=port))
        for ip, port in addresses
    ]
    established = SimpleNamespace(
        status=psutil.CONN_ESTABLISHED, laddr=SimpleNamespace(ip="127.0.0.1", port=1)
    )
    return SimpleNamespace(
        info={"name": name}, net_connections=lambda kind: [*listening, established]
    )


def test_listening_ports_of_the_proxy_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Find the ports a named process listens on at the host, ignoring other processes.

    :param monkeypatch: Pytest helper used to replace the process list.
    """
    processes = [
        _fake_process("xray.exe", ("127.0.0.1", 64551), ("10.0.0.5", 9000)),
        _fake_process("python.exe", ("127.0.0.1", 8000)),
    ]
    monkeypatch.setattr(proxy_port.psutil, "process_iter", lambda attrs: processes)

    assert proxy_port.listening_ports("xray", "127.0.0.1") == [64551]
    assert proxy_port.listening_ports("XRAY", "10.0.0.5") == [9000]
    assert proxy_port.listening_ports("happd", "127.0.0.1") == []


def test_proxy_url_gets_the_current_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace or add the port of the proxy URL and keep its scheme and password.

    :param monkeypatch: Pytest helper used to replace the port search.
    """
    monkeypatch.setattr(proxy_port, "listening_ports", lambda name, host: [64551, 64552])

    assert proxy_port.proxy_with_current_port("http://127.0.0.1:62637", "xray") == (
        "http://127.0.0.1:64551"
    )
    assert proxy_port.proxy_with_current_port("socks5://u:pw@127.0.0.1", "xray") == (
        "socks5://u:pw@127.0.0.1:64551"
    )

    monkeypatch.setattr(proxy_port, "listening_ports", lambda name, host: [])
    with pytest.raises(ConfigError, match="is the proxy app running"):
        proxy_port.proxy_with_current_port("http://127.0.0.1:62637", "xray")


def test_telegram_client_uses_the_current_proxy_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Build every Telegram client with the port the proxy process has now.

    :param monkeypatch: Pytest helper used to replace the port search and the parser.
    :param tmp_path: Folder of the session file.
    """
    used: list[str] = []
    monkeypatch.setattr(proxy_port, "listening_ports", lambda name, host: [64551])
    monkeypatch.setattr(
        telegram_client, "parse_proxy", lambda url: used.append(url) or None
    )
    settings = Settings(
        database_url="sqlite://",
        telegram_api_id=1,
        telegram_api_hash="hash",
        telegram_session=tmp_path / "test.session",
        telegram_proxy="http://127.0.0.1:62637",
        telegram_proxy_process="xray",
    )

    async def build() -> None:
        """Create the client inside an event loop, as Telethon needs."""
        telegram_client.create_client(settings)

    asyncio.run(build())

    assert used == ["http://127.0.0.1:64551"]


def _event(session: Session, title: str) -> int:
    """Store one event and return its id.

    :param session: Open database session.
    :param title: Title of the event.
    :return: Id of the event.
    """
    event = Event(
        title=title,
        first_published_at=BASE_TIME,
        last_published_at=BASE_TIME,
        item_count=2,
        source_count=2,
    )
    session.add(event)
    session.flush()
    return event.id


def test_event_ids_are_never_reused(session_factory: sessionmaker[Session]) -> None:
    """Give a new event a new id even after the newest event was deleted.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        first = _event(session, "first")
        session.execute(delete(Event))
        second = _event(session, "second")
        session.commit()

    assert second > first


def test_old_events_tables_are_made_again_with_autoincrement(tmp_path: Path) -> None:
    """Drop events tables made without AUTOINCREMENT once, and keep the manual links.

    :param tmp_path: Folder of the test database file.
    """
    engine = create_db_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE event_items"))
        connection.execute(text("DROP TABLE events"))
        connection.execute(
            text(
                "CREATE TABLE events (id INTEGER PRIMARY KEY, title TEXT, "
                "first_published_at TEXT, last_published_at TEXT, item_count INTEGER, "
                "source_count INTEGER, created_at TEXT)"
            )
        )
        connection.execute(
            text("CREATE TABLE event_items (item_id INTEGER PRIMARY KEY, event_id INTEGER)")
        )
        connection.execute(text("INSERT INTO events (id, title) VALUES (7, 'old')"))
        connection.execute(
            text("INSERT INTO event_links (item_id, anchor_item_id, created_at) VALUES (1, 2, '')")
        )

    init_db(engine)
    init_db(engine)

    with engine.connect() as connection:
        table_sql = connection.execute(
            text("SELECT sql FROM sqlite_master WHERE name = 'events'")
        ).scalar_one()
        events = connection.execute(text("SELECT count(*) FROM events")).scalar_one()
        links = connection.execute(text("SELECT count(*) FROM event_links")).scalar_one()
    engine.dispose()
    assert "AUTOINCREMENT" in table_sql.upper()
    assert events == 0
    assert links == 1


def test_rebuild_without_vectors_for_the_key_keeps_the_events(
    session_factory: sessionmaker[Session],
) -> None:
    """Leave the events alone when no stored vector has the caller's model key.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        _event(session, "kept")
        session.commit()
        assert rebuild_events(session, "other-model:v1", now=BASE_TIME) == (0, 0)
        assert session.scalar(select(func.count(Event.id))) == 1


def test_vectors_of_another_size_are_left_out(caplog: pytest.LogCaptureFixture) -> None:
    """Group only the posts whose vectors have the size of the newest post's vector.

    :param caplog: Pytest helper that captures log records.
    """
    old = EventPost(1, 1, BASE_TIME - timedelta(hours=2), "old", np.ones(3, dtype=np.float32))
    new = EventPost(2, 2, BASE_TIME, "new", np.ones(4, dtype=np.float32))
    peer = EventPost(3, 3, BASE_TIME - timedelta(hours=1), "peer", np.ones(4, dtype=np.float32))

    with caplog.at_level("WARNING"):
        kept = _same_vector_size([old, new, peer])

    assert [post.item_id for post in kept] == [2, 3]
    assert "1 posts have vectors of another size than 4" in caplog.text


def test_post_indexed_after_muting_is_hidden(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Hide a post indexed after its word was muted, and show it again after unmuting.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    word = api_client.post("/api/muted-words", json={"phrase": "вебинар"}).json()
    with session_factory() as session:
        source = add_source(session)
        add_item(session, source, "1", minutes_ago=2, text="Бесплатные вебинары недели")
        add_item(session, source, "2", minutes_ago=1, text="Новости дня")
    index_missing(session_factory)

    def texts() -> list[str]:
        return [item["text"] for item in api_client.get("/api/feed").json()["items"]]

    assert texts() == ["Новости дня"]
    assert api_client.get("/api/muted-words").json()[0]["hidden_count"] == 1
    api_client.delete(f"/api/muted-words/{word['id']}")
    assert texts() == ["Новости дня", "Бесплатные вебинары недели"]
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(MutedItem)) == 0


def test_state_rows_are_inserted_without_collisions(
    session_factory: sessionmaker[Session],
) -> None:
    """Insert a missing state row once, even when asked twice, and count changes right.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        first = add_item(session, source, "1").id
        second = add_item(session, source, "2").id
        set_item_state(session, first, is_saved=True)
        session.commit()

        assert mark_items_read(session, [first, second, 999]) == 2
        assert mark_items_read(session, [first, second]) == 0
        set_item_state(session, second, is_saved=True)
        session.commit()
        states = {state.item_id: state for state in session.scalars(select(FeedItemState))}

    assert set(states) == {first, second}
    assert all(state.is_read for state in states.values())
    assert states[first].is_saved and states[second].is_saved


def test_current_proxy_follows_the_proxy_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a direct connection, keep a fixed port, or take the process's current port.

    :param monkeypatch: Pytest helper used to replace the port lookup.
    """
    monkeypatch.setattr(proxy_port, "listening_ports", lambda name, host: [54218])

    assert proxy_port.current_proxy(None, "xray") is None
    assert proxy_port.current_proxy("http://127.0.0.1:59425", None) == "http://127.0.0.1:59425"
    assert proxy_port.current_proxy("http://127.0.0.1:59425", "xray") == "http://127.0.0.1:54218"


def test_feed_client_ignores_proxy_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ignore HTTPS_PROXY: a collector started from a shell keeps a stale proxy port.

    :param monkeypatch: Pytest helper used to set the environment.
    """
    from alpheus.rss.feeds import open_http

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:59425")

    client = open_http()

    assert client.trust_env is False
    asyncio.run(client.aclose())


def test_system_proxy_is_read_each_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Follow the Windows system proxy; connect directly when it is off.

    :param monkeypatch: Pytest helper used to replace the registry reader.
    """
    registry = {"https": "http://127.0.0.1:52087", "http": "http://127.0.0.1:52087"}
    monkeypatch.setattr(proxy_port.sys, "platform", "win32")
    # The registry reader exists only in Windows Python; on Linux (CI) it is added here.
    monkeypatch.setattr(
        proxy_port.urllib.request, "getproxies_registry", lambda: registry, raising=False
    )

    assert proxy_port.current_proxy(config.TELEGRAM_PROXY_SYSTEM, "xray") == "http://127.0.0.1:52087"
    # Another VPN app switched on: the next connection takes its port.
    registry["https"] = "http://127.0.0.1:10809"
    assert proxy_port.current_proxy(config.TELEGRAM_PROXY_SYSTEM, None) == "http://127.0.0.1:10809"
    registry.clear()
    assert proxy_port.current_proxy(config.TELEGRAM_PROXY_SYSTEM, None) is None


def test_system_proxy_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Connect directly on other systems, which have no Windows proxy setting.

    :param monkeypatch: Pytest helper used to replace the platform name.
    """
    monkeypatch.setattr(proxy_port.sys, "platform", "linux")
    assert proxy_port.system_proxy() is None
