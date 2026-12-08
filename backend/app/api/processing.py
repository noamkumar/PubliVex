from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from app.auth.access import CameraScope, get_camera_scope, require_permission
from app.auth.security import get_current_user, require_admin
from app.config import Settings, get_settings
from app.database.session import get_db
from app.errors import AppError
from app.models.camera import Camera
from app.models.user import User
from app.schemas.camera import CameraOut
from app.schemas.processing import (
    CameraProcessingSettingsUpdate,
    ProcessingSessionOut,
    ProcessingStartRequest,
    ProcessingStopResponse,
)
from app.services import processing_service
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(tags=["processing"])


@router.post("/api/cameras/{camera_id}/processing/start", response_model=ProcessingSessionOut)
async def start_camera_processing(
    camera_id: int,
    payload: ProcessingStartRequest = Body(default_factory=ProcessingStartRequest),
    current_user: User = Depends(require_permission("processing_control")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> ProcessingSessionOut:
    scope.require_camera(camera_id)
    cam = db.get(Camera, camera_id)
    if cam is not None and getattr(cam, "is_system", False):
        raise AppError(403, "SYSTEM_CAMERA_READONLY", "System virtual cameras cannot be modified.")
    return await processing_service.start_processing(
        db,
        camera_id=camera_id,
        payload=payload,
        actor=current_user,
        settings=settings,
        runtime=runtime,
    )


@router.post("/api/cameras/{camera_id}/processing/stop", response_model=ProcessingStopResponse)
async def stop_camera_processing(
    camera_id: int,
    session_id: str | None = Query(default=None),
    current_user: User = Depends(require_permission("processing_control")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> ProcessingStopResponse:
    scope.require_camera(camera_id)
    return await processing_service.stop_processing(
        db,
        camera_id=camera_id,
        actor=current_user,
        runtime=runtime,
        session_id=session_id,
    )


@router.post("/api/processing/sessions/{session_id}/stop", response_model=ProcessingStopResponse)
async def stop_processing_session(
    session_id: str,
    current_user: User = Depends(require_permission("processing_control")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> ProcessingStopResponse:
    return await processing_service.stop_processing_by_session_id(
        db,
        session_id=session_id,
        actor=current_user,
        scope=scope,
        runtime=runtime,
    )


@router.get("/api/cameras/{camera_id}/processing/status")
def get_camera_processing_status(
    camera_id: int,
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict:
    scope.require_camera(camera_id)
    return processing_service.get_camera_processing_status(
        db,
        camera_id=camera_id,
        runtime=runtime,
    )


@router.get("/api/processing/status")
def get_all_processing_status(
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict:
    return processing_service.get_all_processing_status(
        db,
        settings=settings,
        runtime=runtime,
        scope=scope,
    )


@router.get("/api/processing/sessions", response_model=list[ProcessingSessionOut])
def list_processing_sessions(
    camera_id: int | None = Query(default=None),
    status: str | None = Query(default=None),
    active_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> list[ProcessingSessionOut]:
    return processing_service.list_processing_sessions(
        db,
        camera_id=camera_id,
        status=status,
        active_only=active_only,
        limit=limit,
        runtime=runtime,
        scope=scope,
    )


@router.get("/api/processing/sessions/{session_id}", response_model=ProcessingSessionOut)
def get_processing_session_detail(
    session_id: str,
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> ProcessingSessionOut:
    return processing_service.get_processing_session(
        db,
        session_id=session_id,
        runtime=runtime,
        scope=scope,
    )


@router.patch("/api/cameras/{camera_id}/processing-settings", response_model=CameraOut)
def patch_camera_processing_settings(
    camera_id: int,
    payload: CameraProcessingSettingsUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> CameraOut:
    return processing_service.update_camera_processing_settings(
        db,
        camera_id=camera_id,
        payload=payload,
        actor=admin,
        runtime=runtime,
    )
