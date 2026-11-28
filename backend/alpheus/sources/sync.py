"""Platform-independent upkeep of the ``sources`` table, shared by all collectors."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.db.models import Source

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RemoteSource:
    """A channel or community the account follows, as its platform reports it."""

    external_id: str
    title: str
    handle: str | None = None
    url: str | None = None


def sync_platform_sources(
    session: Session,
    platform: str,
    remote_sources: Sequence[RemoteSource],
    *,
    activate_new: bool,
) -> int:
    """Bring the stored sources of one platform in line with what the account follows.

    A new source is created. A known source gets its title, handle and address
    refreshed. A source that is no longer followed is switched off; it is never switched
    on again automatically, so a manual switch-off stays in force. The caller commits.

    :param session: Open database session.
    :param platform: Platform whose sources are synced.
    :param remote_sources: Everything the account follows on the platform right now.
    :param activate_new: Whether a new source is collected at once (``True``) or waits
        until the reader switches it on (``False``).
    :return: Number of sources created.
    """
    known = {
        source.external_id: source
        for source in session.scalars(select(Source).where(Source.platform == platform))
    }

    created = 0
    followed_ids = set()
    for remote in remote_sources:
        followed_ids.add(remote.external_id)
        source = known.get(remote.external_id)
        if source is None:
            session.add(
                Source(
                    platform=platform,
                    external_id=remote.external_id,
                    handle=remote.handle,
                    title=remote.title,
                    url=remote.url,
                    is_active=activate_new,
                )
            )
            created += 1
        else:
            source.handle = remote.handle
            source.title = remote.title
            source.url = remote.url

    for external_id, source in known.items():
        if external_id not in followed_ids and source.is_active:
            source.is_active = False
            logger.info("Switched off source %d: it is no longer followed", source.id)

    session.flush()
    return created


class AddOutcome(StrEnum):
    """What :func:`add_platform_source` did with a source picked by hand."""

    ADDED = "added"
    SWITCHED_ON = "switched on"
    ALREADY_ON = "already on"


def add_platform_source(session: Session, platform: str, remote: RemoteSource) -> AddOutcome:
    """Store one source the reader picked by hand and switch it on.

    Unlike :func:`sync_platform_sources`, this touches no other source. A new source is
    created switched on; a known one gets its title, handle and address refreshed and is
    switched on. The caller commits.

    :param session: Open database session.
    :param platform: Platform of the source.
    :param remote: The source as its platform reports it.
    :return: What was done.
    """
    source = session.scalars(
        select(Source).where(Source.platform == platform, Source.external_id == remote.external_id)
    ).one_or_none()
    if source is None:
        session.add(
            Source(
                platform=platform,
                external_id=remote.external_id,
                handle=remote.handle,
                title=remote.title,
                url=remote.url,
                is_active=True,
            )
        )
        session.flush()
        return AddOutcome.ADDED

    source.handle = remote.handle
    source.title = remote.title
    source.url = remote.url
    if source.is_active:
        return AddOutcome.ALREADY_ON
    source.is_active = True
    return AddOutcome.SWITCHED_ON


def record_source_error(
    session_factory: sessionmaker[Session], source_id: int, error: Exception
) -> None:
    """Store the last collection error of a source, so the interface can show it.

    :param session_factory: Factory of database sessions.
    :param source_id: Id of the source.
    :param error: The error that stopped the collection of the source.
    """
    message = f"{type(error).__name__}: {error}"[: config.LAST_ERROR_MAX_LENGTH]
    with session_factory() as session:
        source = session.get(Source, source_id)
        if source is not None:
            source.last_error = message
            session.commit()
