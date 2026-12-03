from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth.access import CameraScope, get_camera_scope
from app.auth.security import get_current_user
from app.database.session import get_db
from app.errors import AppError
from app.models.user import User
from app.schemas.mobile import (
    ViewerOfferRequest,
    ViewerOfferResponse,
    ViewerStopRequest,
    ViewerStopResponse,
)
from app.services import mobile_service
from app.services.runtime import MobileRuntime, get_mobile_runtime
from camera_engine.mobile.gateway import GatewayError, check_webrtc_available

router = APIRouter(prefix="/api/cameras", tags=["monitoring-webrtc"])


@router.post("/{camera_id}/viewer/offer", response_model=ViewerOfferResponse)
async def viewer_webrtc_offer(
    camera_id: int,
    payload: ViewerOfferRequest,
    current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> ViewerOfferResponse:
    scope.require_camera(camera_id)
    if not runtime.rate_limiter.allow(current_user.id, "viewer"):
        mobile_service.record_signaling_rejection(
            db,
            user_id=current_user.id,
            camera_id=camera_id,
            code="RATE_LIMITED",
            reason="Too many viewer signaling attempts",
        )
        raise AppError(
            429,
            "RATE_LIMITED",
            "Too many viewer signaling attempts. Please wait briefly.",
        )

    cam = mobile_service.get_camera_or_404(db, camera_id)
    if cam.source_type != "MOBILE" or cam.source_mode != "LIVE":
        raise AppError(
            409,
            "INVALID_CAMERA_MODE",
            "Live WebRTC viewing is only available for MOBILE + LIVE cameras.",
        )
    if not cam.is_enabled:
        raise AppError(409, "CAMERA_DISABLED", "Camera is disabled.")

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
    if db.in_transaction():
        db.commit()

    try:
        result = await runtime.gateway.accept_viewer_offer(
            camera_id=camera_id,
            viewer_user_id=current_user_id,
            sdp=payload.sdp,
            sdp_type=payload.type,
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

    return ViewerOfferResponse(**result)


@router.post("/{camera_id}/viewer/stop", response_model=ViewerStopResponse)
async def viewer_webrtc_stop(
    camera_id: int,
    payload: ViewerStopRequest,
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> ViewerStopResponse:
    scope.require_camera(camera_id)
    mobile_service.get_camera_or_404(db, camera_id)
    stopped = await runtime.gateway.stop_viewer(camera_id, payload.viewer_id)
    return ViewerStopResponse(
        camera_id=camera_id,
        viewer_id=payload.viewer_id,
        stopped=stopped,
    )
