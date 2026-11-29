"""Tests of the Telegram collector with a fake Telethon client."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from factories import fake_message
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from telethon.errors import UnauthorizedError
from telethon.tl.types import PeerChannel

from alpheus import config
from alpheus.collection import loop_timing
from alpheus.db.models import FeedItem, Source
from alpheus.sources.links import add_telegram_channel
from alpheus.telegram import collector


def fake_channel(
    channel_id: int, title: str, username: str | None = None, *, broadcast: bool = True
) -> SimpleNamespace:
    """Build an object that looks like a Telethon channel entity.

    :param channel_id: Numeric id of the channel.
    :param title: Title of the channel.
    :param username: Public username, or ``None``.
    :param broadcast: ``True`` for a channel, ``False`` for a group.
    :return: The fake entity.
    """
    return SimpleNamespace(id=channel_id, title=title, username=username, broadcast=broadcast)


class FakeTelegramClient:
    """Stand-in for the Telethon client methods the collector uses.

    ``known_ids`` are the channels whose access key the session remembers; others can be
    reached only by username.
    """

    def __init__(
        self, channels: list[SimpleNamespace], messages: dict[int, list[Any]]
    ) -> None:
        self.channels = {channel.username.lower(): channel for channel in channels if channel.username}
        self.known_ids = {channel.id for channel in channels}
        self.messages = messages
        self.calls: list[dict[str, Any]] = []
        self.failing_channels: set[int] = set()
        self.lookups: list[str] = []

    async def get_entity(self, username: str) -> SimpleNamespace:
        """Look up a username like Telethon does.

        :param username: Username without "@".
        :return: The entity.
        :raises ValueError: If no such username exists.
        """
        self.lookups.append(username)
        try:
            return self.channels[username.lower()]
        except KeyError:
            raise ValueError(f'No user has "{username}" as username') from None

    async def get_input_entity(self, peer: Any) -> PeerChannel:
        """Turn a peer or a username into a peer, like the session cache does.

        :param peer: ``PeerChannel`` or a username.
        :return: The peer.
        :raises ValueError: If the session does not know the channel.
        """
        if isinstance(peer, str):
            return PeerChannel((await self.get_entity(peer)).id)
        if peer.channel_id not in self.known_ids:
            raise ValueError("Could not find the input entity")
        return peer

    async def get_messages(
        self,
        peer: Any,
        *,
        limit: int,
        min_id: int = 0,
        reverse: bool = False,
        offset_id: int = 0,
    ) -> list[Any]:
        """Return messages like Telethon does: newest first unless ``reverse`` is set.

        :param peer: Channel peer; only ``channel_id`` is read.
        :param limit: Largest number of messages to return.
        :param min_id: Return only messages with a greater id.
        :param reverse: Return the oldest messages first.
        :param offset_id: When set, return only messages with a smaller id.
        :return: The matching messages.
        :raises RuntimeError: If the channel is configured to fail.
        """
        call = {"channel_id": peer.channel_id, "limit": limit, "min_id": min_id, "reverse": reverse}
        if offset_id:
            call["offset_id"] = offset_id
        self.calls.append(call)
        if peer.channel_id in self.failing_channels:
            raise RuntimeError("channel is broken")
        channel_messages = self.messages.get(peer.channel_id, [])
        newer = [
            message
            for message in channel_messages
            if message.id > min_id and (not offset_id or message.id < offset_id)
        ]
        ordered = sorted(newer, key=lambda message: message.id, reverse=not reverse)
        return ordered[:limit]


def _add_channel(
    session_factory: sessionmaker[Session], channel_id: int, handle: str | None, **fields: Any
) -> int:
    """Store a looked-up Telegram source and return its id.

    :param session_factory: Session factory of the test database.
    :param channel_id: Numeric id of the channel.
    :param handle: Username of the channel.
    :param fields: Other columns of the source.
    :return: Id of the source.
    """
    with session_factory() as session:
        source = Source(
            platform=config.PLATFORM_TELEGRAM,
            external_id=str(channel_id),
            handle=handle,
            title=handle or str(channel_id),
            is_active=fields.pop("is_active", True),
            **fields,
        )
        session.add(source)
        session.commit()
        return source.id


def _add_link(session_factory: sessionmaker[Session], username: str) -> None:
    """Add a channel by link, as the API does.

    :param session_factory: Session factory of the test database.
    :param username: Username from the link.
    """
    with session_factory() as session:
        add_telegram_channel(session, username)
        session.commit()


def _sources_by_external_id(session_factory: sessionmaker[Session]) -> dict[str, Source]:
    """Load all sources keyed by their platform id.

    :param session_factory: Session factory of the test database.
    :return: Sources by ``external_id``.
    """
    with session_factory() as session:
        return {source.external_id: source for source in session.scalars(select(Source))}


@pytest.fixture()
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the pauses between channels.

    :param monkeypatch: Pytest helper used to replace ``asyncio.sleep``.
    """

    async def no_sleep(seconds: float) -> None:
        """Replace ``asyncio.sleep`` so the test does not wait.

        :param seconds: Requested pause, ignored.
        """

    monkeypatch.setattr(collector.asyncio, "sleep", no_sleep)


def test_collect_backfills_then_reads_only_new_messages(
    session_factory: sessionmaker[Session],
) -> None:
    """Load the latest messages first, then only those after the stored position.

    :param session_factory: Session factory of the test database.
    """
    messages = [fake_message(1, "one"), fake_message(2, "two"), fake_message(3, "three")]
    client = FakeTelegramClient([fake_channel(100, "News", "news")], {100: messages})
    source_id = _add_channel(session_factory, 100, "news")

    first = asyncio.run(collector.collect_source(client, session_factory, source_id))
    messages.extend([fake_message(4, "four"), fake_message(5, None, action=object())])
    second = asyncio.run(collector.collect_source(client, session_factory, source_id))
    third = asyncio.run(collector.collect_source(client, session_factory, source_id))

    assert (first, second, third) == (3, 1, 0)
    assert client.calls[0] == {
        "channel_id": 100,
        "limit": config.TELEGRAM_BACKFILL_LIMIT,
        "min_id": 0,
        "reverse": False,
    }
    assert client.calls[1] == {
        "channel_id": 100,
        "limit": config.TELEGRAM_BATCH_LIMIT,
        "min_id": 3,
        "reverse": True,
    }
    # The skipped service message 5 still moves the position forward.
    assert client.calls[2]["min_id"] == 5

    source = _sources_by_external_id(session_factory)["100"]
    assert source.collect_cursor == "5"
    assert source.last_collected_at is not None
    assert source.last_error is None
    with session_factory() as session:
        texts = list(session.scalars(select(FeedItem.text).order_by(FeedItem.published_at)))
        urls = list(session.scalars(select(FeedItem.url).order_by(FeedItem.published_at)))
    assert texts == ["one", "two", "three", "four"]
    assert urls[0] == "https://t.me/news/1"


def test_unfollowed_channel_is_read_by_username(session_factory: sessionmaker[Session]) -> None:
    """Read a channel the session does not know by id through its username.

    :param session_factory: Session factory of the test database.
    """
    client = FakeTelegramClient([fake_channel(100, "News", "news")], {100: [fake_message(1)]})
    client.known_ids.clear()
    source_id = _add_channel(session_factory, 100, "news")

    added = asyncio.run(collector.collect_source(client, session_factory, source_id))

    assert added == 1
    assert client.lookups == ["news"]


def test_cycle_continues_after_a_failing_channel(
    session_factory: sessionmaker[Session], no_pause: None
) -> None:
    """Record the error of a broken channel and still collect the others.

    :param session_factory: Session factory of the test database.
    :param no_pause: Fixture that skips the pauses.
    """
    client = FakeTelegramClient(
        [fake_channel(100, "Broken", "broken"), fake_channel(200, "Fine", "fine")],
        {200: [fake_message(1, "works")]},
    )
    client.failing_channels = {100}
    _add_channel(session_factory, 100, "broken")
    _add_channel(session_factory, 200, "fine")

    added = asyncio.run(collector.run_cycle(client, session_factory))

    sources = _sources_by_external_id(session_factory)
    assert added == 1
    assert sources["100"].last_error == "RuntimeError: channel is broken"
    assert sources["100"].collect_cursor is None
    assert sources["200"].last_error is None
    assert sources["200"].collect_cursor == "1"
    with session_factory() as session:
        assert session.scalar(select(func.count(FeedItem.id))) == 1


def test_cycle_looks_up_channels_added_by_link(
    session_factory: sessionmaker[Session], no_pause: None
) -> None:
    """Store the id and title of a linked channel and collect it in the same cycle.

    :param session_factory: Session factory of the test database.
    :param no_pause: Fixture that skips the pauses.
    """
    client = FakeTelegramClient(
        [fake_channel(100, "Data Secrets", "data_secrets"), fake_channel(200, "Chat", "chat", broadcast=False)],
        {100: [fake_message(1, "hello")]},
    )
    _add_link(session_factory, "Data_Secrets")
    _add_link(session_factory, "chat")
    _add_link(session_factory, "nobody_here")

    added = asyncio.run(collector.run_cycle(client, session_factory))

    sources = _sources_by_external_id(session_factory)
    assert added == 1
    assert (sources["100"].title, sources["100"].handle, sources["100"].is_active) == (
        "Data Secrets",
        "data_secrets",
        True,
    )
    assert "not a channel" in sources["@chat"].last_error
    assert "nobody_here" in sources["@nobody_here"].last_error


def test_link_to_a_known_channel_switches_it_on(
    session_factory: sessionmaker[Session], no_pause: None
) -> None:
    """Switch on the stored channel when its link is added, without a second entry.

    :param session_factory: Session factory of the test database.
    :param no_pause: Fixture that skips the pauses.
    """
    old_id = _add_channel(session_factory, 100, None, is_active=False)
    client = FakeTelegramClient([fake_channel(100, "News", "news")], {})
    _add_link(session_factory, "news")

    asyncio.run(collector.run_cycle(client, session_factory))

    sources = _sources_by_external_id(session_factory)
    assert list(sources) == ["100"]
    assert (sources["100"].id, sources["100"].is_active, sources["100"].handle) == (
        old_id,
        True,
        "news",
    )


class StopLoop(Exception):
    """Raised by the fake pause to end an endless collector loop in a test."""


class FlakyTelegramClient(FakeTelegramClient):
    """Fake client whose first connection fails."""

    def __init__(self, channels: list[SimpleNamespace], messages: dict[int, list[Any]]) -> None:
        super().__init__(channels, messages)
        self.connects = 0
        self.first_error: Exception = ConnectionError("Could not connect to proxy")

    async def connect(self) -> None:
        """Fail on the first attempt, then count the connections.

        :raises Exception: ``first_error`` on the first attempt.
        """
        self.connects += 1
        if self.connects == 1:
            raise self.first_error


def _run_endless(
    client: FlakyTelegramClient,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    cycles: int,
) -> None:
    """Run the endless collector until it has waited ``cycles`` whole intervals.

    :param client: Fake client the collector gets instead of a real connection.
    :param session_factory: Session factory of the test database.
    :param monkeypatch: Pytest helper used to replace the connection and the pauses.
    :param cycles: Number of cycles to run.
    :raises StopLoop: Always, after the last cycle; the caller expects it.
    """
    interval = 3600
    settings = SimpleNamespace(poll_interval_seconds=interval, media_dir=None, backfill_limit=None)
    waited = [0.0]
    # The pause between cycles is measured on this clock; the fake pauses move it.
    monkeypatch.setattr(loop_timing, "wall_clock", lambda: waited[0])

    @asynccontextmanager
    async def fake_authorized_client(_settings: Any) -> AsyncIterator[FlakyTelegramClient]:
        """Connect the fake client and yield it instead of connecting to Telegram.

        :param _settings: Runtime settings, not used.
        :return: Async iterator that yields the fake client.
        """
        await client.connect()
        yield client

    async def fake_sleep(seconds: float) -> None:
        """Skip every pause and stop the loop after the last cycle.

        :param seconds: Requested pause.
        :raises StopLoop: After ``cycles`` whole intervals.
        """
        if seconds >= config.TELEGRAM_CHANNEL_PAUSE_SECONDS * 10:
            waited[0] += seconds
            if waited[0] >= interval * cycles:
                raise StopLoop

    monkeypatch.setattr(collector, "authorized_client", fake_authorized_client)
    monkeypatch.setattr(collector.asyncio, "sleep", fake_sleep)
    asyncio.run(collector.run_collector(settings, session_factory))


def test_endless_collector_survives_a_failed_cycle(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log a failed cycle, connect anew for the next cycle and collect in it.

    The channel was collected before, so the new-source checks between the cycles do not
    connect.

    :param session_factory: Session factory of the test database.
    :param monkeypatch: Pytest helper used to replace the connection and the pauses.
    :param caplog: Pytest helper that captures log records.
    """
    client = FlakyTelegramClient([fake_channel(200, "Fine", "fine")], {200: [fake_message(1)]})
    _add_channel(session_factory, 200, "fine", last_error="ConnectionError: earlier")

    with caplog.at_level("ERROR", logger=collector.logger.name), pytest.raises(StopLoop):
        _run_endless(client, session_factory, monkeypatch, cycles=2)

    assert "Telegram cycle failed" in caplog.text
    assert client.connects == 2
    with session_factory() as session:
        assert session.scalar(select(func.count(FeedItem.id))) == 1


def test_new_channel_is_collected_between_cycles(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Collect a channel added by link at the next minute check, not after the interval.

    :param session_factory: Session factory of the test database.
    :param monkeypatch: Pytest helper used to replace the connection and the pauses.
    """
    client = FlakyTelegramClient([fake_channel(100, "News", "news")], {100: [fake_message(1)]})
    client.connects = 1  # The first connection works.
    _add_link(session_factory, "news")

    with pytest.raises(StopLoop):
        _run_endless(client, session_factory, monkeypatch, cycles=1)

    # The cycle collected the channel; the checks after it found nothing new.
    assert client.connects == 2
    assert client.lookups == ["news"]
    with session_factory() as session:
        assert session.scalar(select(func.count(FeedItem.id))) == 1


def test_endless_collector_stops_when_signed_out(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop the endless collector when Telegram signs the session out.

    :param session_factory: Session factory of the test database.
    :param monkeypatch: Pytest helper used to replace the connection and the pauses.
    """
    client = FlakyTelegramClient([fake_channel(200, "Fine", "fine")], {})
    client.first_error = UnauthorizedError(None, "AUTH_KEY_UNREGISTERED")

    with pytest.raises(UnauthorizedError):
        _run_endless(client, session_factory, monkeypatch, cycles=2)

    assert client.connects == 1


def test_first_collection_follows_the_backfill_setting(
    session_factory: sessionmaker[Session],
) -> None:
    """Ask Telegram for ALPHEUS_BACKFILL_LIMIT messages at the first collection only.

    :param session_factory: Session factory of the test database.
    """
    messages = [fake_message(1, "one"), fake_message(2, "two"), fake_message(3, "three")]
    client = FakeTelegramClient([fake_channel(100, "News", "news")], {100: messages})
    source_id = _add_channel(session_factory, 100, "news")

    asyncio.run(collector.collect_source(client, session_factory, source_id, backfill_limit=2))
    asyncio.run(collector.collect_source(client, session_factory, source_id, backfill_limit=2))

    assert [call["limit"] for call in client.calls] == [2, config.TELEGRAM_BATCH_LIMIT]


def test_cycle_fails_when_no_channel_is_collected(
    session_factory: sessionmaker[Session], no_pause: None
) -> None:
    """Report a failed cycle when every channel fails, so the sidebar shows the problem.

    :param session_factory: Session factory of the test database.
    :param no_pause: Fixture that skips the pauses.
    """
    client = FakeTelegramClient([fake_channel(100, "Broken", "broken")], {})
    client.failing_channels = {100}
    _add_channel(session_factory, 100, "broken")

    with pytest.raises(collector.TelegramCycleError, match="1 tried"):
        asyncio.run(collector.run_cycle(client, session_factory))


def test_cycle_without_switched_on_channels_succeeds(
    session_factory: sessionmaker[Session], no_pause: None
) -> None:
    """A cycle with nothing to collect is not a failure.

    :param session_factory: Session factory of the test database.
    :param no_pause: Fixture that skips the pauses.
    """
    client = FakeTelegramClient([], {})

    assert asyncio.run(collector.run_cycle(client, session_factory)) == 0
