"""Model base types and the UTC timestamp policy.

SQLite does not preserve timezone metadata for its datetime type.  Datetimes
are therefore normalized to UTC on write and returned as UTC-aware values on
read.  Application code should use timezone-aware datetimes; naive values are
treated as UTC for compatibility with simple defaults.
"""

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import DateTime
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator[datetime]):
    """A timezone-aware UTC datetime facade over SQLite's naive datetime."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(
        self, value: datetime | None, dialect: Any
    ) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(
        self, value: datetime | None, dialect: Any
    ) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=timezone.utc)


def utc_now() -> datetime:
    """Return the single timestamp default used by persisted entities."""

    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Declarative base for all helpdesk tables."""
