from __future__ import annotations

from datetime import datetime, timezone
import logging
import threading
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, sessionmaker

from app.config import Settings
from app.database.base import to_utc_iso, utc_now
from app.errors import AppError
from app.models.camera import Camera, VideoSource
from app.models.mobile import CameraAssignment
from app.models.processing import ProcessingSession
from app.models.user import User
from app.schemas.processing import (
    CameraProcessingSettingsUpdate,
    ProcessingSessionOut,
    ProcessingStartRequest,
    ProcessingStopResponse,
    ProcessingSummaryOut,
)
from app.services.audit_service import record_audit_log
from app.services.secrets_service import decrypt_secret_payload
from camera_engine.frame_processor import scrub_sensitive_text
from camera_engine.stream_manager import IngestStatusEvent, StreamManagerError

logger = logging.getLogger(__name__)

ACTIVE_PROCESSING_STATUSES = ("starting", "running", "stopping")

_write_lock = threading.Lock()


def _begin_sqlite_immediate(db: Session) -> None:
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "sqlite" and not db.in_transaction():
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")


def assert_can_control_processing(db: Session, camera: Camera, user: User) -> None:
    """Admins may control any enabled camera; operators only CCTV or assigned MOBILE cameras."""
    if not user.is_active:
        raise AppError(403, "USER_INACTIVE", "User account is inactive.")
    if user.role == "admin":
        return
    if camera.source_type == "MOBILE":
        assigned = db.scalar(
            select(CameraAssignment).where(
                CameraAssignment.camera_id == camera.id,
                CameraAssignment.user_id == user.id,
            )
        )
        if assigned is None:
            raise AppError(
                403,
                "NOT_ASSIGNED",
                "You are not assigned as an operator for this mobile camera.",
            )


def _load_camera_full_or_404(db: Session, camera_id: int) -> Camera:
    cam = db.scalar(
        select(Camera)
        .options(
            joinedload(Camera.location),
            joinedload(Camera.video_source).joinedload(VideoSource.upload_media),
            joinedload(Camera.video_source).joinedload(VideoSource.protected_config),
        )
        .where(Camera.id == camera_id)
    )
    if cam is None:
        raise AppError(404, "CAMERA_NOT_FOUND", "Camera not found.")
    return cam


def _normalize_playback_speed(raw_speed: float | str | None, *, source_mode: str) -> float | None:
    if source_mode != "RECORDED":
        return None
    if raw_speed is None or raw_speed == "as_fast_as_possible":
        return 0.0
    return float(raw_speed)


def serialize_processing_session(
    row: ProcessingSession,
    *,
    camera: Camera | None = None,
    username: str | None = None,
    live_stats: dict[str, Any] | None = None,
) -> ProcessingSessionOut:
    cam = camera or row.camera
    usr_name = username or (row.user.username if row.user else None)
    summary_obj = ProcessingSummaryOut(**live_stats) if live_stats else None
    return ProcessingSessionOut(
        id=row.id,
        camera_id=row.camera_id,
        camera_code=cam.camera_code if cam else None,
        camera_name=cam.name if cam else None,
        source_type=row.source_type,
        source_mode=row.source_mode,
        status=row.status,
        sample_fps=row.sample_fps,
        max_frame_side=row.max_frame_side,
        playback_speed=row.playback_speed,
        recording_started_at=to_utc_iso(row.recording_started_at),
        recording_time_unknown=row.recording_time_unknown,
        frames_decoded=int(live_stats["frames_decoded"]) if live_stats else row.frames_decoded,
        frames_sampled=int(live_stats["frames_sampled"]) if live_stats else row.frames_sampled,
        frames_dropped=int(live_stats["frames_dropped"]) if live_stats else row.frames_dropped,
        timestamp_anomalies=int(live_stats["timestamp_anomalies"]) if live_stats else row.timestamp_anomalies,
        reconnect_count=int(live_stats["reconnect_count"]) if live_stats else row.reconnect_count,
        started_at=to_utc_iso(row.started_at) or "",
        ended_at=to_utc_iso(row.ended_at),
        end_reason=row.end_reason,
        error_message=row.error_message,
        started_by=row.started_by,
        started_by_username=usr_name,
        live_stats=summary_obj,
    )


async def start_processing(
    db: Session,
    *,
    camera_id: int,
    payload: ProcessingStartRequest,
    actor: User,
    settings: Settings,
    runtime: Any,
) -> ProcessingSessionOut:
    cam = _load_camera_full_or_404(db, camera_id)
    assert_can_control_processing(db, cam, actor)

    if not cam.is_enabled:
        raise AppError(409, "CAMERA_DISABLED", "Camera is disabled. Enable it before starting processing.")

    vs = cam.video_source
    sample_fps = float(
        payload.sample_fps
        if payload.sample_fps is not None
        else (vs.sample_fps if vs and vs.sample_fps is not None else settings.DEFAULT_SAMPLE_FPS)
    )
    max_frame_side = int(
        payload.max_frame_side
        if payload.max_frame_side is not None
        else (vs.max_frame_side if vs and vs.max_frame_side is not None else settings.MAX_FRAME_SIDE)
    )
    playback_speed = _normalize_playback_speed(payload.playback_speed, source_mode=cam.source_mode)

    file_path: str | None = None
    protocol: str | None = vs.protocol if vs else None
    url: str | None = None
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None

    rec_start_dt: datetime | None = None
    if cam.source_mode == "RECORDED":
        if payload.recording_started_at is None and not payload.recording_time_unknown:
            raise AppError(
                422,
                "RECORDING_START_REQUIRED",
                "Recorded video requires recording_started_at (with timezone) or recording_time_unknown=true.",
                {
                    "recording_started_at": "Provide recording start time with timezone or mark recording timestamp unknown."
                },
            )
        if payload.recording_started_at is not None and not payload.recording_time_unknown:
            rec_start_dt = datetime.fromisoformat(payload.recording_started_at.replace("Z", "+00:00")).astimezone(
                timezone.utc
            )

        if not (vs and vs.upload_media and vs.upload_media.is_active):
            raise AppError(
                409,
                "NO_MEDIA_UPLOADED",
                "Upload a recorded video file in Camera Management before starting processing.",
            )
        media_full = settings.storage_videos_dir / vs.upload_media.storage_key
        if not media_full.is_file():
            raise AppError(
                409,
                "MEDIA_FILE_MISSING",
                "Recorded video file is missing from storage.",
            )
        file_path = str(media_full)
    elif cam.source_type == "MOBILE" and cam.source_mode == "LIVE":
        gw_info = runtime.gateway.get_session_info(cam.id)
        if gw_info is None or gw_info.get("state") not in {"connected", "reconnecting"}:
            raise AppError(
                409,
                "MOBILE_STREAM_OFFLINE",
                "Mobile live processing requires an active mobile WebRTC stream.",
            )
    elif cam.source_type == "CCTV" and cam.source_mode == "LIVE":
        secret_payload: dict[str, Any] = {}
        if vs and vs.protected_config:
            secret_payload = decrypt_secret_payload(vs.protected_config.ciphertext, settings)
        protocol = (vs.protocol if vs else "RTSP") or "RTSP"
        url = secret_payload.get("url")
        host = secret_payload.get("host")
        port = secret_payload.get("port")
        username = secret_payload.get("username")
        password = secret_payload.get("password")
        if protocol == "RTSP" and not url:
            raise AppError(422, "SOURCE_NOT_CONFIGURED", "RTSP stream URL is not configured for this camera.")
        if protocol == "ONVIF" and not host:
            raise AppError(422, "SOURCE_NOT_CONFIGURED", "ONVIF host is not configured for this camera.")

    session_id = uuid.uuid4().hex
    started_at = utc_now()

    with _write_lock:
        _begin_sqlite_immediate(db)
        # Re-check inside exclusive DB transaction
        cam_fresh = db.scalar(select(Camera).where(Camera.id == camera_id))
        if cam_fresh is None:
            db.rollback()
            raise AppError(404, "CAMERA_NOT_FOUND", "Camera not found.")
        if not cam_fresh.is_enabled:
            db.rollback()
            raise AppError(409, "CAMERA_DISABLED", "Camera is disabled.")

        existing_cam_active = db.scalar(
            select(ProcessingSession).where(
                ProcessingSession.camera_id == camera_id,
                ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
            )
        )
        if existing_cam_active is not None:
            db.rollback()
            raise AppError(
                409,
                "ALREADY_PROCESSING",
                "A processing session is already active for this camera.",
            )

        active_total = db.scalar(
            select(func.count(ProcessingSession.id)).where(
                ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES)
            )
        ) or 0
        if active_total >= settings.MAX_CONCURRENT_PROCESSING:
            db.rollback()
            raise AppError(
                409,
                "PROCESSING_LIMIT_REACHED",
                f"Maximum of {settings.MAX_CONCURRENT_PROCESSING} concurrent processing sessions reached.",
            )

        row = ProcessingSession(
            id=session_id,
            camera_id=cam.id,
            source_type=cam.source_type,
            source_mode=cam.source_mode,
            status="starting",
            sample_fps=sample_fps,
            max_frame_side=max_frame_side,
            playback_speed=playback_speed,
            recording_started_at=rec_start_dt,
            recording_time_unknown=payload.recording_time_unknown if cam.source_mode == "RECORDED" else False,
            started_at=started_at,
            started_by=actor.id,
        )
        db.add(row)
        record_audit_log(
            db,
            user_id=actor.id,
            action="PROCESSING_STARTED",
            entity_type="camera",
            entity_id=cam.camera_code,
            details={
                "session_id": session_id,
                "source_type": cam.source_type,
                "source_mode": cam.source_mode,
                "sample_fps": sample_fps,
                "max_frame_side": max_frame_side,
                "playback_speed": playback_speed,
                "recording_time_unknown": row.recording_time_unknown,
            },
        )
        db.commit()

    try:
        summary = await runtime.stream_manager.start_session(
            camera_id=cam.id,
            camera_code=cam.camera_code,
            source_type=cam.source_type,
            source_mode=cam.source_mode,
            session_id=session_id,
            started_by=actor.id,
            started_at_utc=started_at,
            sample_fps=sample_fps,
            max_frame_side=max_frame_side,
            playback_speed=playback_speed,
            recording_started_at=to_utc_iso(rec_start_dt),
            recording_time_unknown=payload.recording_time_unknown,
            file_path=file_path,
            protocol=protocol,
            url=url,
            host=host,
            port=port,
            username=username,
            password=password,
        )
    except StreamManagerError as exc:
        with _write_lock:
            row_err = db.scalar(select(ProcessingSession).where(ProcessingSession.id == session_id))
            if row_err is not None and row_err.ended_at is None:
                row_err.status = "error"
                row_err.ended_at = utc_now()
                row_err.end_reason = exc.code.lower()
                row_err.error_message = scrub_sensitive_text(
                    exc.message, raw_url=url, username=username, password=password
                )
                db.commit()
        raise AppError(exc.http_status, exc.code, exc.message) from exc
    except Exception as exc:
        safe_msg = scrub_sensitive_text(str(exc), raw_url=url, username=username, password=password)
        with _write_lock:
            row_err = db.scalar(select(ProcessingSession).where(ProcessingSession.id == session_id))
            if row_err is not None and row_err.ended_at is None:
                row_err.status = "error"
                row_err.ended_at = utc_now()
                row_err.end_reason = "start_failed"
                row_err.error_message = safe_msg or "Failed to start processing worker."
                db.commit()
        raise AppError(500, "PROCESSING_START_FAILED", safe_msg or "Failed to start processing.") from exc

    await runtime.status_hub.broadcast_status(
        {
            "type": "processing_state",
            "camera_id": cam.id,
            "camera_code": cam.camera_code,
            "status": cam.status,
            "processing": summary,
        }
    )

    db.refresh(row)
    return serialize_processing_session(row, camera=cam, username=actor.username, live_stats=summary)


async def stop_processing(
    db: Session,
    *,
    camera_id: int,
    actor: User,
    runtime: Any,
    reason: str = "user_stopped",
) -> ProcessingStopResponse:
    cam = _load_camera_full_or_404(db, camera_id)
    assert_can_control_processing(db, cam, actor)

    res = await runtime.stream_manager.stop_session(camera_id, reason=reason)
    stopped_any = res is not None

    with _write_lock:
        active_row = db.scalar(
            select(ProcessingSession)
            .where(
                ProcessingSession.camera_id == camera_id,
                ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
            )
            .order_by(ProcessingSession.started_at.desc())
        )
        if active_row is not None:
            stopped_any = True
            active_row.status = "stopped"
            active_row.ended_at = utc_now()
            active_row.end_reason = reason
            if res is not None:
                active_row.frames_decoded = int(res.get("frames_decoded") or active_row.frames_decoded)
                active_row.frames_sampled = int(res.get("frames_sampled") or active_row.frames_sampled)
                active_row.frames_dropped = int(res.get("frames_dropped") or active_row.frames_dropped)
                active_row.timestamp_anomalies = int(res.get("timestamp_anomalies") or active_row.timestamp_anomalies)
                active_row.reconnect_count = int(res.get("reconnect_count") or active_row.reconnect_count)
            if cam.source_type == "CCTV" and cam.source_mode == "LIVE":
                cam.status = "offline" if cam.is_enabled else "disabled"
                cam.last_test_message = "Live processing stopped" if cam.is_enabled else "Camera disabled"
                cam.updated_at = utc_now()
            record_audit_log(
                db,
                user_id=actor.id,
                action="PROCESSING_STOPPED",
                entity_type="camera",
                entity_id=cam.camera_code,
                details={
                    "session_id": active_row.id,
                    "reason": reason,
                    "frames_decoded": active_row.frames_decoded,
                    "frames_sampled": active_row.frames_sampled,
                    "frames_dropped": active_row.frames_dropped,
                },
            )
            db.commit()

        latest_row = db.scalar(
            select(ProcessingSession)
            .options(joinedload(ProcessingSession.user))
            .where(ProcessingSession.camera_id == camera_id)
            .order_by(ProcessingSession.started_at.desc())
        )

    idle_summary = runtime.stream_manager.get_camera_processing_summary(camera_id)
    await runtime.status_hub.broadcast_status(
        {
            "type": "processing_state",
            "camera_id": cam.id,
            "camera_code": cam.camera_code,
            "status": cam.status,
            "processing": idle_summary,
        }
    )

    return ProcessingStopResponse(
        camera_id=cam.id,
        session_id=latest_row.id if latest_row and stopped_any else None,
        stopped=stopped_any,
        status=latest_row.status if latest_row else "idle",
        message="Processing stopped." if stopped_any else "No active processing session for this camera.",
        session=serialize_processing_session(latest_row, camera=cam) if latest_row else None,
    )


def get_camera_processing_status(
    db: Session,
    *,
    camera_id: int,
    runtime: Any,
) -> dict[str, Any]:
    cam = _load_camera_full_or_404(db, camera_id)
    live = runtime.stream_manager.get_camera_processing_summary(cam.id)
    latest_row = db.scalar(
        select(ProcessingSession)
        .options(joinedload(ProcessingSession.user))
        .where(ProcessingSession.camera_id == cam.id)
        .order_by(ProcessingSession.started_at.desc())
    )
    return {
        "camera_id": cam.id,
        "camera_code": cam.camera_code,
        "camera_name": cam.name,
        "source_type": cam.source_type,
        "source_mode": cam.source_mode,
        "is_enabled": cam.is_enabled,
        "camera_status": cam.status,
        "processing": live,
        "latest_session": serialize_processing_session(
            latest_row,
            camera=cam,
            live_stats=live if live.get("session_id") == (latest_row.id if latest_row else None) else None,
        ).model_dump()
        if latest_row
        else None,
    }


def get_all_processing_status(
    db: Session,
    *,
    settings: Settings,
    runtime: Any,
) -> dict[str, Any]:
    cams = list(db.scalars(select(Camera).order_by(Camera.id.asc())).all())
    items = []
    for cam in cams:
        live = runtime.stream_manager.get_camera_processing_summary(cam.id)
        latest_row = db.scalar(
            select(ProcessingSession)
            .options(joinedload(ProcessingSession.user))
            .where(ProcessingSession.camera_id == cam.id)
            .order_by(ProcessingSession.started_at.desc())
        )
        items.append(
            {
                "camera_id": cam.id,
                "camera_code": cam.camera_code,
                "camera_name": cam.name,
                "source_type": cam.source_type,
                "source_mode": cam.source_mode,
                "is_enabled": cam.is_enabled,
                "camera_status": cam.status,
                "processing": live,
                "latest_session": serialize_processing_session(
                    latest_row,
                    camera=cam,
                    live_stats=live if live.get("session_id") == (latest_row.id if latest_row else None) else None,
                ).model_dump()
                if latest_row
                else None,
            }
        )
    return {
        "active_count": runtime.stream_manager.active_count(),
        "max_concurrent": settings.MAX_CONCURRENT_PROCESSING,
        "cameras": items,
    }


def get_processing_session(
    db: Session,
    *,
    session_id: str,
    runtime: Any,
) -> ProcessingSessionOut:
    row = db.scalar(
        select(ProcessingSession)
        .options(joinedload(ProcessingSession.camera), joinedload(ProcessingSession.user))
        .where(ProcessingSession.id == session_id)
    )
    if row is None:
        raise AppError(404, "SESSION_NOT_FOUND", "Processing session not found.")
    live = runtime.stream_manager.get_camera_processing_summary(row.camera_id)
    matched_live = live if (live and live.get("session_id") == row.id) else None
    return serialize_processing_session(row, live_stats=matched_live)


def update_camera_processing_settings(
    db: Session,
    *,
    camera_id: int,
    payload: CameraProcessingSettingsUpdate,
    actor: User,
    runtime: Any,
) -> Any:
    from app.services import camera_service

    with _write_lock:
        _begin_sqlite_immediate(db)
        cam = _load_camera_full_or_404(db, camera_id)
        active_db = db.scalar(
            select(ProcessingSession).where(
                ProcessingSession.camera_id == camera_id,
                ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
            )
        )
        if active_db is not None or runtime.stream_manager.get_session_owner(camera_id) is not None:
            db.rollback()
            raise AppError(
                409,
                "PROCESSING_ACTIVE",
                "Stop active processing on this camera before modifying sampling settings.",
            )

        vs = cam.video_source
        if vs is None:
            db.rollback()
            raise AppError(422, "SOURCE_NOT_CONFIGURED", "Camera video source is not initialized.")

        if "sample_fps" in payload.model_fields_set:
            vs.sample_fps = payload.sample_fps
        if "max_frame_side" in payload.model_fields_set:
            vs.max_frame_side = payload.max_frame_side
        cam.updated_at = utc_now()

        record_audit_log(
            db,
            user_id=actor.id,
            action="CAMERA_PROCESSING_SETTINGS_UPDATED",
            entity_type="camera",
            entity_id=cam.camera_code,
            details={"sample_fps": vs.sample_fps, "max_frame_side": vs.max_frame_side},
        )
        db.commit()

    return camera_service.get_camera(
        db,
        camera_id,
        current_user=actor,
        gateway=runtime.gateway,
        stream_manager=runtime.stream_manager,
    )


def list_processing_sessions(
    db: Session,
    *,
    camera_id: int | None = None,
    status: str | None = None,
    active_only: bool = False,
    limit: int = 50,
    runtime: Any = None,
) -> list[ProcessingSessionOut]:
    stmt = (
        select(ProcessingSession)
        .options(joinedload(ProcessingSession.camera), joinedload(ProcessingSession.user))
        .order_by(ProcessingSession.started_at.desc())
        .limit(max(1, min(200, limit)))
    )
    if camera_id is not None:
        stmt = stmt.where(ProcessingSession.camera_id == camera_id)
    if active_only:
        stmt = stmt.where(ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES))
    elif status:
        stmt = stmt.where(ProcessingSession.status == status)

    rows = list(db.scalars(stmt).unique().all())
    out: list[ProcessingSessionOut] = []
    for row in rows:
        live = (
            runtime.stream_manager.get_camera_processing_summary(row.camera_id)
            if runtime is not None
            else None
        )
        matched_live = live if (live and live.get("session_id") == row.id) else None
        out.append(serialize_processing_session(row, live_stats=matched_live))
    return out


def persist_ingest_event_sync(session_factory: sessionmaker[Session], event: IngestStatusEvent) -> None:
    """Persist StreamManager lifecycle transitions & final counts safely outside the asyncio loop."""
    with _write_lock:
        with session_factory() as db:
            row = db.scalar(select(ProcessingSession).where(ProcessingSession.id == event.session_id))
            cam = db.scalar(select(Camera).where(Camera.id == event.camera_id))
            if row is None:
                return

            now = utc_now()
            row.frames_decoded = max(row.frames_decoded, int(event.frames_decoded))
            row.frames_sampled = max(row.frames_sampled, int(event.frames_sampled))
            row.frames_dropped = max(row.frames_dropped, int(event.frames_dropped))
            row.timestamp_anomalies = max(row.timestamp_anomalies, int(event.timestamp_anomalies))
            row.reconnect_count = max(row.reconnect_count, int(event.reconnect_count))

            if cam is not None and cam.source_type == "CCTV" and cam.source_mode == "LIVE" and event.camera_status:
                if not cam.is_enabled:
                    cam.status = "disabled"
                else:
                    cam.status = event.camera_status
                    if event.camera_status == "online":
                        cam.last_tested_at = now
                        cam.last_test_message = "Live RTSP stream active"
                    elif event.camera_status == "reconnecting":
                        cam.last_test_message = scrub_sensitive_text(event.error_message) or "Reconnecting..."
                    elif event.camera_status == "offline":
                        cam.last_test_message = scrub_sensitive_text(event.error_message) or "RTSP stream offline"
                cam.updated_at = now

            if event.event == "status":
                if row.ended_at is None:
                    row.status = event.status
                    if event.error_message:
                        row.error_message = scrub_sensitive_text(event.error_message)
                    elif event.status == "running":
                        row.error_message = None
                db.commit()
                return

            if event.event == "stats":
                db.commit()
                return

            if event.event in {"completed", "stopped", "error"} and row.ended_at is None:
                row.status = event.status
                row.ended_at = now
                row.end_reason = event.reason
                if event.error_message:
                    row.error_message = scrub_sensitive_text(event.error_message)
                if cam is not None and cam.source_type == "CCTV" and cam.source_mode == "LIVE":
                    if not cam.is_enabled:
                        cam.status = "disabled"
                    elif event.event == "error":
                        cam.status = event.camera_status or "offline"
                        cam.last_test_message = row.error_message or "RTSP stream unreachable"
                    elif event.event == "stopped":
                        cam.status = "offline"
                        cam.last_test_message = f"Live ingestion stopped ({event.reason or 'stopped'})"
                    cam.updated_at = now

                action_map = {
                    "completed": "PROCESSING_COMPLETED",
                    "stopped": "PROCESSING_STOPPED",
                    "error": "PROCESSING_FAILED",
                }
                record_audit_log(
                    db,
                    user_id=row.started_by,
                    action=action_map[event.event],
                    entity_type="camera",
                    entity_id=cam.camera_code if cam else str(event.camera_id),
                    details={
                        "session_id": row.id,
                        "reason": event.reason,
                        "frames_decoded": row.frames_decoded,
                        "frames_sampled": row.frames_sampled,
                        "frames_dropped": row.frames_dropped,
                        "timestamp_anomalies": row.timestamp_anomalies,
                        "error_message": row.error_message,
                    },
                )
                db.commit()


def reconcile_stale_processing_sync(db: Session, *, reason: str = "server_restart") -> int:
    """Mark any stale starting/running/stopping processing sessions closed on startup/shutdown."""
    now = utc_now()
    with _write_lock:
        stale = list(
            db.scalars(
                select(ProcessingSession).where(
                    ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES)
                )
            ).all()
        )
        for row in stale:
            row.status = "stopped"
            row.ended_at = now
            row.end_reason = reason

        if stale:
            record_audit_log(
                db,
                user_id=None,
                action="PROCESSING_SESSIONS_RECONCILED",
                entity_type="system",
                entity_id="stream_manager",
                details={"reason": reason, "closed_sessions": len(stale)},
            )
            db.commit()
        return len(stale)


def find_processing_revocations_sync(
    session_factory: sessionmaker[Session],
    active_sessions: list[tuple[int, str, int]],
) -> list[tuple[int, str, str]]:
    """Return list of (camera_id, session_id, reason) whose user/camera/assignment is no longer valid."""
    if not active_sessions:
        return []
    revocations: list[tuple[int, str, str]] = []
    with session_factory() as db:
        for cam_id, session_id, user_id in active_sessions:
            cam = db.scalar(select(Camera).where(Camera.id == cam_id))
            if cam is None:
                revocations.append((cam_id, session_id, "camera_deleted"))
                continue
            if not cam.is_enabled:
                revocations.append((cam_id, session_id, "camera_disabled"))
                continue
            usr = db.scalar(select(User).where(User.id == user_id))
            if usr is None or not usr.is_active:
                revocations.append((cam_id, session_id, "user_deactivated"))
                continue
            if usr.role != "admin" and cam.source_type == "MOBILE":
                assigned = db.scalar(
                    select(CameraAssignment).where(
                        CameraAssignment.camera_id == cam_id,
                        CameraAssignment.user_id == user_id,
                    )
                )
                if assigned is None:
                    revocations.append((cam_id, session_id, "assignment_revoked"))
                    continue
    return revocations
