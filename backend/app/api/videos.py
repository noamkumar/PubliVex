from __future__ import annotations

from fastapi import APIRouter, Body, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.auth.access import CameraScope, get_camera_scope, load_camera_scope, require_permission
from app.auth.security import (
    bearer_scheme,
    get_current_auth,
    get_current_user,
    validate_session_token,
    validate_video_playback_ticket,
)
from app.config import Settings, get_settings
from app.database.session import get_db
from app.errors import AppError
from app.models.user import AuthSession, User
from app.schemas.processing import ProcessingSessionOut
from app.schemas.video import (
    PlaybackTicketOut,
    VideoLibraryItemOut,
    VideoProcessRequest,
    VideoSelectActiveRequest,
    VideoTimeOverlayDetectOut,
    VideoTimeOverlayDetectRequest,
    VideoUpdateRequest,
)
from app.services import video_service
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(prefix="/api/videos", tags=["video-processing"])


def require_video_stream_access(
    media_id: int,
    ticket: str | None = Query(default=None),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> tuple[User, CameraScope]:
    """Authenticate video stream Range requests via short-lived ?ticket= or Bearer JWT."""
    if ticket:
        usr, _sess = validate_video_playback_ticket(db, ticket, media_id=media_id, settings=settings)
    elif credentials is not None and credentials.scheme.lower() == "bearer" and credentials.credentials:
        usr, _sess = validate_session_token(db, credentials.credentials, settings, allow_pwd_change_only=False)
    else:
        raise AppError(401, "UNAUTHORIZED", "Playback ticket or Bearer credentials required.")
    return usr, load_camera_scope(db, usr)


require_video_stream_access._is_media_ticket_auth = True  # type: ignore[attr-defined]


@router.get("", response_model=list[VideoLibraryItemOut])
def list_library_videos(
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
) -> list[VideoLibraryItemOut]:
    return video_service.list_videos(db, scope=scope)


@router.post("/upload", response_model=VideoLibraryItemOut, status_code=201)
async def upload_video(
    file: UploadFile = File(...),
    title: str | None = Form(default=None),
    camera_id: int | None = Form(default=None),
    recording_started_at: str | None = Form(default=None),
    recording_time_unknown: bool = Form(default=True),
    current_user: User = Depends(require_permission("processing_control")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> VideoLibraryItemOut:
    return await video_service.upload_library_video(
        db,
        file=file,
        title=title,
        camera_id=camera_id,
        recording_started_at=recording_started_at,
        recording_time_unknown=recording_time_unknown,
        actor=current_user,
        scope=scope,
        settings=settings,
        runtime=runtime,
    )


@router.patch("/{media_id}", response_model=VideoLibraryItemOut)
def patch_video(
    media_id: int,
    payload: VideoUpdateRequest,
    current_user: User = Depends(require_permission("processing_control")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> VideoLibraryItemOut:
    return video_service.update_video_metadata(
        db,
        media_id=media_id,
        payload=payload,
        actor=current_user,
        scope=scope,
        settings=settings,
    )


@router.delete("/{media_id}")
def delete_video(
    media_id: int,
    current_user: User = Depends(require_permission("processing_control")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict:
    return video_service.delete_library_video(
        db,
        media_id=media_id,
        actor=current_user,
        scope=scope,
        settings=settings,
        runtime=runtime,
    )


@router.post("/{media_id}/select-active", response_model=VideoLibraryItemOut)
def select_active_video(
    media_id: int,
    payload: VideoSelectActiveRequest,
    current_user: User = Depends(require_permission("processing_control")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> VideoLibraryItemOut:
    return video_service.select_video_active_for_camera(
        db,
        media_id=media_id,
        camera_id=payload.camera_id,
        actor=current_user,
        scope=scope,
        settings=settings,
        runtime=runtime,
    )


@router.post("/{media_id}/time-overlay/detect", response_model=VideoTimeOverlayDetectOut)
async def detect_video_time_overlay(
    media_id: int,
    payload: VideoTimeOverlayDetectRequest = Body(default_factory=VideoTimeOverlayDetectRequest),
    current_user: User = Depends(require_permission("processing_control")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> VideoTimeOverlayDetectOut:
    return await video_service.detect_video_time_overlay_service(
        db,
        media_id=media_id,
        payload=payload,
        actor=current_user,
        scope=scope,
        settings=settings,
        runtime=runtime,
    )


@router.post("/{media_id}/process", response_model=ProcessingSessionOut)
async def process_video(
    media_id: int,
    payload: VideoProcessRequest,
    current_user: User = Depends(require_permission("processing_control")),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> ProcessingSessionOut:
    return await video_service.process_library_video(
        db,
        media_id=media_id,
        payload=payload,
        actor=current_user,
        scope=scope,
        settings=settings,
        runtime=runtime,
    )


@router.post("/{media_id}/playback-ticket", response_model=PlaybackTicketOut)
def issue_video_playback_ticket(
    media_id: int,
    auth_pair: tuple[User, AuthSession] = Depends(get_current_auth),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PlaybackTicketOut:
    current_user, auth_sess = auth_pair
    return video_service.issue_playback_ticket(
        db,
        media_id=media_id,
        actor=current_user,
        auth_session=auth_sess,
        scope=scope,
        settings=settings,
        runtime=runtime,
    )


@router.get("/{media_id}/stream")
def stream_video(
    media_id: int,
    request: Request,
    stream_auth: tuple[User, CameraScope] = Depends(require_video_stream_access),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> Response:
    user, scope = stream_auth
    file_path, mime_type, total_size = video_service.resolve_stream_media_for_user(
        db,
        media_id=media_id,
        user=user,
        scope=scope,
        settings=settings,
        runtime=runtime,
    )
    return video_service.build_range_video_response(
        file_path,
        mime_type,
        total_size,
        request.headers.get("range") or "",
        shutting_down=getattr(request.app.state, "shutting_down", None),
        shutting_down_flag=getattr(request.app.state, "shutting_down_flag", None),
    )


@router.get("/{media_id}/overlay")
def get_video_overlay(
    media_id: int,
    session_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict:
    return video_service.get_video_overlay_replay(
        db,
        media_id=media_id,
        session_id=session_id,
        user=current_user,
        scope=scope,
        settings=settings,
        runtime=runtime,
    )
