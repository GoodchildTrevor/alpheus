"""Tests of the VK collector with a fake API client."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from factories import vk_post
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.collection import loop_timing
from alpheus.db.models import FeedItem, Source
from alpheus.exceptions import VkApiError
from alpheus.sources.sync import AddOutcome
from alpheus.vk import collector
from alpheus.vk.collector import SkipReason


class FakeVkClient:
    """Stand-in for the VK client methods the collector uses."""

    def __init__(
        self, groups: list[dict[str, Any]], walls: dict[int, list[dict[str, Any]]]
    ) -> None:
        self.groups = groups
        self.walls = walls
        self.wall_calls: list[dict[str, int]] = []
        self.errors: dict[int, Exception] = {}
        self.list_calls = 0
        self.lookups: list[str] = []

    async def get_groups(self) -> list[dict[str, Any]]:
        """Return the configured communities, like ``groups.get`` with a user token.

        :return: Community objects.
        """
        self.list_calls += 1
        return list(self.groups)

    async def get_group(self, ref: str) -> dict[str, Any] | None:
        """Find a configured community by id or short name, like ``groups.getById``.

        :param ref: Id or short name.
        :return: The community, or ``None`` when there is no such community.
        """
        self.lookups.append(ref)
        for candidate in self.groups:
            if ref in (str(candidate["id"]), candidate.get("screen_name")):
                return candidate
        return None

    async def get_wall(self, owner_id: int, *, count: int, offset: int = 0) -> list[dict[str, Any]]:
        """Return a wall page like VK does: the pinned post first, then newest first.

        :param owner_id: Id of the wall owner.
        :param count: Number of posts to return.
        :param offset: Number of posts to skip.
        :return: The requested page.
        :raises Exception: The error configured for this wall, if any.
        """
        self.wall_calls.append({"owner_id": owner_id, "count": count, "offset": offset})
        if owner_id in self.errors:
            raise self.errors[owner_id]
        posts = self.walls.get(owner_id, [])
        pinned = [post for post in posts if post.get("is_pinned")]
        regular = sorted(
            (post for post in posts if not post.get("is_pinned")),
            key=lambda post: post["id"],
            reverse=True,
        )
        return (pinned + regular)[offset : offset + count]


def group(group_id: int, name: str, screen_name: str = "", **fields: Any) -> dict[str, Any]:
    """Build a community object like ``groups.get`` returns it.

    :param group_id: Id of the community.
    :param name: Title of the community.
    :param screen_name: Short name of the community.
    :param fields: Extra fields such as ``deactivated``.
    :return: The community object.
    """
    return {"id": group_id, "name": name, "screen_name": screen_name, **fields}


def sources_by_external_id(session_factory: sessionmaker[Session]) -> dict[str, Source]:
    """Load all sources keyed by their platform id.

    :param session_factory: Session factory of the test database.
    :return: Sources by ``external_id``.
    """
    with session_factory() as session:
        return {source.external_id: source for source in session.scalars(select(Source))}


def switch_on_all(session_factory: sessionmaker[Session]) -> None:
    """Switch on every stored source, as the reader would in the interface.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        for source in session.scalars(select(Source)):
            source.is_active = True
        session.commit()


def stored_texts(session_factory: sessionmaker[Session]) -> list[str]:
    """Load the texts of all stored items, oldest first.

    :param session_factory: Session factory of the test database.
    :return: Item texts.
    """
    with session_factory() as session:
        return list(session.scalars(select(FeedItem.text).order_by(FeedItem.published_at)))


def test_sync_imports_communities_switched_off(session_factory: sessionmaker[Session]) -> None:
    """Import the communities as switched-off sources and leave out blocked ones.

    :param session_factory: Session factory of the test database.
    """
    client = FakeVkClient(
        [
            group(10, "News", "news"),
            group(20, "Dead", "dead", deactivated="banned"),
            group(30, "Bare"),
        ],
        {},
    )

    created = asyncio.run(collector.sync_sources(client, session_factory))

    sources = sources_by_external_id(session_factory)
    assert created == 2
    assert set(sources) == {"10", "30"}
    assert sources["10"].platform == config.PLATFORM_VK
    assert sources["10"].handle == "news"
    assert sources["10"].url == "https://vk.com/news"
    assert sources["10"].is_active is False
    assert sources["30"].handle is None
    assert sources["30"].url == "https://vk.com/club30"


def test_sync_updates_titles_and_switches_off_left_communities(
    session_factory: sessionmaker[Session],
) -> None:
    """Refresh a renamed community and switch off one the account left.

    :param session_factory: Session factory of the test database.
    """
    client = FakeVkClient([group(10, "News", "news"), group(30, "Old", "old")], {})
    asyncio.run(collector.sync_sources(client, session_factory))
    switch_on_all(session_factory)

    client.groups = [group(10, "News 2", "news2")]
    created = asyncio.run(collector.sync_sources(client, session_factory))

    sources = sources_by_external_id(session_factory)
    assert created == 0
    assert sources["10"].title == "News 2"
    assert sources["10"].url == "https://vk.com/news2"
    assert sources["10"].is_active is True
    assert sources["30"].is_active is False


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("apiclub", "apiclub"),
        ("  https://vk.com/apiclub?w=wall-1_2  ", "apiclub"),
        ("vk.com/club1/", "club1"),
        ("HTTPS://M.VK.RU/public1#top", "public1"),
        ("-123", "123"),
        ("123", "123"),
        ("   ", ""),
    ],
)
def test_normalize_ref(text: str, expected: str) -> None:
    """Strip addresses down to the short name or id that ``groups.getById`` accepts.

    :param text: The community as the reader wrote it.
    :param expected: The expected short name or id.
    """
    assert collector.normalize_ref(text) == expected


def test_add_stores_named_communities_switched_on(session_factory: sessionmaker[Session]) -> None:
    """Add new communities, switch on known ones, and skip what cannot be read.

    :param session_factory: Session factory of the test database.
    """
    client = FakeVkClient([group(20, "Old title", "old"), group(30, "Fine", "fine")], {})
    asyncio.run(collector.sync_sources(client, session_factory))
    with session_factory() as session:
        session.scalars(select(Source).where(Source.external_id == "30")).one().is_active = True
        session.commit()
    client.groups = [
        group(10, "News", "news"),
        group(20, "New title", "old"),
        group(30, "Fine", "fine"),
        group(40, "Private", "private", is_closed=1),
        group(50, "Dead", "dead", deactivated="banned"),
    ]
    refs = ["https://vk.com/news?w=wall-10_1", "-20", "fine", "private", "dead", "missing", "  "]

    results = asyncio.run(collector.add_sources(client, session_factory, refs))

    assert [(result.ref, result.outcome, result.title) for result in results] == [
        (refs[0], AddOutcome.ADDED, "News"),
        ("-20", AddOutcome.SWITCHED_ON, "New title"),
        ("fine", AddOutcome.ALREADY_ON, "Fine"),
        ("private", SkipReason.CLOSED, "Private"),
        ("dead", SkipReason.BLOCKED, "Dead"),
        ("missing", SkipReason.NOT_FOUND, None),
        ("  ", SkipReason.NOT_FOUND, None),
    ]
    assert client.lookups == ["news", "20", "fine", "private", "dead", "missing"]
    sources = sources_by_external_id(session_factory)
    assert set(sources) == {"10", "20", "30"}
    assert all(source.is_active for source in sources.values())
    assert sources["10"].url == "https://vk.com/news"
    assert sources["20"].title == "New title"


def test_cycle_does_not_ask_for_the_community_list(
    session_factory: sessionmaker[Session],
) -> None:
    """Collect without ``groups.get``, which fails with any token but a user token.

    :param session_factory: Session factory of the test database.
    """
    client = FakeVkClient([group(10, "News", "news")], {-10: [vk_post(1, "one")]})
    asyncio.run(collector.add_sources(client, session_factory, ["news"]))

    added = asyncio.run(collector.run_cycle(client, session_factory, 1800))

    assert added == 1
    assert client.list_calls == 0


def test_collect_reads_first_page_then_only_new_posts(
    session_factory: sessionmaker[Session],
) -> None:
    """Store the newest posts first, then only posts after the stored position.

    :param session_factory: Session factory of the test database.
    """
    wall = [vk_post(1, "one"), vk_post(2, "two"), vk_post(3, "three")]
    client = FakeVkClient([group(10, "News", "news")], {-10: wall})
    asyncio.run(collector.sync_sources(client, session_factory))
    source_id = sources_by_external_id(session_factory)["10"].id

    first = asyncio.run(collector.collect_source(client, session_factory, source_id))
    wall.extend([vk_post(4, "four"), vk_post(5, "Buy now", marked_as_ads=1)])
    second = asyncio.run(collector.collect_source(client, session_factory, source_id))
    third = asyncio.run(collector.collect_source(client, session_factory, source_id))

    assert (first, second, third) == (3, 1, 0)
    assert client.wall_calls == [
        {"owner_id": -10, "count": config.VK_WALL_PAGE_SIZE, "offset": 0}
    ] * 3
    assert stored_texts(session_factory) == ["one", "two", "three", "four"]
    source = sources_by_external_id(session_factory)["10"]
    # The skipped advertising post 5 still moves the position forward.
    assert source.collect_cursor == "5"
    assert source.last_collected_at is not None
    assert source.last_error is None


def test_collect_reads_more_pages_until_the_stored_position(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Page through the wall when more new posts exist than one page holds.

    :param session_factory: Session factory of the test database.
    :param monkeypatch: Pytest helper used to shrink the page size.
    """
    monkeypatch.setattr(config, "VK_WALL_PAGE_SIZE", 2)
    wall = [vk_post(1, "post 1"), vk_post(2, "post 2")]
    client = FakeVkClient([group(10, "News", "news")], {-10: wall})
    asyncio.run(collector.sync_sources(client, session_factory))
    source_id = sources_by_external_id(session_factory)["10"].id
    asyncio.run(collector.collect_source(client, session_factory, source_id))
    client.wall_calls.clear()

    wall.extend(vk_post(number, f"post {number}") for number in range(3, 8))
    added = asyncio.run(collector.collect_source(client, session_factory, source_id))

    assert added == 5
    assert [call["offset"] for call in client.wall_calls] == [0, 2, 4]
    assert stored_texts(session_factory) == [f"post {number}" for number in range(1, 8)]


def test_old_pinned_post_does_not_stop_the_paging(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ignore an old pinned post when deciding whether the stored position is reached.

    :param session_factory: Session factory of the test database.
    :param monkeypatch: Pytest helper used to shrink the page size.
    """
    monkeypatch.setattr(config, "VK_WALL_PAGE_SIZE", 2)
    wall = [vk_post(1, "pinned", is_pinned=1), vk_post(5, "five"), vk_post(6, "six")]
    client = FakeVkClient([group(10, "News", "news")], {-10: wall})
    asyncio.run(collector.sync_sources(client, session_factory))
    with session_factory() as session:
        source = session.scalars(select(Source)).one()
        source.collect_cursor = "4"
        session.commit()
        source_id = source.id

    added = asyncio.run(collector.collect_source(client, session_factory, source_id))

    assert added == 2
    assert [call["offset"] for call in client.wall_calls] == [0, 2]
    assert stored_texts(session_factory) == ["five", "six"]


def test_cycle_collects_only_switched_on_sources_and_survives_an_error(
    session_factory: sessionmaker[Session],
) -> None:
    """Skip switched-off communities, store an error and collect the rest.

    :param session_factory: Session factory of the test database.
    """
    client = FakeVkClient(
        [group(10, "Closed", "closed"), group(20, "Fine", "fine"), group(30, "Not picked", "np")],
        {-20: [vk_post(1, "works", owner_id=-20)], -30: [vk_post(1, "ignored", owner_id=-30)]},
    )
    client.errors[-10] = VkApiError(15, "Access denied")
    asyncio.run(collector.sync_sources(client, session_factory))
    with session_factory() as session:
        for source in session.scalars(select(Source).where(Source.external_id.in_(["10", "20"]))):
            source.is_active = True
        session.commit()

    added = asyncio.run(collector.run_cycle(client, session_factory, 1800))

    sources = sources_by_external_id(session_factory)
    assert added == 1
    assert [call["owner_id"] for call in client.wall_calls] == [-10, -20]
    assert sources["10"].last_error == "VkApiError: VK API error 15: Access denied"
    assert sources["20"].last_error is None
    assert sources["30"].last_collected_at is None
    assert stored_texts(session_factory) == ["works"]


def test_used_up_daily_limit_ends_the_cycle_quietly(session_factory: sessionmaker[Session]) -> None:
    """Stop the batch at the daily limit without raising and without further calls.

    :param session_factory: Session factory of the test database.
    """
    client = FakeVkClient(
        [group(10, "First", "first"), group(20, "Second", "second"), group(30, "Third", "third")],
        {-10: [vk_post(1, owner_id=-10)], -30: [vk_post(2, owner_id=-30)]},
    )
    client.errors[-20] = VkApiError(config.VK_ERROR_RATE_LIMIT_REACHED, "Rate limit reached")
    asyncio.run(collector.sync_sources(client, session_factory))
    switch_on_all(session_factory)

    added = asyncio.run(collector.run_cycle(client, session_factory, 1800))

    assert added == 1
    assert [call["owner_id"] for call in client.wall_calls] == [-10, -20]


def test_cycle_without_any_collected_source_fails(session_factory: sessionmaker[Session]) -> None:
    """Fail the cycle when no community could be collected, so the status shows a failure.

    :param session_factory: Session factory of the test database.
    """
    client = FakeVkClient(
        [group(10, "First", "first"), group(20, "Second", "second")],
        {-20: [vk_post(1, owner_id=-20)]},
    )
    client.errors[-10] = VkApiError(config.VK_ERROR_RATE_LIMIT_REACHED, "Rate limit reached")
    asyncio.run(collector.sync_sources(client, session_factory))
    switch_on_all(session_factory)

    with pytest.raises(collector.VkCycleError):
        asyncio.run(collector.run_cycle(client, session_factory, 1800))

    assert [call["owner_id"] for call in client.wall_calls] == [-10]


def test_rejected_token_stops_the_collector(session_factory: sessionmaker[Session]) -> None:
    """Raise when VK rejects the token, because no later call can work.

    :param session_factory: Session factory of the test database.
    """
    client = FakeVkClient([group(10, "First", "first"), group(20, "Second", "second")], {})
    client.errors[-10] = VkApiError(config.VK_ERROR_AUTH_FAILED, "User authorization failed")
    asyncio.run(collector.sync_sources(client, session_factory))
    switch_on_all(session_factory)

    with pytest.raises(VkApiError) as error:
        asyncio.run(collector.run_cycle(client, session_factory, 1800))

    assert error.value.code == config.VK_ERROR_AUTH_FAILED
    assert [call["owner_id"] for call in client.wall_calls] == [-10]


def test_new_sources_are_collected_between_cycles(session_factory: sessionmaker[Session]) -> None:
    """Collect only sources that are switched on, never collected and not failed.

    :param session_factory: Session factory of the test database.
    """
    client = FakeVkClient(
        [group(10, "Collected", "a"), group(20, "Just picked", "b"), group(30, "Off", "c"),
         group(40, "Failed before", "d")],
        {-10: [vk_post(1, "old", owner_id=-10)], -20: [vk_post(2, "fresh", owner_id=-20)]},
    )
    asyncio.run(collector.sync_sources(client, session_factory))
    with session_factory() as session:
        sources = {source.external_id: source for source in session.scalars(select(Source))}
        sources["10"].is_active = True
        sources["20"].is_active = True
        sources["40"].is_active = True
        sources["40"].last_error = "VkApiError: VK API error 15: Access denied"
        session.commit()
        collected_id = sources["10"].id
    asyncio.run(collector.collect_source(client, session_factory, collected_id))
    client.wall_calls.clear()

    added = asyncio.run(collector.collect_new_sources(client, session_factory))

    assert added == 1
    assert [call["owner_id"] for call in client.wall_calls] == [-20]
    assert stored_texts(session_factory) == ["old", "fresh"]


def test_budget_warning(caplog: pytest.LogCaptureFixture) -> None:
    """Warn only when the planned number of calls per day exceeds the budget.

    :param caplog: Pytest helper that captures log records.
    """
    with caplog.at_level("WARNING", logger=collector.logger.name):
        collector._warn_if_over_budget(10, 1800)
        assert caplog.records == []

        collector._warn_if_over_budget(200, 1800)
        assert config.ENV_VK_POLL_INTERVAL_SECONDS in caplog.text


class StopLoop(Exception):
    """Raised by the fake pause to end an endless collector loop in a test."""


def _run_endless(
    monkeypatch: pytest.MonkeyPatch, cycle_errors: list[Exception | None], steps: list[str]
) -> None:
    """Run the endless VK collector with fake steps until the error list is used up.

    The pause between cycles is 120 s, so two checks for new sources run between cycles.

    :param monkeypatch: Pytest helper used to replace the client, the steps and the pauses.
    :param cycle_errors: Error to raise in each cycle, ``None`` for a cycle that works.
    :param steps: List that receives the names of the steps that ran, in order.
    :raises StopLoop: After the last cycle; the caller expects it.
    """
    settings = SimpleNamespace(vk_poll_interval_seconds=120, backfill_limit=None)

    @asynccontextmanager
    async def fake_open_client(_settings: Any) -> AsyncIterator[object]:
        """Yield a placeholder client instead of opening a connection.

        :param _settings: Runtime settings, not used.
        :return: Async iterator that yields the placeholder.
        """
        yield object()

    async def fake_cycle(
        _client: Any, _session_factory: Any, _interval: int, _backfill_limit: int | None
    ) -> int:
        """Record the cycle and raise its configured error.

        :param _client: Client, not used.
        :param _session_factory: Session factory, not used.
        :param _interval: Pause between cycles, not used.
        :param _backfill_limit: First-collection depth, not used.
        :return: Number of items added, always 0.
        :raises Exception: The error configured for this cycle.
        """
        steps.append("cycle")
        error = cycle_errors[steps.count("cycle") - 1]
        if error is not None:
            raise error
        return 0

    async def fake_new_sources(
        _client: Any, _session_factory: Any, _backfill_limit: int | None
    ) -> int:
        """Record the check for newly switched-on sources.

        :param _client: Client, not used.
        :param _session_factory: Session factory, not used.
        :param _backfill_limit: First-collection depth, not used.
        :return: Number of items added, always 0.
        """
        steps.append("new")
        return 0

    now = [0.0]

    async def fake_sleep(seconds: float) -> None:
        """Move the fake clock instead of waiting; stop once every configured cycle ran.

        :param seconds: Requested pause.
        :raises StopLoop: When all cycles ran.
        """
        if steps.count("cycle") == len(cycle_errors):
            raise StopLoop
        now[0] += seconds

    monkeypatch.setattr(collector, "open_client", fake_open_client)
    monkeypatch.setattr(collector, "run_cycle", fake_cycle)
    monkeypatch.setattr(collector, "collect_new_sources", fake_new_sources)
    monkeypatch.setattr(loop_timing.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(loop_timing, "wall_clock", lambda: now[0])
    asyncio.run(collector.run_collector(settings, None))


def test_endless_collector_survives_a_failed_cycle(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Log a failed cycle and run the next one.

    :param monkeypatch: Pytest helper used to replace the client, the steps and the pauses.
    :param caplog: Pytest helper that captures log records.
    """
    steps: list[str] = []

    with caplog.at_level("ERROR", logger=collector.logger.name), pytest.raises(StopLoop):
        _run_endless(monkeypatch, [RuntimeError("database is locked"), None], steps)

    assert "VK cycle failed" in caplog.text
    assert steps == ["cycle", "new", "new", "cycle"]


def test_endless_collector_stops_on_a_rejected_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop the endless collector when VK rejects the token.

    :param monkeypatch: Pytest helper used to replace the client, the steps and the pauses.
    """
    error = VkApiError(config.VK_ERROR_AUTH_FAILED, "User authorization failed")

    steps: list[str] = []

    with pytest.raises(VkApiError):
        _run_endless(monkeypatch, [error, None], steps)

    assert steps == ["cycle"]


def test_warn_when_more_new_posts_than_the_pages_hold(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log a warning when the page limit is reached before the stored position.

    :param session_factory: Session factory of the test database.
    :param monkeypatch: Pytest helper used to make the pages small.
    :param caplog: Pytest helper that captures log records.
    """
    monkeypatch.setattr(config, "VK_WALL_PAGE_SIZE", 2)
    monkeypatch.setattr(config, "VK_WALL_MAX_PAGES", 2)
    client = FakeVkClient(
        [group(10, "First", "first")],
        {-10: [vk_post(post_id, owner_id=-10) for post_id in range(1, 7)]},
    )
    asyncio.run(collector.sync_sources(client, session_factory))
    switch_on_all(session_factory)
    with session_factory() as session:
        source = session.scalar(select(Source))
        source.collect_cursor = "0"
        session.commit()
        source_id = source.id

    with caplog.at_level("WARNING", logger=collector.logger.name):
        asyncio.run(collector.collect_source(client, session_factory, source_id))

    assert "the older ones are skipped" in caplog.text


def test_first_collection_follows_the_backfill_setting(
    session_factory: sessionmaker[Session],
) -> None:
    """Ask VK for ALPHEUS_BACKFILL_LIMIT posts at the first collection, full pages later.

    :param session_factory: Session factory of the test database.
    """
    wall = [vk_post(1, "one"), vk_post(2, "two"), vk_post(3, "three")]
    client = FakeVkClient([group(10, "News", "news")], {-10: wall})
    asyncio.run(collector.sync_sources(client, session_factory))
    source_id = sources_by_external_id(session_factory)["10"].id

    first = asyncio.run(
        collector.collect_source(client, session_factory, source_id, backfill_limit=2)
    )
    asyncio.run(collector.collect_source(client, session_factory, source_id, backfill_limit=2))

    assert first == 2
    assert [call["count"] for call in client.wall_calls] == [2, config.VK_WALL_PAGE_SIZE]
