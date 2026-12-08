from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.auth.access import CameraScope, get_camera_scope
from app.auth.security import get_current_user
from app.database.session import get_db
from app.models.user import User
from app.schemas.detection import DetectionListResponse
from app.services import analytics_service, detection_service
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


def _release_dep_db(db: Session) -> None:
    # Roll back instead of committing so read-only GETs do not trigger Session after_commit cache invalidation.
    if db.in_transaction():
        db.rollback()
    db.close()


@router.get("/summary")
async def get_dashboard_summary(
    tz: str | None = Query(default=None, max_length=64),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    user_id = int(current_user.id)
    _release_dep_db(db)

    def _run() -> dict[str, Any]:
        with runtime.session_factory() as thread_db:
            user_row = thread_db.get(User, user_id) or current_user
            return analytics_service.get_dashboard_summary_sync(
                thread_db,
                tz_name=tz,
                settings=runtime.settings,
                runtime=runtime,
                use_cache=True,
                actor=user_row,
            )

    return await asyncio.to_thread(_run)


@router.get("/latest-detections", response_model=DetectionListResponse)
async def get_dashboard_latest_detections(
    limit: int = Query(default=10, ge=1, le=50),
    source: str | None = Query(default=None),
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> DetectionListResponse:
    _release_dep_db(db)

    def _run() -> DetectionListResponse:
        with runtime.session_factory() as thread_db:
            return detection_service.list_detections_sync(
                thread_db,
                source=source,
                sort="created_desc",
                page=1,
                page_size=limit,
                scope=scope,
                settings=runtime.settings,
            )

    return await asyncio.to_thread(_run)


@router.get("/series")
async def get_dashboard_series(
    bucket: Literal["hour", "day"] = Query(default="hour"),
    from_ts: str | None = Query(default=None, alias="from"),
    to_ts: str | None = Query(default=None, alias="to"),
    tz: str | None = Query(default=None, max_length=64),
    group: Literal["review_status", "camera"] = Query(default="review_status"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    user_id = int(current_user.id)
    _release_dep_db(db)

    def _run() -> dict[str, Any]:
        with runtime.session_factory() as thread_db:
            user_row = thread_db.get(User, user_id) or current_user
            return analytics_service.get_dashboard_series_sync(
                thread_db,
                bucket=bucket,
                from_ts=from_ts,
                to_ts=to_ts,
                tz_name=tz,
                group=group,
                default_tz=runtime.settings.REPORT_DEFAULT_TZ,
                actor=user_row,
            )

    return await asyncio.to_thread(_run)


@router.get("/bootstrap")
async def get_dashboard_bootstrap(
    request: Request,
    tz: str | None = Query(default=None, max_length=64),
    bucket: Literal["hour", "day"] = Query(default="hour"),
    from_ts: str | None = Query(default=None, alias="from"),
    to_ts: str | None = Query(default=None, alias="to"),
    group: Literal["review_status", "camera"] = Query(default="review_status"),
    limit: int = Query(default=10, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> Response:
    from app.api import auth as auth_api  # noqa: PLC0415
    from app.services import camera_service, demo_service  # noqa: PLC0415
    from app.services.thumb_cache import etag_matches  # noqa: PLC0415

    req_base = str(request.base_url)
    fwd_host = request.headers.get("x-forwarded-host")
    fwd_proto = request.headers.get("x-forwarded-proto")
    if_none_match = request.headers.get("if-none-match")
    user_id = int(current_user.id)
    _release_dep_db(db)

    def _run() -> bytes:
        with runtime.session_factory() as db:
            user_row = db.get(User, user_id) or current_user
            summary = analytics_service.get_dashboard_summary_sync(
                db,
                tz_name=tz,
                settings=runtime.settings,
                runtime=runtime,
                use_cache=True,
                actor=user_row,
            )
            series = analytics_service.get_dashboard_series_sync(
                db,
                bucket=bucket,
                from_ts=from_ts,
                to_ts=to_ts,
                tz_name=tz,
                group=group,
                default_tz=runtime.settings.REPORT_DEFAULT_TZ,
                actor=user_row,
            )
            latest = detection_service.list_detections_sync(
                db,
                sort="created_desc",
                page=1,
                page_size=limit,
                scope=scope,
                settings=runtime.settings,
            )
            cameras = camera_service.list_cameras(
                db,
                current_user=user_row,
                gateway=runtime.gateway,
                stream_manager=runtime.stream_manager,
                analysis_scheduler=runtime.analysis_scheduler,
            )
            health = analytics_service.build_system_health_payload(db, runtime)
            me = auth_api._build_user_summary(db, user_row, runtime.settings)  # noqa: SLF001
            demo_st = (
                demo_service.get_demo_status(
                    db,
                    request_base_url=req_base,
                    forwarded_host=fwd_host,
                    forwarded_proto=fwd_proto,
                    actor=user_row,
                    scope=scope,
                    settings=runtime.settings,
                    runtime=runtime,
                ).model_dump(mode="json")
                if not runtime.settings.is_operational
                else None
            )
            payload = {
                "me": me.model_dump(mode="json"),
                "health": health,
                "summary": summary,
                "series": series,
                "latest_detections": latest.model_dump(mode="json"),
                "cameras": [c.model_dump(mode="json") for c in cameras],
                "demo_status": demo_st,
            }
            return json.dumps(payload, separators=(",", ":"), sort_keys=False).encode("utf-8")

    body = await asyncio.to_thread(_run)
    etag = f'W/"{hashlib.sha256(body).hexdigest()[:16]}"'
    hdrs = {
        "Cache-Control": "no-store",
        "ETag": etag,
    }
    if etag_matches(if_none_match, etag):
        return Response(status_code=304, headers=hdrs)
    return Response(content=body, media_type="application/json", headers=hdrs)
