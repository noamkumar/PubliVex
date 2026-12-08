from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.auth.access import CameraScope, get_camera_scope, require_permission
from app.auth.security import get_current_user
from app.config import Settings, get_settings
from app.database.session import get_db
from app.models.user import User
from app.schemas.detection import (
    DetectionDetailOut,
    DetectionListResponse,
    DetectionReviewRequest,
    ReviewStatsResponse,
)
from app.services import detection_service
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(tags=["detections"])


@router.get("/api/detections", response_model=DetectionListResponse)
def list_detections(
    q: str | None = Query(default=None, max_length=120),
    person: str | None = Query(default=None, max_length=100),
    camera_id: int | None = Query(default=None),
    source: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    min_score: float | None = Query(default=None, ge=-1.0, le=1.0),
    max_score: float | None = Query(default=None, ge=-1.0, le=1.0),
    review_status: str | None = Query(default=None),
    session_id: str | None = Query(default=None, max_length=64),
    ambiguous: bool | None = Query(default=None),
    uncertain: bool | None = Query(default=None),
    sort: str = Query(default="newest", pattern="^(newest|oldest|score_desc|uncertain_first)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DetectionListResponse:
    return detection_service.list_detections_sync(
        db,
        q=q,
        person=person,
        camera_id=camera_id,
        source=source,
        date_from=date_from,
        date_to=date_to,
        min_score=min_score,
        max_score=max_score,
        review_status=review_status,
        session_id=session_id,
        ambiguous=ambiguous,
        uncertain=uncertain,
        sort=sort,
        page=page,
        page_size=page_size,
        scope=scope,
        settings=settings,
    )


@router.get("/api/detections/review-stats", response_model=ReviewStatsResponse)
def get_review_stats(
    since: str | None = Query(default=None),
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
) -> ReviewStatsResponse:
    return detection_service.get_review_stats_sync(db, since=since, scope=scope)


@router.get("/api/detections/summary")
def get_detections_dashboard_summary(
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    return detection_service.get_dashboard_detection_counts_sync(db, scope=scope)


@router.get("/api/detections/{detection_id}", response_model=DetectionDetailOut)
def get_detection_detail(
    detection_id: int,
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DetectionDetailOut:
    return detection_service.get_detection_detail_sync(
        db, detection_id, storage_backend=settings.STORAGE_BACKEND, scope=scope, settings=settings
    )


@router.get("/api/detections/{detection_id}/evidence")
async def get_detection_evidence(
    request: Request,
    detection_id: int,
    max_side: int | None = Query(default=None, ge=32, le=1024),
    current_user: User = Depends(require_permission("biometric_view")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> Response:
    from app.services.thumb_cache import etag_matches  # noqa: PLC0415

    if_none_match = request.headers.get("if-none-match")
    actor_ref = SimpleNamespace(
        id=int(current_user.id),
        username=str(current_user.username),
        role=str(current_user.role),
    )
    if db.in_transaction():
        db.rollback()
    db.close()

    def _run() -> tuple[bytes, str]:
        with runtime.session_factory() as thread_db:
            return detection_service.get_cached_detection_evidence_sync(
                thread_db,
                detection_id=detection_id,
                actor=actor_ref,
                settings=settings,
                scope=scope,
                max_side=max_side,
            )

    jpeg_bytes, etag = await asyncio.to_thread(_run)
    hdrs = {
        "Cache-Control": "no-store",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    if etag_matches(if_none_match, etag):
        return Response(status_code=304, headers=hdrs)
    return Response(content=jpeg_bytes, media_type="image/jpeg", headers=hdrs)


@router.post("/api/detections/{detection_id}/review", response_model=DetectionDetailOut)
async def review_detection(
    detection_id: int,
    payload: DetectionReviewRequest,
    current_user: User = Depends(require_permission("review")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> DetectionDetailOut:
    out = await asyncio.to_thread(
        detection_service.review_detection_sync,
        db,
        detection_id=detection_id,
        payload=payload,
        actor=current_user,
        scope=scope,
        settings=settings,
    )
    if getattr(runtime, "status_hub", None) is not None:
        from app.models.detection import Detection
        from app.models.retention import Alert
        from app.services import alert_service
        from sqlalchemy import select
        from sqlalchemy.orm import joinedload

        def _build_ws_for_det() -> dict | None:
            with runtime.session_factory() as s_read:
                al = s_read.scalar(
                    select(Alert)
                    .options(joinedload(Alert.detection).joinedload(Detection.processing_session))
                    .where(
                        Alert.alert_type == "potential_match",
                        Alert.detection_id == detection_id,
                    )
                )
                if al is None:
                    return None
                cams, facs, locs = alert_service._build_camera_meta_maps(s_read)  # noqa: SLF001
                ctx = alert_service._camera_context(al.camera_id, cams, facs, locs, al.detection)  # noqa: SLF001
                return {
                    "type": "alert_updated",
                    "alert": alert_service.build_ws_notification_alert_payload(al, camera_ctx=ctx),
                }

        ws_msg = await asyncio.to_thread(_build_ws_for_det)
        if ws_msg is not None:
            await runtime.status_hub.broadcast_notification(ws_msg)
    return out
