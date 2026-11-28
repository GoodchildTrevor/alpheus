"""Collector status: when each part last ran well or failed, for the sidebar."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.db.models import CollectorStatus
from alpheus.db.types import utc_now

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StatusSummary:
    """Status row with the verdict the sidebar shows."""

    status: CollectorStatus
    # The last run failed, or no run succeeded for too long.
    is_failing: bool
    # No successful run for more than config.STATUS_STALE_INTERVALS intervals.
    is_stale: bool


def _record(
    session_factory: sessionmaker[Session],
    name: str,
    interval_seconds: int,
    error: BaseException | None,
) -> None:
    """Store the result of one run; a database failure is logged, not raised.

    :param session_factory: Factory of database sessions.
    :param name: Name of the part (a platform or ``config.STATUS_EVENTS``).
    :param interval_seconds: Pause between runs of the part.
    :param error: The error of a failed run; ``None`` for a success.
    """
    try:
        with session_factory() as session:
            row = session.get(CollectorStatus, name) or CollectorStatus(name=name)
            row.interval_seconds = interval_seconds
            if error is None:
                row.last_success_at = utc_now()
            else:
                row.last_failure_at = utc_now()
                text = str(error) or type(error).__name__
                row.last_error = text[: config.STATUS_ERROR_MAX_CHARS]
            session.add(row)
            session.commit()
    except Exception:
        # The status is only a display; the run itself must not fail or change its error
        # because of it.
        logger.exception("The %s status could not be stored", name)


@contextmanager
def recorded_run(
    session_factory: sessionmaker[Session], name: str, interval_seconds: int
) -> Iterator[None]:
    """Record the result of the run inside the ``with`` block; errors pass through.

    :param session_factory: Factory of database sessions.
    :param name: Name of the part (a platform or ``config.STATUS_EVENTS``).
    :param interval_seconds: Pause between runs of the part.
    :return: Iterator for the ``with`` statement.
    """
    try:
        yield
    except Exception as err:
        _record(session_factory, name, interval_seconds, err)
        raise
    _record(session_factory, name, interval_seconds, None)


def summarize(status: CollectorStatus, now: datetime | None = None) -> StatusSummary:
    """Decide whether a part of the collector looks broken.

    :param status: Status row.
    :param now: Current time; ``None`` for the clock.
    :return: The row with its verdict.
    """
    now = now or utc_now()
    allowed = timedelta(
        seconds=status.interval_seconds * config.STATUS_STALE_INTERVALS
        + config.STATUS_STALE_GRACE_SECONDS
    )
    is_stale = status.last_success_at is None or now - status.last_success_at > allowed
    failed_last = status.last_failure_at is not None and (
        status.last_success_at is None or status.last_failure_at > status.last_success_at
    )
    return StatusSummary(status, is_failing=failed_last or is_stale, is_stale=is_stale)


def list_status(session: Session, now: datetime | None = None) -> list[StatusSummary]:
    """Return the status of every part that has run at least once, by name.

    :param session: Open database session.
    :param now: Current time; ``None`` for the clock.
    :return: Status rows with their verdicts.
    """
    rows = session.scalars(select(CollectorStatus).order_by(CollectorStatus.name))
    return [summarize(row, now) for row in rows]
