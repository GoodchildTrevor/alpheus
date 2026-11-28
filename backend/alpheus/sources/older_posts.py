"""Older posts of one channel, loaded on the reader's request.

The first collection keeps only the newest posts of a channel. At the end of a channel's
feed the reader can ask for older ones. The web server cannot reach Telegram itself (only
the collector holds the Telegram session), so it stores a request, and the collector
handles it at its next new-source check. Each platform's collector reads the posts; this
module keeps the requests.
"""

from __future__ import annotations

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.db.models import FeedItem, OlderPostsRequest, Source
from alpheus.db.types import utc_now
from alpheus.exceptions import AlpheusError


class OlderPostsError(AlpheusError):
    """Older posts cannot be asked for this source."""


def oldest_stored_id(session: Session, source_id: int) -> int | None:
    """Return the platform id of the oldest stored post of a source.

    Telegram message ids and VK post ids grow with time, so the smallest id is the oldest
    post.

    :param session: Open database session.
    :param source_id: Id of the source.
    :return: The id, or ``None`` when the source has no stored posts.
    """
    return session.scalar(
        select(func.min(cast(FeedItem.external_id, Integer))).where(
            FeedItem.source_id == source_id
        )
    )


def request_older(session: Session, source_id: int) -> OlderPostsRequest:
    """Ask the collector for older posts of a source.

    A request that is still waiting is kept as it is. The caller commits the session.

    :param session: Open database session.
    :param source_id: Id of the source.
    :return: The waiting request.
    :raises LookupError: If the source does not exist.
    :raises OlderPostsError: If the platform has no older posts to give, the source has
        no stored posts yet, or an earlier request found no older posts.
    """
    source = session.get(Source, source_id)
    if source is None:
        raise LookupError(f"Source {source_id} does not exist")
    if source.platform not in config.OLDER_POSTS_PLATFORMS:
        raise OlderPostsError("Sites give only their latest posts, so there is nothing older")
    if oldest_stored_id(session, source_id) is None:
        raise OlderPostsError("This channel has no posts yet; wait for its first collection")
    request = session.get(OlderPostsRequest, source_id)
    if request is None:
        request = OlderPostsRequest(source_id=source_id)
        session.add(request)
    elif request.status == config.OLDER_STATUS_PENDING:
        return request
    elif request.status == config.OLDER_STATUS_EXHAUSTED:
        raise OlderPostsError("This channel has no older posts")
    request.status = config.OLDER_STATUS_PENDING
    request.requested_at = utc_now()
    request.finished_at = None
    request.added_count = None
    request.error = None
    session.flush()
    return request


def pending_source_ids(session_factory: sessionmaker[Session], platform: str) -> list[int]:
    """List the sources of one platform that wait for older posts.

    :param session_factory: Factory of database sessions.
    :param platform: Platform of the sources.
    :return: Source ids, oldest request first.
    """
    with session_factory() as session:
        return list(
            session.scalars(
                select(OlderPostsRequest.source_id)
                .join(Source, Source.id == OlderPostsRequest.source_id)
                .where(
                    Source.platform == platform,
                    OlderPostsRequest.status == config.OLDER_STATUS_PENDING,
                )
                .order_by(OlderPostsRequest.requested_at)
            )
        )


def finish_request(
    session_factory: sessionmaker[Session],
    source_id: int,
    *,
    added: int = 0,
    exhausted: bool = False,
    error: Exception | None = None,
) -> None:
    """Store the result of a request.

    :param session_factory: Factory of database sessions.
    :param source_id: Id of the source.
    :param added: Number of posts stored.
    :param exhausted: The platform has no posts older than the stored ones.
    :param error: The error that stopped the request, if any.
    """
    with session_factory() as session:
        request = session.get(OlderPostsRequest, source_id)
        if request is None:
            return
        if error is not None:
            request.status = config.OLDER_STATUS_FAILED
            request.error = f"{type(error).__name__}: {error}"[: config.LAST_ERROR_MAX_LENGTH]
        elif exhausted:
            request.status = config.OLDER_STATUS_EXHAUSTED
        else:
            request.status = config.OLDER_STATUS_DONE
        request.added_count = added
        request.finished_at = utc_now()
        session.commit()


def status_by_source(session: Session) -> dict[int, str]:
    """Return the state of the latest request of every source that has one.

    :param session: Open database session.
    :return: Map of source id to request state.
    """
    rows = session.execute(select(OlderPostsRequest.source_id, OlderPostsRequest.status))
    return {source_id: status for source_id, status in rows}
