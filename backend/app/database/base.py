from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

from sqlalchemy import DateTime, String
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator

from app.database.backend import casefold_search, is_sqlite_dialect

_SPACE_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} ")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_utc_timestamp(value: datetime | str | None) -> datetime | None:
    """Parse an ISO/SQLite timestamp string or datetime into timezone-aware UTC datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return ensure_utc(value)
    raw = str(value).strip()
    if not raw:
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    if _SPACE_TS_RE.match(normalized):
        normalized = normalized[:10] + "T" + normalized[11:]
    parsed = datetime.fromisoformat(normalized)
    return ensure_utc(parsed)


def format_utc_iso_micros(dt: datetime | str | None) -> str | None:
    """Serialize any UTC datetime/string to canonical 27-char YYYY-MM-DDTHH:MM:SS.ffffffZ."""
    parsed = parse_utc_timestamp(dt)
    if parsed is None:
        return None
    return (
        f"{parsed.year:04d}-{parsed.month:02d}-{parsed.day:02d}T"
        f"{parsed.hour:02d}:{parsed.minute:02d}:{parsed.second:02d}."
        f"{parsed.microsecond:06d}Z"
    )


def to_utc_iso(dt: datetime | str | None) -> str | None:
    parsed = parse_utc_timestamp(dt)
    if parsed is None:
        return None
    return parsed.isoformat().replace("+00:00", "Z")


def escape_like(needle: str) -> str:
    return needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def unicode_casefold_contains(column: Any, raw_query: str) -> Any:
    """Delegate case-insensitive substring matching to the database backend adapter."""
    return casefold_search(column, raw_query)


class UTCTimestamp(TypeDecorator[datetime]):
    """SQLAlchemy column type storing fixed-width microsecond UTC ISO strings in SQLite."""

    impl = String(32)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if is_sqlite_dialect(dialect):
            return dialect.type_descriptor(String(32))
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value: datetime | str | None, dialect: Dialect) -> Any:
        if value is None:
            return None
        if is_sqlite_dialect(dialect):
            return format_utc_iso_micros(value)
        return parse_utc_timestamp(value)

    def process_result_value(self, value: datetime | str | None, dialect: Dialect) -> datetime | None:
        return parse_utc_timestamp(value)


class Base(DeclarativeBase):
    pass
