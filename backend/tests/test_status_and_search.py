"""Tests of the collector status and of search by word forms."""

from __future__ import annotations

from datetime import timedelta

import pytest
from factories import BASE_TIME, add_item, add_source
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.collection.ingest import NormalizedItem, store_items
from alpheus.collection.status import recorded_run, summarize
from alpheus.db.models import CollectorStatus, ItemSearchText
from alpheus.feed.search import index_missing, lemma_text, plain_text

HOUR = 3600


def test_recorded_run_stores_success_and_failure(session_factory: sessionmaker[Session]) -> None:
    """Store the time of a good run, and the time and text of a failed one.

    :param session_factory: Session factory of the test database.
    """
    with recorded_run(session_factory, config.PLATFORM_TELEGRAM, HOUR):
        pass
    with pytest.raises(ConnectionError), recorded_run(
        session_factory, config.PLATFORM_TELEGRAM, HOUR
    ):
        raise ConnectionError("Cannot send requests while disconnected")

    with session_factory() as session:
        row = session.get(CollectorStatus, config.PLATFORM_TELEGRAM)
        assert row.last_success_at is not None
        assert row.last_failure_at >= row.last_success_at
        assert row.last_error == "Cannot send requests while disconnected"
        assert row.interval_seconds == HOUR
        assert summarize(row).is_failing


def test_status_turns_stale_without_success() -> None:
    """Call a part stale when no run succeeded for two intervals plus the grace time."""
    row = CollectorStatus(name="vk", interval_seconds=HOUR, last_success_at=BASE_TIME)
    grace = timedelta(seconds=config.STATUS_STALE_GRACE_SECONDS)

    fresh = summarize(row, now=BASE_TIME + timedelta(hours=2) + grace)
    stale = summarize(row, now=BASE_TIME + timedelta(hours=2) + grace + timedelta(seconds=1))

    assert (fresh.is_failing, fresh.is_stale) == (False, False)
    assert (stale.is_failing, stale.is_stale) == (True, True)


def test_status_endpoint(api_client: TestClient, session_factory: sessionmaker[Session]) -> None:
    """List the parts that have run, with their verdicts.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    assert api_client.get("/api/status").json() == []
    with recorded_run(session_factory, config.STATUS_EVENTS, HOUR):
        pass

    (row,) = api_client.get("/api/status").json()

    assert row["name"] == config.STATUS_EVENTS
    assert (row["is_failing"], row["is_stale"], row["last_error"]) == (False, False, None)


def test_search_forms() -> None:
    """Fold case and "ё" in the plain form; keep whole lemmas between spaces."""
    assert plain_text("  Ёлка   и НАЛОГИ ") == "елка и налоги"
    assert lemma_text("Кошек кормят") == " кошка кормить "


def _search(api_client: TestClient, query: str) -> list[str]:
    """Return the texts the feed finds for a search text.

    :param api_client: API test client.
    :param query: Search text.
    :return: Texts of the found posts, newest first.
    """
    response = api_client.get("/api/feed", params={"q": query})
    assert response.status_code == 200
    return [item["text"] for item in response.json()["items"]]


def test_search_by_word_forms(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Find other forms of a word and Cyrillic text in any case; every word must match.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        add_item(session, source, "1", minutes_ago=3, text="Налоги выросли")
        add_item(session, source, "2", minutes_ago=2, text="Кошек кормят дважды")
        add_item(session, source, "3", minutes_ago=1, text="Люди и кошка")
    assert index_missing(session_factory) == 3

    assert _search(api_client, "налог") == ["Налоги выросли"]
    assert _search(api_client, "НАЛОГИ") == ["Налоги выросли"]
    assert _search(api_client, "кошка") == ["Люди и кошка", "Кошек кормят дважды"]
    assert _search(api_client, "человек кошка") == ["Люди и кошка"]
    assert _search(api_client, "кошка налог") == []
    # A piece of a word still matches.
    assert _search(api_client, "кормя") == ["Кошек кормят дважды"]


def test_search_falls_back_to_raw_text_before_indexing(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Find a post that has no search form yet by its raw text.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        add_item(session, source, "1", text="Release notes of Python 3.14")

    assert _search(api_client, "python") == ["Release notes of Python 3.14"]


def test_stored_items_are_indexed(session_factory: sessionmaker[Session]) -> None:
    """Index posts when the collector stores them.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        item = NormalizedItem(
            external_id="1",
            text="Новые вакансии",
            url="https://t.me/news/1",
            published_at=BASE_TIME,
            attachments=[],
        )
        store_items(session, source, [item])
        session.commit()

        (row,) = session.scalars(select(ItemSearchText))
        assert (row.plain, row.lemmas) == ("новые вакансии", " новый вакансия ")
    assert index_missing(session_factory) == 0
