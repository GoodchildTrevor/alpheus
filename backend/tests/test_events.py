"""Tests of the events: grouping, titles, embedding, rebuilds, the grouped feed and its API."""

from __future__ import annotations

import asyncio
import json
import math
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import httpx
import numpy as np
import pytest
from factories import BASE_TIME, add_item, add_source
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.api.app import create_app
from alpheus.db.engine import create_db_engine, create_session_factory, init_db
from alpheus.db.models import (
    AdFlag,
    Event,
    EventExcludedItem,
    EventItem,
    FeedItem,
    ItemEmbedding,
    Source,
)
from alpheus.events import grouping as events
from alpheus.events.grouping import (
    EventPost,
    apply_links,
    group_posts,
    headline,
    model_key,
    rebuild_events,
)
from alpheus.settings import load_settings

NOW = BASE_TIME + timedelta(hours=1)
KEY = model_key(config.DEFAULT_EMBEDDINGS_MODEL)
# Long enough to take part in events (config.EVENTS_MIN_TEXT_CHARS).
LONG = " — a text that is long enough to be grouped into an event"


def _vector(degrees: float) -> np.ndarray:
    """Return a unit vector in the plane at the given angle.

    Two such vectors have the similarity ``cos(difference of the angles)``.

    :param degrees: Angle of the vector.
    :return: Float32 vector of length 1.
    """
    radians = math.radians(degrees)
    return np.array([math.cos(radians), math.sin(radians)], dtype=np.float32)


def _post(item_id: int, source_id: int, hours: float, degrees: float) -> EventPost:
    """Build a post for the grouping function.

    :param item_id: Id of the post.
    :param source_id: Id of its source.
    :param hours: Publication time, in hours after ``BASE_TIME``.
    :param degrees: Angle of its vector.
    :return: The post.
    """
    return EventPost(
        item_id, source_id, BASE_TIME + timedelta(hours=hours), f"post {item_id}", _vector(degrees)
    )


def _ids(groups: list[list[EventPost]]) -> list[list[int]]:
    """Return the post ids of each group.

    :param groups: Groups from :func:`group_posts`.
    :return: Ids, group by group.
    """
    return [[post.item_id for post in group] for group in groups]


def _embed(session: Session, item: FeedItem, degrees: float) -> None:
    """Store a vector for a post, as ``embed_missing`` would.

    :param session: Open database session.
    :param item: The post.
    :param degrees: Angle of its vector.
    """
    session.add(ItemEmbedding(item_id=item.id, model_key=KEY, vector=_vector(degrees).tobytes()))
    session.commit()


@pytest.fixture()
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the events code see ``NOW`` as the current time.

    :param monkeypatch: Pytest helper that restores the clock afterwards.
    """
    monkeypatch.setattr(events, "utc_now", lambda: NOW)


def test_similar_posts_join_one_group() -> None:
    """Join a post to a similar open group; a different post starts its own."""
    groups = group_posts([_post(1, 1, 0, 0), _post(2, 2, 1, 20), _post(3, 3, 2, 90)])

    assert _ids(groups) == [[1, 2], [3]]


def test_a_group_closes_after_the_time_span() -> None:
    """Start a new group for a similar post that comes too late."""
    late = config.EVENTS_MAX_SPAN_HOURS + 1
    groups = group_posts([_post(1, 1, 0, 0), _post(2, 2, late, 0)])

    assert _ids(groups) == [[1], [2]]


def test_joining_by_the_centre_stops_chains() -> None:
    """Keep a post out when it is like the last member but not like the group as a whole.

    30 degrees apart means similarity 0.87, above the threshold of 0.82; the third post is
    30 degrees from the second one but 45 degrees from the centre of the first two.
    """
    groups = group_posts([_post(1, 1, 0, 0), _post(2, 2, 1, 30), _post(3, 3, 2, 60)])

    assert _ids(groups) == [[1, 2], [3]]


def _group_with_loops(posts: list[EventPost], threshold: float) -> list[list[EventPost]]:
    """Group posts like :func:`group_posts`, but compare them with one group at a time.

    :param posts: Posts with unit-length vectors.
    :param threshold: Least similarity to a group's centre for a post to join it.
    :return: The groups.
    """
    groups: list[list[EventPost]] = []
    for post in sorted(posts, key=lambda item: (item.published_at, item.item_id)):
        best, best_similarity = None, threshold
        for group in groups:
            if post.published_at - group[0].published_at > timedelta(
                hours=config.EVENTS_MAX_SPAN_HOURS
            ):
                continue
            total = np.sum([member.vector.astype(np.float64) for member in group], axis=0)
            similarity = float(post.vector @ (total / np.linalg.norm(total)))
            if similarity >= best_similarity:
                best, best_similarity = group, similarity
        if best is None:
            groups.append([post])
        else:
            best.append(post)
    return groups


@pytest.mark.parametrize("seed", range(5))
def test_comparing_with_all_groups_at_once_changes_nothing(seed: int) -> None:
    """Make the same groups as a plain loop, also when a similarity equals the threshold.

    :param seed: Seed of the random posts.
    """
    random = np.random.default_rng(seed)
    topics = random.standard_normal((20, 64))
    vectors = topics[random.integers(20, size=150)] + 0.6 * random.standard_normal((150, 64))
    vectors = (vectors / np.linalg.norm(vectors, axis=1, keepdims=True)).astype(np.float32)
    posts = [
        EventPost(number, 1, BASE_TIME + timedelta(hours=float(hours)), "", vector)
        for number, (hours, vector) in enumerate(
            zip(random.uniform(0, 168, size=150), vectors, strict=True)
        )
    ]
    # The similarity of two real posts: float32 rounding alone could push it to either side.
    pairs = np.sort(vectors.astype(np.float64) @ vectors.T.astype(np.float64), axis=None)
    edge = float(pairs[np.searchsorted(pairs, 0.7)])

    for threshold in (0.7, edge):
        groups = _ids(group_posts(posts, threshold))
        assert groups == _ids(_group_with_loops(posts, threshold))
        assert any(len(group) > 1 for group in groups)


def test_headline_takes_the_first_real_line() -> None:
    """Drop marks, links and VK mention markup from the title; cut long titles at a word."""
    text = "\n🔥 [club1|Яндекс] открыл https://ya.ru/news офис\nподробности"
    assert headline(text) == "Яндекс открыл офис"

    long_title = headline("слово " * 60)
    assert len(long_title) <= config.EVENTS_TITLE_MAX_CHARS
    assert long_title.endswith("слово…")


def test_rebuild_groups_only_posts_that_take_part(session_factory: sessionmaker[Session]) -> None:
    """Group posts of two sources; leave out ads, short texts, switched-off sources.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        first = add_source(session, external_id="1", title="First", handle="first")
        second = add_source(session, external_id="2", title="Second", handle="second")
        third = add_source(session, external_id="3", title="Third", handle="third")
        off = add_source(session, external_id="4", title="Off", handle="off", is_active=False)
        news = add_item(session, first, "1", minutes_ago=30, text="Big news" + LONG)
        retold = add_item(session, second, "1", minutes_ago=20, text="Big news retold" + LONG)
        ad = add_item(session, third, "1", minutes_ago=10, text="Big news ad" + LONG)
        short = add_item(session, third, "2", minutes_ago=5, text="Big news")
        hidden = add_item(session, off, "1", minutes_ago=5, text="Big news off" + LONG)
        for item in (news, retold, ad, short, hidden):
            _embed(session, item, 0)
        session.add(AdFlag(item_id=ad.id, rule="erid"))
        session.commit()

        assert rebuild_events(session, KEY, now=NOW) == (1, 2)
        session.commit()

        (event,) = session.scalars(select(Event))
        members = set(session.scalars(select(EventItem.item_id)))
        assert members == {news.id, retold.id}
        assert (event.item_count, event.source_count) == (2, 2)
        assert event.title.startswith("Big news")


def test_rebuild_needs_two_sources(session_factory: sessionmaker[Session]) -> None:
    """Make no event of similar posts of one source.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        for number in range(3):
            _embed(session, add_item(session, source, str(number), text=f"News {number}" + LONG), 0)

        assert rebuild_events(session, KEY, now=NOW) == (0, 0)


def test_rebuild_keeps_events_before_the_window(session_factory: sessionmaker[Session]) -> None:
    """Leave events that ended before the window alone and never regroup their posts.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        first = add_source(session, external_id="1", title="First", handle="first")
        second = add_source(session, external_id="2", title="Second", handle="second")
        old_a = add_item(session, first, "1", minutes_ago=0, text="Old news" + LONG)
        old_b = add_item(session, second, "1", minutes_ago=0, text="Old news too" + LONG)
        for item in (old_a, old_b):
            _embed(session, item, 0)
        assert rebuild_events(session, KEY, now=NOW) == (1, 2)
        session.commit()
        old_event_id = session.scalar(select(Event.id))

        later = NOW + timedelta(days=config.EVENTS_WINDOW_DAYS + 1)
        assert rebuild_events(session, KEY, now=later) == (0, 0)
        session.commit()

        assert session.scalar(select(Event.id)) == old_event_id
        assert len(session.scalars(select(EventItem)).all()) == 2


def test_embed_missing_sends_new_long_posts_once(
    session_factory: sessionmaker[Session], frozen_now: None
) -> None:
    """Embed each long post of the window once, with the instruction in front.

    :param session_factory: Session factory of the test database.
    :param frozen_now: Fixture that fixes the current time.
    """
    with session_factory() as session:
        first = add_source(session, external_id="1", title="First", handle="first")
        second = add_source(session, external_id="2", title="Second", handle="second")
        add_item(session, first, "1", minutes_ago=2, text="Rocket launch" + LONG)
        add_item(session, second, "1", minutes_ago=1, text="Rocket launch again" + LONG)
        add_item(session, second, "2", text="short")
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        sent.extend(texts)
        data = [{"index": index, "embedding": [3.0, 4.0]} for index in range(len(texts))]
        return httpx.Response(200, json={"data": data})

    settings = load_settings(
        {config.ENV_DATABASE_URL: "sqlite://", config.ENV_EMBEDDINGS_URL: "http://api.test/v1"}
    )
    transport = httpx.MockTransport(handler)

    result = asyncio.run(events.update_events(settings, session_factory, transport))

    assert (result.embedded, result.events, result.grouped_items) == (2, 1, 2)
    assert len(sent) == 2
    assert all(text.startswith(config.EVENTS_INSTRUCTION) for text in sent)
    with session_factory() as session:
        stored = session.scalars(select(ItemEmbedding)).all()
        assert {row.model_key for row in stored} == {KEY}
        assert np.allclose(np.frombuffer(stored[0].vector, dtype=np.float32), [0.6, 0.8])
    assert asyncio.run(events.embed_missing(settings, session_factory, transport)) == 0


def _two_source_event(session_factory: sessionmaker[Session]) -> dict[str, int]:
    """Store an event of two posts and one post outside any event.

    :param session_factory: Session factory of the test database.
    :return: Ids: ``first``, ``second`` (sources), ``old``, ``new`` (event posts), ``lone``.
    """
    with session_factory() as session:
        first = add_source(session, external_id="1", title="First", handle="first")
        second = add_source(session, external_id="2", title="Second", handle="second")
        old = add_item(session, first, "1", minutes_ago=30, text="Election results" + LONG)
        lone = add_item(session, first, "2", minutes_ago=20, text="Weather" + LONG)
        new = add_item(session, second, "1", minutes_ago=10, text="Election results now" + LONG)
        _embed(session, old, 0)
        _embed(session, lone, 90)
        _embed(session, new, 5)
        rebuild_events(session, KEY, now=NOW)
        session.commit()
        return {
            "first": first.id,
            "second": second.id,
            "old": old.id,
            "new": new.id,
            "lone": lone.id,
        }


def _feed(api_client: TestClient, **params: str | int | bool) -> dict:
    """Request the feed.

    :param api_client: API test client.
    :param params: Query parameters.
    :return: Body of the response.
    """
    response = api_client.get("/api/feed", params=params)
    assert response.status_code == 200
    return response.json()


def test_grouped_feed_shows_one_card_per_event(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Show the newest post of an event with the event's data; the plain feed is unchanged.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    ids = _two_source_event(session_factory)

    plain = _feed(api_client)
    grouped = _feed(api_client, group_events=True)

    assert [item["id"] for item in plain["items"]] == [ids["new"], ids["lone"], ids["old"]]
    assert all(item["event"] is None for item in plain["items"])
    assert [item["id"] for item in grouped["items"]] == [ids["new"], ids["lone"]]
    event = grouped["items"][0]["event"]
    assert event["item_ids"] == [ids["new"], ids["old"]]
    assert event["source_titles"] == ["Second", "First"]
    assert (event["item_count"], event["source_count"]) == (2, 2)
    assert grouped["items"][1]["event"] is None
    # A single source's feed is never grouped.
    single = _feed(api_client, group_events=True, source_id=ids["first"])
    assert [item["id"] for item in single["items"]] == [ids["lone"], ids["old"]]


def test_grouped_feed_pages_and_filters(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Never show an event twice across pages; let the filters choose its newest post.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    ids = _two_source_event(session_factory)

    first_page = _feed(api_client, group_events=True, limit=1)
    second_page = _feed(api_client, group_events=True, limit=1, cursor=first_page["next_cursor"])
    assert [item["id"] for item in first_page["items"]] == [ids["new"]]
    assert [item["id"] for item in second_page["items"]] == [ids["lone"]]
    assert second_page["next_cursor"] is None

    api_client.put(f"/api/items/{ids['new']}/state", json={"is_read": True})
    unread = _feed(api_client, group_events=True, view="unread")
    assert [item["id"] for item in unread["items"]] == [ids["lone"], ids["old"]]
    assert unread["items"][1]["event"]["item_ids"] == [ids["new"], ids["old"]]


def test_event_posts_endpoint(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Return all posts of an event, newest first; 404 for an unknown event.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    ids = _two_source_event(session_factory)
    event_id = _feed(api_client, group_events=True)["items"][0]["event"]["id"]

    response = api_client.get(f"/api/events/{event_id}")

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [ids["new"], ids["old"]]
    assert api_client.get(f"/api/events/{event_id + 100}").status_code == 404


def test_event_posts_by_post_survive_a_rebuild(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Find the event by one of its posts, also after the event got a new id.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    ids = _two_source_event(session_factory)
    with session_factory() as session:
        # A rebuild deletes the event and stores it again under a new id.
        old_event = session.get(Event, session.scalar(select(EventItem.event_id)))
        new_event = Event(
            title=old_event.title,
            first_published_at=old_event.first_published_at,
            last_published_at=old_event.last_published_at,
            item_count=old_event.item_count,
            source_count=old_event.source_count,
        )
        session.add(new_event)
        session.flush()
        session.execute(update(EventItem).values(event_id=new_event.id))
        session.delete(old_event)
        session.commit()
        assert new_event.id != old_event.id

    response = api_client.get(f"/api/items/{ids['old']}/event-posts")

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [ids["new"], ids["old"]]
    assert api_client.get(f"/api/items/{ids['lone']}/event-posts").json() == []
    assert api_client.get(f"/api/items/{ids['lone'] + 100}/event-posts").status_code == 404


def test_source_switch_keeps_its_posts_out_of_events(
    api_client: TestClient, session_factory: sessionmaker[Session], frozen_now: None
) -> None:
    """Switch a source's events off and on; the events are rebuilt at once.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    :param frozen_now: Fixture that fixes the current time.
    """
    ids = _two_source_event(session_factory)

    response = api_client.put(f"/api/sources/{ids['second']}/events", json={"enabled": False})

    assert response.status_code == 200
    assert response.json()["group_events"] is False
    sources = api_client.get("/api/sources").json()
    assert {source["title"]: source["group_events"] for source in sources} == {
        "First": True,
        "Second": False,
    }
    assert len(_feed(api_client, group_events=True)["items"]) == 3

    api_client.put(f"/api/sources/{ids['second']}/events", json={"enabled": True})
    assert len(_feed(api_client, group_events=True)["items"]) == 2
    assert api_client.put("/api/sources/999/events", json={"enabled": True}).status_code == 404


def test_links_move_posts_to_their_anchor_group() -> None:
    """Move a linked post into its anchor's group; ignore a link to a post not grouped."""
    groups = group_posts([_post(1, 1, 0, 0), _post(2, 2, 1, 5), _post(3, 3, 2, 90)])

    assert _ids(apply_links(groups, {3: 1})) == [[1, 2, 3]]
    assert _ids(apply_links(groups, {2: 3})) == [[1], [2, 3]]
    assert _ids(apply_links(groups, {3: 99})) == [[1, 2], [3]]


def test_taking_a_post_out_of_its_event(
    api_client: TestClient, session_factory: sessionmaker[Session], frozen_now: None
) -> None:
    """Keep a post out of events across rebuilds; let it back in on request.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    :param frozen_now: Fixture that fixes the current time.
    """
    ids = _two_source_event(session_factory)
    url = f"/api/items/{ids['new']}/event-exclusion"

    assert api_client.put(url, json={"excluded": True}).status_code == 204
    # Only posts of one source are left, so there is no event.
    assert all(item["event"] is None for item in _feed(api_client, group_events=True)["items"])
    with session_factory() as session:
        rebuild_events(session, KEY, now=NOW)
        session.commit()
    assert len(_feed(api_client, group_events=True)["items"]) == 3

    assert api_client.put(url, json={"excluded": False}).status_code == 204
    assert len(_feed(api_client, group_events=True)["items"]) == 2
    missing = api_client.put("/api/items/999/event-exclusion", json={"excluded": True})
    assert missing.status_code == 404


def test_adding_a_post_to_an_event(
    api_client: TestClient, session_factory: sessionmaker[Session], frozen_now: None
) -> None:
    """Offer nearby events for a post and add it to the chosen one for good.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    :param frozen_now: Fixture that fixes the current time.
    """
    ids = _two_source_event(session_factory)
    with session_factory() as session:
        short = add_item(session, session.get(Source, ids["second"]), "9", text="short")

    candidates = api_client.get(f"/api/items/{ids['lone']}/event-candidates").json()
    (candidate,) = candidates
    assert candidate["item_id"] is None
    assert candidate["source_titles"] == ["Second", "First"]
    assert candidate["similarity"] < 0.2

    response = api_client.put(
        f"/api/items/{ids['lone']}/event", json={"event_id": candidate["event_id"]}
    )

    assert response.status_code == 204
    # The short post stands alone; the three others are one card.
    short_card, card = _feed(api_client, group_events=True)["items"]
    assert short_card["id"] == short.id
    assert card["event"]["item_ids"] == [ids["new"], ids["lone"], ids["old"]]
    with session_factory() as session:
        rebuild_events(session, KEY, now=NOW)
        session.commit()
    assert len(_feed(api_client, group_events=True)["items"]) == 2
    # A post in the event is not offered its own event again.
    assert api_client.get(f"/api/items/{ids['lone']}/event-candidates").json() == []
    assert api_client.get(f"/api/items/{short.id}/event-candidates").status_code == 409
    assert api_client.put(f"/api/items/{short.id}/event", json={"event_id": 1}).status_code == 409
    assert api_client.get("/api/items/999/event-candidates").status_code == 404


def test_candidates_skip_vectors_of_another_size(
    api_client: TestClient, session_factory: sessionmaker[Session], frozen_now: None
) -> None:
    """Leave out an event whose vectors came from another model, without an error.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    :param frozen_now: Fixture that fixes the current time.
    """
    ids = _two_source_event(session_factory)
    with session_factory() as session:
        session.execute(
            update(ItemEmbedding)
            .where(ItemEmbedding.item_id.in_([ids["old"], ids["new"]]))
            .values(vector=np.ones(3, dtype=np.float32).tobytes())
        )
        session.commit()

    response = api_client.get(f"/api/items/{ids['lone']}/event-candidates")

    assert response.status_code == 200
    assert response.json() == []


def test_starting_an_event_with_a_lone_post(
    api_client: TestClient, session_factory: sessionmaker[Session], frozen_now: None
) -> None:
    """Offer posts in no event of other channels; joining two posts starts an event for good.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    :param frozen_now: Fixture that fixes the current time.
    """
    ids = _two_source_event(session_factory)
    with session_factory() as session:
        soul = add_item(
            session, session.get(Source, ids["second"]), "2", minutes_ago=15, text="Soul" + LONG
        )
        same = add_item(
            session, session.get(Source, ids["first"]), "3", minutes_ago=5, text="Rain" + LONG
        )
        old = add_item(
            session,
            session.get(Source, ids["second"]),
            "3",
            minutes_ago=(config.EVENTS_WINDOW_DAYS + 1) * 24 * 60,
            text="Old" + LONG,
        )
        # Too far from the lone post to be grouped with it by the rebuild.
        _embed(session, soul, 130)
        _embed(session, same, 95)
        _embed(session, old, 90)
        rebuild_events(session, KEY, now=NOW)
        session.commit()
    url = f"/api/items/{ids['lone']}/event"

    post, event = api_client.get(f"/api/items/{ids['lone']}/event-candidates").json()

    # A post of the same channel is not offered; the most similar candidate comes first.
    assert (post["event_id"], post["item_id"], post["item_count"]) == (None, soul.id, 1)
    assert post["source_titles"] == ["Second"]
    assert post["similarity"] == pytest.approx(math.cos(math.radians(40)), abs=0.001)
    assert event["event_id"] is not None and event["item_id"] is None

    assert api_client.put(url, json={"item_id": same.id}).status_code == 409
    # A post older than the rebuilt period would not be grouped: refused, not linked.
    assert api_client.put(url, json={"item_id": old.id}).status_code == 409
    assert api_client.get(f"/api/items/{old.id}/event-candidates").status_code == 409
    assert api_client.put(url, json={"item_id": 999}).status_code == 404
    both = {"item_id": soul.id, "event_id": event["event_id"]}
    assert api_client.put(url, json=both).status_code == 422
    assert api_client.put(url, json={"item_id": soul.id}).status_code == 204

    def joined() -> list[int]:
        cards = _feed(api_client, group_events=True)["items"]
        return next(card["event"]["item_ids"] for card in cards if card["id"] == soul.id)

    assert joined() == [soul.id, ids["lone"]]
    with session_factory() as session:
        rebuild_events(session, KEY, now=NOW)
        session.commit()
    assert joined() == [soul.id, ids["lone"]]

    # A post of a channel kept out of events is not offered and cannot be joined.
    api_client.put(f"/api/sources/{ids['second']}/events", json={"enabled": False})
    candidates = api_client.get(f"/api/items/{ids['lone']}/event-candidates").json()
    assert soul.id not in [candidate["item_id"] for candidate in candidates]
    assert api_client.put(url, json={"item_id": soul.id}).status_code == 409
    assert api_client.get(f"/api/items/{soul.id}/event-candidates").status_code == 409


def test_events_only_feed(api_client: TestClient, session_factory: sessionmaker[Session]) -> None:
    """Show only events, one card each; posts in no event are left out.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    ids = _two_source_event(session_factory)

    page = _feed(api_client, events_only=True)

    assert [item["id"] for item in page["items"]] == [ids["new"]]
    assert page["items"][0]["event"]["item_ids"] == [ids["new"], ids["old"]]
    api_client.put(f"/api/items/{ids['new']}/state", json={"is_read": True})
    unread = _feed(api_client, events_only=True, view="unread")
    assert [item["id"] for item in unread["items"]] == [ids["old"]]


@pytest.fixture()
def file_session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    """Provide a session factory of a database file, where every session has its own connection.

    The in-memory database has one connection, so it cannot show who waits for whom.

    :param tmp_path: Folder of the test.
    :return: Iterator that yields the session factory.
    """
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    init_db(engine)
    yield create_session_factory(engine)
    engine.dispose()


@pytest.mark.parametrize("change", ["source", "exclusion", "event", "post"])
def test_others_can_write_while_a_change_groups_the_posts(
    file_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    frozen_now: None,
    change: str,
) -> None:
    """Keep the database free for the collector while an API change builds the events again.

    :param file_session_factory: Session factory of a database file.
    :param monkeypatch: Pytest helper that restores the grouping afterwards.
    :param frozen_now: Fixture that fixes the current time.
    :param change: The change the reader makes.
    """
    ids = _two_source_event(file_session_factory)
    with file_session_factory() as session:
        event_id = session.scalar(select(Event.id))
        soul = add_item(
            session, session.get(Source, ids["second"]), "2", minutes_ago=15, text="Soul" + LONG
        )
        _embed(session, soul, 130)
    url, body = {
        "source": (f"/api/sources/{ids['second']}/events", {"enabled": False}),
        "exclusion": (f"/api/items/{ids['new']}/event-exclusion", {"excluded": True}),
        "event": (f"/api/items/{ids['lone']}/event", {"event_id": event_id}),
        "post": (f"/api/items/{ids['lone']}/event", {"item_id": soul.id}),
    }[change]
    written = []

    def group_while_others_write(posts: list[EventPost]) -> list[list[EventPost]]:
        # A held write lock makes this commit fail with "database is locked".
        with file_session_factory() as other:
            other.execute(text("PRAGMA busy_timeout = 100"))
            other.execute(update(Source).values(title=Source.title + "!"))
            other.commit()
        written.append(True)
        return group_posts(posts)

    monkeypatch.setattr(events, "group_posts", group_while_others_write)
    with TestClient(create_app(file_session_factory)) as client:
        assert client.put(url, json=body).is_success

    assert written == [True]


def test_a_change_during_the_grouping_is_not_undone(
    file_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Group again when the reader takes a post out while the events are being built.

    :param file_session_factory: Session factory of a database file.
    :param monkeypatch: Pytest helper that restores the grouping afterwards.
    """
    ids = _two_source_event(file_session_factory)
    grouped = []

    def group_while_the_reader_changes(posts: list[EventPost]) -> list[list[EventPost]]:
        grouped.append({post.item_id for post in posts})
        if len(grouped) == 1:
            with file_session_factory() as other:
                other.add(EventExcludedItem(item_id=ids["new"]))
                other.commit()
        return group_posts(posts)

    monkeypatch.setattr(events, "group_posts", group_while_the_reader_changes)
    with file_session_factory() as session:
        assert rebuild_events(session, KEY, now=NOW) == (0, 0)
        session.commit()

        assert session.scalars(select(EventItem)).all() == []
    assert grouped == [{ids["old"], ids["lone"], ids["new"]}, {ids["old"], ids["lone"]}]


def test_the_collector_loop_does_not_wait_for_the_grouping(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, frozen_now: None
) -> None:
    """Group the posts outside the thread of the event loop, which the collectors share.

    :param session_factory: Session factory of the test database.
    :param monkeypatch: Pytest helper that restores the grouping afterwards.
    :param frozen_now: Fixture that fixes the current time.
    """
    _two_source_event(session_factory)
    threads = []

    def remember_thread(posts: list[EventPost]) -> list[list[EventPost]]:
        threads.append(threading.current_thread())
        return group_posts(posts)

    monkeypatch.setattr(events, "group_posts", remember_thread)
    settings = load_settings(
        {config.ENV_DATABASE_URL: "sqlite://", config.ENV_EMBEDDINGS_URL: "http://api.test/v1"}
    )

    result = asyncio.run(events.update_events(settings, session_factory))

    assert (result.embedded, result.events, result.grouped_items) == (0, 1, 2)
    assert len(threads) == 1
    assert threads[0] is not threading.current_thread()


def test_an_event_keeps_its_id_while_its_posts_stay(
    api_client: TestClient, session_factory: sessionmaker[Session], frozen_now: None
) -> None:
    """Keep the id across rebuilds that do not change the event's posts; a new post changes it.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    :param frozen_now: Fixture that fixes the current time.
    """
    ids = _two_source_event(session_factory)
    with session_factory() as session:
        event_id = session.scalar(select(Event.id))
        rain = add_item(
            session, session.get(Source, ids["second"]), "2", minutes_ago=15, text="Rain" + LONG
        )
        _embed(session, rain, 95)

        # Another event appears: the weather post and the rain post.
        assert rebuild_events(session, KEY, now=NOW) == (2, 4)
        session.commit()

    # An id a page got before the rebuild still works, also to add a post to the event.
    response = api_client.get(f"/api/events/{event_id}")
    assert [item["id"] for item in response.json()] == [ids["new"], ids["old"]]
    url = f"/api/items/{ids['lone']}/event"
    assert api_client.put(url, json={"event_id": event_id}).status_code == 204
    # The event has a third post now, so it is a new event.
    assert api_client.get(f"/api/events/{event_id}").status_code == 404


def test_an_event_that_lost_a_post_gets_its_dates_again(
    api_client: TestClient, session_factory: sessionmaker[Session], frozen_now: None
) -> None:
    """Correct the dates and the title of an event that keeps its id after it lost a post.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    :param frozen_now: Fixture that fixes the current time.
    """
    ids = _two_source_event(session_factory)
    with session_factory() as session:
        newest = add_item(
            session, session.get(Source, ids["first"]), "3", minutes_ago=1, text="Results" + LONG
        )
        _embed(session, newest, 2)
        assert rebuild_events(session, KEY, now=NOW) == (1, 3)
        session.commit()

    url = f"/api/items/{newest.id}/event-exclusion"
    assert api_client.put(url, json={"excluded": True}).status_code == 204

    with session_factory() as session:
        (event,) = session.scalars(select(Event))
        assert (event.item_count, event.source_count) == (2, 2)
        assert event.first_published_at == session.get(FeedItem, ids["old"]).published_at
        assert event.last_published_at == session.get(FeedItem, ids["new"]).published_at
        assert event.title.startswith("Election results")
