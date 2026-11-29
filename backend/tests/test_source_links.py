"""Tests of adding sources by link: link parsing and the ``POST /api/sources`` route."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.db.models import Source
from alpheus.sources.links import SourceLinkError, parse_link


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("https://t.me/data_secrets", ("telegram", "data_secrets")),
        ("t.me/s/Data_Secrets", ("telegram", "Data_Secrets")),
        ("https://telegram.me/news_room/123", ("telegram", "news_room")),
        ("@pythonl", ("telegram", "pythonl")),
        ("https://vk.com/memeblex?w=wall-1_2", ("vk", "memeblex")),
        ("m.vk.ru/club123", ("vk", "club123")),
    ],
)
def test_links_are_recognized(link: str, expected: tuple[str, str]) -> None:
    """Find the platform and the name in the usual forms of a link.

    :param link: Pasted link.
    :param expected: Platform and name.
    """
    assert parse_link(link) == expected


@pytest.mark.parametrize(
    ("link", "reason"),
    [
        ("https://t.me/+AbCdEf123", "Private channel"),
        ("t.me/joinchat/AbCdEf", "Private channel"),
        ("data_secrets", "Not a link"),
        ("example.com/news", "Not a link"),
        ("https://vk.com/", "Not a link to a VK community"),
    ],
)
def test_wrong_links_are_refused(link: str, reason: str) -> None:
    """Refuse invite links and links of other sites with a reason for the reader.

    :param link: Pasted link.
    :param reason: Start of the reason.
    """
    with pytest.raises(SourceLinkError, match=reason):
        parse_link(link)


class FakeVk:
    """Stand-in for the VK client: knows one open and one closed community."""

    async def get_group(self, ref: str) -> dict[str, Any] | None:
        """Find a community like ``groups.getById``.

        :param ref: Id or short name.
        :return: The community, or ``None``.
        """
        groups = {
            "memeblex": {"id": 5, "name": "Мемблексы", "screen_name": "memeblex"},
            "closed_club": {"id": 6, "name": "Closed", "screen_name": "closed_club", "is_closed": 1},
        }
        return groups.get(ref)


def test_links_are_added_in_order(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Add Telegram and VK sources from one paste and explain every refused line.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """

    @asynccontextmanager
    async def open_vk() -> AsyncIterator[FakeVk]:
        """Yield the fake VK client.

        :return: Async iterator that yields the fake.
        """
        yield FakeVk()

    api_client.app.state.open_vk = open_vk
    links = [
        "https://t.me/data_secrets",
        "",
        "vk.com/memeblex",
        "https://t.me/+secret",
        "vk.com/closed_club",
        "@DATA_SECRETS",
    ]

    answer = api_client.post("/api/sources", json={"links": links})

    assert answer.status_code == 200
    assert [(row["ok"], row["message"]) for row in answer.json()] == [
        (True, "added"),
        (True, "added"),
        (False, "Private channel: Alpheus reads only public channels"),
        (False, "closed, cannot be read"),
        (True, "already on"),
    ]
    with session_factory() as session:
        sources = {source.external_id: source for source in session.scalars(select(Source))}
    assert set(sources) == {"@data_secrets", "5"}
    assert sources["@data_secrets"].platform == config.PLATFORM_TELEGRAM
    assert sources["@data_secrets"].is_active
    assert sources["5"].title == "Мемблексы"


def test_vk_link_without_vk_set_up_explains_why(api_client: TestClient) -> None:
    """Refuse a VK link with the reason when the API cannot reach VK.

    :param api_client: API test client.
    """
    answer = api_client.post("/api/sources", json={"links": ["vk.com/memeblex"]})

    assert answer.json()[0]["ok"] is False
    assert answer.json()[0]["message"].startswith("VK failed:")


def test_site_link_with_a_bad_port_is_refused(api_client: TestClient) -> None:
    """A malformed site link is refused with a reason, not with a server error.

    :param api_client: API test client.
    """
    answer = api_client.post("/api/sources", json={"links": ["https://example.com:abc/feed"]})

    assert answer.status_code == 200
    row = answer.json()[0]
    assert not row["ok"]
    assert "not valid" in row["message"]
