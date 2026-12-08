from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.auth.access import CameraScope, get_camera_scope, get_user_permissions
from app.auth.security import get_current_user, require_admin
from app.config import Settings, get_settings
from app.database.backend import write_with_retry as run_with_sqlite_retry
from app.database.session import get_db
from app.errors import AppError
from app.models.user import User
from app.schemas.camera import (
    CameraArchiveDeleteResponse,
    CameraClockUpdate,
    CameraCreate,
    CameraDeletePreviewResponse,
    CameraEraseRequest,
    CameraEraseResponse,
    CameraOut,
    CameraTestResponse,
    CameraUpdate,
)
from app.schemas.mobile import (
    CameraOperatorsResponse,
    CameraOperatorsUpdateRequest,
    StreamReleaseResponse,
)
from app.services import camera_service, erasure_service, mobile_service, processing_service, video_service
from app.services.audit_service import record_audit_log
from app.services.runtime import MobileRuntime, get_mobile_runtime
from app.storage import build_media_store
from camera_engine.recorded.validate import validate_recorded_video

router = APIRouter(prefix="/api/cameras", tags=["cameras"])


@router.get("", response_model=list[CameraOut])
def get_cameras(
    status_filter: str | None = Query(default=None, alias="status"),
    source_type: str | None = Query(default=None),
    source_mode: str | None = Query(default=None),
    facility_id: int | None = Query(default=None),
    q: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> list[CameraOut]:
    return camera_service.list_cameras(
        db,
        status=status_filter,
        source_type=source_type,
        source_mode=source_mode,
        facility_id=facility_id,
        q=q,
        current_user=current_user,
        gateway=runtime.gateway,
        stream_manager=runtime.stream_manager,
        analysis_scheduler=runtime.analysis_scheduler,
    )


@router.get("/{camera_id}", response_model=CameraOut)
def get_camera(
    camera_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> CameraOut:
    return camera_service.get_camera(
        db,
        camera_id,
        current_user=current_user,
        gateway=runtime.gateway,
        stream_manager=runtime.stream_manager,
        analysis_scheduler=runtime.analysis_scheduler,
    )


@router.post("", response_model=CameraOut, status_code=status.HTTP_201_CREATED)
def create_camera(
    payload: CameraCreate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> CameraOut:
    return camera_service.create_camera(
        db, payload, admin, settings, gateway=runtime.gateway, stream_manager=runtime.stream_manager
    )


@router.patch("/{camera_id}", response_model=CameraOut)
async def update_camera(
    camera_id: int,
    payload: CameraUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> CameraOut:
    updated = camera_service.update_camera(
        db, camera_id, payload, admin, settings, gateway=runtime.gateway, stream_manager=runtime.stream_manager
    )
    if payload.is_enabled is False:
        if db.in_transaction():
            db.commit()
        await runtime.stream_manager.stop_session(camera_id, reason="camera_disabled")
        await runtime.gateway.end_session(
            camera_id,
            reason="camera_disabled",
            final_camera_status="disabled",
        )
        updated = camera_service.get_camera(
            db, camera_id, current_user=admin, gateway=runtime.gateway, stream_manager=runtime.stream_manager
        )
    return updated


@router.patch("/{camera_id}/clock", response_model=CameraOut)
def update_camera_clock(
    camera_id: int,
    payload: CameraClockUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> CameraOut:
    return camera_service.update_camera_clock(
        db,
        camera_id,
        payload,
        admin,
        gateway=runtime.gateway,
        stream_manager=runtime.stream_manager,
    )


@router.post("/{camera_id}/enable", response_model=CameraOut)
def enable_camera(
    camera_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> CameraOut:
    return camera_service.set_camera_enabled(
        db, camera_id, True, admin, settings, gateway=runtime.gateway, stream_manager=runtime.stream_manager
    )


@router.post("/{camera_id}/disable", response_model=CameraOut)
async def disable_camera(
    camera_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> CameraOut:
    disabled = camera_service.set_camera_enabled(
        db, camera_id, False, admin, settings, gateway=runtime.gateway, stream_manager=runtime.stream_manager
    )
    if db.in_transaction():
        db.commit()
    stopped_proc = await runtime.stream_manager.stop_session(camera_id, reason="camera_disabled")
    ended = await runtime.gateway.end_session(
        camera_id,
        reason="camera_disabled",
        final_camera_status="disabled",
    )
    if ended is not None or stopped_proc is not None:
        disabled = camera_service.get_camera(
            db, camera_id, current_user=admin, gateway=runtime.gateway, stream_manager=runtime.stream_manager
        )
    return disabled


@router.post("/{camera_id}/test", response_model=CameraTestResponse)
async def test_camera(
    camera_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> CameraTestResponse:
    job = camera_service.prepare_camera_test(db, camera_id, settings)
    try:
        stream_summary = None
        if job["source_type"] == "MOBILE" and job["source_mode"] == "LIVE":
            stream_summary = runtime.gateway.get_camera_summary(camera_id)
        probe_result = await asyncio.to_thread(
            camera_service.run_probe_blocking,
            source_type=job["source_type"],
            source_mode=job["source_mode"],
            protocol=job["protocol"],
            secret_payload=job["secret_payload"],
            media_path=job["media_path"],
            timeout_seconds=settings.PROBE_TIMEOUT_SECONDS,
            stream_summary=stream_summary,
        )
        return camera_service.finalize_camera_test(db, camera_id, probe_result, admin)
    finally:
        camera_service.release_camera_test_slot(job["camera_db_id"])


@router.post("/{camera_id}/source-upload", response_model=CameraOut)
async def upload_camera_source(
    camera_id: int,
    file: UploadFile = File(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> CameraOut:
    _camera, ext = camera_service.validate_upload_preconditions(db, camera_id, file.filename)
    store = runtime.media_store or build_media_store(settings)
    temp_path, size_bytes, checksum = await camera_service.stream_upload_to_temp(
        file, store, settings.MAX_UPLOAD_MB
    )

    try:
        validation = await asyncio.to_thread(validate_recorded_video, temp_path, settings.PROBE_TIMEOUT_SECONDS)
        if validation.status != "online":
            raise AppError(
                422,
                "INVALID_VIDEO_FILE",
                validation.message,
                {"file": validation.message},
            )
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise

    return camera_service.commit_uploaded_media(
        db,
        camera_id=camera_id,
        temp_path=temp_path,
        ext=ext,
        size_bytes=size_bytes,
        checksum=checksum,
        original_filename=file.filename,
        mime_type=file.content_type,
        duration_seconds=validation.duration_seconds,
        metadata_json=validation.details,
        actor=admin,
        settings=settings,
        gateway=runtime.gateway,
        stream_manager=runtime.stream_manager,
    )


@router.get("/{camera_id}/operators", response_model=CameraOperatorsResponse)
def get_camera_operators(
    camera_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> CameraOperatorsResponse:
    return mobile_service.get_camera_operators(db, camera_id)


@router.put("/{camera_id}/operators", response_model=CameraOperatorsResponse)
async def set_camera_operators(
    camera_id: int,
    payload: CameraOperatorsUpdateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> CameraOperatorsResponse:
    result, removed_ids = mobile_service.set_camera_operators(
        db,
        camera_id=camera_id,
        user_ids=payload.user_ids,
        actor=admin,
    )
    active_info = runtime.gateway.get_session_info(camera_id)
    if active_info and active_info.get("operator_id") in removed_ids:
        await runtime.gateway.end_session(
            camera_id,
            reason="assignment_revoked",
            final_camera_status="offline",
            expected_session_id=active_info.get("session_id"),
        )
    proc_owner = runtime.stream_manager.get_session_owner(camera_id)
    if proc_owner is not None:
        session_id, owner_id = proc_owner
        revocations = await asyncio.to_thread(
            processing_service.find_processing_revocations_sync,
            runtime.session_factory,
            [(camera_id, session_id, owner_id)],
        )
        if revocations:
            await runtime.stream_manager.stop_session(camera_id, reason=revocations[0][2])
    return result


@router.post("/{camera_id}/release-stream", response_model=StreamReleaseResponse)
async def release_camera_stream(
    camera_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> StreamReleaseResponse:
    cam = mobile_service.get_camera_or_404(db, camera_id)
    if cam.source_type != "MOBILE" or cam.source_mode != "LIVE":
        raise AppError(
            409,
            "INVALID_CAMERA_MODE",
            "Stream release is only supported for MOBILE + LIVE cameras.",
        )

    cam_id = cam.id
    cam_code = cam.camera_code
    is_enabled = cam.is_enabled
    admin_id = admin.id
    # Close read-only DEFERRED snapshot BEFORE gateway end_session writes on a worker session
    if db.in_transaction():
        db.commit()

    ended_id = await runtime.gateway.end_session(
        cam_id,
        reason="admin_release",
        final_camera_status="offline" if is_enabled else "disabled",
    )

    def _audit_and_read(session: Session) -> str:
        record_audit_log(
            session,
            user_id=admin_id,
            action="CAMERA_STREAM_RELEASED",
            entity_type="camera",
            entity_id=cam_code,
            details={"camera_id": cam_id, "ended_session_id": ended_id},
        )
        session.flush()
        fresh_cam = mobile_service.get_camera_or_404(session, cam_id)
        return fresh_cam.status

    final_status = run_with_sqlite_retry(db, _audit_and_read, immediate=True)

    return StreamReleaseResponse(
        camera_id=cam_id,
        released=ended_id is not None,
        ended_session_id=ended_id,
        status=final_status,
        message="Active mobile stream released." if ended_id else "No active mobile stream to release.",
    )


@router.get("/{camera_id}/video")
def stream_recorded_camera_video(
    camera_id: int,
    request: Request,
    current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> Response:
    scope.require_camera(camera_id)
    file_path, mime_type, total_size = camera_service.resolve_recorded_video_file(
        db,
        camera_id=camera_id,
        settings=settings,
        store=runtime.media_store,
    )
    return video_service.build_range_video_response(
        file_path,
        mime_type,
        total_size,
        request.headers.get("range") or "",
    )


@router.get("/{camera_id}/recorded-overlays")
def get_recorded_camera_overlays(
    camera_id: int,
    session_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict:
    scope.require_camera(camera_id)
    perms = get_user_permissions(db, current_user)
    can_view_biometric = "biometric_view" in perms
    frames = runtime.frame_hub.get_recorded_overlays(
        camera_id,
        can_view_biometric=can_view_biometric,
        session_id=session_id,
    )
    return {"camera_id": camera_id, "frames": frames}


@router.get("/{camera_id}/delete-preview", response_model=CameraDeletePreviewResponse)
def get_camera_delete_preview(
    camera_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> CameraDeletePreviewResponse:
    return camera_service.get_camera_delete_preview_sync(db, camera_id)


@router.delete("/{camera_id}", response_model=CameraArchiveDeleteResponse)
async def delete_camera(
    camera_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> CameraArchiveDeleteResponse:
    cam_preview = camera_service.get_camera_delete_preview_sync(db, camera_id)
    if cam_preview.is_system:
        raise AppError(403, "SYSTEM_CAMERA_READONLY", "System virtual cameras cannot be deleted.")
    if db.in_transaction():
        db.commit()

    stopped_proc = await runtime.stream_manager.stop_session(camera_id, reason="camera_deleted")
    if stopped_proc is not None and getattr(runtime, "analysis_scheduler", None) is not None:
        sid = stopped_proc.get("session_id")
        if sid:
            runtime.analysis_scheduler.finalize_session_summary(sid, camera_id)
    ended_mobile = await runtime.gateway.end_session(
        camera_id,
        reason="camera_deleted",
        final_camera_status="disabled",
    )
    res = camera_service.archive_camera_sync(
        db,
        camera_id=camera_id,
        actor=admin,
        settings=settings,
        store=runtime.media_store or build_media_store(settings),
    )
    if (stopped_proc is not None or ended_mobile is not None) and res.sessions_stopped == 0:
        res = res.model_copy(
            update={"sessions_stopped": int(stopped_proc is not None) + int(ended_mobile is not None)}
        )
    return res


@router.post("/{camera_id}/erase", response_model=CameraEraseResponse)
async def erase_camera(
    camera_id: int,
    payload: CameraEraseRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> CameraEraseResponse:
    erasure_service._validate_erasure_actor_and_reason(  # noqa: SLF001
        admin,
        payload.reason_category,
        payload.reason,
        forbidden_msg="Only administrators can permanently erase cameras.",
    )
    cam = camera_service._load_camera_or_404(db, camera_id, include_deleted=True)  # noqa: SLF001
    if getattr(cam, "is_system", False):
        raise AppError(403, "SYSTEM_CAMERA_READONLY", "System virtual cameras cannot be erased.")
    expected_code = (cam.original_code or cam.camera_code).strip()
    if (payload.confirm_camera_code or "").strip().upper() != expected_code.upper():
        raise AppError(
            422,
            "CONFIRMATION_MISMATCH",
            "Confirmation text does not match the camera ID.",
            {"confirm_camera_code": f'Must match exact Camera ID "{expected_code}".'},
        )
    if db.in_transaction():
        db.commit()

    stopped_proc = await runtime.stream_manager.stop_session(camera_id, reason="camera_deleted")
    if stopped_proc is not None and getattr(runtime, "analysis_scheduler", None) is not None:
        sid = stopped_proc.get("session_id")
        if sid:
            runtime.analysis_scheduler.finalize_session_summary(sid, camera_id)
    await runtime.gateway.end_session(
        camera_id,
        reason="camera_deleted",
        final_camera_status="disabled",
    )
    store = runtime.media_store or build_media_store(settings)
    data = erasure_service.erase_camera_sync(
        db,
        camera_id=camera_id,
        confirm_camera_code=payload.confirm_camera_code,
        reason_category=payload.reason_category,
        reason=payload.reason,
        actor=admin,
        settings=settings,
        store=store,
    )
    return CameraEraseResponse(**data)
