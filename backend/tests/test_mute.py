"""Tests of muted words and of the channel page counts."""

from __future__ import annotations

from datetime import timedelta

from factories import BASE_TIME, add_item, add_source
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.feed.search import index_missing
from alpheus.sources.service import source_stats

DAY_MINUTES = 24 * 60


def _texts(api_client: TestClient, **params: str) -> list[str]:
    """Return the texts of the first feed page.

    :param api_client: API test client.
    :param params: Query parameters of the feed request.
    :return: Texts of the items, newest first.
    """
    response = api_client.get("/api/feed", params=params)
    assert response.status_code == 200
    return [item["text"] for item in response.json()["items"]]


def _store_posts(session_factory: sessionmaker[Session]) -> dict[str, int]:
    """Store and index three posts of one source.

    :param session_factory: Session factory of the test database.
    :return: Map from post text to post id.
    """
    with session_factory() as session:
        source = add_source(session)
        items = [
            add_item(session, source, "1", minutes_ago=3, text="Итоги розыгрыша призов"),
            add_item(session, source, "2", minutes_ago=2, text="Приглашаем на бесплатный вебинар"),
            add_item(session, source, "3", minutes_ago=1, text="Новости дня"),
        ]
        ids = {item.text: item.id for item in items}
    index_missing(session_factory)
    return ids


def test_mute_hides_every_form_and_can_be_undone(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """A muted word hides its other forms; "Show muted" and unmuting bring the post back.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    _store_posts(session_factory)
    response = api_client.post("/api/muted-words", json={"phrase": "  Розыгрыш "})
    assert response.status_code == 201
    word = response.json()
    assert word["phrase"] == "Розыгрыш"
    assert word["hidden_count"] == 1

    assert _texts(api_client) == ["Новости дня", "Приглашаем на бесплатный вебинар"]
    assert api_client.get("/api/muted-words").json() == [
        {"id": word["id"], "phrase": "Розыгрыш", "hidden_count": 1}
    ]

    shown = api_client.get("/api/feed", params={"show_muted": "true"}).json()["items"]
    assert [(item["text"], item["muted_by"]) for item in shown] == [
        ("Новости дня", None),
        ("Приглашаем на бесплатный вебинар", None),
        ("Итоги розыгрыша призов", "Розыгрыш"),
    ]

    assert api_client.delete(f"/api/muted-words/{word['id']}").status_code == 204
    assert len(_texts(api_client)) == 3
    assert api_client.delete(f"/api/muted-words/{word['id']}").status_code == 404


def test_muted_phrase_needs_its_words_in_order(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """A phrase hides a post only when its words follow each other.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    _store_posts(session_factory)
    api_client.post("/api/muted-words", json={"phrase": "бесплатные вебинары"})
    api_client.post("/api/muted-words", json={"phrase": "дня новости"})
    assert _texts(api_client) == ["Новости дня", "Итоги розыгрыша призов"]


def test_mute_rejects_empty_and_repeated_words(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Refuse a phrase without words and a phrase muted already in another form.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    _store_posts(session_factory)
    assert api_client.post("/api/muted-words", json={"phrase": "!!"}).status_code == 409
    assert api_client.post("/api/muted-words", json={"phrase": ""}).status_code == 422
    assert api_client.post("/api/muted-words", json={"phrase": "вебинар"}).status_code == 201
    response = api_client.post("/api/muted-words", json={"phrase": "Вебинары"})
    assert response.status_code == 409
    assert "muted already" in response.json()["detail"]


def test_muted_posts_leave_counts_but_saved_and_filed_stay(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Unread counts skip muted posts; Saved and posts put in a folder by hand keep them.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    ids = _store_posts(session_factory)
    raffle = ids["Итоги розыгрыша призов"]
    webinar = ids["Приглашаем на бесплатный вебинар"]
    api_client.put(f"/api/items/{raffle}/state", json={"is_saved": True})
    folder = api_client.post("/api/folders", json={"name": "Keep"}).json()
    api_client.put(f"/api/folders/{folder['id']}/items/{webinar}")

    api_client.post("/api/muted-words", json={"phrase": "розыгрыш"})
    api_client.post("/api/muted-words", json={"phrase": "вебинар"})

    assert _texts(api_client) == ["Новости дня"]
    assert api_client.get("/api/sources").json()[0]["unread_count"] == 1
    assert _texts(api_client, view=config.FEED_VIEW_SAVED) == ["Итоги розыгрыша призов"]
    assert _texts(api_client, folder_id=str(folder["id"])) == ["Приглашаем на бесплатный вебинар"]


def test_source_stats_count_all_and_recent_posts(session_factory: sessionmaker[Session]) -> None:
    """Count every stored post, the posts of the recent days, and find the newest one.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        empty = add_source(session, external_id="200", title="Quiet", handle="quiet")
        add_item(session, source, "1", minutes_ago=10 * DAY_MINUTES)
        add_item(session, source, "2", minutes_ago=2 * DAY_MINUTES)
        add_item(session, source, "3", minutes_ago=5)
        session.commit()

        stats = source_stats(session, source.id, BASE_TIME)
        assert stats.post_count == 3
        assert stats.recent_post_count == 2
        assert stats.last_post_at == BASE_TIME - timedelta(minutes=5)

        nothing = source_stats(session, empty.id, BASE_TIME)
        assert (nothing.post_count, nothing.recent_post_count, nothing.last_post_at) == (
            0,
            0,
            None,
        )


def test_source_stats_route(api_client: TestClient, session_factory: sessionmaker[Session]) -> None:
    """Return the counts of a known source and 404 for an unknown one.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        add_item(session, source, "1")
        source_id = source.id
        session.commit()

    response = api_client.get(f"/api/sources/{source_id}/stats")
    assert response.status_code == 200
    body = response.json()
    assert body["post_count"] == 1
    assert body["recent_days"] == config.SOURCE_STATS_RECENT_DAYS
    assert body["last_post_at"] is not None
    assert api_client.get("/api/sources/999/stats").status_code == 404
