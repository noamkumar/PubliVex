from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.auth.security import require_admin
from app.config import Settings, get_settings
from app.database.base import ensure_utc, to_utc_iso
from app.database.session import get_db
from app.models.audit import AuditLog
from app.models.user import User
from app.services.audit_service import AUDIT_ACTION_CATALOG, sanitize_details
from app.services.timezone_utils import format_local_display, parse_date_or_iso_bound, validate_timezone_name

router = APIRouter(prefix="/api/admin/audit", tags=["admin-audit"])


@router.get("")
def list_audit_logs(
    user_id: int | None = Query(default=None, ge=1),
    action: str | None = Query(default=None, max_length=64),
    entity_type: str | None = Query(default=None, max_length=64),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    tz: str | None = Query(default=None, max_length=64),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    tz_clean, zi = validate_timezone_name(tz, default_tz=settings.REPORT_DEFAULT_TZ)
    from_dt = parse_date_or_iso_bound(date_from, zi=zi, is_end=False, field_name="date_from")
    to_dt = parse_date_or_iso_bound(date_to, zi=zi, is_end=True, field_name="date_to")

    stmt = select(AuditLog, User.username).outerjoin(User, User.id == AuditLog.user_id)
    count_stmt = select(func.count(AuditLog.id))
    filters: list[Any] = []

    if user_id is not None:
        filters.append(AuditLog.user_id == int(user_id))
    if action and action.strip() and action.strip() != "all":
        filters.append(AuditLog.action == action.strip())
    if entity_type and entity_type.strip() and entity_type.strip() != "all":
        filters.append(AuditLog.entity_type == entity_type.strip())
    if from_dt is not None:
        filters.append(AuditLog.event_time >= from_dt)
    if to_dt is not None:
        filters.append(AuditLog.event_time <= to_dt)
    if q and q.strip():
        needle = q.strip().lower()
        filters.append(
            or_(
                func.lower(AuditLog.action).contains(needle),
                func.lower(AuditLog.entity_type).contains(needle),
                func.lower(func.coalesce(AuditLog.entity_id, "")).contains(needle),
            )
        )

    if filters:
        stmt = stmt.where(*filters)
        count_stmt = count_stmt.where(*filters)

    total = int(db.scalar(count_stmt) or 0)
    capped_size = min(200, max(1, int(page_size)))
    safe_page = max(1, int(page))
    offset = (safe_page - 1) * capped_size

    rows = list(
        db.execute(
            stmt.order_by(AuditLog.event_time.desc(), AuditLog.id.desc())
            .offset(offset)
            .limit(capped_size)
        ).all()
    )

    items = []
    for log_row, username in rows:
        ev_dt = ensure_utc(log_row.event_time)
        safe_details = sanitize_details(log_row.details) if isinstance(log_row.details, dict) else None
        cat_info = AUDIT_ACTION_CATALOG.get(log_row.action)
        items.append(
            {
                "id": log_row.id,
                "user_id": log_row.user_id,
                "username": username,
                "action": log_row.action,
                "category": cat_info[0] if cat_info else "System",
                "entity_type": log_row.entity_type,
                "entity_id": log_row.entity_id,
                "event_time_utc": to_utc_iso(ev_dt) or "",
                "event_time_local": format_local_display(ev_dt, zi, tz_clean) if ev_dt else "",
                "details": safe_details,
            }
        )

    distinct_actions = sorted(
        {
            str(a)
            for a in db.scalars(select(AuditLog.action).distinct()).all()
            if a
        }
        | set(AUDIT_ACTION_CATALOG.keys())
    )
    distinct_entities = sorted(
        {
            str(e)
            for e in db.scalars(select(AuditLog.entity_type).distinct()).all()
            if e
        }
    )

    return {
        "timezone": tz_clean,
        "items": items,
        "total": total,
        "page": safe_page,
        "page_size": capped_size,
        "available_actions": distinct_actions,
        "available_entity_types": distinct_entities,
    }
