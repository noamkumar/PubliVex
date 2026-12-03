from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.auth.access import CameraScope, get_camera_scope
from app.auth.security import get_current_user
from app.database.session import get_db
from app.errors import AppError
from app.models.camera import Camera, VideoSource
from app.models.mobile import CameraAssignment
from app.models.user import User
from app.schemas.camera import CameraOut
from app.schemas.mobile import (
    MobileOfferRequest,
    MobileOfferResponse,
    MobileStopRequest,
    MobileStopResponse,
    StreamSessionOut,
)
from app.services import camera_service, mobile_service
from app.services.runtime import MobileRuntime, get_mobile_runtime
from camera_engine.mobile.gateway import GatewayError, check_webrtc_available

router = APIRouter(tags=["mobile-streaming"])


@router.get("/api/mobile/cameras", response_model=list[CameraOut])
def list_my_mobile_cameras(
    current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> list[CameraOut]:
    stmt = scope.filter(
        select(Camera)
        .join(CameraAssignment, CameraAssignment.camera_id == Camera.id)
        .options(
            joinedload(Camera.location),
            joinedload(Camera.video_source).joinedload(VideoSource.upload_media),
        )
        .where(
            CameraAssignment.user_id == current_user.id,
            Camera.source_type == "MOBILE",
            Camera.source_mode == "LIVE",
            Camera.is_enabled.is_(True),
        )
        .order_by(Camera.id.asc()),
        Camera.id,
    )
    cameras = list(db.scalars(stmt).unique().all())
    return [
        camera_service.serialize_camera(
            db,
            cam,
            current_user=current_user,
            gateway=runtime.gateway,
            stream_manager=runtime.stream_manager,
        )
        for cam in cameras
    ]


@router.post("/api/cameras/{camera_id}/mobile/offer", response_model=MobileOfferResponse)
async def publisher_webrtc_offer(
    camera_id: int,
    payload: MobileOfferRequest,
    current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> MobileOfferResponse:
    scope.require_camera(camera_id)
    if not runtime.rate_limiter.allow(current_user.id, "publisher"):
        mobile_service.record_signaling_rejection(
            db,
            user_id=current_user.id,
            camera_id=camera_id,
            code="RATE_LIMITED",
            reason="Too many mobile signaling attempts",
        )
        raise AppError(
            429,
            "RATE_LIMITED",
            "Too many mobile signaling attempts. Please wait a moment before retrying.",
        )

    try:
        mobile_service.assert_can_publish(db, camera_id=camera_id, user=current_user)
    except AppError as exc:
        mobile_service.record_signaling_rejection(
            db,
            user_id=current_user.id,
            camera_id=camera_id,
            code=exc.code,
            reason=exc.message,
        )
        raise

    webrtc_ok, webrtc_err = check_webrtc_available()
    if not webrtc_ok:
        msg = f"Mobile WebRTC streaming is unavailable on this server ({webrtc_err})."
        mobile_service.record_signaling_rejection(
            db,
            user_id=current_user.id,
            camera_id=camera_id,
            code="WEBRTC_UNAVAILABLE",
            reason=msg,
        )
        raise AppError(503, "WEBRTC_UNAVAILABLE", msg)

    current_user_id = current_user.id
    current_username = current_user.username
    if db.in_transaction():
        db.commit()

    try:
        result = await runtime.gateway.accept_publisher_offer(
            camera_id=camera_id,
            user_id=current_user_id,
            username=current_username,
            sdp=payload.sdp,
            sdp_type=payload.type,
            facing_mode=payload.facing_mode,
            session_id=payload.session_id,
        )
    except GatewayError as exc:
        mobile_service.record_signaling_rejection(
            db,
            user_id=current_user_id,
            camera_id=camera_id,
            code=exc.code,
            reason=exc.message,
        )
        raise AppError(exc.http_status, exc.code, exc.message) from exc

    return MobileOfferResponse(**result)


@router.post("/api/cameras/{camera_id}/mobile/stop", response_model=MobileStopResponse)
async def publisher_webrtc_stop(
    camera_id: int,
    payload: MobileStopRequest | None = None,
    current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> MobileStopResponse:
    scope.require_camera(camera_id)
    cam = mobile_service.get_camera_or_404(db, camera_id)
    current_user_id = current_user.id
    if db.in_transaction():
        db.commit()
    try:
        res = await runtime.gateway.stop_publisher(
            camera_id,
            user_id=current_user_id,
            session_id=payload.session_id if payload else None,
        )
    except GatewayError as exc:
        raise AppError(exc.http_status, exc.code, exc.message) from exc

    db.expire_all()
    cam = mobile_service.get_camera_or_404(db, camera_id)
    return MobileStopResponse(
        camera_id=camera_id,
        session_id=res["session_id"],
        stopped=res["stopped"],
        status=cam.status,
        message="Mobile stream stopped." if res["stopped"] else "No active session to stop.",
    )


@router.get("/api/cameras/{camera_id}/sessions", response_model=list[StreamSessionOut])
def get_camera_sessions(
    camera_id: int,
    limit: int = Query(default=20, ge=1, le=100),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
) -> list[StreamSessionOut]:
    scope.require_camera(camera_id)
    return mobile_service.list_camera_sessions(db, camera_id=camera_id, limit=limit)
