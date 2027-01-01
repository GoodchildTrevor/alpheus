"""Tests of the RSS and Atom feeds: reading, finding a site's feed, collecting, adding."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.db.models import FeedItem, Source
from alpheus.rss import collector
from alpheus.rss.feeds import (
    FeedEntry,
    FeedError,
    find_feed,
    html_to_text,
    open_http,
    parse_feed,
)

RSS = """<?xml version="1.0"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
<channel><title>The Quietus</title><link>https://thequietus.com</link>
{items}
</channel></rss>"""

ITEM = """<item><title>Album {n}</title><link>https://thequietus.com/{n}</link>
<guid>q-{n}</guid><pubDate>Thu, {day:02d} Nov 2026 07:00:00 +0000</pubDate>
<description>&lt;p&gt;Review &lt;b&gt;{n}&lt;/b&gt;&lt;/p&gt;&lt;p&gt;Second&lt;/p&gt;</description>
<media:thumbnail url="https://img.example/{n}.jpg"/></item>"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Blog</title>
<link rel="self" href="https://blog.example/atom.xml"/><link href="https://blog.example/"/>
<entry><id>tag:blog,1</id><title>Hello</title><link href="https://blog.example/1"/>
<updated>2026-11-26T15:09:31Z</updated><summary type="html">&lt;img src="https://blog.example/a.png"&gt; Text</summary></entry>
</feed>"""


def _rss(count: int) -> str:
    """Build an RSS feed with ``count`` items, the newest first.

    :param count: Number of items.
    :return: The feed.
    """
    return RSS.format(items="".join(ITEM.format(n=n, day=n) for n in range(count, 0, -1)))


def test_rss_and_atom_are_read() -> None:
    """Read title, link, id, date, summary and picture from RSS 2.0 and Atom."""
    rss = parse_feed(_rss(2).encode())
    atom = parse_feed(ATOM.encode())

    assert (rss.title, rss.link, len(rss.entries)) == ("The Quietus", "https://thequietus.com", 2)
    entry = rss.entries[0]
    assert (entry.entry_id, entry.link, entry.image) == (
        "q-2",
        "https://thequietus.com/2",
        "https://img.example/2.jpg",
    )
    assert entry.published_at.isoformat() == "2026-11-02T07:00:00+00:00"
    assert (atom.title, atom.link) == ("Blog", "https://blog.example/")
    assert atom.entries[0].image == "https://blog.example/a.png"
    assert atom.entries[0].published_at.year == 2026


def test_a_page_is_not_a_feed() -> None:
    """Refuse a document that is not RSS or Atom."""
    with pytest.raises(FeedError):
        parse_feed(b"<html><body>hi</body></html>")


def test_html_becomes_plain_text() -> None:
    """Keep paragraphs, drop tags, scripts and extra spaces."""
    text = html_to_text("<p>One &amp; <b>two</b></p><script>x()</script><p>Three</p>")

    assert text == "One & two\n\nThree"


def _site(routes: dict[str, str]) -> httpx.MockTransport:
    """Build a fake site that answers the given paths.

    :param routes: Body by URL path; other paths answer 404.
    :return: Transport for :func:`open_http`.
    """

    def answer(request: httpx.Request) -> httpx.Response:
        body = routes.get(request.url.path)
        return httpx.Response(200, text=body) if body is not None else httpx.Response(404)

    return httpx.MockTransport(answer)


def test_feed_is_found_through_the_page() -> None:
    """Follow the feed link a page declares."""
    page = '<html><head><link rel="alternate" type="application/rss+xml" href="/feed"></head></html>'
    transport = _site({"/": page, "/feed": _rss(1)})

    async def run() -> tuple[str, str]:
        async with open_http(transport) as client:
            url, feed = await find_feed(client, "https://thequietus.com/")
            return url, feed.title

    assert asyncio.run(run()) == ("https://thequietus.com/feed", "The Quietus")


def _add_feed_source(session_factory: sessionmaker[Session]) -> int:
    """Store a switched-on RSS source.

    :param session_factory: Session factory of the test database.
    :return: Its id.
    """
    with session_factory() as session:
        source = Source(
            platform=config.PLATFORM_RSS,
            external_id="https://thequietus.com/feed",
            title="The Quietus",
            url="https://thequietus.com",
            is_active=True,
        )
        session.add(source)
        session.commit()
        return source.id


def test_first_collection_takes_only_the_newest_entries(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Take the newest entries first, then every new one.

    :param session_factory: Session factory of the test database.
    :param monkeypatch: Pytest helper used to shrink the first-collection limit.
    """
    monkeypatch.setattr(config, "RSS_BACKFILL_LIMIT", 2)
    source_id = _add_feed_source(session_factory)
    pages = {"/feed": _rss(3)}

    async def collect() -> int:
        async with open_http(_site(pages)) as client:
            return await collector.collect_source(client, session_factory, source_id)

    first = asyncio.run(collect())
    pages["/feed"] = _rss(5)
    second = asyncio.run(collect())

    assert (first, second) == (2, 2)
    with session_factory() as session:
        ids = sorted(session.scalars(select(FeedItem.external_id)))
        text = session.scalar(select(FeedItem.text).where(FeedItem.external_id == "q-3"))
    # Entry 1 was beyond the first limit and is never taken later either.
    assert ids == ["q-2", "q-3", "q-4", "q-5"]
    assert text == "Album 3\n\nReview 3\n\nSecond"


def test_site_link_is_added_and_shows_previews(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Add a site by the link of its page; its entries show the feed's picture.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    page = '<link rel="alternate" type="application/atom+xml" href="https://blog.example/atom.xml">'
    transport = _site({"/": page, "/atom.xml": ATOM})
    api_client.app.state.rss_transport = transport

    first = api_client.post("/api/sources", json={"links": ["https://blog.example/"]}).json()
    again = api_client.post("/api/sources", json={"links": ["https://blog.example/"]}).json()

    assert (first[0]["ok"], first[0]["message"], first[0]["title"]) == (True, "added", "Blog")
    assert again[0]["message"] == "already on"
    with session_factory() as session:
        source_id = session.scalar(select(Source.id).where(Source.platform == config.PLATFORM_RSS))

    async def collect() -> int:
        async with open_http(transport) as client:
            return await collector.collect_source(client, session_factory, source_id)

    assert asyncio.run(collect()) == 1
    item = api_client.get("/api/feed").json()["items"][0]
    assert item["previews"] == ["https://blog.example/a.png"]
    assert item["large_previews"] == ["https://blog.example/a.png"]
    assert item["url"] == "https://blog.example/1"


def test_first_collection_follows_the_backfill_setting(
    session_factory: sessionmaker[Session],
) -> None:
    """Take as many entries at the first collection as ALPHEUS_BACKFILL_LIMIT says.

    :param session_factory: Session factory of the test database.
    """
    source_id = _add_feed_source(session_factory)

    async def collect() -> int:
        async with open_http(_site({"/feed": _rss(3)})) as client:
            return await collector.collect_source(
                client, session_factory, source_id, backfill_limit=1
            )

    assert asyncio.run(collect()) == 1


def test_relative_links_and_images_are_resolved_against_the_feed() -> None:
    """A relative entry link or image address points to the site, not to Alpheus."""
    entry = FeedEntry(
        entry_id="1",
        title="Post",
        link="/posts/1",
        published_at=None,
        summary="",
        image="img/1.jpg",
    )
    now = datetime(2026, 11, 29, tzinfo=UTC)

    [item] = collector.normalize_entries(
        [entry], "https://blog.example", now, base_url="https://blog.example/feeds/all.xml"
    )

    assert item.url == "https://blog.example/posts/1"
    assert item.raw["link"] == "https://blog.example/posts/1"
    assert item.raw["image"] == "https://blog.example/feeds/img/1.jpg"


def test_relative_links_follow_a_redirected_feed(session_factory: sessionmaker[Session]) -> None:
    """Resolve a relative entry link against the feed's address after a redirect.

    :param session_factory: Session factory of the test database.
    """
    source_id = _add_feed_source(session_factory)
    feed = RSS.format(items="<item><title>Post</title><link>story/1</link><guid>s-1</guid></item>")

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "thequietus.com":
            return httpx.Response(301, headers={"Location": "https://cdn.example/news/rss.xml"})
        return httpx.Response(200, text=feed)

    async def collect() -> int:
        async with open_http(httpx.MockTransport(answer)) as client:
            return await collector.collect_source(client, session_factory, source_id)

    assert asyncio.run(collect()) == 1
    with session_factory() as session:
        assert session.scalar(select(FeedItem.url)) == "https://cdn.example/news/story/1"


def test_malformed_entry_link_does_not_stop_the_feed() -> None:
    """A link that urljoin cannot read is kept as it is; the other entries still come."""
    entries = [
        FeedEntry(
            entry_id="1",
            title="Bad",
            link="http://[broken/post",
            published_at=None,
            summary="",
            image="http://[broken/1.jpg",
        ),
        FeedEntry(entry_id="2", title="Good", link="/posts/2", published_at=None, summary=""),
    ]
    now = datetime(2026, 11, 29, tzinfo=UTC)

    bad, good = collector.normalize_entries(entries, "https://blog.example", now)

    assert bad.url == "http://[broken/post"
    assert bad.raw["image"] == "http://[broken/1.jpg"
    assert good.url == "https://blog.example/posts/2"


def test_socks4_proxy_is_refused_for_sites() -> None:
    """httpx has no SOCKS4 support: say so instead of failing deep in a request."""
    with pytest.raises(FeedError, match="socks4 works only for Telegram"):
        open_http(proxy="socks4://127.0.0.1:1080")
