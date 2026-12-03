from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.access import CameraScope, get_camera_scope
from app.auth.security import get_current_user
from app.config import Settings, get_settings
from app.database.session import get_db
from app.models.user import User
from app.services import alert_service, analytics_service
from app.services.runtime import MobileRuntime, get_mobile_runtime
from app.services.timezone_utils import parse_date_or_iso_bound, validate_timezone_name

router = APIRouter(tags=["alerts"])


class AlertAcknowledgeRequest(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class AlertResolveRequest(BaseModel):
    note: str = Field(..., min_length=1, max_length=500)


@router.get("/api/alerts/summary")
def get_alerts_summary(
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    return analytics_service.get_alerts_summary_sync(
        db,
        unacked_warn_seconds=int(settings.ALERT_UNACKED_WARN_SECONDS),
        allowed_camera_ids=None if scope.is_all else scope.allowed_camera_ids,
    )


@router.get("/api/alerts")
def list_alerts(
    alert_type: Literal["potential_match", "camera_offline", "all"] = Query(default="all"),
    status: Literal["open", "acknowledged", "resolved", "all"] = Query(default="all"),
    priority: Literal["normal", "elevated", "all"] = Query(default="all"),
    camera_id: int | None = Query(default=None, ge=1),
    from_ts: str | None = Query(default=None),
    to_ts: str | None = Query(default=None),
    tz: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    tz_name, zi = validate_timezone_name(tz, default_tz=settings.REPORT_DEFAULT_TZ)
    from_dt = parse_date_or_iso_bound(from_ts, zi=zi, is_end=False, field_name="from_ts")
    to_dt = parse_date_or_iso_bound(to_ts, zi=zi, is_end=True, field_name="to_ts")
    return alert_service.list_alerts_sync(
        db,
        alert_type=alert_type,
        status=status,
        priority=priority,
        camera_id=camera_id,
        from_dt=from_dt,
        to_dt=to_dt,
        zi=zi,
        tz_name=tz_name,
        unacked_warn_seconds=int(settings.ALERT_UNACKED_WARN_SECONDS),
        page=page,
        page_size=page_size,
        scope=scope,
    )


@router.get("/api/alerts/{alert_id}")
def get_alert_detail(
    alert_id: int,
    tz: str | None = Query(default=None),
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    tz_name, zi = validate_timezone_name(tz, default_tz=settings.REPORT_DEFAULT_TZ)
    return alert_service.get_alert_detail_sync(
        db,
        alert_id=alert_id,
        zi=zi,
        tz_name=tz_name,
        unacked_warn_seconds=int(settings.ALERT_UNACKED_WARN_SECONDS),
        scope=scope,
    )


@router.post("/api/alerts/{alert_id}/acknowledge")
async def acknowledge_alert(
    alert_id: int,
    payload: AlertAcknowledgeRequest | None = None,
    tz: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    tz_name, zi = validate_timezone_name(tz, default_tz=settings.REPORT_DEFAULT_TZ)
    detail, ws_msg = await asyncio.to_thread(
        alert_service.acknowledge_alert_sync,
        db,
        alert_id=alert_id,
        note=payload.note if payload else None,
        actor=current_user,
        zi=zi,
        tz_name=tz_name,
        unacked_warn_seconds=int(settings.ALERT_UNACKED_WARN_SECONDS),
        scope=scope,
    )
    if getattr(runtime, "status_hub", None) is not None:
        await runtime.status_hub.broadcast_notification(ws_msg)
    return detail


@router.post("/api/alerts/{alert_id}/resolve")
async def resolve_offline_alert(
    alert_id: int,
    payload: AlertResolveRequest,
    tz: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    tz_name, zi = validate_timezone_name(tz, default_tz=settings.REPORT_DEFAULT_TZ)
    detail, ws_msg = await asyncio.to_thread(
        alert_service.resolve_offline_alert_sync,
        db,
        alert_id=alert_id,
        note=payload.note,
        actor=current_user,
        zi=zi,
        tz_name=tz_name,
        unacked_warn_seconds=int(settings.ALERT_UNACKED_WARN_SECONDS),
        scope=scope,
    )
    if getattr(runtime, "status_hub", None) is not None:
        await runtime.status_hub.broadcast_notification(ws_msg)
    return detail


@router.post("/api/alerts/acknowledge-all")
async def acknowledge_all_alerts(
    alert_type: Literal["potential_match", "camera_offline", "all"] = Query(default="all"),
    payload: AlertAcknowledgeRequest | None = None,
    current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    result, ws_msg = await asyncio.to_thread(
        alert_service.acknowledge_all_alerts_sync,
        db,
        actor=current_user,
        alert_type=alert_type,
        note=payload.note if payload else None,
        unacked_warn_seconds=int(settings.ALERT_UNACKED_WARN_SECONDS),
        scope=scope,
    )
    if getattr(runtime, "status_hub", None) is not None and result["acknowledged_count"] > 0:
        await runtime.status_hub.broadcast_notification(ws_msg)
    return result
