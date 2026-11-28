"""Tests of loading older posts of one channel on the reader's request."""

from __future__ import annotations

import asyncio

import pytest
from factories import fake_message, vk_post
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from test_telegram_collector import FakeTelegramClient, _add_channel, fake_channel
from test_vk_collector import FakeVkClient

from alpheus import config
from alpheus.db.models import FeedItem, OlderPostsRequest, Source
from alpheus.db.types import utc_now
from alpheus.exceptions import VkApiError
from alpheus.sources.older_posts import (
    OlderPostsError,
    oldest_stored_id,
    pending_source_ids,
    request_older,
    status_by_source,
)
from alpheus.telegram import collector as telegram_collector
from alpheus.vk import collector as vk_collector


@pytest.fixture()
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the pauses between Telegram channels.

    :param monkeypatch: Pytest helper used to replace ``asyncio.sleep``.
    """

    async def no_sleep(seconds: float) -> None:
        """Replace ``asyncio.sleep`` so the test does not wait.

        :param seconds: Requested pause, ignored.
        """

    monkeypatch.setattr(telegram_collector.asyncio, "sleep", no_sleep)


def _add_source(session_factory: sessionmaker[Session], platform: str, post_ids: list[int]) -> int:
    """Store a source with posts of the given platform ids.

    :param session_factory: Session factory of the test database.
    :param platform: Platform of the source.
    :param post_ids: Platform ids of its stored posts.
    :return: Id of the source.
    """
    with session_factory() as session:
        number = session.scalar(select(func.count()).select_from(Source)) + 1
        source = Source(platform=platform, external_id=str(number), title="Channel")
        session.add(source)
        session.flush()
        for post_id in post_ids:
            session.add(
                FeedItem(
                    source_id=source.id,
                    external_id=str(post_id),
                    url=f"https://example.org/{post_id}",
                    published_at=utc_now(),
                )
            )
        session.commit()
        return source.id


def _item_count(session_factory: sessionmaker[Session], source_id: int) -> int:
    """Count the stored posts of a source.

    :param session_factory: Session factory of the test database.
    :param source_id: Id of the source.
    :return: Number of posts.
    """
    with session_factory() as session:
        return session.scalar(
            select(func.count()).select_from(FeedItem).where(FeedItem.source_id == source_id)
        )


def test_oldest_stored_id_compares_numbers(session_factory: sessionmaker[Session]) -> None:
    """Compare ids as numbers, not as text ("9" is older than "10").

    :param session_factory: Session factory of the test database.
    """
    source_id = _add_source(session_factory, config.PLATFORM_TELEGRAM, [10, 9, 120])
    with session_factory() as session:
        assert oldest_stored_id(session, source_id) == 9


def test_request_is_refused_where_nothing_older_can_come(
    session_factory: sessionmaker[Session],
) -> None:
    """Refuse a site feed, a source without posts and an unknown source.

    :param session_factory: Session factory of the test database.
    """
    feed_id = _add_source(session_factory, config.PLATFORM_RSS, [1])
    empty_id = _add_source(session_factory, config.PLATFORM_TELEGRAM, [])
    with session_factory() as session:
        with pytest.raises(OlderPostsError, match="Sites"):
            request_older(session, feed_id)
        with pytest.raises(OlderPostsError, match="no posts yet"):
            request_older(session, empty_id)
        with pytest.raises(LookupError):
            request_older(session, 999)


def test_request_states(session_factory: sessionmaker[Session]) -> None:
    """Keep a waiting request, renew a finished one and refuse after the channel's start.

    :param session_factory: Session factory of the test database.
    """
    source_id = _add_source(session_factory, config.PLATFORM_VK, [5])
    with session_factory() as session:
        first = request_older(session, source_id)
        first_time = first.requested_at
        assert request_older(session, source_id).requested_at == first_time
        session.commit()
    assert pending_source_ids(session_factory, config.PLATFORM_VK) == [source_id]
    assert pending_source_ids(session_factory, config.PLATFORM_TELEGRAM) == []

    with session_factory() as session:
        request = session.get(OlderPostsRequest, source_id)
        request.status = config.OLDER_STATUS_FAILED
        request.error = "boom"
        session.commit()
        renewed = request_older(session, source_id)
        assert (renewed.status, renewed.error) == (config.OLDER_STATUS_PENDING, None)
        renewed.status = config.OLDER_STATUS_EXHAUSTED
        session.commit()
        with pytest.raises(OlderPostsError, match="no older posts"):
            request_older(session, source_id)
        assert status_by_source(session) == {source_id: config.OLDER_STATUS_EXHAUSTED}


def test_telegram_loads_older_messages_until_the_start(
    session_factory: sessionmaker[Session], no_pause: None
) -> None:
    """Load 50 older messages per request and report the channel's start.

    :param session_factory: Session factory of the test database.
    :param no_pause: Fixture that skips the pauses.
    """
    messages = [fake_message(message_id, f"post {message_id}") for message_id in range(1, 121)]
    client = FakeTelegramClient([fake_channel(100, "News", "news")], {100: messages})
    source_id = _add_channel(session_factory, 100, "news")
    asyncio.run(telegram_collector.collect_source(client, session_factory, source_id))
    assert _item_count(session_factory, source_id) == config.TELEGRAM_BACKFILL_LIMIT

    for expected_status in (config.OLDER_STATUS_DONE, config.OLDER_STATUS_EXHAUSTED):
        with session_factory() as session:
            request_older(session, source_id)
            session.commit()
        ids = pending_source_ids(session_factory, config.PLATFORM_TELEGRAM)
        asyncio.run(telegram_collector._collect_older_sources(client, session_factory, ids, None))
        with session_factory() as session:
            assert session.get(OlderPostsRequest, source_id).status == expected_status

    assert client.calls[1]["offset_id"] == 71
    assert client.calls[1]["limit"] == config.OLDER_POSTS_LIMIT
    assert _item_count(session_factory, source_id) == 120
    with session_factory() as session:
        source = session.get(Source, source_id)
        request = session.get(OlderPostsRequest, source_id)
    # The regular position stays at the newest message.
    assert source.collect_cursor == "120"
    assert request.added_count == 20


def test_telegram_failure_is_stored_on_the_request(
    session_factory: sessionmaker[Session], no_pause: None
) -> None:
    """Store a failed request so the reader can see it and ask again.

    :param session_factory: Session factory of the test database.
    :param no_pause: Fixture that skips the pauses.
    """
    client = FakeTelegramClient([fake_channel(100, "News", "news")], {100: [fake_message(5)]})
    source_id = _add_channel(session_factory, 100, "news")
    asyncio.run(telegram_collector.collect_source(client, session_factory, source_id))
    with session_factory() as session:
        request_older(session, source_id)
        session.commit()
    client.failing_channels.add(100)

    added = asyncio.run(
        telegram_collector._collect_older_sources(client, session_factory, [source_id], None)
    )

    assert added == 0
    with session_factory() as session:
        request = session.get(OlderPostsRequest, source_id)
    assert request.status == config.OLDER_STATUS_FAILED
    assert "channel is broken" in request.error


def _add_community(session_factory: sessionmaker[Session], group_id: int) -> int:
    """Store a VK community source.

    :param session_factory: Session factory of the test database.
    :param group_id: Id of the community.
    :return: Id of the source.
    """
    with session_factory() as session:
        source = Source(platform=config.PLATFORM_VK, external_id=str(group_id), title="Club")
        session.add(source)
        session.commit()
        return source.id


def test_vk_loads_older_posts_until_the_wall_ends(session_factory: sessionmaker[Session]) -> None:
    """Load older posts below the stored ones, skip the pinned one, then report the end.

    :param session_factory: Session factory of the test database.
    """
    posts = [vk_post(post_id, f"post {post_id}") for post_id in range(1, 131)]
    posts.append(vk_post(500, "pinned rules", is_pinned=1))
    client = FakeVkClient([], {-7: posts})
    source_id = _add_community(session_factory, 7)
    asyncio.run(vk_collector.collect_source(client, session_factory, source_id))
    first_count = _item_count(session_factory, source_id)

    statuses = []
    for _ in range(3):
        with session_factory() as session:
            request_older(session, source_id)
            session.commit()
        asyncio.run(vk_collector.collect_older_requests(client, session_factory))
        with session_factory() as session:
            statuses.append(session.get(OlderPostsRequest, source_id).status)
        if statuses[-1] == config.OLDER_STATUS_EXHAUSTED:
            break

    assert statuses[-1] == config.OLDER_STATUS_EXHAUSTED
    assert statuses[0] == config.OLDER_STATUS_DONE
    # Every post of the wall is stored once, the pinned one included from the first run.
    assert _item_count(session_factory, source_id) == 131
    assert first_count < 131
    with session_factory() as session:
        texts = set(session.scalars(select(FeedItem.text).where(FeedItem.source_id == source_id)))
    assert "post 1" in texts


def test_vk_rejected_token_stops_the_check(session_factory: sessionmaker[Session]) -> None:
    """Raise a rejected token, after storing the failure on the request.

    :param session_factory: Session factory of the test database.
    """
    client = FakeVkClient([], {-7: [vk_post(3)]})
    source_id = _add_community(session_factory, 7)
    asyncio.run(vk_collector.collect_source(client, session_factory, source_id))
    with session_factory() as session:
        request_older(session, source_id)
        session.commit()
    client.errors[-7] = VkApiError(config.VK_ERROR_AUTH_FAILED, "User authorization failed")

    with pytest.raises(VkApiError):
        asyncio.run(vk_collector.collect_older_requests(client, session_factory))
    with session_factory() as session:
        assert session.get(OlderPostsRequest, source_id).status == config.OLDER_STATUS_FAILED


def test_api_asks_for_older_posts(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Store a request through the API and show its state on the source.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    channel_id = _add_source(session_factory, config.PLATFORM_TELEGRAM, [3])
    feed_id = _add_source(session_factory, config.PLATFORM_RSS, [3])

    response = api_client.post(f"/api/sources/{channel_id}/older")
    refused = api_client.post(f"/api/sources/{feed_id}/older")
    missing = api_client.post("/api/sources/999/older")
    listed = {source["id"]: source for source in api_client.get("/api/sources").json()}

    assert response.status_code == 200
    assert response.json()["older_status"] == config.OLDER_STATUS_PENDING
    assert refused.status_code == 409
    assert missing.status_code == 404
    assert listed[channel_id]["older_status"] == config.OLDER_STATUS_PENDING
    assert listed[feed_id]["older_status"] is None
