from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import mimetypes
from pathlib import Path
import threading
import time
from typing import Any

from fastapi import UploadFile
from fastapi.responses import Response, StreamingResponse
from starlette._utils import create_collapsing_task_group
from starlette.responses import ClientDisconnect
from starlette.types import Message, Receive, Scope, Send
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, joinedload

from app.auth.access import CameraScope, get_user_permissions
from app.auth.security import create_video_playback_ticket
from app.config import Settings
from app.database.backend import (
    begin_write as immediate_transaction,
    write_with_retry as run_with_sqlite_retry,
)
from app.database.base import to_utc_iso, utc_now
from app.errors import AppError
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, MediaObject, VideoSource
from app.models.detection import DetectionSample
from app.models.processing import ProcessingSession
from app.models.user import AuthSession, User
from app.schemas.processing import ProcessingStartRequest
from app.schemas.video import (
    PlaybackTicketOut,
    VideoLibraryItemOut,
    VideoProcessRequest,
    VideoSessionSummaryOut,
    VideoTimeOverlayDetectOut,
    VideoTimeOverlayDetectRequest,
    VideoUpdateRequest,
)
from app.services import camera_service, processing_service
from app.services.analysis.settings_store import LiveOverlaySettingsManager
from app.services.audit_service import record_audit_log
from app.services.retention_service import purge_pending_media_sync
from app.services.timezone_utils import validate_timezone_name
from app.storage import InvalidStorageKeyError, MediaStorageError, MediaStore, build_media_store
from camera_engine.recorded.validate import validate_recorded_video

ACTIVE_PROCESSING_STATUSES = processing_service.ACTIVE_PROCESSING_STATUSES
_write_lock = threading.Lock()
_audit_throttle: dict[tuple[str, int, int], float] = {}
_audit_throttle_lock = threading.Lock()


def _should_audit_throttled(kind: str, user_id: int, media_id: int, *, window_seconds: float = 60.0) -> bool:
    key = (kind, int(user_id), int(media_id))
    now = time.monotonic()
    with _audit_throttle_lock:
        last = _audit_throttle.get(key)
        if last is not None and (now - last) < window_seconds:
            return False
        _audit_throttle[key] = now
        if len(_audit_throttle) > 2048:
            cutoff = now - window_seconds * 4
            for k in [kk for kk, ts in _audit_throttle.items() if ts < cutoff]:
                _audit_throttle.pop(k, None)
        return True


class ShutdownAwareStreamingResponse(StreamingResponse):
    """StreamingResponse that exits cleanly when shutting_down is set."""

    def __init__(
        self,
        content: Any,
        *,
        shutting_down: asyncio.Event | None = None,
        shutting_down_flag: threading.Event | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(content, **kwargs)
        self._shutting_down = shutting_down
        self._shutting_down_flag = shutting_down_flag
        self._response_started = False
        self._response_complete = False

    def _is_shutting_down(self) -> bool:
        return bool(
            (self._shutting_down is not None and self._shutting_down.is_set())
            or (self._shutting_down_flag is not None and self._shutting_down_flag.is_set())
        )

    async def _wait_for_shutdown(self) -> None:
        if self._shutting_down is not None:
            await self._shutting_down.wait()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "websocket" or self._shutting_down is None:
            await super().__call__(scope, receive, send)
            return

        async def _tracked_send(message: Message) -> None:
            msg_type = message.get("type")
            if msg_type == "http.response.start":
                self._response_started = True
            elif msg_type == "http.response.body" and not message.get("more_body", False):
                self._response_complete = True
            await send(message)

        spec_version = tuple(map(int, scope.get("asgi", {}).get("spec_version", "2.0").split(".")))

        try:
            if spec_version >= (2, 4):
                try:
                    await self.stream_response(_tracked_send)
                except OSError as exc:
                    raise ClientDisconnect() from exc
            else:
                from functools import partial

                async with create_collapsing_task_group() as task_group:

                    async def wrap(func: Any) -> None:
                        await func()
                        task_group.cancel_scope.cancel()

                    task_group.start_soon(wrap, partial(self.stream_response, _tracked_send))
                    task_group.start_soon(wrap, self._wait_for_shutdown)
                    await wrap(partial(self.listen_for_disconnect, receive))

            if self.background is not None:
                await self.background()
        finally:
            if (
                scope.get("type") == "http"
                and self._is_shutting_down()
                and self._response_started
                and not self._response_complete
            ):
                try:
                    await asyncio.wait_for(
                        send({"type": "http.response.body", "body": b"", "more_body": False}),
                        timeout=0.05,
                    )
                except Exception:
                    pass


def _iter_file_range(
    path: Path,
    start: int,
    length: int,
    chunk_size: int = 65536,
    *,
    stop_flag: threading.Event | None = None,
    stop_event: asyncio.Event | None = None,
):
    remaining = length
    with path.open("rb") as fh:
        fh.seek(start)
        while remaining > 0:
            if (stop_flag is not None and stop_flag.is_set()) or (
                stop_event is not None and stop_event.is_set()
            ):
                break
            chunk = fh.read(min(chunk_size, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


async def _aiter_file_range(
    path: Path,
    start: int,
    length: int,
    chunk_size: int = 65536,
    *,
    stop_flag: threading.Event | None = None,
    stop_event: asyncio.Event | None = None,
):
    if (stop_flag is not None and stop_flag.is_set()) or (
        stop_event is not None and stop_event.is_set()
    ):
        return
    it = _iter_file_range(path, start, length) if chunk_size == 65536 else _iter_file_range(path, start, length, chunk_size)
    try:
        for chunk in it:
            yield chunk
            if (stop_flag is not None and stop_flag.is_set()) or (
                stop_event is not None and stop_event.is_set()
            ):
                break
    finally:
        close_fn = getattr(it, "close", None)
        if callable(close_fn):
            close_fn()


def build_range_video_response(
    file_path: Path,
    mime_type: str,
    total_size: int,
    range_header: str,
    *,
    shutting_down: asyncio.Event | None = None,
    shutting_down_flag: threading.Event | None = None,
) -> Response:
    base_headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
    }
    clean_range = (range_header or "").strip()
    if not clean_range:
        return ShutdownAwareStreamingResponse(
            _aiter_file_range(
                file_path,
                0,
                total_size,
                stop_flag=shutting_down_flag,
                stop_event=shutting_down,
            ),
            shutting_down=shutting_down,
            shutting_down_flag=shutting_down_flag,
            status_code=200,
            media_type=mime_type,
            headers={**base_headers, "Content-Length": str(total_size)},
        )

    if not clean_range.lower().startswith("bytes="):
        return Response(
            status_code=416,
            headers={**base_headers, "Content-Range": f"bytes */{total_size}"},
        )
    spec = clean_range[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return Response(
            status_code=416,
            headers={**base_headers, "Content-Range": f"bytes */{total_size}"},
        )
    start_s, end_s = spec.split("-", 1)
    try:
        if start_s == "":
            suffix = int(end_s)
            if suffix <= 0 or total_size == 0:
                raise ValueError("invalid suffix")
            start = max(0, total_size - suffix)
            end = total_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else (total_size - 1)
    except ValueError:
        return Response(
            status_code=416,
            headers={**base_headers, "Content-Range": f"bytes */{total_size}"},
        )

    if total_size == 0 or start < 0 or end < start or start >= total_size:
        return Response(
            status_code=416,
            headers={**base_headers, "Content-Range": f"bytes */{total_size}"},
        )
    end = min(end, total_size - 1)
    content_length = end - start + 1
    return ShutdownAwareStreamingResponse(
        _aiter_file_range(
            file_path,
            start,
            content_length,
            stop_flag=shutting_down_flag,
            stop_event=shutting_down,
        ),
        shutting_down=shutting_down,
        shutting_down_flag=shutting_down_flag,
        status_code=206,
        media_type=mime_type,
        headers={
            **base_headers,
            "Content-Range": f"bytes {start}-{end}/{total_size}",
            "Content-Length": str(content_length),
        },
    )


def resolve_media_video_file_by_object(
    mo: MediaObject | None,
    settings: Settings,
    *,
    store: MediaStore | None = None,
    require_is_active: bool = True,
) -> tuple[Path, str, int]:
    if (
        mo is None
        or mo.media_type != "video"
        or mo.delete_state != "active"
        or (require_is_active and not mo.is_active)
    ):
        raise AppError(404, "MEDIA_NOT_FOUND", "Video media record is not available.")

    eff_store = store or build_media_store(settings)
    try:
        full_path = eff_store.resolve_path("video", mo.storage_key)
    except InvalidStorageKeyError as exc:
        raise AppError(404, "MEDIA_NOT_FOUND", "Video media file not found.") from exc
    if not full_path.is_file():
        raise AppError(404, "MEDIA_NOT_FOUND", "Video media file is missing from storage.")

    ext = full_path.suffix.lower()
    ext_mime = {
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
        ".avi": "video/x-msvideo",
        ".mkv": "video/x-matroska",
    }.get(ext)
    guessed, _ = mimetypes.guess_type(full_path.name)
    mime = ext_mime or mo.mime_type or guessed or "video/mp4"
    return full_path, mime, int(full_path.stat().st_size)


def _parse_validated_iso_utc(raw_ts: str | None, *, settings: Settings) -> datetime | None:
    if raw_ts is None or str(raw_ts).strip() == "":
        return None
    raw = str(raw_ts).strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AppError(
            422,
            "INVALID_TIMESTAMP",
            "Provide recording_started_at in valid ISO-8601 format with timezone.",
            {"recording_started_at": "Invalid ISO-8601 timestamp."},
        ) from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise AppError(
            422,
            "TIMEZONE_REQUIRED",
            "recording_started_at must include an explicit timezone or 'Z' suffix.",
            {"recording_started_at": "Explicit timezone required."},
        )
    utc_dt = dt.astimezone(timezone.utc)
    if utc_dt < datetime(1990, 1, 1, tzinfo=timezone.utc):
        raise AppError(
            422,
            "RECORDING_TIME_OUT_OF_RANGE",
            "Recording start timestamp cannot be before 1990-01-01T00:00:00Z.",
            {"recording_started_at": "Recording start timestamp cannot be before 1990-01-01T00:00:00Z."},
        )
    max_future = utc_now() + timedelta(minutes=int(settings.RECORDING_START_MAX_FUTURE_MINUTES))
    if utc_dt > max_future:
        raise AppError(
            422,
            "RECORDING_TIME_FUTURE",
            f"Recording start timestamp cannot be more than {settings.RECORDING_START_MAX_FUTURE_MINUTES} minutes in the future.",
            {
                "recording_started_at": f"Recording start timestamp cannot be more than {settings.RECORDING_START_MAX_FUTURE_MINUTES} minutes in the future."
            },
        )
    return utc_dt


def _load_video_media_or_404(db: Session, media_id: int) -> MediaObject:
    mo = db.scalar(
        select(MediaObject).where(
            MediaObject.id == media_id,
            MediaObject.media_type == "video",
            MediaObject.delete_state == "active",
        )
    )
    if mo is None:
        raise AppError(404, "VIDEO_NOT_FOUND", "Video record was not found or has been deleted.")
    return mo


def _linked_camera_ids_for_media(db: Session, mo: MediaObject) -> set[int]:
    vs_cams = list(
        db.scalars(select(VideoSource.camera_id).where(VideoSource.upload_media_id == mo.id)).all()
    )
    sess_cams = list(
        db.scalars(
            select(ProcessingSession.camera_id)
            .where(ProcessingSession.upload_media_id == mo.id)
            .distinct()
        ).all()
    )
    cam_ids = {int(c) for c in vs_cams} | {int(c) for c in sess_cams}
    meta = mo.metadata_json if isinstance(mo.metadata_json, dict) else {}
    if meta.get("camera_id") is not None:
        try:
            cam_ids.add(int(meta["camera_id"]))
        except (TypeError, ValueError):
            pass
    return cam_ids


def _assert_media_in_scope(db: Session, mo: MediaObject, scope: CameraScope) -> None:
    if scope.is_all:
        return
    linked = _linked_camera_ids_for_media(db, mo)
    if not (linked & scope.allowed_camera_ids):
        raise AppError(404, "VIDEO_NOT_FOUND", "Video record was not found.")


def _serialize_video_session(
    row: ProcessingSession,
    *,
    cam: Camera | None,
    sample_count: int,
) -> VideoSessionSummaryOut:
    return VideoSessionSummaryOut(
        id=row.id,
        camera_id=row.camera_id,
        camera_code=cam.camera_code if cam else None,
        camera_name=cam.name if cam else None,
        source_type=row.source_type,
        source_mode=row.source_mode,
        session_mode=str(getattr(row, "session_mode", None) or ("live_paced" if row.source_mode == "LIVE" else "batch")),
        status=row.status,
        sample_fps=float(row.sample_fps),
        playback_speed=row.playback_speed,
        recording_started_at=to_utc_iso(row.recording_started_at),
        recording_time_unknown=bool(row.recording_time_unknown),
        match_profile=getattr(row, "match_profile", None),
        ocr_enabled=bool(getattr(row, "ocr_enabled", False)),
        ocr_verdict=getattr(row, "ocr_verdict", None),
        frames_decoded=int(row.frames_decoded or 0),
        frames_sampled=int(row.frames_sampled or 0),
        frames_analyzed=int(row.frames_analyzed or 0),
        candidates_created=int(row.candidates_created or 0),
        sample_count=int(sample_count),
        started_at=to_utc_iso(row.started_at) or "",
        ended_at=to_utc_iso(row.ended_at),
        analysis_state=row.analysis_state or "off",
    )


def _serialize_video_item(
    db: Session,
    mo: MediaObject,
    *,
    scope: CameraScope,
) -> VideoLibraryItemOut:
    vs_rows = list(
        db.scalars(
            select(VideoSource)
            .options(joinedload(VideoSource.camera))
            .where(VideoSource.upload_media_id == mo.id)
        ).all()
    )
    attached_cams = [
        vs.camera for vs in vs_rows if vs.camera is not None and scope.allows(vs.camera.id)
    ]

    sess_q = (
        select(ProcessingSession)
        .options(joinedload(ProcessingSession.camera))
        .where(ProcessingSession.upload_media_id == mo.id)
        .order_by(ProcessingSession.started_at.desc())
    )
    sess_rows = [s for s in db.scalars(sess_q).all() if scope.allows(s.camera_id)]
    sess_ids = [s.id for s in sess_rows]
    sample_counts: dict[str, int] = {}
    if sess_ids:
        for sid, cnt in db.execute(
            select(DetectionSample.processing_session_id, func.count(DetectionSample.id))
            .where(DetectionSample.processing_session_id.in_(sess_ids))
            .group_by(DetectionSample.processing_session_id)
        ).all():
            sample_counts[str(sid)] = int(cnt or 0)

    serialized_sessions = [
        _serialize_video_session(
            s,
            cam=s.camera,
            sample_count=sample_counts.get(s.id, 0),
        )
        for s in sess_rows
    ]
    meta = dict(mo.metadata_json or {}) if isinstance(mo.metadata_json, dict) else {}
    suggested = meta.get("suggested_recording_started_at")
    title = (mo.title or "").strip() or (mo.original_filename or f"Video #{mo.id}")
    return VideoLibraryItemOut(
        id=int(mo.id),
        title=title,
        original_filename=mo.original_filename,
        mime_type=mo.mime_type,
        size_bytes=int(mo.size_bytes),
        checksum=mo.checksum,
        duration_seconds=mo.duration_seconds,
        is_active=bool(mo.is_active),
        recording_started_at=to_utc_iso(mo.recording_started_at),
        recording_time_unknown=bool(mo.recording_time_unknown),
        suggested_recording_started_at=str(suggested) if suggested else None,
        metadata_json=meta,
        created_at=to_utc_iso(mo.created_at) or "",
        attached_camera_ids=[int(c.id) for c in attached_cams],
        attached_camera_codes=[str(c.camera_code) for c in attached_cams],
        active_processing=any(s.status in ACTIVE_PROCESSING_STATUSES for s in sess_rows),
        session_count=len(serialized_sessions),
        latest_session=serialized_sessions[0] if serialized_sessions else None,
        sessions=serialized_sessions[:10],
    )


def list_videos(
    db: Session,
    *,
    scope: CameraScope,
) -> list[VideoLibraryItemOut]:
    rows = list(
        db.scalars(
            select(MediaObject)
            .where(MediaObject.media_type == "video", MediaObject.delete_state == "active")
            .order_by(MediaObject.created_at.desc(), MediaObject.id.desc())
        ).all()
    )
    items: list[VideoLibraryItemOut] = []
    for mo in rows:
        if not scope.is_all:
            linked = _linked_camera_ids_for_media(db, mo)
            if not (linked & scope.allowed_camera_ids):
                continue
        items.append(_serialize_video_item(db, mo, scope=scope))
    return items


async def upload_library_video(
    db: Session,
    *,
    file: UploadFile,
    title: str | None,
    camera_id: int | None,
    recording_started_at: str | None,
    recording_time_unknown: bool,
    actor: User,
    scope: CameraScope,
    settings: Settings,
    runtime: Any,
) -> VideoLibraryItemOut:
    target_cam: Camera | None = None
    if camera_id is not None:
        scope.require_camera(camera_id)
        target_cam = db.scalar(
            select(Camera)
            .options(joinedload(Camera.video_source))
            .where(Camera.id == camera_id, Camera.deleted_at.is_(None))
        )
        if target_cam is None:
            raise AppError(404, "CAMERA_NOT_FOUND", "Camera not found.")
        if target_cam.is_system:
            raise AppError(403, "SYSTEM_CAMERA_READONLY", "System virtual cameras cannot be modified.")
    elif not scope.is_all:
        # Restricted operators must link uploads to one of their permitted RECORDED cameras.
        allowed_rec = db.scalar(
            scope.filter(
                select(Camera).where(
                    Camera.deleted_at.is_(None),
                    Camera.source_mode == "RECORDED",
                    Camera.is_enabled.is_(True),
                ),
                Camera.id,
            ).order_by(Camera.id.asc())
        )
        if allowed_rec is None:
            raise AppError(
                403,
                "CAMERA_SCOPE_RESTRICTED",
                "Restricted operators must select an assigned RECORDED camera when uploading a video.",
            )
        target_cam = allowed_rec

    filename = file.filename or "upload.mp4"
    ext = Path(filename).suffix.lower()
    if ext not in camera_service.ALLOWED_VIDEO_EXTENSIONS:
        raise AppError(
            422,
            "UNSUPPORTED_VIDEO_TYPE",
            "Only MP4, AVI, MKV, and MOV video files are supported.",
            {"file": "Only .mp4, .avi, .mkv, and .mov files are supported."},
        )

    rec_start_dt = _parse_validated_iso_utc(recording_started_at, settings=settings)
    eff_unknown = bool(recording_time_unknown) if rec_start_dt is None else False

    store: MediaStore = getattr(runtime, "media_store", None) or build_media_store(settings)
    temp_path, size_bytes, checksum = await camera_service.stream_upload_to_temp(
        file,
        store,
        settings.MAX_UPLOAD_MB,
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

    if db.in_transaction():
        db.commit()

    try:
        stored_media = store.commit_temp_file(
            "video",
            temp_path,
            ext=ext,
            size_bytes=size_bytes,
            checksum=checksum,
        )
    except (MediaStorageError, OSError) as exc:
        temp_path.unlink(missing_ok=True)
        raise AppError(500, "VIDEO_STORAGE_ERROR", "Unable to store uploaded video file cleanly.") from exc

    safe_orig = camera_service._sanitize_client_filename(filename)  # noqa: SLF001
    clean_title = (title or "").strip()[:200] or safe_orig
    guessed_mime, _ = mimetypes.guess_type(f"video{ext}")
    mime_type = (file.content_type or guessed_mime or "video/mp4")[:64]
    meta_dict = dict(validation.details or {})
    if target_cam is not None:
        meta_dict["camera_id"] = int(target_cam.id)

    target_cam_id = int(target_cam.id) if target_cam is not None else None
    actor_id = int(actor.id)

    def _insert_tx(session: Session) -> int:
        mo = MediaObject(
            storage_key=stored_media.storage_key,
            media_type="video",
            mime_type=mime_type,
            size_bytes=stored_media.size_bytes,
            checksum=stored_media.checksum,
            original_filename=safe_orig,
            title=clean_title,
            duration_seconds=validation.duration_seconds,
            recording_started_at=rec_start_dt,
            recording_time_unknown=eff_unknown,
            metadata_json=meta_dict,
            is_encrypted=False,
            is_active=True,
            delete_state="active",
        )
        session.add(mo)
        session.flush()

        attached_to_camera = False
        if target_cam_id is not None:
            has_active = (
                session.scalar(
                    select(ProcessingSession.id).where(
                        ProcessingSession.camera_id == target_cam_id,
                        ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
                    )
                )
                is not None
            )
            cam_row = session.scalar(
                select(Camera)
                .options(joinedload(Camera.video_source))
                .where(Camera.id == target_cam_id, Camera.deleted_at.is_(None))
            )
            if cam_row is not None and not has_active:
                vs = cam_row.video_source
                if vs is None:
                    vs = VideoSource(camera_id=cam_row.id, protocol="UPLOAD", enabled=cam_row.is_enabled)
                    session.add(vs)
                vs.protocol = "UPLOAD"
                vs.upload_media_id = mo.id
                vs.masked_url = None
                vs.has_credentials = False
                if cam_row.is_enabled:
                    cam_row.status = "configured"
                    cam_row.last_test_message = "Video attached from Video Processing library"
                cam_row.updated_at = utc_now()
                attached_to_camera = True

        record_audit_log(
            session,
            user_id=actor_id,
            action="video_uploaded",
            entity_type="media_object",
            entity_id=mo.id,
            details={
                "media_id": mo.id,
                "camera_id": target_cam_id,
                "attached_to_camera": attached_to_camera,
                "size_bytes": stored_media.size_bytes,
                "duration_seconds": validation.duration_seconds,
                "recording_time_unknown": eff_unknown,
            },
        )
        session.flush()
        return int(mo.id)

    try:
        with _write_lock:
            new_media_id = run_with_sqlite_retry(db, _insert_tx, immediate=True)
    except Exception:
        try:
            store.delete("video", stored_media.storage_key)
        except OSError:
            pass
        raise

    if db.in_transaction():
        db.commit()
    db.expire_all()
    mo = _load_video_media_or_404(db, new_media_id)
    return _serialize_video_item(db, mo, scope=scope)


def update_video_metadata(
    db: Session,
    *,
    media_id: int,
    payload: VideoUpdateRequest,
    actor: User,
    scope: CameraScope,
    settings: Settings,
) -> VideoLibraryItemOut:
    mo = _load_video_media_or_404(db, media_id)
    _assert_media_in_scope(db, mo, scope)

    rec_start_dt = _parse_validated_iso_utc(payload.recording_started_at, settings=settings)
    if db.in_transaction():
        db.commit()

    def _update_tx(session: Session) -> None:
        row = _load_video_media_or_404(session, media_id)
        changed: list[str] = []
        if payload.title is not None:
            clean = payload.title.strip()[:200]
            if not clean:
                raise AppError(422, "VALIDATION_ERROR", "Title cannot be empty.", {"title": "Title required."})
            row.title = clean
            changed.append("title")
        if payload.recording_time_unknown is True:
            row.recording_time_unknown = True
            row.recording_started_at = None
            changed.append("recording_time_unknown")
        elif payload.recording_started_at is not None:
            row.recording_started_at = rec_start_dt
            row.recording_time_unknown = False
            changed.append("recording_started_at")
        elif payload.recording_time_unknown is False and row.recording_started_at is None:
            raise AppError(
                422,
                "RECORDING_START_REQUIRED",
                "Provide recording_started_at when recording_time_unknown is false.",
                {"recording_started_at": "Provide a valid timestamp with timezone."},
            )
        elif payload.recording_time_unknown is False:
            row.recording_time_unknown = False
            changed.append("recording_time_unknown")

        record_audit_log(
            session,
            user_id=actor.id,
            action="video_updated",
            entity_type="media_object",
            entity_id=media_id,
            details={"media_id": media_id, "changed_fields": changed},
        )
        session.flush()

    with _write_lock:
        run_with_sqlite_retry(db, _update_tx, immediate=True)
    if db.in_transaction():
        db.commit()
    db.expire_all()
    return _serialize_video_item(db, _load_video_media_or_404(db, media_id), scope=scope)


def select_video_active_for_camera(
    db: Session,
    *,
    media_id: int,
    camera_id: int,
    actor: User,
    scope: CameraScope,
    settings: Settings,
    runtime: Any,
) -> VideoLibraryItemOut:
    scope.require_camera(camera_id)
    mo = _load_video_media_or_404(db, media_id)
    _assert_media_in_scope(db, mo, scope)
    store: MediaStore = getattr(runtime, "media_store", None) or build_media_store(settings)
    resolve_media_video_file_by_object(mo, settings, store=store, require_is_active=False)

    if db.in_transaction():
        db.commit()

    def _select_tx(session: Session) -> None:
        cam = session.scalar(
            select(Camera)
            .options(joinedload(Camera.video_source))
            .where(Camera.id == camera_id, Camera.deleted_at.is_(None))
        )
        if cam is None:
            raise AppError(404, "CAMERA_NOT_FOUND", "Camera not found.")
        if cam.source_mode != "RECORDED":
            raise AppError(
                409,
                "INVALID_CAMERA_MODE",
                "Only cameras in RECORDED mode can select an uploaded video file.",
            )
        has_active = (
            session.scalar(
                select(ProcessingSession.id).where(
                    ProcessingSession.camera_id == camera_id,
                    ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
                )
            )
            is not None
        )
        if has_active:
            raise AppError(
                409,
                "STREAM_ACTIVE",
                "Stop active processing on this camera before switching its attached video.",
            )
        mo_row = _load_video_media_or_404(session, media_id)
        mo_row.is_active = True
        vs = cam.video_source
        if vs is None:
            vs = VideoSource(camera_id=cam.id, protocol="UPLOAD", enabled=cam.is_enabled)
            session.add(vs)
        vs.protocol = "UPLOAD"
        vs.upload_media_id = mo_row.id
        vs.masked_url = None
        vs.has_credentials = False
        if cam.is_enabled:
            cam.status = "configured"
            cam.last_test_message = "Active video selected"
        cam.updated_at = utc_now()
        record_audit_log(
            session,
            user_id=actor.id,
            action="video_selected_active",
            entity_type="media_object",
            entity_id=media_id,
            details={"media_id": media_id, "camera_id": cam.id, "camera_code": cam.camera_code},
        )
        session.flush()

    with _write_lock:
        run_with_sqlite_retry(db, _select_tx, immediate=True)
    if db.in_transaction():
        db.commit()
    db.expire_all()
    return _serialize_video_item(db, _load_video_media_or_404(db, media_id), scope=scope)


def delete_library_video(
    db: Session,
    *,
    media_id: int,
    actor: User,
    scope: CameraScope,
    settings: Settings,
    runtime: Any,
) -> dict[str, Any]:
    mo = _load_video_media_or_404(db, media_id)
    _assert_media_in_scope(db, mo, scope)

    active_sess = db.scalar(
        select(ProcessingSession.id).where(
            ProcessingSession.upload_media_id == media_id,
            ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
        )
    )
    if active_sess is not None:
        raise AppError(
            409,
            "STREAM_ACTIVE",
            "Stop active processing for this video before deleting it.",
        )
    attached_cams = list(
        db.scalars(select(VideoSource.camera_id).where(VideoSource.upload_media_id == media_id)).all()
    )
    if attached_cams:
        active_cam_sess = db.scalar(
            select(ProcessingSession.id).where(
                ProcessingSession.camera_id.in_(attached_cams),
                ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
            )
        )
        if active_cam_sess is not None:
            raise AppError(
                409,
                "STREAM_ACTIVE",
                "Stop active processing on the camera using this video before deleting it.",
            )

    if db.in_transaction():
        db.commit()

    def _mark_delete_tx(session: Session) -> None:
        now = utc_now()
        row = _load_video_media_or_404(session, media_id)
        session.execute(
            update(VideoSource).where(VideoSource.upload_media_id == media_id).values(upload_media_id=None)
        )
        if attached_cams:
            session.execute(
                update(Camera)
                .where(Camera.id.in_(attached_cams), Camera.status != "disabled")
                .values(status="configured", last_test_message="Attached video deleted", updated_at=now)
            )
        bound_session_ids = [
            str(sid)
            for sid in session.scalars(
                select(ProcessingSession.id).where(ProcessingSession.upload_media_id == media_id)
            ).all()
        ]
        if bound_session_ids:
            session.execute(
                delete(DetectionSample).where(DetectionSample.processing_session_id.in_(bound_session_ids))
            )
        session.execute(
            update(ProcessingSession)
            .where(ProcessingSession.upload_media_id == media_id)
            .values(upload_media_id=None)
        )
        row.is_active = False
        row.delete_state = "pending"
        row.deleted_at = now
        row.purge_reason = "manual_video_delete"
        record_audit_log(
            session,
            user_id=actor.id,
            action="video_deleted",
            entity_type="media_object",
            entity_id=media_id,
            details={"media_id": media_id},
        )
        session.flush()

    with _write_lock:
        run_with_sqlite_retry(db, _mark_delete_tx, immediate=True)
    if db.in_transaction():
        db.commit()

    store: MediaStore = getattr(runtime, "media_store", None) or build_media_store(settings)
    purge_res = purge_pending_media_sync(db, store, media_ids=[media_id])
    return {
        "deleted": True,
        "media_id": media_id,
        "purged": int(purge_res.get("purged") or 0),
        "message": "Video deleted from library and storage.",
    }


async def detect_video_time_overlay_service(
    db: Session,
    *,
    media_id: int,
    payload: VideoTimeOverlayDetectRequest,
    actor: User,
    scope: CameraScope,
    settings: Settings,
    runtime: Any,
) -> VideoTimeOverlayDetectOut:
    from ai_engine.ocr.clock_reader import detect_video_time_overlay, is_ocr_available

    mo = _load_video_media_or_404(db, media_id)
    _assert_media_in_scope(db, mo, scope)
    store: MediaStore = getattr(runtime, "media_store", None) or build_media_store(settings)
    media_path, _, _ = resolve_media_video_file_by_object(
        mo, settings, store=store, require_is_active=True
    )
    tz_clean, _ = validate_timezone_name(payload.timezone, default_tz=settings.REPORT_DEFAULT_TZ)
    actor_id = int(actor.id)
    media_path_str = str(media_path)
    roi_norm_arg = payload.roi_norm
    date_fmt_arg = str(payload.date_format or "auto")
    sample_frames_arg = int(settings.OCR_SAMPLE_FRAMES)
    tol_sec_arg = float(settings.OCR_FIT_TOLERANCE_SECONDS)
    ocr_enabled_now = bool(is_ocr_available())

    # Release the FastAPI dependency session back to QueuePool before potentially long OCR work.
    if db.in_transaction():
        db.commit()
    db.close()

    def _run_detect() -> dict[str, Any]:
        if not ocr_enabled_now:
            return {
                "ocr_available": False,
                "verdict": "not_found",
                "detected_roi_norm": roi_norm_arg,
                "detected_format": None,
                "inferred_timezone": tz_clean,
                "base_utc": None,
                "slope": None,
                "max_residual_seconds": None,
                "suggested_options": [],
                "roi_preview_data_url": None,
                "samples": [],
                "elapsed_ms": 0.0,
                "reason": "OCR runtime not installed.",
            }
        return detect_video_time_overlay(
            media_path_str,
            roi_norm=roi_norm_arg,
            date_format=date_fmt_arg,
            timezone_name=tz_clean,
            sample_frames=sample_frames_arg,
            tolerance_seconds=tol_sec_arg,
            ocr_fn=lambda img, roi, df, tz: runtime.face_engine.ocr_region(
                img, roi_norm=roi, date_format=df, timezone_name=tz
            ),
        )

    loop = asyncio.get_running_loop()
    inflight_map = getattr(runtime, "_ocr_inflight", None)
    if not isinstance(inflight_map, dict):
        inflight_map = {}
        try:
            setattr(runtime, "_ocr_inflight", inflight_map)
        except Exception:
            inflight_map = {}
    roi_key = json.dumps(roi_norm_arg, sort_keys=True) if roi_norm_arg is not None else "auto"
    sf_key = (id(loop), int(media_id), roi_key, date_fmt_arg, tz_clean, ocr_enabled_now)
    existing_task = inflight_map.get(sf_key)
    if existing_task is not None and not existing_task.done():
        result = await asyncio.shield(existing_task)
    else:
        task = asyncio.create_task(asyncio.to_thread(_run_detect))
        inflight_map[sf_key] = task
        try:
            result = await asyncio.shield(task)
        finally:
            if inflight_map.get(sf_key) is task:
                inflight_map.pop(sf_key, None)

    def _persist_meta_tx(session: Session) -> None:
        row = _load_video_media_or_404(session, media_id)
        meta = dict(row.metadata_json or {}) if isinstance(row.metadata_json, dict) else {}
        meta["ocr_detection"] = {
            "ocr_available": bool(result.get("ocr_available")),
            "verdict": result.get("verdict"),
            "detected_roi_norm": result.get("detected_roi_norm"),
            "detected_format": result.get("detected_format"),
            "inferred_timezone": result.get("inferred_timezone"),
            "base_utc": result.get("base_utc"),
            "slope": result.get("slope"),
            "max_residual_seconds": result.get("max_residual_seconds"),
            "reason": result.get("reason"),
        }
        row.metadata_json = meta
        record_audit_log(
            session,
            user_id=actor_id,
            action="video_time_overlay_detected",
            entity_type="media_object",
            entity_id=media_id,
            details={
                "media_id": media_id,
                "verdict": result.get("verdict"),
                "samples_count": len(result.get("samples") or []),
            },
        )
        session.flush()

    sess_factory = getattr(runtime, "session_factory", None)
    if sess_factory is not None:
        with sess_factory() as write_db:
            with _write_lock:
                run_with_sqlite_retry(write_db, _persist_meta_tx, immediate=True)
            if write_db.in_transaction():
                write_db.commit()
    else:
        with _write_lock:
            run_with_sqlite_retry(db, _persist_meta_tx, immediate=True)
        if db.in_transaction():
            db.commit()
    return VideoTimeOverlayDetectOut(**result)


async def process_library_video(
    db: Session,
    *,
    media_id: int,
    payload: VideoProcessRequest,
    actor: User,
    scope: CameraScope,
    settings: Settings,
    runtime: Any,
):
    mo = _load_video_media_or_404(db, media_id)
    _assert_media_in_scope(db, mo, scope)

    if payload.camera_id is None:
        if not scope.is_all:
            raise AppError(
                403,
                "CAMERA_SCOPE_RESTRICTED",
                "Restricted operators must select one of their assigned cameras for offline video processing.",
            )
        target_cam = camera_service.get_or_allocate_offline_video_camera(
            db, actor=actor, settings=settings
        )
        target_camera_id = int(target_cam.id)
    else:
        scope.require_camera(payload.camera_id)
        target_camera_id = int(payload.camera_id)

    prior_count = int(
        db.scalar(
            select(func.count(ProcessingSession.id)).where(
                ProcessingSession.upload_media_id == media_id,
                ProcessingSession.camera_id == target_camera_id,
            )
        )
        or 0
    )
    if prior_count > 0 and payload.session_mode != "live_paced" and not payload.confirm_reprocess:
        raise AppError(
            409,
            "REPROCESS_CONFIRMATION_REQUIRED",
            f"This video already has {prior_count} prior processing session(s) on this camera. Confirm reprocessing to start a fresh session.",
            {"existing_sessions": prior_count},
        )

    if payload.recording_started_at is not None or payload.recording_time_unknown is not None:
        update_video_metadata(
            db,
            media_id=media_id,
            payload=VideoUpdateRequest(
                recording_started_at=payload.recording_started_at,
                recording_time_unknown=payload.recording_time_unknown,
            ),
            actor=actor,
            scope=scope,
            settings=settings,
        )
        mo = _load_video_media_or_404(db, media_id)

    start_req = ProcessingStartRequest(
        sample_fps=payload.sample_fps,
        max_frame_side=payload.max_frame_side,
        playback_speed=(
            1.0
            if payload.session_mode == "live_paced"
            else (payload.playback_speed if payload.playback_speed is not None else 1.0)
        ),
        recording_started_at=to_utc_iso(mo.recording_started_at) if not mo.recording_time_unknown else None,
        recording_time_unknown=bool(mo.recording_time_unknown),
        analysis_enabled=True,
        session_mode=payload.session_mode,
        match_profile=payload.match_profile,
        upload_media_id=media_id,
        ocr_enabled=bool(payload.ocr_enabled),
        ocr_roi_json=payload.ocr_roi_json,
        ocr_date_format=payload.ocr_date_format or "auto",
        ocr_timezone=payload.ocr_timezone,
        ocr_verdict=payload.ocr_verdict,
        ocr_fit_json=payload.ocr_fit_json,
    )
    if prior_count > 0 and payload.confirm_reprocess:
        def _audit_reproc(session: Session) -> None:
            record_audit_log(
                session,
                user_id=actor.id,
                action="video_reprocess_confirmed",
                entity_type="media_object",
                entity_id=media_id,
                details={"media_id": media_id, "camera_id": target_camera_id, "prior_sessions": prior_count},
            )
            session.flush()

        run_with_sqlite_retry(db, _audit_reproc, immediate=True)
        if db.in_transaction():
            db.commit()

    return await processing_service.start_processing(
        db,
        camera_id=target_camera_id,
        payload=start_req,
        actor=actor,
        settings=settings,
        runtime=runtime,
    )


def issue_playback_ticket(
    db: Session,
    *,
    media_id: int,
    actor: User,
    auth_session: AuthSession,
    scope: CameraScope,
    settings: Settings,
    runtime: Any,
) -> PlaybackTicketOut:
    mo = _load_video_media_or_404(db, media_id)
    _assert_media_in_scope(db, mo, scope)
    store: MediaStore = getattr(runtime, "media_store", None) or build_media_store(settings)
    resolve_media_video_file_by_object(mo, settings, store=store, require_is_active=False)

    ticket, ttl_seconds = create_video_playback_ticket(
        user_id=actor.id,
        auth_session_id=auth_session.id,
        media_id=media_id,
        settings=settings,
    )
    if _should_audit_throttled("playback_ticket", actor.id, media_id, window_seconds=60.0):
        def _audit_ticket(session: Session) -> None:
            record_audit_log(
                session,
                user_id=actor.id,
                action="video_playback_ticket_issued",
                entity_type="media_object",
                entity_id=media_id,
                details={"media_id": media_id, "ttl_seconds": ttl_seconds},
            )
            session.flush()

        if db.in_transaction():
            db.commit()
        run_with_sqlite_retry(db, _audit_ticket, immediate=True)
        if db.in_transaction():
            db.commit()

    return PlaybackTicketOut(
        media_id=media_id,
        ticket=ticket,
        expires_in_seconds=ttl_seconds,
        stream_path=f"/api/videos/{media_id}/stream",
    )


def resolve_stream_media_for_user(
    db: Session,
    *,
    media_id: int,
    user: User,
    scope: CameraScope,
    settings: Settings,
    runtime: Any,
) -> tuple[Path, str, int]:
    mo = _load_video_media_or_404(db, media_id)
    _assert_media_in_scope(db, mo, scope)
    store: MediaStore = getattr(runtime, "media_store", None) or build_media_store(settings)
    file_path, mime_type, total_size = resolve_media_video_file_by_object(
        mo, settings, store=store, require_is_active=False
    )
    if _should_audit_throttled("video_stream", user.id, media_id, window_seconds=60.0):
        def _audit_stream(session: Session) -> None:
            record_audit_log(
                session,
                user_id=user.id,
                action="video_stream_viewed",
                entity_type="media_object",
                entity_id=media_id,
                details={"media_id": media_id},
            )
            session.flush()

        if db.in_transaction():
            db.commit()
        run_with_sqlite_retry(db, _audit_stream, immediate=True)
        if db.in_transaction():
            db.commit()
    return file_path, mime_type, total_size


def get_video_overlay_replay(
    db: Session,
    *,
    media_id: int,
    session_id: str | None,
    user: User,
    scope: CameraScope,
    settings: Settings,
    runtime: Any,
) -> dict[str, Any]:
    mo = _load_video_media_or_404(db, media_id)
    _assert_media_in_scope(db, mo, scope)

    target_sess: ProcessingSession | None = None
    if session_id:
        target_sess = db.scalar(
            select(ProcessingSession)
            .options(joinedload(ProcessingSession.camera))
            .where(ProcessingSession.id == session_id)
        )
        if target_sess is None:
            raise AppError(404, "PROCESSING_SESSION_NOT_FOUND", "Processing session not found.")
        scope.require_camera(target_sess.camera_id)
        if target_sess.upload_media_id is not None and int(target_sess.upload_media_id) != int(media_id):
            raise AppError(404, "PROCESSING_SESSION_NOT_FOUND", "Session does not belong to this video.")
    else:
        cand_rows = list(
            db.scalars(
                select(ProcessingSession)
                .options(joinedload(ProcessingSession.camera))
                .where(ProcessingSession.upload_media_id == media_id)
                .order_by(ProcessingSession.started_at.desc())
            ).all()
        )
        for row in cand_rows:
            if scope.allows(row.camera_id):
                target_sess = row
                break

    overlay_mgr = getattr(runtime, "overlay_settings_manager", None) or LiveOverlaySettingsManager(settings)
    overlay_cfg = overlay_mgr.load_from_db(db).as_dict()
    perms = get_user_permissions(db, user)
    can_view_biometric = "biometric_view" in perms
    allow_names = bool(can_view_biometric and overlay_cfg.get("show_names"))
    allow_uncertain_names = bool(
        allow_names and overlay_cfg.get("uncertain_shows_name", True) and not settings.is_operational
    )

    if target_sess is None:
        return {
            "media_id": media_id,
            "session": None,
            "frames": [],
            "overlay_settings": overlay_cfg,
            "source": "none",
        }

    meta = mo.metadata_json if isinstance(mo.metadata_json, dict) else {}
    frame_w = int(meta.get("width") or 640)
    frame_h = int(meta.get("height") or 480)

    sample_rows = list(
        db.execute(
            select(DetectionSample, Person)
            .outerjoin(Person, Person.id == DetectionSample.person_id)
            .where(DetectionSample.processing_session_id == target_sess.id)
            .order_by(DetectionSample.video_time_ms.asc(), DetectionSample.frame_index.asc(), DetectionSample.id.asc())
        ).all()
    )

    frames_out: list[dict[str, Any]] = []
    source_used = "database"
    if sample_rows:
        candidate_pids = {
            int(person.id)
            for _smp, person in sample_rows
            if person is not None and str(getattr(person, "status", "active")) == "active"
        }
        active_ref_person_ids: set[int] = set()
        if candidate_pids and can_view_biometric:
            active_ref_rows = db.scalars(
                select(FaceEmbedding.person_id)
                .join(MediaObject, MediaObject.id == FaceEmbedding.source_media_id)
                .where(
                    FaceEmbedding.person_id.in_(sorted(candidate_pids)),
                    FaceEmbedding.is_active.is_(True),
                    MediaObject.is_active.is_(True),
                )
            ).all()
            active_ref_person_ids = {int(pid) for pid in active_ref_rows if pid is not None}

        grouped: dict[tuple[float, int], list[dict[str, Any]]] = {}
        for smp, person in sample_rows:
            t_key = (round(float(smp.video_time_ms), 3), int(smp.frame_index))
            is_unc = bool(smp.uncertain or smp.ambiguous or smp.kind == "uncertain")
            eff_kind = "uncertain" if is_unc else str(smp.kind)
            confirmed_ref_pid = (
                int(person.id)
                if (
                    eff_kind == "candidate"
                    and not is_unc
                    and can_view_biometric
                    and person is not None
                    and str(getattr(person, "status", "active")) == "active"
                    and int(person.id) in active_ref_person_ids
                )
                else None
            )
            face_dict: dict[str, Any] = {
                "bbox_norm": {
                    "x1": float(smp.bbox_x1),
                    "y1": float(smp.bbox_y1),
                    "x2": float(smp.bbox_x2),
                    "y2": float(smp.bbox_y2),
                },
                "kind": eff_kind,
                "person_id": confirmed_ref_pid,
                "score": float(smp.score) if smp.score is not None else None,
                "uncertain": bool(smp.uncertain),
                "ambiguous": bool(smp.ambiguous),
                "label": None,
                "person_ref": None,
                "detection_id": smp.detection_id,
            }
            if eff_kind in {"candidate", "uncertain"} and person is not None and can_view_biometric:
                if (eff_kind == "candidate" and allow_names) or (
                    eff_kind == "uncertain" and allow_uncertain_names
                ):
                    face_dict["label"] = person.display_name
                    face_dict["person_ref"] = person.case_ref
                    if bool(overlay_cfg.get("show_case_type_tag", False)):
                        ctype = str(getattr(person, "case_type", None) or "").strip().lower()
                        if ctype in {"missing_child", "criminal", "other"}:
                            face_dict["case_type"] = ctype
                elif eff_kind == "candidate":
                    face_dict["person_ref"] = person.case_ref
                    if bool(overlay_cfg.get("show_case_type_tag", False)):
                        ctype = str(getattr(person, "case_type", None) or "").strip().lower()
                        if ctype in {"missing_child", "criminal", "other"}:
                            face_dict["case_type"] = ctype
            grouped.setdefault(t_key, []).append(face_dict)

        for (v_ms, f_idx), faces in grouped.items():
            frames_out.append(
                {
                    "type": "analysis_result",
                    "camera_id": target_sess.camera_id,
                    "session_id": target_sess.id,
                    "video_time_ms": v_ms,
                    "frame_index": f_idx,
                    "frame_width": frame_w,
                    "frame_height": frame_h,
                    "faces": faces,
                }
            )
    elif getattr(runtime, "frame_hub", None) is not None:
        source_used = "live_memory"
        frames_out = list(
            runtime.frame_hub.get_recorded_overlays(
                target_sess.camera_id,
                can_view_biometric=can_view_biometric,
                session_id=target_sess.id,
            )
        )

    return {
        "media_id": media_id,
        "session": _serialize_video_session(
            target_sess,
            cam=target_sess.camera,
            sample_count=len(sample_rows),
        ).model_dump(),
        "frames": frames_out,
        "overlay_settings": overlay_cfg,
        "source": source_used,
    }
