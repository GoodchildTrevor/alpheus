"""Reading RSS 2.0, RSS 1.0 (RDF) and Atom feeds, and finding a site's feed in its page.

The standard library parser is used: it does not load external entities, and the expat
library under it stops entity-expansion attacks, so feeds from any site are safe to read.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

from alpheus import config
from alpheus.exceptions import AlpheusError


class FeedError(AlpheusError):
    """A downloaded document is not a feed, or a site gave no feed."""


@dataclass(frozen=True)
class FeedEntry:
    """One entry of a feed."""

    entry_id: str
    title: str
    link: str | None
    published_at: datetime | None
    # Summary or content as the site sent it, usually HTML.
    summary: str
    image: str | None = None


@dataclass(frozen=True)
class Feed:
    """A parsed feed."""

    title: str
    link: str | None
    entries: list[FeedEntry] = field(default_factory=list)


def _name(element: ElementTree.Element) -> str:
    """Return the tag of an element without its namespace.

    :param element: XML element.
    :return: Local name, for example ``item``.
    """
    return element.tag.rsplit("}", 1)[-1]


def _child(element: ElementTree.Element, *names: str) -> ElementTree.Element | None:
    """Find the first child with one of the given local names, in the order of the names.

    :param element: Parent element.
    :param names: Local names to look for.
    :return: The child, or ``None``.
    """
    for name in names:
        for child in element:
            if _name(child) == name:
                return child
    return None


def _text(element: ElementTree.Element, *names: str) -> str:
    """Return the stripped text of the first child with one of the given names.

    :param element: Parent element.
    :param names: Local names to look for.
    :return: The text, or an empty string.
    """
    child = _child(element, *names)
    return (child.text or "").strip() if child is not None else ""


def _date(value: str) -> datetime | None:
    """Read an RSS (RFC 822) or Atom (ISO 8601) date.

    :param value: Date text.
    :return: Aware datetime, or ``None`` when the text is not a date.
    """
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _atom_link(element: ElementTree.Element) -> str | None:
    """Return the page link of an Atom feed or entry.

    :param element: Atom ``feed`` or ``entry`` element.
    :return: ``href`` of the alternate link, or of the first link.
    """
    links = [child for child in element if _name(child) == "link" and child.get("href")]
    for link in links:
        if link.get("rel", "alternate") == "alternate":
            return link.get("href")
    return links[0].get("href") if links else None


def _image(element: ElementTree.Element, summary: str) -> str | None:
    """Find a picture of an entry: media thumbnail or content, image enclosure, first <img>.

    :param element: RSS ``item`` or Atom ``entry`` element.
    :param summary: Summary HTML of the entry.
    :return: Image URL, or ``None``.
    """
    for child in element:
        name = _name(child)
        url = child.get("url") or child.get("href")
        if not url:
            continue
        kind = child.get("type") or ""
        if name == "thumbnail":
            return url
        if name == "content" and (child.get("medium") == "image" or kind.startswith("image/")):
            return url
        if name in ("enclosure", "link") and kind.startswith("image/"):
            return url
    match = re.search(r"<img[^>]+src=[\"']([^\"']+)[\"']", summary, flags=re.IGNORECASE)
    return match.group(1) if match else None


def _entry(element: ElementTree.Element, atom: bool) -> FeedEntry:
    """Read one RSS item or Atom entry.

    :param element: The item element.
    :param atom: ``True`` for an Atom entry.
    :return: The entry.
    """
    link = _atom_link(element) if atom else _text(element, "link") or None
    summary = _text(element, "summary", "description", "encoded", "content")
    published = _date(_text(element, "published", "pubDate", "date", "updated", "issued"))
    entry_id = _text(element, "id", "guid") or link or _text(element, "title")
    return FeedEntry(
        entry_id=entry_id,
        title=_text(element, "title"),
        link=link,
        published_at=published,
        summary=summary,
        image=_image(element, summary),
    )


def parse_feed(data: bytes) -> Feed:
    """Read an RSS 2.0, RSS 1.0 or Atom document.

    :param data: The downloaded document.
    :return: The feed with its entries, in the document's order.
    :raises FeedError: If the document is not XML or not a feed.
    """
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as err:
        raise FeedError(f"Not a feed: {err}") from err
    kind = _name(root)
    if kind == "feed":
        entries = [_entry(child, atom=True) for child in root if _name(child) == "entry"]
        return Feed(_text(root, "title"), _atom_link(root), entries)
    if kind in ("rss", "RDF"):
        channel = _child(root, "channel")
        if channel is None:
            raise FeedError("Not a feed: the RSS document has no channel")
        # RSS 2.0 keeps the items in the channel; RSS 1.0 keeps them beside it.
        holder = channel if kind == "rss" else root
        entries = [_entry(child, atom=False) for child in holder if _name(child) == "item"]
        return Feed(_text(channel, "title"), _text(channel, "link") or None, entries)
    raise FeedError(f"Not a feed: the document is <{kind}>")


class _FeedLinkFinder(HTMLParser):
    """Collects the feed links a page declares in ``<link rel="alternate">``."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        rel = values.get("rel", "").lower().split()
        if tag == "link" and "alternate" in rel and values.get("type", "").lower() in config.RSS_FEED_TYPES:
            if values.get("href"):
                self.links.append(values["href"])


def find_feed_links(page: str, page_url: str) -> list[str]:
    """Find the feed addresses a page declares.

    :param page: HTML of the page.
    :param page_url: Address of the page, to resolve relative links.
    :return: Absolute feed addresses, in the page's order.
    """
    finder = _FeedLinkFinder()
    finder.feed(page)
    return [urljoin(page_url, link) for link in finder.links]


class _TextExtractor(HTMLParser):
    """Turns HTML into plain text with paragraph breaks."""

    BLOCKS = frozenset({"p", "br", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "tr"})
    SKIPPED = frozenset({"script", "style"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIPPED:
            self.skipping += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIPPED:
            self.skipping = max(0, self.skipping - 1)
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    """Return the plain text of an HTML fragment: tags removed, paragraphs kept.

    :param html: HTML or plain text.
    :return: Text with single spaces and at most one empty line between paragraphs.
    """
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    lines = [" ".join(line.split()) for line in "".join(extractor.parts).splitlines()]
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


async def download(client: httpx.AsyncClient, url: str) -> tuple[bytes, str]:
    """Download a feed or a page, refusing documents larger than ``config.RSS_MAX_BYTES``.

    :param client: HTTP client that follows redirects.
    :param url: Address.
    :return: The body and the final address after redirects.
    :raises FeedError: If the site answers with an error or the document is too large.
    :raises httpx.HTTPError: If the site cannot be reached.
    """
    async with client.stream("GET", url) as response:
        if response.status_code != httpx.codes.OK:
            raise FeedError(f"The site answered {response.status_code}")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > config.RSS_MAX_BYTES:
                raise FeedError(f"The document is larger than {config.RSS_MAX_BYTES} bytes")
        return bytes(body), str(response.url)


def open_http(
    transport: httpx.AsyncBaseTransport | None = None, proxy: str | None = None
) -> httpx.AsyncClient:
    """Create the HTTP client for feeds and pages.

    Proxy variables of the environment (HTTPS_PROXY and others) are ignored: a process
    started from a shell keeps the proxy port of that moment, and the proxy app can move to
    another port later. The proxy is passed in instead, looked up for each use.

    :param transport: Replacement transport; tests pass a mock.
    :param proxy: Proxy URL, or ``None`` for a direct connection.
    :return: Client that follows redirects and sends ``config.RSS_USER_AGENT``.
    :raises FeedError: If the proxy is a SOCKS4 one: httpx supports only http:// and
        socks5:// proxies (socks5 through the ``socksio`` package), while Telegram also
        takes socks4.
    """
    if proxy and proxy.lower().startswith("socks4"):
        raise FeedError("Sites need an http:// or socks5:// proxy; socks4 works only for Telegram")
    return httpx.AsyncClient(
        transport=transport,
        proxy=proxy,
        trust_env=False,
        timeout=config.RSS_TIMEOUT_SECONDS,
        follow_redirects=True,
        headers={"User-Agent": config.RSS_USER_AGENT},
    )


async def find_feed(client: httpx.AsyncClient, url: str) -> tuple[str, Feed]:
    """Find the feed behind a link: the link itself, or the first feed its page declares.

    :param client: HTTP client from :func:`open_http`.
    :param url: Feed address or address of a page of the site.
    :return: The feed address and the parsed feed.
    :raises FeedError: If neither the link nor its page gives a feed.
    :raises httpx.HTTPError: If the site cannot be reached.
    """
    body, final_url = await download(client, url)
    try:
        return final_url, parse_feed(body)
    except FeedError:
        pass
    links = find_feed_links(body.decode("utf-8", errors="replace"), final_url)
    if not links:
        raise FeedError("No feed found on this page")
    feed_body, feed_url = await download(client, links[0])
    return feed_url, parse_feed(feed_body)
