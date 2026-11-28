"""Tests of the HTTP API: feed, item state and sources."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from factories import add_item, add_source
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from alpheus.feed.query import decode_cursor, encode_cursor


def _texts(response_json: dict) -> list[str]:
    """Extract the item texts of a feed response.

    :param response_json: Decoded feed response.
    :return: Texts in the order of the response.
    """
    return [item["text"] for item in response_json["items"]]


def test_health(api_client: TestClient) -> None:
    """Answer the health check.

    :param api_client: API test client.
    """
    assert api_client.get("/api/health").json() == {"status": "ok"}


def test_feed_is_newest_first_and_paginated(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Walk the whole feed page by page without gaps or repeats.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        for number in range(5):
            add_item(session, source, str(number), minutes_ago=number, text=f"post {number}")

    seen: list[str] = []
    cursor = None
    for _ in range(3):
        params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = api_client.get("/api/feed", params=params).json()
        seen.extend(_texts(page))
        cursor = page["next_cursor"]

    assert seen == ["post 0", "post 1", "post 2", "post 3", "post 4"]
    assert cursor is None


def test_feed_pagination_handles_equal_timestamps(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Return every item once when several have the same publication time.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        for number in range(3):
            add_item(session, source, str(number), text=f"post {number}")

    seen: list[str] = []
    cursor = None
    for _ in range(3):
        params = {"limit": 1} | ({"cursor": cursor} if cursor else {})
        page = api_client.get("/api/feed", params=params).json()
        seen.extend(_texts(page))
        cursor = page["next_cursor"]

    assert sorted(seen) == ["post 0", "post 1", "post 2"]
    assert cursor is None


def test_feed_item_fields(api_client: TestClient, session_factory: sessionmaker[Session]) -> None:
    """Expose the fields the frontend needs, with a UTC timestamp.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        add_item(session, source, "7", text="hello")

    (item,) = api_client.get("/api/feed").json()["items"]

    assert item["source_title"] == "News"
    assert item["platform"] == "telegram"
    assert item["url"] == "https://t.me/news/7"
    assert item["content_type"] == "post"
    assert item["is_read"] is False
    assert item["is_saved"] is False
    assert datetime.fromisoformat(item["published_at"]) == datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


def test_unread_and_saved_views(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Filter the feed by the reader's state.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        read_item = add_item(session, source, "1", minutes_ago=1, text="read")
        saved_item = add_item(session, source, "2", minutes_ago=2, text="saved")
        add_item(session, source, "3", minutes_ago=3, text="untouched")

    api_client.put(f"/api/items/{read_item.id}/state", json={"is_read": True})
    response = api_client.put(f"/api/items/{saved_item.id}/state", json={"is_saved": True})

    assert response.json() == {"item_id": saved_item.id, "is_read": False, "is_saved": True}
    assert _texts(api_client.get("/api/feed", params={"view": "unread"}).json()) == [
        "saved",
        "untouched",
    ]
    assert _texts(api_client.get("/api/feed", params={"view": "saved"}).json()) == ["saved"]
    assert len(api_client.get("/api/feed").json()["items"]) == 3


def test_state_can_be_reverted(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Mark an item as read and then as unread again.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        item = add_item(session, add_source(session), "1")

    api_client.put(f"/api/items/{item.id}/state", json={"is_read": True, "is_saved": True})
    response = api_client.put(f"/api/items/{item.id}/state", json={"is_read": False})

    assert response.json() == {"item_id": item.id, "is_read": False, "is_saved": True}


def test_state_of_unknown_item_is_404(api_client: TestClient) -> None:
    """Report a missing item.

    :param api_client: API test client.
    """
    response = api_client.put("/api/items/999/state", json={"is_read": True})

    assert response.status_code == 404


def test_mark_read_ignores_unknown_ids(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Mark several items as read and count only real changes.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        first = add_item(session, source, "1")
        second = add_item(session, source, "2")

    api_client.put(f"/api/items/{first.id}/state", json={"is_read": True})
    response = api_client.post(
        "/api/items/mark-read", json={"ids": [first.id, second.id, 999]}
    )

    assert response.json() == {"updated": 1}
    assert api_client.get("/api/feed", params={"view": "unread"}).json()["items"] == []


def test_mark_read_requires_ids(api_client: TestClient) -> None:
    """Reject an empty list of ids.

    :param api_client: API test client.
    """
    assert api_client.post("/api/items/mark-read", json={"ids": []}).status_code == 422


def test_search_is_literal_and_case_insensitive(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Search text without treating ``%`` and ``_`` as wildcards.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        add_item(session, source, "1", minutes_ago=1, text="Growth of 100% this year")
        add_item(session, source, "2", minutes_ago=2, text="snake_case names")
        add_item(session, source, "3", minutes_ago=3, text="plain words")

    def search(query: str) -> list[str]:
        """Search the feed and return the texts found.

        :param query: Search text.
        :return: Texts of the matching items.
        """
        return _texts(api_client.get("/api/feed", params={"q": query}).json())

    assert search("%") == ["Growth of 100% this year"]
    assert search("_") == ["snake_case names"]
    assert search("PLAIN") == ["plain words"]
    assert search("missing") == []


def test_filter_by_source_and_platform(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Filter the feed by source and by platform.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        news = add_source(session, external_id="100")
        tech = add_source(session, external_id="200", title="Tech", handle="tech")
        add_item(session, news, "1", minutes_ago=1, text="from news")
        add_item(session, tech, "1", minutes_ago=2, text="from tech")

    by_source = api_client.get("/api/feed", params={"source_id": tech.id}).json()
    by_platform = api_client.get("/api/feed", params={"platform": "telegram"}).json()
    other_platform = api_client.get("/api/feed", params={"platform": "vk"}).json()

    assert _texts(by_source) == ["from tech"]
    assert _texts(by_platform) == ["from news", "from tech"]
    assert other_platform["items"] == []


def test_inactive_source_leaves_common_feed_only(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Hide a switched-off source from the feed, but keep its saved items reachable.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        active = add_source(session, external_id="100")
        muted = add_source(session, external_id="200", title="Muted", handle="muted")
        add_item(session, active, "1", minutes_ago=1, text="visible")
        hidden = add_item(session, muted, "1", minutes_ago=2, text="hidden")

    api_client.put(f"/api/items/{hidden.id}/state", json={"is_saved": True})
    response = api_client.patch(f"/api/sources/{muted.id}", json={"is_active": False})

    assert response.json()["is_active"] is False
    assert _texts(api_client.get("/api/feed").json()) == ["visible"]
    assert _texts(api_client.get("/api/feed", params={"view": "saved"}).json()) == ["hidden"]
    assert _texts(api_client.get("/api/feed", params={"source_id": muted.id}).json()) == [
        "hidden"
    ]


def test_sources_list_has_unread_counts(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """List the sources by title with the number of unread items.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        tech = add_source(session, external_id="200", title="Tech", handle="tech")
        news = add_source(session, external_id="100", title="News")
        add_source(session, external_id="300", title="Empty", handle="empty")
        first = add_item(session, news, "1")
        add_item(session, news, "2")
        add_item(session, tech, "1")

    api_client.put(f"/api/items/{first.id}/state", json={"is_read": True})
    sources = api_client.get("/api/sources").json()

    assert [(source["title"], source["unread_count"]) for source in sources] == [
        ("Empty", 0),
        ("News", 1),
        ("Tech", 1),
    ]


def test_sources_are_sorted_without_regard_to_case_in_any_alphabet(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Sort Cyrillic titles with and without a capital together; SQLite's lower() cannot.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    titles = ["Синемарксизм", "древний мир", "Альбомы", "anti-muzic", "GARBAGE"]
    with session_factory() as session:
        for number, title in enumerate(titles):
            add_source(session, external_id=str(number), title=title, handle=None)

    sources = api_client.get("/api/sources").json()

    assert [source["title"] for source in sources] == [
        "anti-muzic",
        "GARBAGE",
        "Альбомы",
        "древний мир",
        "Синемарксизм",
    ]


def test_patch_unknown_source_is_404(api_client: TestClient) -> None:
    """Report a missing source.

    :param api_client: API test client.
    """
    assert api_client.patch("/api/sources/999", json={"is_active": False}).status_code == 404


@pytest.mark.parametrize("cursor", ["", "abc", "12", "12_", "_5", "1_2_3"])
def test_invalid_cursor_is_400(api_client: TestClient, cursor: str) -> None:
    """Reject a cursor that the API did not issue.

    :param api_client: API test client.
    :param cursor: Malformed cursor text.
    """
    assert api_client.get("/api/feed", params={"cursor": cursor}).status_code == 400


def test_invalid_view_and_limit_are_422(api_client: TestClient) -> None:
    """Validate the view name and the page size.

    :param api_client: API test client.
    """
    assert api_client.get("/api/feed", params={"view": "everything"}).status_code == 422
    assert api_client.get("/api/feed", params={"limit": 0}).status_code == 422
    assert api_client.get("/api/feed", params={"limit": 1000}).status_code == 422


def test_cursor_round_trip_is_exact() -> None:
    """Encode and decode a cursor without losing microseconds."""
    published_at = datetime(2026, 11, 24, 12, 30, 15, 123457, tzinfo=UTC)

    assert decode_cursor(encode_cursor(published_at, 42)) == (published_at, 42)
