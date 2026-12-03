from __future__ import annotations

from datetime import datetime, time as dt_time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.database.base import ensure_utc
from app.errors import AppError


def validate_timezone_name(tz_name: str | None, *, default_tz: str = "UTC") -> tuple[str, ZoneInfo]:
    """Validate an IANA timezone name via stdlib zoneinfo (+ tzdata on Windows)."""
    raw = (tz_name or "").strip() or (default_tz or "UTC").strip()
    try:
        zi = ZoneInfo(raw)
    except Exception as exc:
        raise AppError(
            422,
            "INVALID_TIMEZONE",
            f"Unknown or unsupported IANA timezone: {raw!r}.",
            {"tz": "Provide a valid IANA timezone name such as UTC or Asia/Kolkata."},
        ) from exc
    return raw, zi


def format_local_iso(dt: datetime | None, zi: ZoneInfo) -> str | None:
    aware = ensure_utc(dt)
    if aware is None:
        return None
    return aware.astimezone(zi).isoformat()


def format_local_display(dt: datetime | None, zi: ZoneInfo, tz_name: str) -> str:
    aware = ensure_utc(dt)
    if aware is None:
        return "Time unknown"
    local = aware.astimezone(zi)
    return f"{local.strftime('%Y-%m-%d %H:%M:%S')} ({tz_name})"


def parse_date_or_iso_bound(
    raw: str | None,
    *,
    zi: ZoneInfo,
    is_end: bool = False,
    field_name: str = "date",
) -> datetime | None:
    """Parse ISO-8601 datetime or YYYY-MM-DD calendar date in `zi` and convert to UTC."""
    text = (raw or "").strip()
    if not text:
        return None
    # Pure YYYY-MM-DD date string -> interpret as local day start or inclusive end in zi
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            d = datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError as exc:
            raise AppError(
                422,
                "VALIDATION_ERROR",
                f"Invalid date for {field_name}.",
                {field_name: "Provide YYYY-MM-DD or an ISO-8601 timestamp."},
            ) from exc
        if is_end:
            local_dt = datetime.combine(d, dt_time(23, 59, 59, 999999), tzinfo=zi)
        else:
            local_dt = datetime.combine(d, dt_time(0, 0, 0, 0), tzinfo=zi)
        return local_dt.astimezone(timezone.utc)

    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            f"Invalid ISO datetime for {field_name}.",
            {field_name: "Provide an ISO-8601 datetime or YYYY-MM-DD date."},
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zi)
    return parsed.astimezone(timezone.utc)


def local_day_bounds_utc(ref_utc: datetime, zi: ZoneInfo) -> tuple[str, datetime, datetime]:
    """Return (local YYYY-MM-DD label, day_start_utc, day_end_utc_exclusive) for ref_utc in zi."""
    local_now = (ensure_utc(ref_utc) or datetime.now(timezone.utc)).astimezone(zi)
    start_local = datetime.combine(local_now.date(), dt_time.min, tzinfo=zi)
    end_local = start_local + timedelta(days=1)
    return local_now.date().isoformat(), start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)
