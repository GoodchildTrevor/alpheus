"""Tests of the ad rules, the ad flags and how the feed treats ads."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from factories import add_item, add_source
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from alpheus.collection.ingest import NormalizedItem, store_items
from alpheus.db.models import AdFlag
from alpheus.feed.ads import match_ad_rule, scan_all_items, set_ad_verdict, unmask_lookalikes


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("Скидки до 50%!\nРеклама. ООО «Ромашка», ИНН 7700000000, erid: 2VtzqwXyZ1", "erid"),
        ("Подробности по ссылке https://shop.example/?erid=LjN8KabcD", "erid"),
        ("Лучшие курсы английского\n\nРеклама. ИП Иванов И. И.", "ad marking line"),
        ("Новый тариф уже доступен #реклама", "ad hashtag"),
        ("Публикуется на правах рекламы", "ad phrase"),
        ("Это партнёрский материал от банка", "ad phrase"),
    ],
)
def test_marked_ads_match_a_rule(text: str, rule: str) -> None:
    """Catch ads marked as Russian law requires.

    :param text: Post text.
    :param rule: Name of the rule that must match.
    """
    assert match_ad_rule(text) == rule


@pytest.mark.parametrize(
    "text",
    [
        "Реклама в метро подорожала на 20%",
        "Рекламодатели уходят из соцсетей",
        "Новые кроссовки #adidas вышли сегодня",
        "Концерт 12 декабря, билеты в продаже",
    ],
)
def test_ordinary_posts_match_no_rule(text: str) -> None:
    """Leave news about advertising and ordinary posts alone.

    :param text: Post text.
    """
    assert match_ad_rule(text) is None


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        # Latin "P", "e", "a" inside the Russian word.
        ("Pеклaмa. ООО Ромашка", "ad marking line"),
        ("#peклaмa", "ad hashtag"),
        ("Нa пpaвax peклaмы", "ad phrase"),
        # A Latin-only word is not changed: erid still matches.
        ("erid: 2VtzqwXyZ1", "erid"),
    ],
)
def test_latin_lookalike_letters_do_not_hide_ads(text: str, rule: str) -> None:
    """Read Latin look-alike letters inside Russian words as Cyrillic.

    :param text: Post text with mixed letters.
    :param rule: Name of the rule that must match.
    """
    assert match_ad_rule(text) == rule


def test_latin_words_stay_as_they_are() -> None:
    """Change only words that have Cyrillic letters."""
    assert unmask_lookalikes("Hello, Pеклама, OK") == "Hello, Реклама, OK"


def test_new_items_are_flagged_on_store(session_factory: sessionmaker[Session]) -> None:
    """Flag an ad when the collector stores it, and leave ordinary posts without a flag.

    :param session_factory: Session factory of the test database.
    """
    now = datetime.now(UTC)
    with session_factory() as session:
        source = add_source(session, external_id="100")
        items = [
            NormalizedItem("1", "Скидки! #реклама", "https://t.me/a/1", now),
            NormalizedItem("2", "Обычная новость", "https://t.me/a/2", now),
        ]

        assert store_items(session, source, items) == 2
        flags = session.query(AdFlag).all()
        assert [flag.rule for flag in flags] == ["ad hashtag"]


def test_scan_updates_rules_and_keeps_verdicts(session_factory: sessionmaker[Session]) -> None:
    """Re-apply the rules: add new matches, drop stale ones, never touch the reader's verdict.

    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session, external_id="100")
        ad = add_item(session, source, "1", minutes_ago=1, text="Скидки #реклама")
        stale = add_item(session, source, "2", minutes_ago=2, text="Обычная новость")
        judged = add_item(session, source, "3", minutes_ago=3, text="Тоже обычная")
        session.add(AdFlag(item_id=stale.id, rule="old rule"))
        set_ad_verdict(session, judged.id, True)
        session.commit()

        counts, checked = scan_all_items(session)
        session.commit()

        assert (dict(counts), checked) == ({"ad hashtag": 1}, 3)
        assert session.get(AdFlag, ad.id).rule == "ad hashtag"
        assert session.get(AdFlag, stale.id) is None
        assert session.get(AdFlag, judged.id).user_verdict is True


def _texts(response_json: dict) -> list[str]:
    """Return the texts of a feed response, in order.

    :param response_json: Body of a ``GET /api/feed`` response.
    :return: Item texts.
    """
    return [item["text"] for item in response_json["items"]]


def test_feed_hides_ads_until_asked(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Hide ads from the feed and the unread counts; show them on request, in Saved and in folders.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session, external_id="100")
        add_item(session, source, "1", minutes_ago=1, text="Новость")
        ad = add_item(session, source, "2", minutes_ago=2, text="Скидки #реклама")
        scan_all_items(session)
        session.commit()

    assert _texts(api_client.get("/api/feed").json()) == ["Новость"]
    assert api_client.get("/api/sources").json()[0]["unread_count"] == 1

    shown = api_client.get("/api/feed", params={"show_ads": "true"}).json()["items"]
    assert [(i["text"], i["is_ad"], i["ad_rule"]) for i in shown] == [
        ("Новость", False, None),
        ("Скидки #реклама", True, "ad hashtag"),
    ]

    api_client.put(f"/api/items/{ad.id}/state", json={"is_saved": True})
    folder = api_client.post("/api/folders", json={"name": "Later"}).json()
    api_client.put(f"/api/folders/{folder['id']}/items/{ad.id}")
    assert _texts(api_client.get("/api/feed", params={"view": "saved"}).json()) == [
        "Скидки #реклама"
    ]
    assert _texts(api_client.get("/api/feed", params={"folder_id": folder["id"]}).json()) == [
        "Скидки #реклама"
    ]


def test_reader_verdict_overrules_the_rule(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Show a flagged post after "Not an ad", and hide an ordinary one after "Mark as ad".

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session, external_id="100")
        flagged = add_item(session, source, "1", minutes_ago=1, text="Скидки #реклама")
        plain = add_item(session, source, "2", minutes_ago=2, text="Новость")
        scan_all_items(session)
        session.commit()

    response = api_client.put(f"/api/items/{flagged.id}/ad", json={"is_ad": False})
    assert response.json() == {"item_id": flagged.id, "is_ad": False, "rule": "ad hashtag"}
    api_client.put(f"/api/items/{plain.id}/ad", json={"is_ad": True})

    assert _texts(api_client.get("/api/feed").json()) == ["Скидки #реклама"]
    assert api_client.put("/api/items/999/ad", json={"is_ad": True}).status_code == 404
