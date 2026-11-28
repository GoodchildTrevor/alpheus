"""Shared column types and time helpers for the ORM models."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator


def utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC value.

    :return: Current UTC time.
    """
    return datetime.now(UTC)


class UtcDateTime(TypeDecorator[datetime]):
    """Store timezone-aware datetimes and always return them in UTC.

    PostgreSQL keeps the time zone itself. SQLite drops it, so this type converts every
    value to UTC before it is stored and marks every loaded value as UTC. The rest of
    the code therefore never sees a naive datetime.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        """Convert a value to UTC before it goes to the database.

        :param value: Timezone-aware datetime or ``None``.
        :param dialect: Database dialect in use (not needed here).
        :return: The value in UTC, or ``None``.
        :raises ValueError: If the datetime has no time zone.
        """
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("A naive datetime cannot be stored; pass a timezone-aware value")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        """Return a loaded value as a timezone-aware UTC datetime.

        :param value: Datetime read from the database or ``None``.
        :param dialect: Database dialect in use (not needed here).
        :return: The value in UTC, or ``None``.
        """
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
