"""Tests of the storage of collected items."""

from __future__ import annotations

from factories import BASE_TIME, add_source
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from alpheus.collection.ingest import NormalizedItem, store_items
from alpheus.db.models import FeedItem


def _item(external_id: str) -> NormalizedItem:
    """Build a normalized item with the given id.

    :param external_id: Id of the publication on the platform.
    :return: The item.
    """
    return NormalizedItem(
        external_id=external_id,
        text=f"text {external_id}",
        url=f"https://t.me/news/{external_id}",
        published_at=BASE_TIME,
        attachments=[{"type": "photo"}],
    )


def test_store_items_skips_known_and_repeated_items(
    session_factory: sessionmaker[Session],
) -> None:
    """Store every publication once, also when it is collected again.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)

        first = store_items(session, source, [_item("1"), _item("2"), _item("2")])
        session.commit()
        second = store_items(session, source, [_item("2"), _item("3")])
        session.commit()

        assert first == 2
        assert second == 1
        assert session.scalar(select(func.count(FeedItem.id))) == 3


def test_same_external_id_in_two_sources_is_stored_twice(
    session_factory: sessionmaker[Session],
) -> None:
    """Treat equal message ids of different channels as different publications.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        news = add_source(session, external_id="100")
        tech = add_source(session, external_id="200", title="Tech", handle="tech")

        assert store_items(session, news, [_item("1")]) == 1
        assert store_items(session, tech, [_item("1")]) == 1


def test_stored_item_keeps_its_fields(session_factory: sessionmaker[Session]) -> None:
    """Round-trip the fields, including the time zone and the attachments.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session)
        store_items(session, source, [_item("1")])
        session.commit()

    with session_factory() as session:
        stored = session.scalars(select(FeedItem)).one()

        assert stored.text == "text 1"
        assert stored.published_at == BASE_TIME
        assert stored.published_at.tzinfo is not None
        assert stored.attachments == [{"type": "photo"}]
        assert stored.collected_at.tzinfo is not None
