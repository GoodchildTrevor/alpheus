"""Events: posts of several sources about one event, grouped by text embeddings.

The grouping has two steps. First every new post that can take part gets a vector from the
embeddings API. Then the events of the last ``config.EVENTS_WINDOW_DAYS`` days are built
again from the stored vectors: posts are taken oldest first, and each joins the open event
whose centre (mean vector) is the most similar, when that similarity reaches
``config.EVENTS_JOIN_THRESHOLD`` and the event began at most ``config.EVENTS_MAX_SPAN_HOURS``
before the post. An event is kept when it has posts of at least ``config.EVENTS_MIN_SOURCES``
sources. Joining by the centre, not by any one member, keeps a long story from chaining
other news into it.

A post takes part when its source is switched on and not kept out of events, it is not an
ad, and its text has at least ``config.EVENTS_MIN_TEXT_CHARS`` characters.

Database calls and the grouping are synchronous; the collector runs a rebuild in a thread.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx
import numpy as np
from sqlalchemy import Select, delete, false, func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.collection.status import recorded_run
from alpheus.db.models import (
    AdFlag,
    Event,
    EventExcludedItem,
    EventItem,
    EventLink,
    EventsOffSource,
    FeedItem,
    ItemEmbedding,
    Source,
)
from alpheus.db.types import utc_now
from alpheus.events.embeddings import create_embeddings_client
from alpheus.exceptions import AlpheusError
from alpheus.feed.ads import not_ad_condition
from alpheus.settings import Settings

logger = logging.getLogger(__name__)

# A VK mention "[club123|Name]" keeps only the name; links are dropped from titles.
_VK_MENTION_PATTERN = re.compile(r"\[(?:club|public|id)\d+\|([^\]]*)\]")
_LINK_PATTERN = re.compile(r"https?://\S+")
# Emojis, bullets and other marks before the first word of a title.
_LEADING_MARKS_PATTERN = re.compile(r"^[^\w«\"„(]+")


@dataclass(frozen=True)
class EventPost:
    """A post that takes part in the grouping."""

    item_id: int
    source_id: int
    published_at: datetime
    text: str
    # Unit-length vector of the post.
    vector: np.ndarray


@dataclass(frozen=True)
class EventsUpdate:
    """Result of one events update."""

    embedded: int
    events: int
    grouped_items: int


@dataclass(frozen=True)
class EventSummary:
    """An event with its posts (newest first) and the titles of their sources."""

    event: Event
    item_ids: list[int]
    source_titles: list[str]


def model_key(model: str) -> str:
    """Return the key stored with every vector: the model and the text version.

    :param model: Name of the embeddings model (``Settings.embeddings_model``).
    :return: Key such as ``qwen3-embedding:instructed-v1``.
    """
    return f"{model}:{config.EVENTS_EMBEDDING_VERSION}"


def embedding_text(text: str) -> str:
    """Return the text sent to the embeddings API for a post.

    :param text: Text of the post.
    :return: The instruction and the post text with its spaces collapsed.
    """
    return config.EVENTS_INSTRUCTION + " ".join(text.split())


def _taking_part(statement: Select, *, with_excluded: bool = False) -> Select:
    """Keep only the posts that can be grouped (see the module description).

    :param statement: Statement that selects from :class:`FeedItem`.
    :param with_excluded: ``True`` to keep also the posts the reader took out of events.
    :return: The statement with the joins and conditions added.
    """
    statement = (
        statement.join(Source, Source.id == FeedItem.source_id)
        .outerjoin(AdFlag, AdFlag.item_id == FeedItem.id)
        .where(
            Source.is_active.is_(True),
            Source.id.not_in(select(EventsOffSource.source_id)),
            not_ad_condition(),
            func.length(func.trim(FeedItem.text)) >= config.EVENTS_MIN_TEXT_CHARS,
        )
    )
    if with_excluded:
        return statement
    return statement.where(FeedItem.id.not_in(select(EventExcludedItem.item_id)))


def _window_start(now: datetime) -> datetime:
    """Return the start of the period whose events are built again.

    :param now: Current time.
    :return: ``now`` minus ``config.EVENTS_WINDOW_DAYS``.
    """
    return now - timedelta(days=config.EVENTS_WINDOW_DAYS)


async def embed_missing(
    settings: Settings,
    session_factory: sessionmaker[Session],
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    """Get vectors for the posts of the window that have none, or an outdated one.

    :param settings: Runtime settings with the embeddings API address.
    :param session_factory: Factory of database sessions.
    :param transport: HTTP transport for tests; ``None`` for the network.
    :return: Number of posts embedded.
    :raises ConfigError: If the embeddings API address is not set.
    :raises EmbeddingsError: If the API cannot be reached or its answer is unusable.
    """
    key = model_key(settings.embeddings_model)
    since = _window_start(utc_now())
    with session_factory() as session:
        statement = _taking_part(
            select(FeedItem.id, FeedItem.text)
            .outerjoin(ItemEmbedding, ItemEmbedding.item_id == FeedItem.id)
            .where(
                FeedItem.published_at >= since,
                or_(ItemEmbedding.item_id.is_(None), ItemEmbedding.model_key != key),
            )
        ).order_by(FeedItem.published_at)
        rows = session.execute(statement).all()
    if not rows:
        return 0

    async with create_embeddings_client(settings, transport) as client:
        # Each batch is stored at once, so a failure keeps the vectors already received.
        for start in range(0, len(rows), config.EMBEDDINGS_BATCH_SIZE):
            batch = rows[start : start + config.EMBEDDINGS_BATCH_SIZE]
            vectors = await client.embed([embedding_text(text) for _, text in batch])
            with session_factory() as session:
                for (item_id, _), vector in zip(batch, vectors, strict=True):
                    array = np.asarray(vector, dtype=np.float32)
                    norm = float(np.linalg.norm(array))
                    if not norm:
                        continue
                    session.merge(
                        ItemEmbedding(
                            item_id=item_id, model_key=key, vector=(array / norm).tobytes()
                        )
                    )
                session.commit()
    return len(rows)


def _centre(group: Sequence[EventPost]) -> np.ndarray:
    """Return the centre of a group: the mean direction of its vectors.

    :param group: Posts of the group.
    :return: Unit-length float64 vector.
    """
    total = np.sum([post.vector for post in group], axis=0, dtype=np.float64)
    return total / np.linalg.norm(total)


def group_posts(
    posts: Iterable[EventPost],
    threshold: float = config.EVENTS_JOIN_THRESHOLD,
    max_span: timedelta = timedelta(hours=config.EVENTS_MAX_SPAN_HOURS),
) -> list[list[EventPost]]:
    """Group posts by similarity to the centre of each open group, oldest post first.

    :param posts: Posts with unit-length vectors of one size.
    :param threshold: Least similarity to a group's centre for a post to join it.
    :param max_span: Longest time from a group's first post to a post that joins it.
    :return: Groups, each in publication order; a post that joined nothing is a group of one.
    """
    ordered = sorted(posts, key=lambda item: (item.published_at, item.item_id))
    if not ordered:
        return []
    groups: list[list[EventPost]] = []
    # Row i is the centre of group i. One array lets a single matrix product compare a post
    # with every open group; a Python loop over the groups took 20 s for 3,000 posts.
    centres = np.empty((len(ordered), ordered[0].vector.size), dtype=np.float32)
    # Groups are created in time order, so the ones too old for a post form a prefix.
    first_open = 0
    for post in ordered:
        while first_open < len(groups) and (
            post.published_at - groups[first_open][0].published_at > max_span
        ):
            first_open += 1
        rough = centres[first_open : len(groups)] @ post.vector
        near = np.flatnonzero(rough >= threshold - config.EVENTS_SIMILARITY_MARGIN)
        best, best_similarity = None, threshold
        for index in (first_open + near).tolist():
            similarity = float(post.vector @ _centre(groups[index]))
            if similarity >= best_similarity:
                best, best_similarity = index, similarity
        if best is None:
            best = len(groups)
            groups.append([post])
        else:
            groups[best].append(post)
        centres[best] = _centre(groups[best])
    return groups


def apply_links(
    groups: list[list[EventPost]], links: dict[int, int]
) -> list[list[EventPost]]:
    """Move the posts the reader added to events into the group of their anchor posts.

    A linked post leaves its own group. A link whose anchor is not grouped (too old, an
    ad, taken out) changes nothing; chains of links are followed to their end.

    :param groups: Groups from :func:`group_posts`.
    :param links: Map from a linked post id to its anchor post id.
    :return: The groups after the moves, each in publication order; empty ones dropped.
    """
    group_of = {post.item_id: index for index, group in enumerate(groups) for post in group}

    def destination(item_id: int) -> int | None:
        seen = set()
        while item_id in links and item_id not in seen:
            seen.add(item_id)
            item_id = links[item_id]
        return group_of.get(item_id)

    moves = {item_id: destination(item_id) for item_id in links if item_id in group_of}
    result: list[list[EventPost]] = [[] for _ in groups]
    for index, group in enumerate(groups):
        for post in group:
            target = moves.get(post.item_id)
            result[index if target is None else target].append(post)
    return [
        sorted(group, key=lambda post: (post.published_at, post.item_id))
        for group in result
        if group
    ]


def headline(text: str) -> str:
    """Make an event title from a post: its first line without marks, links and emojis.

    :param text: Text of the post.
    :return: Title of at most ``config.EVENTS_TITLE_MAX_CHARS`` characters.
    """
    title = ""
    for line in text.splitlines():
        cleaned = _VK_MENTION_PATTERN.sub(r"\1", line)
        cleaned = " ".join(_LINK_PATTERN.sub(" ", cleaned).split())
        cleaned = _LEADING_MARKS_PATTERN.sub("", cleaned)
        if cleaned:
            title = cleaned
            break
    limit = config.EVENTS_TITLE_MAX_CHARS
    if len(title) <= limit:
        return title
    cut = title[: limit - 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > limit // 2 else cut).rstrip(" ,.;:—-") + "…"


def event_title(group: Sequence[EventPost]) -> str:
    """Take the title of an event from the post closest to its centre.

    :param group: Posts of the event.
    :return: Title of the event.
    """
    centre = np.sum([post.vector for post in group], axis=0)
    central = max(group, key=lambda post: float(post.vector @ centre))
    return headline(central.text)


def _same_vector_size(posts: list[EventPost]) -> list[EventPost]:
    """Keep the posts whose vector has the size of the newest post's vector.

    Vectors of another size come from another model under the same name; comparing them
    would fail. They leave the window within a week.

    :param posts: Posts with vectors.
    :return: The posts that can be compared with each other.
    """
    if not posts:
        return posts
    size = max(posts, key=lambda post: (post.published_at, post.item_id)).vector.size
    same = [post for post in posts if post.vector.size == size]
    if len(same) < len(posts):
        logger.warning(
            "%d posts have vectors of another size than %d and are not grouped",
            len(posts) - len(same),
            size,
        )
    return same


@dataclass(frozen=True)
class _RebuildScope:
    """What a rebuild groups. Equal scopes give equal events."""

    # Start of the period whose posts are read.
    start: datetime
    item_ids: frozenset[int]
    # Map from a linked post id to its anchor post id.
    links: dict[int, int]


def _with_vectors(statement: Select, key: str, start: datetime) -> Select:
    """Keep only the posts of a period that can be grouped and have a vector.

    :param statement: Statement that selects from :class:`FeedItem`.
    :param key: Model key of the vectors.
    :param start: Start of the period.
    :return: The statement with the joins and conditions added.
    """
    return _taking_part(
        statement.join(ItemEmbedding, ItemEmbedding.item_id == FeedItem.id).where(
            ItemEmbedding.model_key == key, FeedItem.published_at >= start
        )
    )


def _rebuild_scope(session: Session, key: str, window_start: datetime) -> _RebuildScope:
    """Find the posts and links a rebuild has to group; no texts or vectors are read.

    :param session: Open database session.
    :param key: Model key of the vectors.
    :param window_start: Start of the period whose events are built again.
    :return: The posts and links.
    """
    reopened = select(Event.id).where(Event.last_published_at >= window_start)
    earliest = session.scalar(
        select(func.min(Event.first_published_at)).where(Event.last_published_at >= window_start)
    )
    start = min(earliest, window_start) if earliest else window_start
    # Posts of the events that stay (ended before the window) are not grouped again.
    kept = set(
        session.scalars(select(EventItem.item_id).where(EventItem.event_id.not_in(reopened)))
    )
    item_ids = frozenset(session.scalars(_with_vectors(select(FeedItem.id), key, start)))
    links = dict(session.execute(select(EventLink.item_id, EventLink.anchor_item_id)).all())
    return _RebuildScope(start, item_ids - kept, links)


def _plan_events(
    session: Session, key: str, scope: _RebuildScope
) -> list[tuple[Event, list[int]]]:
    """Group the posts of a rebuild and prepare the events; nothing is stored.

    :param session: Open database session.
    :param key: Model key of the vectors.
    :param scope: Posts and links to group.
    :return: New events, not yet in the session, with the ids of their posts.
    """
    rows = session.execute(
        _with_vectors(
            select(
                FeedItem.id,
                FeedItem.source_id,
                FeedItem.published_at,
                FeedItem.text,
                ItemEmbedding.vector,
            ),
            key,
            scope.start,
        )
    ).all()
    posts = [
        EventPost(item_id, source_id, published_at, text, np.frombuffer(vector, dtype=np.float32))
        for item_id, source_id, published_at, text, vector in rows
        if item_id in scope.item_ids
    ]
    planned = []
    for group in apply_links(group_posts(_same_vector_size(posts)), scope.links):
        sources = {post.source_id for post in group}
        if len(sources) < config.EVENTS_MIN_SOURCES:
            continue
        event = Event(
            title=event_title(group),
            first_published_at=group[0].published_at,
            last_published_at=max(post.published_at for post in group),
            item_count=len(group),
            source_count=len(sources),
        )
        planned.append((event, [post.item_id for post in group]))
    return planned


def _store_events(
    session: Session, planned: list[tuple[Event, list[int]]], window_start: datetime
) -> None:
    """Replace the events of the rebuilt period with the planned ones.

    An event whose posts are the same keeps its id, so an open page can still use it.

    :param session: Open database session that holds the write lock.
    :param planned: New events with the ids of their posts (see :func:`_plan_events`).
    :param window_start: Start of the period whose events are built again.
    """
    in_window = Event.last_published_at >= window_start
    # populate_existing: the session may hold an event as it was before another rebuild.
    stored = {
        event.id: event
        for event in session.scalars(
            select(Event).where(in_window).execution_options(populate_existing=True)
        )
    }
    members: dict[int, set[int]] = {}
    links = select(EventItem.event_id, EventItem.item_id).join(
        Event, Event.id == EventItem.event_id
    )
    for event_id, item_id in session.execute(links.where(in_window)):
        members.setdefault(event_id, set()).add(item_id)
    event_of = {frozenset(item_ids): event_id for event_id, item_ids in members.items()}

    new = []
    for event, item_ids in planned:
        same = stored.pop(event_of.get(frozenset(item_ids)), None)
        if same is None:
            new.append((event, item_ids))
            continue
        # The posts are the same, but the dates are old after a post was taken out, and a
        # new embeddings model can choose another title.
        same.title = event.title
        same.first_published_at = event.first_published_at
        same.last_published_at = event.last_published_at
        same.item_count = event.item_count
        same.source_count = event.source_count

    gone = list(stored)
    session.execute(delete(EventItem).where(EventItem.event_id.in_(gone)))
    session.execute(delete(Event).where(Event.id.in_(gone)))
    session.add_all(event for event, _ in new)
    session.flush()
    session.add_all(
        EventItem(item_id=item_id, event_id=event.id)
        for event, item_ids in new
        for item_id in item_ids
    )
    session.flush()


def rebuild_events(session: Session, key: str, now: datetime | None = None) -> tuple[int, int]:
    """Build the events of the recent posts again from their stored vectors.

    Events that ended before the window stay as they are. An event that reaches into the
    window is built again from its first post. The caller commits the session.

    Everything is read and grouped before the first change, so the write lock of SQLite is
    held only for the short deletes and inserts at the end. This needs a session without
    uncommitted changes: a caller that changed something commits it first.

    :param session: Open database session.
    :param key: Model key of the vectors to use (see :func:`model_key`).
    :param now: Current time; ``None`` for the clock.
    :return: Number of events and number of posts in them; ``(0, 0)`` without any change
        when no vector has this key (the caller's model setting differs from the
        collector's, and the events must not be wiped).
    """
    if session.scalar(select(ItemEmbedding.item_id).where(ItemEmbedding.model_key == key).limit(1)) is None:
        logger.warning("No stored vectors have the key %s; the events stay as they are", key)
        return 0, 0
    window_start = _window_start(now or utc_now())
    scope = _rebuild_scope(session, key, window_start)
    planned = _plan_events(session, key, scope)

    # An UPDATE of no rows takes the write lock of SQLite: from here on nobody else writes.
    session.execute(update(Event).where(false()).values(title=Event.title))
    # Another process or request may have changed something during the grouping, for example
    # the reader took a post out of an event. Storing the old plan would undo that.
    current_scope = _rebuild_scope(session, key, window_start)
    if current_scope != scope:
        planned = _plan_events(session, key, current_scope)

    _store_events(session, planned, window_start)
    return len(planned), sum(len(item_ids) for _, item_ids in planned)


def _rebuild_and_commit(session_factory: sessionmaker[Session], key: str) -> tuple[int, int]:
    """Build the recent events again in a session of its own.

    :param session_factory: Factory of database sessions.
    :param key: Model key of the vectors to use (see :func:`model_key`).
    :return: Number of events and number of posts in them.
    """
    with session_factory() as session:
        counts = rebuild_events(session, key)
        session.commit()
    return counts


async def update_events(
    settings: Settings,
    session_factory: sessionmaker[Session],
    transport: httpx.AsyncBaseTransport | None = None,
) -> EventsUpdate:
    """Embed the new posts and build the recent events again.

    :param settings: Runtime settings with the embeddings API address.
    :param session_factory: Factory of database sessions.
    :param transport: HTTP transport for tests; ``None`` for the network.
    :return: Counts of the update.
    :raises ConfigError: If the embeddings API address is not set.
    :raises EmbeddingsError: If the API cannot be reached or its answer is unusable.
    """
    embedded = await embed_missing(settings, session_factory, transport)
    # In a thread: the collectors share this event loop and must not wait for the grouping.
    events, grouped = await asyncio.to_thread(
        _rebuild_and_commit, session_factory, model_key(settings.embeddings_model)
    )
    return EventsUpdate(embedded, events, grouped)


async def run_events_loop(settings: Settings, session_factory: sessionmaker[Session]) -> None:
    """Update the events once per Telegram interval until the process is stopped.

    :param settings: Runtime settings with the embeddings API address.
    :param session_factory: Factory of database sessions.
    """
    await asyncio.sleep(config.EVENTS_FIRST_DELAY_SECONDS)
    while True:
        try:
            with recorded_run(
                session_factory, config.STATUS_EVENTS, settings.poll_interval_seconds
            ):
                result = await update_events(settings, session_factory)
            logger.info(
                "Events updated: %d posts embedded, %d events with %d posts",
                result.embedded,
                result.events,
                result.grouped_items,
            )
        except Exception:
            # Worker-loop boundary: the embeddings API runs on another computer and can be
            # off; the feed works without events, and the next run tries again.
            logger.exception(
                "Events update failed; the next one runs in %d s", settings.poll_interval_seconds
            )
        await asyncio.sleep(settings.poll_interval_seconds)


def _summaries(session: Session, event_ids: Select | list[int]) -> dict[int, EventSummary]:
    """Load events with their posts (newest first) and the titles of their sources.

    :param session: Open database session.
    :param event_ids: Ids of the events, or a statement that selects them.
    :return: Map from event id to its summary.
    """
    events = {
        event.id: event for event in session.scalars(select(Event).where(Event.id.in_(event_ids)))
    }
    members: dict[int, list[tuple[int, str]]] = {event_id: [] for event_id in events}
    statement = (
        select(EventItem.event_id, EventItem.item_id, Source.title)
        .join(FeedItem, FeedItem.id == EventItem.item_id)
        .join(Source, Source.id == FeedItem.source_id)
        .where(EventItem.event_id.in_(event_ids))
        .order_by(FeedItem.published_at.desc(), FeedItem.id.desc())
    )
    for event_id, item_id, title in session.execute(statement):
        members[event_id].append((item_id, title))
    return {
        event_id: EventSummary(
            event=events[event_id],
            item_ids=[item_id for item_id, _ in rows],
            source_titles=list(dict.fromkeys(title for _, title in rows)),
        )
        for event_id, rows in members.items()
    }


def events_of_items(session: Session, item_ids: Iterable[int]) -> dict[int, EventSummary]:
    """Find the events of several posts.

    :param session: Open database session.
    :param item_ids: Ids of the posts.
    :return: Map from post id to its event; posts in no event are absent.
    """
    ids = set(item_ids)
    if not ids:
        return {}
    summaries = _summaries(
        session, select(EventItem.event_id).where(EventItem.item_id.in_(ids))
    )
    return {
        item_id: summary
        for summary in summaries.values()
        for item_id in summary.item_ids
        if item_id in ids
    }


def event_item_ids(session: Session, event_id: int) -> list[int]:
    """Return the posts of an event, newest first.

    :param session: Open database session.
    :param event_id: Id of the event.
    :return: Ids of the posts.
    :raises LookupError: If the event does not exist.
    """
    if session.get(Event, event_id) is None:
        raise LookupError(f"Event {event_id} not found")
    statement = (
        select(EventItem.item_id)
        .join(FeedItem, FeedItem.id == EventItem.item_id)
        .where(EventItem.event_id == event_id)
        .order_by(FeedItem.published_at.desc(), FeedItem.id.desc())
    )
    return list(session.scalars(statement))


def event_item_ids_of_item(session: Session, item_id: int) -> list[int]:
    """Return the posts of the event a post belongs to now, newest first.

    An event gets a new id when a rebuild changes its posts, but post ids stay, so a page
    that stays open across a rebuild asks by the post.

    :param session: Open database session.
    :param item_id: Id of the post.
    :return: Ids of the posts of its event; empty when the post is in no event now.
    """
    event_id = session.scalar(select(EventItem.event_id).where(EventItem.item_id == item_id))
    return [] if event_id is None else event_item_ids(session, event_id)


def events_off_source_ids(session: Session) -> set[int]:
    """Return the sources kept out of events.

    :param session: Open database session.
    :return: Their ids.
    """
    return set(session.scalars(select(EventsOffSource.source_id)))


def set_source_events(session: Session, source_id: int, enabled: bool, key: str) -> None:
    """Let a source take part in events or keep it out, and build the events again.

    The rebuild uses the stored vectors only, so it needs no network. The switch is committed
    here, the rebuilt events by the caller.

    :param session: Open database session.
    :param source_id: Id of the source.
    :param enabled: ``True`` to let its posts be grouped.
    :param key: Model key of the vectors to use (see :func:`model_key`).
    :raises LookupError: If the source does not exist.
    """
    if session.get(Source, source_id) is None:
        raise LookupError(f"Source {source_id} not found")
    excluded = session.get(EventsOffSource, source_id)
    if enabled and excluded is not None:
        session.delete(excluded)
    elif not enabled and excluded is None:
        session.add(EventsOffSource(source_id=source_id))
    # Committed before the rebuild, so the grouping does not hold the write lock.
    session.commit()
    rebuild_events(session, key)


class NotGroupableError(AlpheusError):
    """The post cannot take part in events: it is short, an ad, or has no vector yet."""


@dataclass(frozen=True)
class PostCandidate:
    """A post in no event that another post could start a new event with."""

    item_id: int
    title: str
    source_title: str


def _check_taking_part(session: Session, item_id: int, *, moving: bool) -> None:
    """Make sure a post can be grouped; a link of a post that cannot would do nothing.

    :param session: Open database session.
    :param item_id: Id of the post.
    :param moving: ``True`` for the post the reader adds somewhere: a post taken out of
        events may be added again, the link lets it back in.
    :raises NotGroupableError: If the post is kept out of events or older than the period
        the rebuild changes.
    """
    post = select(FeedItem.published_at).where(FeedItem.id == item_id)
    published_at = session.scalar(_taking_part(post, with_excluded=moving))
    if published_at is None:
        raise NotGroupableError(
            "This post cannot join events: its channel is kept out of events, or it is an ad"
            " or too short"
            if moving
            else "The other post cannot join events any more"
        )
    if published_at < _window_start(utc_now()):
        raise NotGroupableError(
            f"Posts older than {config.EVENTS_WINDOW_DAYS} days cannot join events any more"
        )


def _vector_of(session: Session, item_id: int, key: str) -> np.ndarray:
    """Return the stored vector of a post.

    :param session: Open database session.
    :param item_id: Id of the post.
    :param key: Model key of the vectors (see :func:`model_key`).
    :return: Unit-length vector.
    :raises LookupError: If the post does not exist.
    :raises NotGroupableError: If the post has no vector.
    """
    if session.get(FeedItem, item_id) is None:
        raise LookupError(f"Item {item_id} not found")
    vector = session.scalar(
        select(ItemEmbedding.vector).where(
            ItemEmbedding.item_id == item_id, ItemEmbedding.model_key == key
        )
    )
    if vector is None:
        raise NotGroupableError(
            "This post cannot join events: it is too short, an ad, or not processed yet"
        )
    return np.frombuffer(vector, dtype=np.float32)


def event_candidates(
    session: Session, item_id: int, key: str, now: datetime | None = None
) -> list[tuple[EventSummary, float]]:
    """Find the events a post could be added to, the most similar first.

    Only events that the rebuild still changes (see :func:`rebuild_events`) and that are at
    most ``config.EVENTS_CANDIDATE_DAYS`` days away from the post are offered.

    :param session: Open database session.
    :param item_id: Id of the post.
    :param key: Model key of the vectors (see :func:`model_key`).
    :param now: Current time; ``None`` for the clock.
    :return: Events with the similarity of the post to their centre.
    :raises LookupError: If the post does not exist.
    :raises NotGroupableError: If the post has no vector.
    """
    vector = _vector_of(session, item_id, key)
    _check_taking_part(session, item_id, moving=True)
    item = session.get(FeedItem, item_id)
    span = timedelta(days=config.EVENTS_CANDIDATE_DAYS)
    current =session.scalar(select(EventItem.event_id).where(EventItem.item_id == item_id))
    event_ids = [
        event_id
        for event_id in session.scalars(
            select(Event.id).where(
                Event.last_published_at
                >= max(item.published_at - span, _window_start(now or utc_now())),
                Event.first_published_at <= item.published_at + span,
            )
        )
        if event_id != current
    ]
    if not event_ids:
        return []
    sums: dict[int, np.ndarray] = {}
    member_vectors = (
        select(EventItem.event_id, ItemEmbedding.vector)
        .join(ItemEmbedding, ItemEmbedding.item_id == EventItem.item_id)
        .where(EventItem.event_id.in_(event_ids), ItemEmbedding.model_key == key)
    )
    for event_id, blob in session.execute(member_vectors):
        # A vector of another size comes from another model (see _same_vector_size).
        if len(blob) != vector.nbytes:
            continue
        member = np.frombuffer(blob, dtype=np.float32).astype(np.float64)
        sums[event_id] = sums[event_id] + member if event_id in sums else member
    similarity = {
        event_id: float(vector @ (total / np.linalg.norm(total)))
        for event_id, total in sums.items()
    }
    # Events without a comparable vector are left out: their similarity is unknown.
    ranked = sorted(
        _summaries(session, list(similarity)).values(),
        key=lambda summary: similarity[summary.event.id],
        reverse=True,
    )
    return [
        (summary, similarity[summary.event.id])
        for summary in ranked[: config.EVENTS_CANDIDATE_LIMIT]
    ]


def post_candidates(
    session: Session, item_id: int, key: str, now: datetime | None = None
) -> list[tuple[PostCandidate, float]]:
    """Find the posts in no event that a post could start a new event with, the most similar first.

    Only posts of other sources that can be grouped, that are still in the rebuilt period
    and at most ``config.EVENTS_CANDIDATE_DAYS`` days away from the post are offered.

    :param session: Open database session.
    :param item_id: Id of the post.
    :param key: Model key of the vectors (see :func:`model_key`).
    :param now: Current time; ``None`` for the clock.
    :return: Posts with their similarity to the post.
    :raises LookupError: If the post does not exist.
    :raises NotGroupableError: If the post has no vector or cannot be grouped.
    """
    vector = _vector_of(session, item_id, key)
    _check_taking_part(session, item_id, moving=True)
    item = session.get(FeedItem, item_id)
    span = timedelta(days=config.EVENTS_CANDIDATE_DAYS)
    rows = session.execute(
        _taking_part(
            select(FeedItem.id, FeedItem.text, Source.title, ItemEmbedding.vector)
            .join(ItemEmbedding, ItemEmbedding.item_id == FeedItem.id)
            .outerjoin(EventItem, EventItem.item_id == FeedItem.id)
            .where(
                ItemEmbedding.model_key == key,
                EventItem.item_id.is_(None),
                FeedItem.source_id != item.source_id,
                FeedItem.published_at
                >= max(item.published_at - span, _window_start(now or utc_now())),
                FeedItem.published_at <= item.published_at + span,
            )
        )
    ).all()
    ranked = sorted(
        (
            (
                PostCandidate(other_id, headline(text), source_title),
                float(vector @ np.frombuffer(blob, dtype=np.float32)),
            )
            for other_id, text, source_title, blob in rows
            # A vector of another size comes from another model (see _same_vector_size).
            if len(blob) == vector.nbytes
        ),
        key=lambda pair: pair[1],
        reverse=True,
    )
    return ranked[: config.EVENTS_CANDIDATE_LIMIT]


def _detach(session: Session, item_id: int) -> None:
    """Take a post out of its event now, also out of an event the rebuild no longer changes.

    The event is deleted when fewer than ``config.EVENTS_MIN_SOURCES`` sources remain.

    :param session: Open database session.
    :param item_id: Id of the post.
    """
    link = session.get(EventItem, item_id)
    if link is None:
        return
    event_id = link.event_id
    session.delete(link)
    session.flush()
    settle_event(session, event_id)


def settle_event(session: Session, event_id: int) -> None:
    """Fix an event after it lost posts, also one the rebuild no longer changes.

    The event is deleted when fewer than ``config.EVENTS_MIN_SOURCES`` sources remain;
    otherwise its counts are updated.

    :param session: Open database session.
    :param event_id: Id of the event; a deleted event is skipped.
    """
    event = session.get(Event, event_id)
    if event is None:
        return
    remaining = session.execute(
        select(EventItem.item_id, FeedItem.source_id)
        .join(FeedItem, FeedItem.id == EventItem.item_id)
        .where(EventItem.event_id == event_id)
    ).all()
    sources = {source_id for _, source_id in remaining}
    if len(sources) < config.EVENTS_MIN_SOURCES:
        session.execute(delete(EventItem).where(EventItem.event_id == event_id))
        session.delete(event)
    else:
        event.item_count = len(remaining)
        event.source_count = len(sources)
    session.flush()


def set_item_excluded(session: Session, item_id: int, excluded: bool, key: str) -> None:
    """Take a post out of events for good, or let it be grouped again; events are rebuilt.

    The choice is committed here, the rebuilt events by the caller.

    :param session: Open database session.
    :param item_id: Id of the post.
    :param excluded: ``True`` to keep the post out of events.
    :param key: Model key of the vectors (see :func:`model_key`).
    :raises LookupError: If the post does not exist.
    """
    if session.get(FeedItem, item_id) is None:
        raise LookupError(f"Item {item_id} not found")
    row = session.get(EventExcludedItem, item_id)
    if excluded:
        if row is None:
            session.add(EventExcludedItem(item_id=item_id))
        link = session.get(EventLink, item_id)
        if link is not None:
            session.delete(link)
        session.flush()
        _detach(session, item_id)
    elif row is not None:
        session.delete(row)
    # Committed before the rebuild, so the grouping does not hold the write lock.
    session.commit()
    rebuild_events(session, key)


def link_item_to_event(session: Session, item_id: int, event_id: int, key: str) -> None:
    """Add a post to an event; the link outlives rebuilds. Events are rebuilt at once.

    The link is committed here, the rebuilt events by the caller.

    :param session: Open database session.
    :param item_id: Id of the post.
    :param event_id: Id of the event.
    :param key: Model key of the vectors (see :func:`model_key`).
    :raises LookupError: If the post or the event does not exist.
    :raises NotGroupableError: If the post has no vector or the event has no other post.
    """
    _vector_of(session, item_id, key)
    members = [member for member in event_item_ids(session, event_id) if member != item_id]
    if not members:
        raise NotGroupableError("The event has no other post to join")
    _check_taking_part(session, item_id, moving=True)
    excluded = session.get(EventExcludedItem, item_id)
    if excluded is not None:
        session.delete(excluded)
    # The newest post of the event stands for it: this link gives the event a new id.
    session.merge(EventLink(item_id=item_id, anchor_item_id=members[0]))
    # Committed before the rebuild, so the grouping does not hold the write lock.
    session.commit()
    rebuild_events(session, key)


def link_item_to_post(session: Session, item_id: int, other_id: int, key: str) -> None:
    """Join a post with a post of another source; the two start an event if neither is in one.

    The link outlives rebuilds, like :func:`link_item_to_event`. Events are rebuilt at once.

    :param session: Open database session.
    :param item_id: Id of the post that moves.
    :param other_id: Id of the post it joins.
    :param key: Model key of the vectors (see :func:`model_key`).
    :raises LookupError: If one of the posts does not exist.
    :raises NotGroupableError: If one of them cannot be grouped, or both have one source.
    """
    _vector_of(session, item_id, key)
    _vector_of(session, other_id, key)
    if session.get(FeedItem, item_id).source_id == session.get(FeedItem, other_id).source_id:
        raise NotGroupableError("Posts of one channel cannot make an event")
    _check_taking_part(session, item_id, moving=True)
    _check_taking_part(session, other_id, moving=False)
    excluded = session.get(EventExcludedItem, item_id)
    if excluded is not None:
        session.delete(excluded)
    session.merge(EventLink(item_id=item_id, anchor_item_id=other_id))
    # Committed before the rebuild, so the grouping does not hold the write lock.
    session.commit()
    rebuild_events(session, key)
