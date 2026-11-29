"""Tests of loading older posts of one channel on the reader's request."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from factories import fake_message, vk_post
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from test_telegram_collector import FakeTelegramClient, _add_channel, fake_channel
from test_vk_collector import FakeVkClient

from alpheus import config
from alpheus.db.models import FeedItem, FeedItemState, OlderPostsRequest, Source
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


def _store_saved_post(session_factory: sessionmaker[Session], source_id: int, post_id: int) -> None:
    """Store one old post of a source as saved, like the settings import does.

    :param session_factory: Session factory of the test database.
    :param source_id: Id of the source.
    :param post_id: Platform id of the post.
    """
    with session_factory() as session:
        item = FeedItem(
            source_id=source_id,
            external_id=str(post_id),
            url=f"https://example.org/{post_id}",
            published_at=utc_now(),
        )
        session.add(item)
        session.flush()
        session.add(FeedItemState(item_id=item.id, is_saved=True))
        session.commit()


def _stored_ids(session_factory: sessionmaker[Session], source_id: int) -> set[int]:
    """Return the platform ids of the stored posts of a source.

    :param session_factory: Session factory of the test database.
    :param source_id: Id of the source.
    :return: The ids as numbers.
    """
    with session_factory() as session:
        rows = session.scalars(select(FeedItem.external_id).where(FeedItem.source_id == source_id))
        return {int(row) for row in rows}


def _ask_older_vk(
    client: FakeVkClient, session_factory: sessionmaker[Session], source_id: int
) -> None:
    """Store one request for older posts and let the VK collector handle it.

    :param client: Fake VK client.
    :param session_factory: Session factory of the test database.
    :param source_id: Id of the source.
    """
    with session_factory() as session:
        request_older(session, source_id)
        session.commit()
    asyncio.run(vk_collector.collect_older_requests(client, session_factory))


def test_telegram_older_ignores_an_old_saved_post(
    session_factory: sessionmaker[Session], no_pause: None
) -> None:
    """Continue below the collected block, not below an old saved post (the import case).

    :param session_factory: Session factory of the test database.
    :param no_pause: Fixture that skips the pauses.
    """
    messages = [fake_message(message_id, f"post {message_id}") for message_id in range(1, 121)]
    client = FakeTelegramClient([fake_channel(100, "News", "news")], {100: messages})
    source_id = _add_channel(session_factory, 100, "news")
    _store_saved_post(session_factory, source_id, 5)
    asyncio.run(telegram_collector.collect_source(client, session_factory, source_id))

    with session_factory() as session:
        request_older(session, source_id)
        session.commit()
    ids = pending_source_ids(session_factory, config.PLATFORM_TELEGRAM)
    asyncio.run(telegram_collector._collect_older_sources(client, session_factory, ids, None))

    # The block is 71..120; the saved post 5 must not move the start down to 5.
    assert client.calls[-1]["offset_id"] == 71
    assert set(range(21, 121)) <= _stored_ids(session_factory, source_id)


def test_vk_older_ignores_an_old_saved_post(session_factory: sessionmaker[Session]) -> None:
    """Close the gap right below the collected block although an old saved post is stored.

    :param session_factory: Session factory of the test database.
    """
    client = FakeVkClient([], {-7: [vk_post(post_id) for post_id in range(1, 131)]})
    source_id = _add_community(session_factory, 7)
    _store_saved_post(session_factory, source_id, 5)
    asyncio.run(vk_collector.collect_source(client, session_factory, source_id))

    _ask_older_vk(client, session_factory, source_id)

    # The block is 81..130; the next 50 below it come, newest first.
    assert set(range(31, 131)) <= _stored_ids(session_factory, source_id)


def test_vk_older_with_an_old_pinned_post(session_factory: sessionmaker[Session]) -> None:
    """An old pinned post stored by the first collection must not stop "Load older".

    :param session_factory: Session factory of the test database.
    """
    posts = [vk_post(post_id) for post_id in range(2, 131)]
    posts.append(vk_post(1, "rules", is_pinned=1))
    client = FakeVkClient([], {-7: posts})
    source_id = _add_community(session_factory, 7)
    asyncio.run(vk_collector.collect_source(client, session_factory, source_id))
    assert 1 in _stored_ids(session_factory, source_id)

    status = None
    for _ in range(3):
        _ask_older_vk(client, session_factory, source_id)
        with session_factory() as session:
            status = session.get(OlderPostsRequest, source_id).status
        if status == config.OLDER_STATUS_EXHAUSTED:
            break

    assert status == config.OLDER_STATUS_EXHAUSTED
    assert _stored_ids(session_factory, source_id) == set(range(1, 131))


def test_vk_older_after_many_posts_left_the_wall(session_factory: sessionmaker[Session]) -> None:
    """Start one page higher when more stored posts than the margin left the wall.

    :param session_factory: Session factory of the test database.
    """
    posts = [vk_post(post_id) for post_id in range(1, 131)]
    client = FakeVkClient([], {-7: posts})
    source_id = _add_community(session_factory, 7)
    asyncio.run(vk_collector.collect_source(client, session_factory, source_id))
    # 40 of the 50 stored posts are deleted from the wall.
    client.walls[-7] = [post for post in posts if not 86 <= post["id"] <= 125]

    _ask_older_vk(client, session_factory, source_id)

    # Without the step back the read would start at post 60 and skip 61..80 for good.
    assert set(range(31, 81)) <= _stored_ids(session_factory, source_id)


def test_vk_older_ads_do_not_take_places(session_factory: sessionmaker[Session]) -> None:
    """Fill the batch with stored posts: ads below the block are skipped, not counted.

    :param session_factory: Session factory of the test database.
    """
    posts = [
        vk_post(post_id, marked_as_ads=int(post_id <= 120 and post_id % 3 == 0))
        for post_id in range(1, 201)
    ]
    client = FakeVkClient([], {-7: posts})
    source_id = _add_community(session_factory, 7)
    asyncio.run(vk_collector.collect_source(client, session_factory, source_id))

    _ask_older_vk(client, session_factory, source_id)

    # The block is 151..200; the 50 newest real posts below it come, ads 102..120 do not
    # use up places in the batch.
    stored = _stored_ids(session_factory, source_id)
    assert len(stored) == 100
    assert {post_id for post_id in range(98, 151) if post_id % 3 or post_id > 120} <= stored


def test_vk_older_after_the_recent_posts_were_saved(
    session_factory: sessionmaker[Session],
) -> None:
    """Load older posts although only an old pinned post is left unsaved in the block.

    :param session_factory: Session factory of the test database.
    """
    posts = [vk_post(post_id) for post_id in range(2, 101)]
    posts.append(vk_post(1, "rules", is_pinned=1))
    client = FakeVkClient([], {-7: posts})
    source_id = _add_community(session_factory, 7)
    asyncio.run(vk_collector.collect_source(client, session_factory, source_id))
    with session_factory() as session:
        recent = session.scalars(
            select(FeedItem.id).where(FeedItem.source_id == source_id, FeedItem.external_id != "1")
        )
        session.add_all(FeedItemState(item_id=item_id, is_saved=True) for item_id in recent)
        session.commit()

    _ask_older_vk(client, session_factory, source_id)

    # The upper bound is the newest stored post, not the pinned post 1.
    assert set(range(1, 101)) == _stored_ids(session_factory, source_id)


class _DeletingVkClient(FakeVkClient):
    """Fake VK client that deletes one post from the wall after the first wall.get call."""

    def __init__(self, *args: Any, deleted_id: int, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.deleted_id = deleted_id
        self.older_calls = 0

    async def get_wall(self, owner_id: int, *, count: int, offset: int = 0) -> list[dict[str, Any]]:
        """Return a page; after the first call of a request the post is gone from the wall.

        :param owner_id: Id of the wall owner.
        :param count: Number of posts to return.
        :param offset: Number of posts to skip.
        :return: The requested page.
        """
        page = await super().get_wall(owner_id, count=count, offset=offset)
        if offset > 0:
            self.older_calls += 1
            if self.older_calls == 1:
                self.walls[owner_id] = [
                    post for post in self.walls[owner_id] if post["id"] != self.deleted_id
                ]
        return page


def test_vk_older_post_deleted_between_two_pages(session_factory: sessionmaker[Session]) -> None:
    """A post deleted above between two calls must not push a post past the page border.

    :param session_factory: Session factory of the test database.
    """
    client = _DeletingVkClient(
        [], {-7: [vk_post(post_id) for post_id in range(1, 101)]}, deleted_id=100
    )
    source_id = _add_community(session_factory, 7)
    asyncio.run(vk_collector.collect_source(client, session_factory, source_id))

    _ask_older_vk(client, session_factory, source_id)

    # Pages at offsets 30 and 80 without the overlap: post 20 moves to offset 79 and is lost.
    assert set(range(1, 101)) == _stored_ids(session_factory, source_id)
    with session_factory() as session:
        assert session.get(OlderPostsRequest, source_id).status == config.OLDER_STATUS_EXHAUSTED
