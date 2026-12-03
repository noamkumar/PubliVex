from __future__ import annotations

from fastapi import APIRouter, Body, Depends, File, Form, Request, UploadFile
from sqlalchemy.orm import Session

from app.auth.access import CameraScope, get_camera_scope, require_permission
from app.auth.security import get_current_user
from app.config import Settings, get_settings
from app.database.session import get_db
from app.models.user import User
from app.schemas.demo import (
    DemoClearVideoResponse,
    DemoQuickPhoneOut,
    DemoQuickVideoOut,
    DemoStatusOut,
)
from app.services import demo_service
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(prefix="/api/demo", tags=["demo"])


@router.get("/status", response_model=DemoStatusOut)
def get_demo_status_endpoint(
    request: Request,
    current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> DemoStatusOut:
    return demo_service.get_demo_status(
        db,
        request_base_url=str(request.base_url),
        actor=current_user,
        scope=scope,
        settings=settings,
        runtime=runtime,
    )


@router.post("/quick-video", response_model=DemoQuickVideoOut)
async def post_demo_quick_video(
    file: UploadFile = File(...),
    sample_fps: float | None = Form(default=None),
    current_user: User = Depends(require_permission("processing_control")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> DemoQuickVideoOut:
    return await demo_service.quick_video_setup_and_start(
        db,
        file=file,
        sample_fps=sample_fps,
        actor=current_user,
        scope=scope,
        settings=settings,
        runtime=runtime,
    )


@router.delete("/quick-video", response_model=DemoClearVideoResponse)
async def delete_demo_quick_video(
    current_user: User = Depends(require_permission("processing_control")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> DemoClearVideoResponse:
    return await demo_service.clear_quick_video(
        db,
        actor=current_user,
        scope=scope,
        settings=settings,
        runtime=runtime,
    )


@router.post("/quick-phone", response_model=DemoQuickPhoneOut)
async def post_demo_quick_phone(
    request: Request,
    sample_fps: float | None = Body(default=None, embed=True),
    current_user: User = Depends(require_permission("processing_control")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> DemoQuickPhoneOut:
    return await demo_service.quick_phone_setup_and_start(
        db,
        sample_fps=sample_fps,
        request_base_url=str(request.base_url),
        actor=current_user,
        scope=scope,
        settings=settings,
        runtime=runtime,
    )
