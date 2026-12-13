from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import threading
import uuid
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload, sessionmaker

from ai_engine.worker import FaceEngineError
from app.config import Settings
from app.database.backend import (
    begin_write as immediate_transaction,
    write_with_retry as run_with_sqlite_retry,
)
from app.database.base import to_utc_iso, utc_now
from app.errors import AppError
from app.models.camera import Camera, MediaObject, VideoSource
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
from app.services.analysis.scheduler import _idle_analysis_summary
from app.services.analysis.settings_store import resolve_match_profile_spec
from app.services.audit_service import record_audit_log
from app.services.secrets_service import decrypt_secret_payload
from app.services.timezone_utils import validate_timezone_name
from app.storage import InvalidStorageKeyError, build_media_store
from camera_engine.frame_processor import scrub_sensitive_text
from camera_engine.mobile.gateway import check_webrtc_available
from camera_engine.stream_manager import IngestStatusEvent, StreamManagerError

logger = logging.getLogger(__name__)

ACTIVE_PROCESSING_STATUSES = ("starting", "running", "reconnecting", "waiting_for_source", "stopping")

_write_lock = threading.Lock()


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
        .where(Camera.id == camera_id, Camera.deleted_at.is_(None))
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


def _persisted_analysis_from_row(row: ProcessingSession, *, coverage_warn: float = 0.5) -> dict[str, Any]:
    if not row.analysis_enabled:
        return _idle_analysis_summary(coverage_warn=coverage_warn)
    ratio = round(row.frames_analyzed / row.frames_sampled, 4) if row.frames_sampled > 0 else 0.0
    dropped_before = int(getattr(row, "frames_dropped_before_analysis", 0) or 0)
    return {
        "enabled": True,
        "state": row.analysis_state or "off",
        "counters": {
            "frames_sampled": row.frames_sampled,
            "frames_analyzed": row.frames_analyzed,
            "frames_dropped_before_analysis": dropped_before,
            "frames_skipped_busy": row.frames_skipped_busy,
            "faces_detected": row.faces_detected,
            "faces_evaluated": row.faces_evaluated,
            "faces_low_quality": row.faces_low_quality,
            "faces_skipped_cap": row.faces_skipped_cap,
            "no_match": row.no_match_count,
            "candidates_created": row.candidates_created,
            "engine_errors": row.engine_errors,
            "tracks_created": int(getattr(row, "tracks_created", 0) or 0),
            "tracks_with_events": int(getattr(row, "tracks_with_events", 0) or 0),
            "tracker_resets": int(getattr(row, "tracker_resets", 0) or 0),
        },
        "tracking": {
            "enabled": True,
            "tracks_created": int(getattr(row, "tracks_created", 0) or 0),
            "tracks_with_events": int(getattr(row, "tracks_with_events", 0) or 0),
            "tracker_resets": int(getattr(row, "tracker_resets", 0) or 0),
            "active_tracks": 0,
        },
        "coverage": {
            "analyzed": row.frames_analyzed,
            "sampled": row.frames_sampled,
            "ratio": ratio,
            "rolling_60s_analyzed": row.frames_analyzed,
            "rolling_60s_sampled": row.frames_sampled,
            "rolling_60s_ratio": ratio,
            "warn_threshold": round(float(coverage_warn), 4),
            "low_coverage_warning": False,
        },
        "latencies": {
            "engine_p50_ms": None,
            "engine_p95_ms": None,
            "end_to_end_p50_ms": None,
            "end_to_end_p95_ms": None,
        },
        "analysis_fps": 0.0,
        "gallery_size": 0,
        "gallery_excluded_incompatible": 0,
        "gallery_excluded_inactive": 0,
        "last_error": row.analysis_last_error,
    }


def _apply_analysis_summary_to_row(row: ProcessingSession, analysis_summary: dict[str, Any] | None) -> None:
    if not analysis_summary or not row.analysis_enabled:
        return
    counters = analysis_summary.get("counters") or {}
    row.frames_sampled = max(row.frames_sampled, int(counters.get("frames_sampled") or 0))
    row.frames_analyzed = max(row.frames_analyzed, int(counters.get("frames_analyzed") or 0))
    if hasattr(row, "frames_dropped_before_analysis"):
        row.frames_dropped_before_analysis = max(
            int(getattr(row, "frames_dropped_before_analysis", 0) or 0),
            int(counters.get("frames_dropped_before_analysis") or 0),
        )
    row.frames_skipped_busy = max(row.frames_skipped_busy, int(counters.get("frames_skipped_busy") or 0))
    row.faces_detected = max(row.faces_detected, int(counters.get("faces_detected") or 0))
    row.faces_evaluated = max(row.faces_evaluated, int(counters.get("faces_evaluated") or 0))
    row.faces_low_quality = max(row.faces_low_quality, int(counters.get("faces_low_quality") or 0))
    row.faces_skipped_cap = max(row.faces_skipped_cap, int(counters.get("faces_skipped_cap") or 0))
    row.no_match_count = max(row.no_match_count, int(counters.get("no_match") or 0))
    row.candidates_created = max(row.candidates_created, int(counters.get("candidates_created") or 0))
    row.engine_errors = max(row.engine_errors, int(counters.get("engine_errors") or 0))
    if hasattr(row, "tracks_created"):
        row.tracks_created = max(
            int(getattr(row, "tracks_created", 0) or 0),
            int(counters.get("tracks_created") or 0),
        )
    if hasattr(row, "tracks_with_events"):
        row.tracks_with_events = max(
            int(getattr(row, "tracks_with_events", 0) or 0),
            int(counters.get("tracks_with_events") or 0),
        )
    if hasattr(row, "tracker_resets"):
        row.tracker_resets = max(
            int(getattr(row, "tracker_resets", 0) or 0),
            int(counters.get("tracker_resets") or 0),
        )
    if analysis_summary.get("state"):
        row.analysis_state = str(analysis_summary["state"])
    row.analysis_last_error = analysis_summary.get("last_error")


def serialize_processing_session(
    row: ProcessingSession,
    *,
    camera: Camera | None = None,
    username: str | None = None,
    live_stats: dict[str, Any] | None = None,
    analysis_summary: dict[str, Any] | None = None,
) -> ProcessingSessionOut:
    cam = camera or row.camera
    usr_name = username or (row.user.username if row.user else None)
    summary_obj = ProcessingSummaryOut(**live_stats) if live_stats else None
    eff_analysis = analysis_summary if analysis_summary is not None else _persisted_analysis_from_row(row)
    return ProcessingSessionOut(
        id=row.id,
        camera_id=row.camera_id,
        camera_code=cam.camera_code if cam else None,
        camera_name=cam.name if cam else None,
        source_type=row.source_type,
        source_mode=row.source_mode,
        session_mode=str(getattr(row, "session_mode", None) or ("live_paced" if row.source_mode == "LIVE" else "batch")),
        status=row.status,
        sample_fps=row.sample_fps,
        max_frame_side=row.max_frame_side,
        playback_speed=row.playback_speed,
        recording_started_at=to_utc_iso(row.recording_started_at),
        recording_time_unknown=row.recording_time_unknown,
        upload_media_id=row.upload_media_id,
        match_profile=getattr(row, "match_profile", None),
        ocr_enabled=bool(getattr(row, "ocr_enabled", False)),
        ocr_verdict=getattr(row, "ocr_verdict", None),
        ocr_roi_json=getattr(row, "ocr_roi_json", None),
        ocr_date_format=getattr(row, "ocr_date_format", None),
        ocr_timezone=getattr(row, "ocr_timezone", None),
        frames_decoded=int(live_stats.get("frames_decoded", row.frames_decoded) or 0) if live_stats else row.frames_decoded,
        frames_sampled=int(live_stats.get("frames_sampled", row.frames_sampled) or 0) if live_stats else row.frames_sampled,
        frames_dropped=int(live_stats.get("frames_dropped", row.frames_dropped) or 0) if live_stats else row.frames_dropped,
        timestamp_anomalies=int(live_stats.get("timestamp_anomalies", row.timestamp_anomalies) or 0) if live_stats else row.timestamp_anomalies,
        reconnect_count=int(live_stats.get("reconnect_count", row.reconnect_count) or 0) if live_stats else row.reconnect_count,
        started_at=to_utc_iso(row.started_at) or "",
        ended_at=to_utc_iso(row.ended_at),
        end_reason=row.end_reason,
        error_message=row.error_message,
        started_by=row.started_by,
        started_by_username=usr_name,
        analysis_enabled=bool(row.analysis_enabled),
        analysis_state=str(eff_analysis.get("state") or row.analysis_state or "off"),
        analysis=eff_analysis,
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
    allow_waiting_for_mobile: bool = False,
) -> ProcessingSessionOut:
    cam = _load_camera_full_or_404(db, camera_id)
    assert_can_control_processing(db, cam, actor)

    if not cam.is_enabled:
        raise AppError(409, "CAMERA_DISABLED", "Camera is disabled. Enable it before starting processing.")

    from app.services import authorization_service

    authorization_service.check_facility_authorization_for_camera(
        db,
        camera_id=cam.id,
        actor=actor,
        settings=settings,
        gate_name="processing_start",
    )

    vs = cam.video_source
    eff_source_mode = "RECORDED" if payload.upload_media_id is not None else cam.source_mode
    eff_session_mode = (
        "live_paced"
        if (eff_source_mode == "LIVE" or payload.session_mode == "live_paced")
        else "batch"
    )
    if payload.match_profile is not None and resolve_match_profile_spec(payload.match_profile) is None:
        raise AppError(422, "VALIDATION_ERROR", "Unsupported match_profile.", {"match_profile": "Choose strict, balanced, or cctv_relaxed."})

    ocr_tz_clean = "UTC"
    if payload.ocr_enabled:
        ocr_tz_clean, _ = validate_timezone_name(payload.ocr_timezone, default_tz=settings.REPORT_DEFAULT_TZ)

    sample_fps = float(
        payload.sample_fps
        if payload.sample_fps is not None
        else (vs.sample_fps if vs and vs.sample_fps is not None else settings.DEFAULT_SAMPLE_FPS)
    )
    cfg_max_side = int(settings.MAX_FRAME_SIDE)
    if getattr(runtime, "settings_manager", None) is not None:
        try:
            cfg_max_side = max(cfg_max_side, int(runtime.settings_manager.current().max_frame_side))
        except Exception:
            cfg_max_side = int(settings.MAX_FRAME_SIDE)
    max_frame_side = int(
        payload.max_frame_side
        if payload.max_frame_side is not None
        else (vs.max_frame_side if vs and vs.max_frame_side is not None else cfg_max_side)
    )
    playback_speed = (
        1.0
        if (eff_source_mode == "RECORDED" and eff_session_mode == "live_paced")
        else _normalize_playback_speed(payload.playback_speed, source_mode=eff_source_mode)
    )

    file_path: str | None = None
    protocol: str | None = vs.protocol if vs else None
    url: str | None = None
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None
    bound_media_obj: MediaObject | None = None

    rec_start_dt: datetime | None = None
    if eff_source_mode == "RECORDED":
        if payload.upload_media_id is not None:
            bound_media_obj = db.get(MediaObject, int(payload.upload_media_id))
        elif vs and vs.upload_media:
            bound_media_obj = vs.upload_media

        if payload.recording_started_at is None and not payload.recording_time_unknown and not payload.ocr_enabled:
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
            if rec_start_dt < datetime(1990, 1, 1, tzinfo=timezone.utc):
                raise AppError(
                    422,
                    "RECORDING_TIME_OUT_OF_RANGE",
                    "Recording start timestamp cannot be before 1990-01-01T00:00:00Z.",
                    {"recording_started_at": "Recording start timestamp cannot be before 1990-01-01T00:00:00Z."},
                )
            max_future_dt = utc_now() + timedelta(minutes=int(settings.RECORDING_START_MAX_FUTURE_MINUTES))
            if rec_start_dt > max_future_dt:
                raise AppError(
                    422,
                    "RECORDING_TIME_FUTURE",
                    f"Recording start timestamp cannot be more than {settings.RECORDING_START_MAX_FUTURE_MINUTES} minutes in the future.",
                    {
                        "recording_started_at": f"Recording start timestamp cannot be more than {settings.RECORDING_START_MAX_FUTURE_MINUTES} minutes in the future."
                    },
                )

        if bound_media_obj is None or not bound_media_obj.is_active:
            raise AppError(
                409,
                "NO_MEDIA_UPLOADED",
                "Upload a recorded video file before starting processing.",
            )
        store = build_media_store(settings)
        storage_key = bound_media_obj.storage_key
        try:
            media_exists = store.exists("video", storage_key)
            media_full = store.resolve_path("video", storage_key) if media_exists else None
        except InvalidStorageKeyError:
            media_exists = False
            media_full = None
        if not media_exists or media_full is None:
            raise AppError(
                409,
                "VIDEO_FILE_MISSING",
                "Recorded video file is missing from storage.",
            )
        file_path = str(media_full)
    elif cam.source_type == "MOBILE" and eff_source_mode == "LIVE":
        webrtc_ok, webrtc_err = check_webrtc_available()
        if not webrtc_ok:
            raise AppError(
                503,
                "WEBRTC_UNAVAILABLE",
                f"Mobile WebRTC streaming is unavailable on this server ({webrtc_err}).",
            )
        gw_info = runtime.gateway.get_session_info(cam.id)
        if not allow_waiting_for_mobile and (
            gw_info is None or gw_info.get("state") not in {"connected", "reconnecting"}
        ):
            raise AppError(
                409,
                "MOBILE_STREAM_OFFLINE",
                "Mobile live processing requires an active mobile WebRTC stream.",
            )
    elif cam.source_type == "CCTV" and eff_source_mode == "LIVE":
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

    analysis_enabled = (
        bool(settings.ANALYSIS_ENABLED_DEFAULT)
        if payload.analysis_enabled is None
        else bool(payload.analysis_enabled)
    )
    initial_analysis_state = "off"
    gallery_metrics: dict[str, Any] = {}
    if analysis_enabled:
        try:
            engine_meta = await asyncio.to_thread(runtime.face_engine.warmup)
        except FaceEngineError as exc:
            raise AppError(
                503,
                "ANALYSIS_UNAVAILABLE",
                f"Face analysis cannot start because the inference engine is unavailable: {exc.message}. "
                "Verify FACE_MODEL_DIR or start processing with analysis_enabled=false.",
            ) from exc

        if getattr(runtime, "settings_manager", None) is not None:
            runtime.settings_manager.ensure_loaded(runtime.session_factory)
        if getattr(runtime, "gallery_cache", None) is not None:
            gallery_snap = await asyncio.to_thread(
                runtime.gallery_cache.get_snapshot,
                runtime.session_factory,
                engine_meta=engine_meta,
                force=True,
            )
            initial_analysis_state = "idle_no_enrolled_faces" if gallery_snap.size == 0 else "running"
            gallery_metrics = {
                "gallery_size": gallery_snap.size,
                "gallery_excluded_incompatible": gallery_snap.excluded_incompatible,
                "gallery_excluded_inactive": gallery_snap.excluded_inactive,
            }
        else:
            initial_analysis_state = "running"

    session_id = uuid.uuid4().hex
    started_at = utc_now()

    with _write_lock, immediate_transaction(db, auto_commit=False):
        # Re-check inside exclusive DB transaction
        cam_fresh = db.scalar(select(Camera).where(Camera.id == camera_id))
        if cam_fresh is None:
            db.rollback()
            raise AppError(404, "CAMERA_NOT_FOUND", "Camera not found.")
        if not cam_fresh.is_enabled:
            db.rollback()
            raise AppError(409, "CAMERA_DISABLED", "Camera is disabled.")

        bound_media_id = int(bound_media_obj.id) if bound_media_obj is not None else None
        is_live_class = eff_source_mode == "LIVE" or eff_session_mode == "live_paced"

        if eff_source_mode == "LIVE":
            existing_cam_active = db.scalar(
                select(ProcessingSession).where(
                    ProcessingSession.camera_id == camera_id,
                    ProcessingSession.source_mode == "LIVE",
                    ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
                )
            )
        elif bound_media_id is not None:
            existing_cam_active = db.scalar(
                select(ProcessingSession).where(
                    ProcessingSession.camera_id == camera_id,
                    ProcessingSession.upload_media_id == bound_media_id,
                    ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
                )
            )
        else:
            existing_cam_active = db.scalar(
                select(ProcessingSession).where(
                    ProcessingSession.camera_id == camera_id,
                    ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
                )
            )
        if existing_cam_active is not None:
            auto_map = getattr(runtime, "auto_started_mobile_sessions", None)
            if (
                cam.source_type == "MOBILE"
                and eff_source_mode == "LIVE"
                and isinstance(auto_map, dict)
                and auto_map.get(cam.id) == existing_cam_active.id
            ):
                auto_map.pop(cam.id, None)
                existing_id = existing_cam_active.id
                live_summary = (
                    runtime.stream_manager.get_session_processing_summary(existing_id)
                    if getattr(runtime, "stream_manager", None) is not None
                    else None
                )
                live_analysis = (
                    runtime.analysis_scheduler.get_session_analysis_summary(existing_id)
                    if getattr(runtime, "analysis_scheduler", None) is not None
                    else None
                )
                starter_name = (
                    db.scalar(select(User.username).where(User.id == existing_cam_active.started_by))
                    if existing_cam_active.started_by is not None
                    else None
                )
                if db.in_transaction():
                    db.commit()
                return serialize_processing_session(
                    existing_cam_active,
                    camera=cam,
                    username=starter_name or actor.username,
                    live_stats=live_summary,
                    analysis_summary=live_analysis,
                )
            db.rollback()
            raise AppError(
                409,
                "ALREADY_PROCESSING",
                "A processing session is already active for this camera/video.",
            )

        active_live_panel = db.scalar(
            select(func.count(ProcessingSession.id)).where(
                ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
                or_(ProcessingSession.source_mode == "LIVE", ProcessingSession.session_mode == "live_paced"),
            )
        ) or 0
        active_batch = db.scalar(
            select(func.count(ProcessingSession.id)).where(
                ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
                ProcessingSession.source_mode == "RECORDED",
                ProcessingSession.session_mode != "live_paced",
            )
        ) or 0
        active_total = active_live_panel + active_batch
        if is_live_class and active_live_panel >= settings.MAX_LIVE_PANEL_SESSIONS:
            db.rollback()
            raise AppError(
                409,
                "PANEL_LIMIT_REACHED",
                f"Maximum of {settings.MAX_LIVE_PANEL_SESSIONS} concurrent live panel sessions reached.",
            )
        if not is_live_class and active_batch >= settings.MAX_BATCH_VIDEO_SESSIONS:
            db.rollback()
            raise AppError(
                409,
                "BATCH_LIMIT_REACHED",
                f"Maximum of {settings.MAX_BATCH_VIDEO_SESSIONS} concurrent batch video sessions reached.",
            )
        if active_total >= settings.MAX_CONCURRENT_PROCESSING:
            db.rollback()
            raise AppError(
                409,
                "PROCESSING_LIMIT_REACHED",
                f"Maximum of {settings.MAX_CONCURRENT_PROCESSING} concurrent processing sessions reached.",
            )

        initial_session_status = (
            "waiting_for_source"
            if (
                cam.source_type == "MOBILE"
                and eff_source_mode == "LIVE"
                and allow_waiting_for_mobile
                and (gw_info is None or gw_info.get("state") not in {"connected", "reconnecting"})
            )
            else "starting"
        )
        eff_rec_unknown = (
            bool(payload.recording_time_unknown)
            if (eff_source_mode == "RECORDED" and not payload.ocr_enabled)
            else (rec_start_dt is None and eff_source_mode == "RECORDED")
        )
        row = ProcessingSession(
            id=session_id,
            camera_id=cam.id,
            source_type=cam.source_type,
            source_mode=eff_source_mode,
            session_mode=eff_session_mode,
            status=initial_session_status,
            sample_fps=sample_fps,
            max_frame_side=max_frame_side,
            playback_speed=playback_speed,
            recording_started_at=rec_start_dt,
            recording_time_unknown=eff_rec_unknown,
            upload_media_id=bound_media_id if eff_source_mode == "RECORDED" else None,
            match_profile=payload.match_profile,
            ocr_enabled=bool(payload.ocr_enabled),
            ocr_roi_json=payload.ocr_roi_json,
            ocr_date_format=payload.ocr_date_format if payload.ocr_enabled else None,
            ocr_timezone=ocr_tz_clean if payload.ocr_enabled else None,
            ocr_verdict=payload.ocr_verdict if payload.ocr_enabled else None,
            ocr_fit_json=payload.ocr_fit_json if payload.ocr_enabled else None,
            started_at=started_at,
            started_by=actor.id,
            analysis_enabled=analysis_enabled,
            analysis_state=initial_analysis_state,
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
                "source_mode": eff_source_mode,
                "session_mode": eff_session_mode,
                "sample_fps": sample_fps,
                "max_frame_side": max_frame_side,
                "playback_speed": playback_speed,
                "recording_time_unknown": row.recording_time_unknown,
                "analysis_enabled": analysis_enabled,
                "match_profile": payload.match_profile,
                "ocr_enabled": bool(payload.ocr_enabled),
            },
        )
        if analysis_enabled:
            record_audit_log(
                db,
                user_id=actor.id,
                action="analysis_started",
                entity_type="processing_session",
                entity_id=session_id,
                details={
                    "camera_id": cam.id,
                    "camera_code": cam.camera_code,
                    "initial_state": initial_analysis_state,
                    **gallery_metrics,
                },
            )
        db.commit()

    ocr_base_dt: datetime | None = None
    if payload.ocr_enabled and isinstance(payload.ocr_fit_json, dict) and payload.ocr_fit_json.get("base_utc"):
        try:
            ocr_base_dt = datetime.fromisoformat(
                str(payload.ocr_fit_json["base_utc"]).replace("Z", "+00:00")
            ).astimezone(timezone.utc)
        except ValueError:
            ocr_base_dt = None

    if analysis_enabled and getattr(runtime, "analysis_scheduler", None) is not None:
        runtime.analysis_scheduler.register_session(
            session_id=session_id,
            camera_id=cam.id,
            camera_code=cam.camera_code,
            source_mode=eff_source_mode,
            initial_state=initial_analysis_state,
            session_mode=eff_session_mode,
            match_profile=payload.match_profile,
            ocr_enabled=bool(payload.ocr_enabled),
            ocr_roi_norm=payload.ocr_roi_json,
            ocr_date_format=payload.ocr_date_format,
            ocr_timezone=ocr_tz_clean,
            ocr_verdict=payload.ocr_verdict,
            ocr_base_utc=ocr_base_dt,
            clock_offset_seconds=int(getattr(cam, "clock_offset_seconds", 0) or 0),
        )

    try:
        summary = await runtime.stream_manager.start_session(
            camera_id=cam.id,
            camera_code=cam.camera_code,
            source_type=cam.source_type,
            source_mode=eff_source_mode,
            session_id=session_id,
            started_by=actor.id,
            started_at_utc=started_at,
            sample_fps=sample_fps,
            max_frame_side=max_frame_side,
            playback_speed=playback_speed,
            recording_started_at=to_utc_iso(rec_start_dt),
            recording_time_unknown=eff_rec_unknown,
            file_path=file_path,
            protocol=protocol,
            url=url,
            host=host,
            port=port,
            username=username,
            password=password,
            allow_waiting_for_mobile=allow_waiting_for_mobile,
            session_mode=eff_session_mode,
            upload_media_id=bound_media_id,
        )
    except StreamManagerError as exc:
        if analysis_enabled and getattr(runtime, "analysis_scheduler", None) is not None:
            runtime.analysis_scheduler.finalize_session_summary(session_id, cam.id)
        with _write_lock:
            def _mark_failed(session: Session) -> None:
                row_err = session.scalar(select(ProcessingSession).where(ProcessingSession.id == session_id))
                if row_err is not None and row_err.ended_at is None:
                    row_err.status = "failed"
                    row_err.ended_at = utc_now()
                    row_err.end_reason = exc.code.lower()
                    row_err.error_message = scrub_sensitive_text(
                        exc.message, raw_url=url, username=username, password=password
                    )
                session.flush()

            run_with_sqlite_retry(db, _mark_failed, immediate=True)
        raise AppError(exc.http_status, exc.code, exc.message) from exc
    except Exception as exc:
        if analysis_enabled and getattr(runtime, "analysis_scheduler", None) is not None:
            runtime.analysis_scheduler.finalize_session_summary(session_id, cam.id)
        safe_msg = scrub_sensitive_text(str(exc), raw_url=url, username=username, password=password)
        with _write_lock:
            def _mark_err(session: Session) -> None:
                row_err = session.scalar(select(ProcessingSession).where(ProcessingSession.id == session_id))
                if row_err is not None and row_err.ended_at is None:
                    row_err.status = "failed"
                    row_err.ended_at = utc_now()
                    row_err.end_reason = "start_failed"
                    row_err.error_message = safe_msg or "Failed to start processing worker."
                session.flush()

            run_with_sqlite_retry(db, _mark_err, immediate=True)
        raise AppError(500, "PROCESSING_START_FAILED", safe_msg or "Failed to start processing.") from exc

    analysis_summary = (
        runtime.analysis_scheduler.get_session_analysis_summary(session_id)
        if analysis_enabled and getattr(runtime, "analysis_scheduler", None) is not None
        else _idle_analysis_summary()
    )
    proc_payload = {**summary, "analysis": analysis_summary}
    if summary.get("state") == "waiting_for_source" and cam.status == "connecting":
        # Avoid queueing a pre-online "connecting" processing_state ahead of WebRTC "online".
        await runtime.frame_hub.broadcast_status(
            cam.id,
            {
                "type": "processing_status",
                "event": "waiting_for_source",
                "camera_id": cam.id,
                "processing": proc_payload,
                "analysis": analysis_summary,
            },
        )
    else:
        await runtime.status_hub.broadcast_status(
            {
                "type": "processing_state",
                "camera_id": cam.id,
                "camera_code": cam.camera_code,
                "status": cam.status,
                "processing": proc_payload,
                "analysis": analysis_summary,
            }
        )

    if db.in_transaction():
        db.commit()
    db.expire_all()
    fresh_row = db.get(ProcessingSession, session_id) or row
    fresh_cam = db.get(Camera, cam.id) or cam
    return serialize_processing_session(
        fresh_row,
        camera=fresh_cam,
        username=actor.username,
        live_stats=summary,
        analysis_summary=analysis_summary,
    )


async def stop_processing_by_session_id(
    db: Session,
    *,
    session_id: str,
    actor: User,
    scope: Any,
    runtime: Any,
    reason: str = "user_stopped",
) -> ProcessingStopResponse:
    sess_row = db.get(ProcessingSession, session_id)
    if sess_row is None or (scope is not None and not scope.allows(sess_row.camera_id)):
        raise AppError(404, "SESSION_NOT_FOUND", "Processing session not found.")
    return await stop_processing(
        db,
        camera_id=int(sess_row.camera_id),
        actor=actor,
        runtime=runtime,
        reason=reason,
        session_id=session_id,
    )


async def stop_processing(
    db: Session,
    *,
    camera_id: int,
    actor: User,
    runtime: Any,
    reason: str = "user_stopped",
    session_id: str | None = None,
) -> ProcessingStopResponse:
    cam = _load_camera_full_or_404(db, camera_id)
    assert_can_control_processing(db, cam, actor)
    actor_id = actor.id
    cam_id = cam.id
    cam_code = cam.camera_code
    # Close read-only DEFERRED snapshot BEFORE stream_manager.stop_session writes on worker session
    if db.in_transaction():
        db.commit()

    if session_id is not None:
        res = await runtime.stream_manager.stop_session(cam_id, session_id=session_id, reason=reason)
    else:
        res = await runtime.stream_manager.stop_session(cam_id, reason=reason)
    auto_map = getattr(runtime, "auto_started_mobile_sessions", None)
    if isinstance(auto_map, dict):
        auto_map.pop(cam_id, None)
    stopped_any = res is not None
    final_analysis = None
    if getattr(runtime, "analysis_scheduler", None) is not None:
        sid = session_id or (res.get("session_id") if res else None)
        if sid:
            final_analysis = runtime.analysis_scheduler.finalize_session_summary(sid, cam_id)

    with _write_lock:
        def _finalize_stop(session: Session) -> tuple[bool, str | None, str, str, ProcessingSessionOut | None]:
            nonlocal stopped_any
            fresh_cam = session.scalar(select(Camera).where(Camera.id == cam_id))
            q_active = select(ProcessingSession).where(
                ProcessingSession.camera_id == cam_id,
                ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
            )
            if session_id is not None:
                q_active = q_active.where(ProcessingSession.id == session_id)
            else:
                q_active = q_active.order_by(ProcessingSession.started_at.desc())
            active_rows = list(session.scalars(q_active).all())
            for active_row in active_rows:
                stopped_any = True
                active_row.status = "stopped"
                active_row.ended_at = utc_now()
                active_row.end_reason = reason
                if res is not None and (session_id is None or active_row.id == res.get("session_id")):
                    active_row.frames_decoded = int(res.get("frames_decoded") or active_row.frames_decoded)
                    active_row.frames_sampled = int(res.get("frames_sampled") or active_row.frames_sampled)
                    active_row.frames_dropped = int(res.get("frames_dropped") or active_row.frames_dropped)
                    active_row.timestamp_anomalies = int(
                        res.get("timestamp_anomalies") or active_row.timestamp_anomalies
                    )
                    active_row.reconnect_count = int(res.get("reconnect_count") or active_row.reconnect_count)
                _apply_analysis_summary_to_row(active_row, final_analysis)
                if (
                    fresh_cam is not None
                    and fresh_cam.source_type == "CCTV"
                    and active_row.source_mode == "LIVE"
                ):
                    fresh_cam.status = "offline" if fresh_cam.is_enabled else "disabled"
                    fresh_cam.last_test_message = (
                        "Live processing stopped" if fresh_cam.is_enabled else "Camera disabled"
                    )
                    fresh_cam.updated_at = utc_now()
                record_audit_log(
                    session,
                    user_id=actor_id,
                    action="PROCESSING_STOPPED",
                    entity_type="camera",
                    entity_id=cam_code,
                    details={
                        "session_id": active_row.id,
                        "reason": reason,
                        "frames_decoded": active_row.frames_decoded,
                        "frames_sampled": active_row.frames_sampled,
                        "frames_dropped": active_row.frames_dropped,
                    },
                )
                if active_row.analysis_enabled:
                    record_audit_log(
                        session,
                        user_id=actor_id,
                        action="analysis_stopped",
                        entity_type="processing_session",
                        entity_id=active_row.id,
                        details={
                            "camera_id": cam_id,
                            "camera_code": cam_code,
                            "reason": reason,
                            "analysis_state": active_row.analysis_state,
                            "counters": _persisted_analysis_from_row(active_row)["counters"],
                        },
                    )
            session.flush()

            latest_q = select(ProcessingSession).options(joinedload(ProcessingSession.user)).where(ProcessingSession.camera_id == cam_id)
            if session_id is not None:
                latest_q = latest_q.where(ProcessingSession.id == session_id)
            else:
                latest_q = latest_q.order_by(ProcessingSession.started_at.desc())
            latest_row = session.scalar(latest_q)
            sess_out = serialize_processing_session(latest_row, camera=fresh_cam) if latest_row else None
            return (
                stopped_any,
                latest_row.id if latest_row and stopped_any else session_id,
                latest_row.status if latest_row else "idle",
                fresh_cam.status if fresh_cam is not None else "offline",
                sess_out,
            )

        stopped_any, stopped_session_id, stop_row_status, final_cam_status, sess_out = run_with_sqlite_retry(
            db, _finalize_stop, immediate=True
        )

    idle_summary = runtime.stream_manager.get_camera_processing_summary(cam_id)
    idle_analysis = _idle_analysis_summary()
    idle_summary_with_analysis = {**idle_summary, "analysis": idle_analysis}
    await runtime.status_hub.broadcast_status(
        {
            "type": "processing_state",
            "camera_id": cam_id,
            "camera_code": cam_code,
            "status": final_cam_status,
            "processing": idle_summary_with_analysis,
            "analysis": idle_analysis,
        }
    )

    return ProcessingStopResponse(
        camera_id=cam_id,
        session_id=stopped_session_id,
        stopped=stopped_any,
        status=stop_row_status,
        message="Processing stopped." if stopped_any else "No active processing session for this camera.",
        session=sess_out,
    )


def _live_analysis_for_camera(runtime: Any, camera_id: int) -> dict[str, Any]:
    sched = getattr(runtime, "analysis_scheduler", None)
    if sched is None:
        return _idle_analysis_summary()
    return sched.get_camera_analysis_summary(camera_id)


def get_camera_processing_status(
    db: Session,
    *,
    camera_id: int,
    runtime: Any,
) -> dict[str, Any]:
    live = dict(runtime.stream_manager.get_camera_processing_summary(camera_id))
    analysis_sum = _live_analysis_for_camera(runtime, camera_id)
    if db.in_transaction():
        db.rollback()
    cam = _load_camera_full_or_404(db, camera_id)
    live["analysis"] = analysis_sum
    latest_row = db.scalar(
        select(ProcessingSession)
        .options(joinedload(ProcessingSession.user))
        .where(ProcessingSession.camera_id == cam.id)
        .order_by(ProcessingSession.started_at.desc())
    )
    matched_live = live if (latest_row and live.get("session_id") == latest_row.id) else None
    matched_analysis = analysis_sum if matched_live is not None else None
    return {
        "camera_id": cam.id,
        "camera_code": cam.camera_code,
        "camera_name": cam.name,
        "source_type": cam.source_type,
        "source_mode": cam.source_mode,
        "is_enabled": cam.is_enabled,
        "camera_status": cam.status,
        "processing": live,
        "analysis": analysis_sum,
        "latest_session": serialize_processing_session(
            latest_row,
            camera=cam,
            live_stats=matched_live,
            analysis_summary=matched_analysis,
        ).model_dump()
        if latest_row
        else None,
    }


def get_all_processing_status(
    db: Session,
    *,
    settings: Settings,
    runtime: Any,
    scope: Any = None,
) -> dict[str, Any]:
    stmt = (
        select(Camera)
        .where(Camera.is_system.is_(False), Camera.deleted_at.is_(None))
        .order_by(Camera.id.asc())
    )
    if scope is not None:
        stmt = scope.filter(stmt, Camera.id)
    cams = list(db.scalars(stmt).all())
    items = []
    active_scoped_count = 0
    for cam in cams:
        live = dict(runtime.stream_manager.get_camera_processing_summary(cam.id))
        if live.get("state") in ACTIVE_PROCESSING_STATUSES:
            active_scoped_count += 1
        analysis_sum = _live_analysis_for_camera(runtime, cam.id)
        live["analysis"] = analysis_sum
        latest_row = db.scalar(
            select(ProcessingSession)
            .options(joinedload(ProcessingSession.user))
            .where(ProcessingSession.camera_id == cam.id)
            .order_by(ProcessingSession.started_at.desc())
        )
        matched_live = live if (latest_row and live.get("session_id") == latest_row.id) else None
        matched_analysis = analysis_sum if matched_live is not None else None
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
                "analysis": analysis_sum,
                "latest_session": serialize_processing_session(
                    latest_row,
                    camera=cam,
                    live_stats=matched_live,
                    analysis_summary=matched_analysis,
                ).model_dump()
                if latest_row
                else None,
            }
        )
    live_cls, batch_cls = (0, 0)
    if hasattr(runtime.stream_manager, "active_counts_by_class"):
        live_cls, batch_cls = runtime.stream_manager.active_counts_by_class()
    return {
        "active_count": active_scoped_count if scope is not None and not scope.is_all else runtime.stream_manager.active_count(),
        "live_panel_count": live_cls,
        "batch_video_count": batch_cls,
        "max_concurrent": settings.MAX_CONCURRENT_PROCESSING,
        "max_live_panel_sessions": settings.MAX_LIVE_PANEL_SESSIONS,
        "max_batch_video_sessions": settings.MAX_BATCH_VIDEO_SESSIONS,
        "coverage_warn": settings.COVERAGE_WARN,
        "cameras": items,
    }


def get_processing_session(
    db: Session,
    *,
    session_id: str,
    runtime: Any,
    scope: Any = None,
) -> ProcessingSessionOut:
    row = db.scalar(
        select(ProcessingSession)
        .options(joinedload(ProcessingSession.camera), joinedload(ProcessingSession.user))
        .where(ProcessingSession.id == session_id)
    )
    if row is None or (scope is not None and not scope.allows(row.camera_id)):
        raise AppError(404, "SESSION_NOT_FOUND", "Processing session not found.")
    live = runtime.stream_manager.get_camera_processing_summary(row.camera_id)
    matched_live = live if (live and live.get("session_id") == row.id) else None
    sched = getattr(runtime, "analysis_scheduler", None)
    matched_analysis = (
        sched.get_session_analysis_summary(row.id)
        if (sched is not None and matched_live is not None and row.analysis_enabled)
        else None
    )
    return serialize_processing_session(row, live_stats=matched_live, analysis_summary=matched_analysis)


def update_camera_processing_settings(
    db: Session,
    *,
    camera_id: int,
    payload: CameraProcessingSettingsUpdate,
    actor: User,
    runtime: Any,
) -> Any:
    from app.services import camera_service

    with _write_lock, immediate_transaction(db, auto_commit=False):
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
    scope: Any = None,
) -> list[ProcessingSessionOut]:
    stmt = (
        select(ProcessingSession)
        .options(joinedload(ProcessingSession.camera), joinedload(ProcessingSession.user))
        .order_by(ProcessingSession.started_at.desc())
        .limit(max(1, min(200, limit)))
    )
    if scope is not None:
        stmt = scope.filter(stmt, ProcessingSession.camera_id)
    if camera_id is not None:
        stmt = stmt.where(ProcessingSession.camera_id == camera_id)
    if active_only:
        stmt = stmt.where(ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES))
    elif status:
        stmt = stmt.where(ProcessingSession.status == status)

    rows = list(db.scalars(stmt).unique().all())
    out: list[ProcessingSessionOut] = []
    sched = getattr(runtime, "analysis_scheduler", None) if runtime is not None else None
    for row in rows:
        live = (
            runtime.stream_manager.get_camera_processing_summary(row.camera_id)
            if runtime is not None
            else None
        )
        matched_live = live if (live and live.get("session_id") == row.id) else None
        matched_analysis = (
            sched.get_session_analysis_summary(row.id)
            if (sched is not None and matched_live is not None and row.analysis_enabled)
            else None
        )
        out.append(serialize_processing_session(row, live_stats=matched_live, analysis_summary=matched_analysis))
    return out


def persist_analysis_state_sync(
    session_factory: sessionmaker[Session],
    session_id: str,
    analysis_summary: dict[str, Any],
) -> None:
    with _write_lock:
        def _tx(db: Session) -> None:
            row = db.scalar(select(ProcessingSession).where(ProcessingSession.id == session_id))
            if row is None or not row.analysis_enabled:
                return
            _apply_analysis_summary_to_row(row, analysis_summary)
            db.flush()

        with session_factory() as db:
            run_with_sqlite_retry(db, _tx, immediate=True)


def persist_ingest_event_sync(
    session_factory: sessionmaker[Session],
    event: IngestStatusEvent,
    analysis_summary: dict[str, Any] | None = None,
) -> None:
    """Persist StreamManager lifecycle transitions & final counts safely outside the asyncio loop."""
    with _write_lock:
        def _tx(db: Session) -> None:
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
            _apply_analysis_summary_to_row(row, analysis_summary)

            if cam is not None and row.source_mode == "LIVE" and (event.camera_status or event.status == "reconnecting"):
                if not cam.is_enabled:
                    cam.status = "disabled"
                elif event.status == "reconnecting":
                    cam.status = "offline"
                    cam.last_test_message = "Reconnecting"
                elif event.camera_status:
                    cam.status = event.camera_status
                    if event.camera_status == "online":
                        cam.last_tested_at = now
                        cam.last_test_message = "Live stream active" if cam.source_type == "MOBILE" else "Live RTSP stream active"
                    elif event.camera_status == "offline":
                        cam.last_test_message = scrub_sensitive_text(event.error_message) or "Live stream offline"
                cam.updated_at = now

            if event.event == "status":
                if row.ended_at is None:
                    row.status = "failed" if event.status == "error" else event.status
                    if event.error_message:
                        row.error_message = scrub_sensitive_text(event.error_message)
                    elif event.status == "running":
                        row.error_message = None
                db.flush()
                return

            if event.event == "stats":
                db.flush()
                return

            if event.event in {"completed", "completed_with_errors", "stopped", "error", "failed"} and row.ended_at is None:
                row.status = (
                    "failed"
                    if event.event in {"error", "failed"} or event.status == "error"
                    else event.status
                )
                row.ended_at = now
                row.end_reason = event.reason
                if event.error_message:
                    row.error_message = scrub_sensitive_text(event.error_message)
                if cam is not None and cam.source_type == "CCTV" and row.source_mode == "LIVE":
                    if not cam.is_enabled:
                        cam.status = "disabled"
                    elif row.status == "failed":
                        cam.status = event.camera_status or "offline"
                        cam.last_test_message = row.error_message or "RTSP stream unreachable"
                    elif row.status == "stopped":
                        cam.status = "offline"
                        cam.last_test_message = f"Live ingestion stopped ({event.reason or 'stopped'})"
                    cam.updated_at = now

                action_map = {
                    "completed": "PROCESSING_COMPLETED",
                    "completed_with_errors": "PROCESSING_COMPLETED_WITH_ERRORS",
                    "stopped": "PROCESSING_STOPPED",
                    "failed": "PROCESSING_FAILED",
                    "error": "PROCESSING_FAILED",
                }
                record_audit_log(
                    db,
                    user_id=row.started_by,
                    action=action_map.get(row.status, "PROCESSING_FAILED"),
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
                if event.reason == "authorization_ended":
                    record_audit_log(
                        db,
                        user_id=row.started_by,
                        action="SESSION_STOPPED_AUTHORIZATION_ENDED",
                        entity_type="authorization_record",
                        entity_id=str(event.camera_id),
                        details={
                            "session_id": row.id,
                            "camera_id": event.camera_id,
                            "reason": "authorization_ended",
                        },
                    )
                if row.analysis_enabled:
                    record_audit_log(
                        db,
                        user_id=row.started_by,
                        action="analysis_stopped",
                        entity_type="processing_session",
                        entity_id=row.id,
                        details={
                            "camera_id": cam.id if cam else event.camera_id,
                            "camera_code": cam.camera_code if cam else str(event.camera_id),
                            "reason": event.reason,
                            "analysis_state": row.analysis_state,
                            "counters": _persisted_analysis_from_row(row)["counters"],
                        },
                    )
                db.flush()

        with session_factory() as db:
            run_with_sqlite_retry(db, _tx, immediate=True)


def reconcile_stale_processing_sync(db: Session, *, reason: str = "server_restart") -> int:
    """Mark any stale starting/running/stopping processing sessions closed on startup/shutdown."""
    with _write_lock:
        def _tx(session: Session) -> int:
            now = utc_now()
            stale = list(
                session.scalars(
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
                    session,
                    user_id=None,
                    action="PROCESSING_SESSIONS_RECONCILED",
                    entity_type="system",
                    entity_id="stream_manager",
                    details={"reason": reason, "closed_sessions": len(stale)},
                )
            session.flush()
            return len(stale)

        return run_with_sqlite_retry(db, _tx, immediate=True)


def find_processing_revocations_sync(
    session_factory: sessionmaker[Session],
    active_sessions: list[tuple[int, str, int]],
    *,
    settings: Settings | None = None,
    stop_event: Any = None,
) -> list[tuple[int, str, str]]:
    """Return list of (camera_id, session_id, reason) whose user/camera/assignment/authorization is no longer valid."""
    if not active_sessions or (stop_event is not None and stop_event.is_set()):
        return []
    from app.database.backend import short_sqlite_busy_timeout
    from app.services import authorization_service

    revocations: list[tuple[int, str, str]] = []
    with session_factory() as db:
        with short_sqlite_busy_timeout(db, 500):
            for cam_id, session_id, user_id in active_sessions:
                if stop_event is not None and stop_event.is_set():
                    break
                cam = db.scalar(
                    select(Camera).options(joinedload(Camera.location)).where(Camera.id == cam_id)
                )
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
                if settings is not None and settings.is_operational:
                    fac_id = cam.location.facility_id if cam.location is not None else None
                    active_auth = (
                        authorization_service.get_active_authorization_for_facility(db, int(fac_id))
                        if fac_id is not None
                        else None
                    )
                    if active_auth is None:
                        revocations.append((cam_id, session_id, "authorization_ended"))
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
