from __future__ import annotations

import hashlib
import mimetypes
import re
import threading
import uuid
from pathlib import Path
from typing import Any
import uuid

from fastapi import UploadFile
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session, joinedload

from app.auth.access import CameraScope, load_camera_scope
from app.config import Settings
from app.database.backend import (
    begin_write as immediate_transaction,
    casefold_search as unicode_casefold_contains,
)
from app.database.base import to_utc_iso, utc_now
from app.errors import AppError
from app.models.camera import Camera, MediaObject, ProtectedConfig, VideoSource
from app.models.detection import Detection, DetectionSample, Track
from app.models.facility import Facility, Location
from app.models.mobile import CameraAssignment, StreamSession
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.models.user import User, UserCameraAccess
from app.schemas.camera import (
    CameraArchiveDeleteResponse,
    CameraClockUpdate,
    CameraCreate,
    CameraDeletePreviewResponse,
    CameraOut,
    CameraTestResponse,
    CameraUpdate,
    FacilityRef,
    LocationRef,
    MediaRef,
    ProbeDetails,
    SourceOut,
)
from app.schemas.mobile import AssignedOperatorOut, StreamSummaryOut
from app.schemas.processing import ProcessingSummaryOut
from app.services.audit_service import record_audit_log
from app.services.facility_service import build_location_path
from app.services.retention_service import purge_pending_media_sync
from app.storage import InvalidStorageKeyError, MediaStorageError, MediaStore, build_media_store
from app.services.secrets_service import (
    decrypt_secret_payload,
    encrypt_secret_payload,
    validate_and_split_rtsp_url,
    validate_onvif_endpoint,
)
from camera_engine.cctv.probe import probe_onvif_camera, probe_rtsp_stream
from camera_engine.common import ProbeResult
from camera_engine.recorded.validate import validate_recorded_video

ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".avi", ".mkv", ".mov"}
UPLOAD_CHUNK_BYTES = 1024 * 1024

_write_lock = threading.Lock()
_test_registry_lock = threading.Lock()
_active_camera_tests: set[int] = set()


def _validate_location_for_camera(db: Session, facility_id: int | None, location_id: int) -> tuple[Location, Facility]:
    loc = db.scalar(select(Location).where(Location.id == location_id))
    if not loc:
        raise AppError(
            422,
            "INVALID_LOCATION",
            "Selected location does not exist.",
            {"location_id": "Selected location does not exist."},
        )
    if not loc.is_active:
        raise AppError(
            422,
            "INACTIVE_LOCATION",
            "Selected location is inactive.",
            {"location_id": "Selected location is inactive."},
        )
    if facility_id is not None and loc.facility_id != facility_id:
        raise AppError(
            422,
            "LOCATION_FACILITY_MISMATCH",
            "Selected location does not belong to the chosen facility.",
            {"location_id": "Location does not belong to the chosen facility."},
        )
    fac = db.scalar(select(Facility).where(Facility.id == loc.facility_id))
    if not fac:
        raise AppError(422, "INVALID_FACILITY", "Facility not found.", {"facility_id": "Facility not found."})
    return loc, fac


def _load_assignments_map(db: Session, camera_ids: list[int]) -> dict[int, list[tuple[CameraAssignment, User]]]:
    if not camera_ids:
        return {}
    rows = db.execute(
        select(CameraAssignment, User)
        .join(User, CameraAssignment.user_id == User.id)
        .where(CameraAssignment.camera_id.in_(camera_ids))
        .order_by(User.username.asc())
    ).all()
    grouped: dict[int, list[tuple[CameraAssignment, User]]] = {}
    for assign, usr in rows:
        grouped.setdefault(assign.camera_id, []).append((assign, usr))
    return grouped


def serialize_camera(
    db: Session,
    camera: Camera,
    *,
    current_user: User | None = None,
    gateway: Any = None,
    stream_manager: Any = None,
    analysis_scheduler: Any = None,
    assignments_override: list[tuple[CameraAssignment, User]] | None = None,
) -> CameraOut:
    loc = camera.location or db.scalar(select(Location).where(Location.id == camera.location_id))
    assert loc is not None
    fac = db.scalar(select(Facility).where(Facility.id == loc.facility_id))
    assert fac is not None
    locs = list(db.scalars(select(Location).where(Location.facility_id == fac.id)).all())
    by_id = {item.id: item for item in locs}
    loc_path = build_location_path(loc, by_id, fac.name)

    vs = camera.video_source
    media_out: MediaRef | None = None
    if vs and vs.upload_media and vs.upload_media.is_active:
        media_out = MediaRef(
            original_filename=vs.upload_media.original_filename,
            size_bytes=vs.upload_media.size_bytes,
            duration_seconds=vs.upload_media.duration_seconds,
        )

    source_out = SourceOut(
        protocol=vs.protocol if vs else "RTSP",
        masked_url=vs.masked_url if vs else None,
        has_credentials=vs.has_credentials if vs else False,
        media=media_out,
        sample_fps=vs.sample_fps if vs else None,
        max_frame_side=vs.max_frame_side if vs else None,
    )

    if assignments_override is not None:
        assign_rows = assignments_override
    else:
        assign_rows = db.execute(
            select(CameraAssignment, User)
            .join(User, CameraAssignment.user_id == User.id)
            .where(CameraAssignment.camera_id == camera.id)
            .order_by(User.username.asc())
        ).all()

    is_assigned_to_me = bool(
        current_user is not None and any(usr.id == current_user.id for _, usr in assign_rows)
    )
    assigned_operators: list[AssignedOperatorOut] | None = None
    if current_user is not None and current_user.role == "admin":
        assigned_operators = [
            AssignedOperatorOut(
                user_id=usr.id,
                username=usr.username,
                role=usr.role,
                is_active=usr.is_active,
                assigned_at=to_utc_iso(assign.assigned_at) or "",
            )
            for assign, usr in assign_rows
        ]

    stream_out: StreamSummaryOut | None = None
    effective_status = camera.status
    if camera.source_type == "MOBILE" and camera.source_mode == "LIVE":
        summary_dict = gateway.get_camera_summary(camera.id) if gateway is not None else {}
        stream_out = StreamSummaryOut(**summary_dict) if summary_dict else StreamSummaryOut()
        if not camera.is_enabled:
            effective_status = "disabled"
        elif stream_out.state == "connected":
            effective_status = "online"
        elif stream_out.state == "connecting":
            effective_status = "connecting"
        elif stream_out.state == "reconnecting":
            effective_status = "offline"

    processing_out: ProcessingSummaryOut | None = None
    if stream_manager is not None:
        processing_dict = dict(stream_manager.get_camera_processing_summary(camera.id) or {})
        if analysis_scheduler is not None and not processing_dict.get("analysis"):
            processing_dict["analysis"] = analysis_scheduler.get_camera_analysis_summary(camera.id)
        processing_out = ProcessingSummaryOut(**processing_dict)

    if camera.source_type == "MOBILE":
        has_live_stream = True
        stream_status_label = "Mobile live stream"
    elif camera.source_mode == "LIVE" or (vs is not None and vs.protocol in {"RTSP", "ONVIF"} and bool(vs.masked_url)):
        has_live_stream = True
        stream_status_label = "Live stream configured"
    else:
        has_live_stream = False
        stream_status_label = "No live stream (offline videos only)"

    return CameraOut(
        id=camera.id,
        camera_id=camera.camera_code,
        name=camera.name,
        source_type=camera.source_type,
        source_mode=camera.source_mode,
        has_live_stream=has_live_stream,
        stream_status_label=stream_status_label,
        is_enabled=camera.is_enabled,
        is_system=bool(getattr(camera, "is_system", False)),
        status=effective_status,
        last_tested_at=to_utc_iso(camera.last_tested_at),
        last_test_message=camera.last_test_message,
        clock_offset_seconds=int(getattr(camera, "clock_offset_seconds", 0) or 0),
        clock_note=getattr(camera, "clock_note", None),
        created_at=to_utc_iso(camera.created_at) or "",
        updated_at=to_utc_iso(camera.updated_at) or "",
        facility=FacilityRef(id=fac.id, name=fac.name, facility_type=fac.facility_type),
        location=LocationRef(id=loc.id, name=loc.name, type=loc.location_type, path=loc_path),
        source=source_out,
        stream=stream_out,
        processing=processing_out,
        assigned_operators=assigned_operators,
        is_assigned_to_me=is_assigned_to_me,
    )


def _load_camera_or_404(db: Session, camera_id: int, *, include_deleted: bool = False) -> Camera:
    stmt = (
        select(Camera)
        .options(
            joinedload(Camera.location),
            joinedload(Camera.video_source).joinedload(VideoSource.upload_media),
            joinedload(Camera.video_source).joinedload(VideoSource.protected_config),
        )
        .where(Camera.id == camera_id)
    )
    if not include_deleted:
        stmt = stmt.where(Camera.deleted_at.is_(None))
    cam = db.scalar(stmt)
    if not cam:
        raise AppError(404, "CAMERA_NOT_FOUND", "Camera not found.")
    return cam


def list_cameras(
    db: Session,
    *,
    status: str | None = None,
    source_type: str | None = None,
    source_mode: str | None = None,
    facility_id: int | None = None,
    q: str | None = None,
    current_user: User | None = None,
    gateway: Any = None,
    stream_manager: Any = None,
    analysis_scheduler: Any = None,
    include_system: bool = False,
) -> list[CameraOut]:
    stmt = (
        select(Camera)
        .join(Location, Camera.location_id == Location.id)
        .options(
            joinedload(Camera.location),
            joinedload(Camera.video_source).joinedload(VideoSource.upload_media),
        )
        .where(Camera.deleted_at.is_(None))
    )
    if not include_system:
        stmt = stmt.where(Camera.is_system.is_(False))
    if status:
        stmt = stmt.where(Camera.status == status)
    if source_type:
        stmt = stmt.where(Camera.source_type == source_type)
    if source_mode:
        stmt = stmt.where(Camera.source_mode == source_mode)
    if facility_id is not None:
        stmt = stmt.where(Location.facility_id == facility_id)
    if current_user is not None:
        stmt = load_camera_scope(db, current_user).filter(stmt, Camera.id)
    if q and q.strip():
        stmt = stmt.where(
            or_(
                unicode_casefold_contains(Camera.camera_code, q),
                unicode_casefold_contains(Camera.name, q),
            )
        )

    cameras = list(db.scalars(stmt.order_by(Camera.id.asc())).unique().all())
    cam_ids = [cam.id for cam in cameras]
    assignments_map = _load_assignments_map(db, cam_ids)
    return [
        serialize_camera(
            db,
            cam,
            current_user=current_user,
            gateway=gateway,
            stream_manager=stream_manager,
            analysis_scheduler=analysis_scheduler,
            assignments_override=assignments_map.get(cam.id, []),
        )
        for cam in cameras
    ]


def get_camera(
    db: Session,
    camera_id: int,
    *,
    current_user: User | None = None,
    gateway: Any = None,
    stream_manager: Any = None,
    analysis_scheduler: Any = None,
) -> CameraOut:
    if current_user is not None:
        load_camera_scope(db, current_user).require_camera(camera_id)
    return serialize_camera(
        db,
        _load_camera_or_404(db, camera_id),
        current_user=current_user,
        gateway=gateway,
        stream_manager=stream_manager,
        analysis_scheduler=analysis_scheduler,
    )


def _derive_camera_source_mode(
    *,
    source_type: str,
    requested_mode: str | None,
    protocol: str | None,
    stream_url: str | None,
    host: str | None,
    clear_stream: bool = False,
    existing_source: VideoSource | None = None,
    existing_mode: str | None = None,
) -> str:
    if requested_mode is not None:
        return requested_mode
    if source_type == "MOBILE":
        return "LIVE"
    if clear_stream:
        return "RECORDED"
    if stream_url is not None:
        return "LIVE" if stream_url.strip() else "RECORDED"
    if host is not None:
        return "LIVE" if host.strip() else "RECORDED"
    if existing_source is not None and existing_source.protocol in {"RTSP", "ONVIF"} and existing_source.masked_url:
        return "LIVE"
    if protocol == "UPLOAD":
        return "RECORDED"
    if existing_mode in {"LIVE", "RECORDED"} and existing_source is None:
        return existing_mode
    return "RECORDED"


def _collect_camera_exclusive_video_ids(
    session: Session,
    *,
    camera_id: int,
    video_source: VideoSource | None,
) -> list[int]:
    candidate_ids: set[int] = set()
    if video_source is not None and video_source.upload_media_id is not None:
        candidate_ids.add(int(video_source.upload_media_id))
    for mid in session.scalars(
        select(ProcessingSession.upload_media_id).where(
            ProcessingSession.camera_id == camera_id,
            ProcessingSession.upload_media_id.is_not(None),
        )
    ).all():
        if mid is not None:
            candidate_ids.add(int(mid))
    if not candidate_ids:
        return []
    shared_ids = set(
        int(x)
        for x in session.scalars(
            select(VideoSource.upload_media_id).where(
                VideoSource.camera_id != camera_id,
                VideoSource.upload_media_id.in_(candidate_ids),
            )
        ).all()
        if x is not None
    ) | set(
        int(x)
        for x in session.scalars(
            select(ProcessingSession.upload_media_id).where(
                ProcessingSession.camera_id != camera_id,
                ProcessingSession.upload_media_id.in_(candidate_ids),
            )
        ).all()
        if x is not None
    )
    return sorted(candidate_ids - shared_ids)


def _resolve_source_config(
    *,
    source_type: str,
    source_mode: str,
    protocol: str | None,
    stream_url: str | None,
    host: str | None,
    port: int | None,
    username: str | None,
    password: str | None,
    existing_source: VideoSource | None,
    settings: Settings,
) -> tuple[str, str | None, bool, dict[str, Any] | None]:
    existing_secrets: dict[str, Any] = {}
    if existing_source and existing_source.protected_config:
        existing_secrets = decrypt_secret_payload(existing_source.protected_config.ciphertext, settings)

    if source_mode == "RECORDED":
        return "UPLOAD", None, False, None

    if source_type == "MOBILE" and source_mode == "LIVE":
        return "WEBRTC", None, False, None

    # CCTV + LIVE
    resolved_protocol = protocol or (existing_source.protocol if existing_source else "RTSP") or "RTSP"
    if resolved_protocol not in {"RTSP", "ONVIF"}:
        raise AppError(
            422,
            "INVALID_PROTOCOL",
            "CCTV live cameras require protocol RTSP or ONVIF.",
            {"protocol": "Select RTSP or ONVIF for CCTV live cameras."},
        )

    if resolved_protocol == "RTSP":
        raw_url = stream_url if stream_url is not None else existing_secrets.get("url")
        # Determine password fallback only if password field omitted / blank AND no password embedded in URL
        masked_url, split_user, split_pass = validate_and_split_rtsp_url(raw_url, username, password)
        if (password is None or password == "") and split_pass is None and existing_source and existing_source.protocol == "RTSP":
            split_pass = existing_secrets.get("password")
        if (username is None or username == "") and split_user is None and existing_source and existing_source.protocol == "RTSP":
            split_user = existing_secrets.get("username")

        has_credentials = bool(split_user or split_pass)
        secret_payload = {
            "protocol": "RTSP",
            "url": masked_url,
            "username": split_user,
            "password": split_pass,
        }
        return "RTSP", masked_url, has_credentials, secret_payload

    # ONVIF
    effective_host = host if host is not None else existing_secrets.get("host")
    effective_port = port if port is not None else existing_secrets.get("port")
    clean_host, clean_port = validate_onvif_endpoint(effective_host, effective_port)
    final_user = username if (username is not None and username != "") else existing_secrets.get("username")
    final_pass = password if (password is not None and password != "") else existing_secrets.get("password")
    has_credentials = bool(final_user or final_pass)
    masked_url = f"onvif://{clean_host}:{clean_port}"
    secret_payload = {
        "protocol": "ONVIF",
        "host": clean_host,
        "port": clean_port,
        "username": final_user,
        "password": final_pass,
    }
    return "ONVIF", masked_url, has_credentials, secret_payload


def create_camera(
    db: Session,
    payload: CameraCreate,
    actor: User,
    settings: Settings,
    *,
    gateway: Any = None,
    stream_manager: Any = None,
) -> CameraOut:
    with _write_lock, immediate_transaction(db, auto_commit=False):
        dup = db.scalar(
            select(Camera).where(
                func.upper(Camera.camera_code) == payload.camera_code,
                Camera.deleted_at.is_(None),
            )
        )
        if dup:
            db.rollback()
            raise AppError(
                409,
                "DUPLICATE_CAMERA_CODE",
                f'Camera ID "{payload.camera_code}" already exists.',
                {"camera_code": f'Camera ID "{payload.camera_code}" already exists.'},
            )

        _validate_location_for_camera(db, payload.facility_id, payload.location_id)

        effective_mode = _derive_camera_source_mode(
            source_type=payload.source_type,
            requested_mode=payload.source_mode,
            protocol=payload.protocol,
            stream_url=payload.stream_url,
            host=payload.host,
        )

        protocol, masked_url, has_credentials, secret_payload = _resolve_source_config(
            source_type=payload.source_type,
            source_mode=effective_mode,
            protocol=payload.protocol,
            stream_url=payload.stream_url,
            host=payload.host,
            port=payload.port,
            username=payload.username,
            password=payload.password,
            existing_source=None,
            settings=settings,
        )

        protected_ref: int | None = None
        if secret_payload is not None:
            pc = ProtectedConfig(ciphertext=encrypt_secret_payload(secret_payload, settings))
            db.add(pc)
            db.flush()
            protected_ref = pc.id

        initial_status = "configured" if payload.is_enabled else "disabled"
        if effective_mode == "RECORDED" and payload.is_enabled:
            initial_msg = (
                "No video uploaded"
                if payload.source_mode == "RECORDED"
                else "No live stream (offline videos only)"
            )
        else:
            initial_msg = None

        camera = Camera(
            camera_code=payload.camera_code,
            name=payload.name,
            source_type=payload.source_type,
            source_mode=effective_mode,
            location_id=payload.location_id,
            is_enabled=payload.is_enabled,
            status=initial_status,
            last_tested_at=None,
            last_test_message=initial_msg,
            clock_offset_seconds=int(payload.clock_offset_seconds or 0),
            clock_note=(payload.clock_note.strip() or None) if payload.clock_note else None,
        )
        db.add(camera)
        db.flush()

        video_source = VideoSource(
            camera_id=camera.id,
            protocol=protocol,
            masked_url=masked_url,
            has_credentials=has_credentials,
            protected_config_ref=protected_ref,
            upload_media_id=None,
            sample_fps=payload.sample_fps,
            max_frame_side=payload.max_frame_side,
            enabled=payload.is_enabled,
        )
        db.add(video_source)

        record_audit_log(
            db,
            user_id=actor.id,
            action="CAMERA_CREATED",
            entity_type="camera",
            entity_id=camera.camera_code,
            details={
                "name": camera.name,
                "source_type": camera.source_type,
                "source_mode": camera.source_mode,
                "protocol": protocol,
                "masked_url": masked_url,
                "is_enabled": camera.is_enabled,
            },
        )
        db.commit()

    return get_camera(db, camera.id, current_user=actor, gateway=gateway, stream_manager=stream_manager)


def update_camera(
    db: Session,
    camera_id: int,
    payload: CameraUpdate,
    actor: User,
    settings: Settings,
    *,
    gateway: Any = None,
    stream_manager: Any = None,
) -> CameraOut:
    with _write_lock, immediate_transaction(db, auto_commit=False):
        camera = _load_camera_or_404(db, camera_id)
        if getattr(camera, "is_system", False):
            db.rollback()
            raise AppError(403, "SYSTEM_CAMERA_READONLY", "System virtual cameras cannot be modified.")

        if payload.camera_code is not None and payload.camera_code.strip().upper() != camera.camera_code:
            db.rollback()
            raise AppError(
                422,
                "IMMUTABLE_CAMERA_CODE",
                "Camera ID cannot be changed after registration.",
                {"camera_code": "Camera ID is immutable after registration."},
            )

        target_location_id = payload.location_id if payload.location_id is not None else camera.location_id
        target_facility_id = payload.facility_id
        if payload.location_id is not None or payload.facility_id is not None:
            _validate_location_for_camera(db, target_facility_id, target_location_id)

        next_enabled = payload.is_enabled if payload.is_enabled is not None else camera.is_enabled

        next_type = payload.source_type or camera.source_type
        vs = camera.video_source
        next_mode = _derive_camera_source_mode(
            source_type=next_type,
            requested_mode=payload.source_mode,
            protocol=payload.protocol,
            stream_url=payload.stream_url,
            host=payload.host,
            clear_stream=bool(getattr(payload, "clear_stream", False)),
            existing_source=vs,
            existing_mode=camera.source_mode,
        )
        if gateway is not None and gateway.get_session_info(camera.id) is not None:
            if next_type != camera.source_type or next_mode != camera.source_mode:
                db.rollback()
                raise AppError(
                    409,
                    "STREAM_ACTIVE",
                    "Stop or release the active mobile stream before changing camera source type or mode.",
                )

        stream_changed = bool(getattr(payload, "clear_stream", False)) or any(
            v is not None
            for v in (
                payload.source_type,
                payload.source_mode,
                payload.protocol,
                payload.stream_url,
                payload.host,
                payload.port,
                payload.username,
                payload.password,
            )
        ) or (next_type != camera.source_type or next_mode != camera.source_mode)

        old_protected_ref: int | None = vs.protected_config_ref if vs is not None else None
        if stream_changed:
            protocol, masked_url, has_credentials, secret_payload = _resolve_source_config(
                source_type=next_type,
                source_mode=next_mode,
                protocol=payload.protocol,
                stream_url=None if payload.clear_stream else payload.stream_url,
                host=None if payload.clear_stream else payload.host,
                port=payload.port,
                username=payload.username,
                password=payload.password,
                existing_source=None if payload.clear_stream else vs,
                settings=settings,
            )
            if vs is None:
                vs = VideoSource(camera_id=camera.id, protocol=protocol)
                db.add(vs)
            vs.protocol = protocol
            vs.masked_url = masked_url
            vs.has_credentials = has_credentials
            if secret_payload is not None:
                pc = ProtectedConfig(ciphertext=encrypt_secret_payload(secret_payload, settings))
                db.add(pc)
                db.flush()
                vs.protected_config_ref = pc.id
            else:
                vs.protected_config_ref = None
            if old_protected_ref is not None and vs.protected_config_ref != old_protected_ref:
                db.execute(delete(ProtectedConfig).where(ProtectedConfig.id == old_protected_ref))
            if next_mode != "RECORDED":
                vs.upload_media_id = None

        if vs is not None:
            changing_proc_settings = (
                ("sample_fps" in payload.model_fields_set and payload.sample_fps != vs.sample_fps)
                or ("max_frame_side" in payload.model_fields_set and payload.max_frame_side != vs.max_frame_side)
            )
            if changing_proc_settings and stream_manager is not None and stream_manager.get_session_owner(camera.id) is not None:
                db.rollback()
                raise AppError(
                    409,
                    "PROCESSING_ACTIVE",
                    "Stop active processing on this camera before modifying sampling settings.",
                )
            if "sample_fps" in payload.model_fields_set:
                vs.sample_fps = payload.sample_fps
            if "max_frame_side" in payload.model_fields_set:
                vs.max_frame_side = payload.max_frame_side

        if payload.name is not None:
            camera.name = payload.name
        camera.source_type = next_type
        camera.source_mode = next_mode
        camera.location_id = target_location_id

        if next_enabled != camera.is_enabled:
            camera.is_enabled = next_enabled
            if vs is not None:
                vs.enabled = next_enabled
            camera.status = "configured" if next_enabled else "disabled"
            if not next_enabled:
                camera.last_test_message = "Camera disabled"
        elif stream_changed:
            camera.status = "configured" if camera.is_enabled else "disabled"
            camera.last_tested_at = None
            if next_mode == "RECORDED" and (vs is None or not vs.upload_media_id):
                camera.last_test_message = (
                    "No video uploaded"
                    if payload.source_mode == "RECORDED"
                    else "No live stream (offline videos only)"
                )
            else:
                camera.last_test_message = None

        old_clock_offset = int(getattr(camera, "clock_offset_seconds", 0) or 0)
        old_clock_note = getattr(camera, "clock_note", None)
        if "clock_offset_seconds" in payload.model_fields_set and payload.clock_offset_seconds is not None:
            camera.clock_offset_seconds = int(payload.clock_offset_seconds)
        if "clock_note" in payload.model_fields_set:
            camera.clock_note = (payload.clock_note.strip() or None) if payload.clock_note else None

        camera.updated_at = utc_now()

        if camera.clock_offset_seconds != old_clock_offset or camera.clock_note != old_clock_note:
            record_audit_log(
                db,
                user_id=actor.id,
                action="camera_clock_updated",
                entity_type="camera",
                entity_id=camera.camera_code,
                details={
                    "camera_id": camera.id,
                    "old_offset_seconds": old_clock_offset,
                    "new_offset_seconds": camera.clock_offset_seconds,
                    "old_note": old_clock_note,
                    "new_note": camera.clock_note,
                },
            )

        record_audit_log(
            db,
            user_id=actor.id,
            action="CAMERA_UPDATED",
            entity_type="camera",
            entity_id=camera.camera_code,
            details={
                "name": camera.name,
                "source_type": camera.source_type,
                "source_mode": camera.source_mode,
                "masked_url": vs.masked_url if vs else None,
                "is_enabled": camera.is_enabled,
                "status": camera.status,
            },
        )
        db.commit()

    return get_camera(db, camera.id, current_user=actor, gateway=gateway, stream_manager=stream_manager)


def update_camera_clock(
    db: Session,
    camera_id: int,
    payload: CameraClockUpdate,
    actor: User,
    *,
    gateway: Any = None,
    stream_manager: Any = None,
) -> CameraOut:
    with _write_lock, immediate_transaction(db, auto_commit=False):
        camera = _load_camera_or_404(db, camera_id)
        if getattr(camera, "is_system", False):
            db.rollback()
            raise AppError(403, "SYSTEM_CAMERA_READONLY", "System virtual cameras cannot be modified.")
        old_offset = int(getattr(camera, "clock_offset_seconds", 0) or 0)
        old_note = getattr(camera, "clock_note", None)
        camera.clock_offset_seconds = int(payload.clock_offset_seconds)
        camera.clock_note = payload.clock_note
        camera.updated_at = utc_now()
        record_audit_log(
            db,
            user_id=actor.id,
            action="camera_clock_updated",
            entity_type="camera",
            entity_id=camera.camera_code,
            details={
                "camera_id": camera.id,
                "old_offset_seconds": old_offset,
                "new_offset_seconds": camera.clock_offset_seconds,
                "old_note": old_note,
                "new_note": camera.clock_note,
            },
        )
        db.commit()

    return get_camera(db, camera.id, current_user=actor, gateway=gateway, stream_manager=stream_manager)


def set_camera_enabled(
    db: Session,
    camera_id: int,
    enabled: bool,
    actor: User,
    settings: Settings,
    *,
    gateway: Any = None,
    stream_manager: Any = None,
) -> CameraOut:
    with _write_lock, immediate_transaction(db, auto_commit=False):
        camera = _load_camera_or_404(db, camera_id)
        if getattr(camera, "is_system", False):
            db.rollback()
            raise AppError(403, "SYSTEM_CAMERA_READONLY", "System virtual cameras cannot be modified.")

        camera.is_enabled = enabled
        camera.status = "configured" if enabled else "disabled"
        if not enabled:
            camera.last_test_message = "Camera disabled"
        elif camera.source_mode == "RECORDED" and not (camera.video_source and camera.video_source.upload_media_id):
            camera.last_test_message = "No video uploaded"
        else:
            camera.last_test_message = "Re-enabled; connectivity test required"

        if camera.video_source:
            camera.video_source.enabled = enabled
        camera.updated_at = utc_now()

        record_audit_log(
            db,
            user_id=actor.id,
            action="CAMERA_ENABLED" if enabled else "CAMERA_DISABLED",
            entity_type="camera",
            entity_id=camera.camera_code,
            details={"is_enabled": enabled, "status": camera.status},
        )
        db.commit()

    return get_camera(db, camera.id, current_user=actor, gateway=gateway, stream_manager=stream_manager)


def _sanitize_client_filename(filename: str | None) -> str:
    base = Path(filename or "upload.mp4").name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._")
    if not cleaned:
        cleaned = "video.mp4"
    return cleaned[:255]


def probe_mobile_live_summary(stream_summary: dict[str, Any] | None) -> ProbeResult:
    summary = stream_summary or {}
    state = summary.get("state", "idle")
    if state == "connected":
        width = summary.get("width")
        height = summary.get("height")
        fps = summary.get("fps")
        details = (
            {"codec": "webrtc", "width": int(width), "height": int(height), "fps": fps}
            if width and height
            else None
        )
        return ProbeResult(
            status="online",
            message=f"Mobile stream active (frames arriving at {fps or 0.0} fps).",
            latency_ms=0,
            details=details,
        )
    if state == "connecting":
        return ProbeResult(
            status="connecting",
            message="Mobile publisher is connecting; waiting for first decoded frame.",
            latency_ms=0,
            details=None,
        )
    if state == "reconnecting":
        return ProbeResult(
            status="offline",
            message="Reconnecting",
            latency_ms=0,
            details=None,
        )
    return ProbeResult(
        status="offline",
        message="No operator is currently streaming from this mobile camera.",
        latency_ms=0,
        details=None,
    )


def run_probe_blocking(
    *,
    source_type: str,
    source_mode: str,
    protocol: str,
    secret_payload: dict[str, Any] | None,
    media_path: Path | None,
    timeout_seconds: int,
    stream_summary: dict[str, Any] | None = None,
) -> ProbeResult:
    if source_type == "MOBILE" and source_mode == "LIVE":
        return probe_mobile_live_summary(stream_summary)

    if source_mode == "RECORDED":
        if media_path is None:
            return ProbeResult(
                status="configured",
                message="No live stream (offline videos only)",
                latency_ms=0,
                details=None,
            )
        return validate_recorded_video(media_path, timeout_seconds=timeout_seconds)

    # CCTV + LIVE
    if protocol == "ONVIF":
        host = (secret_payload or {}).get("host") or ""
        port = int((secret_payload or {}).get("port") or 80)
        return probe_onvif_camera(
            host=host,
            port=port,
            username=(secret_payload or {}).get("username"),
            password=(secret_payload or {}).get("password"),
            timeout_seconds=timeout_seconds,
        )

    url = (secret_payload or {}).get("url") or ""
    return probe_rtsp_stream(
        url=url,
        username=(secret_payload or {}).get("username"),
        password=(secret_payload or {}).get("password"),
        timeout_seconds=timeout_seconds,
    )


def acquire_camera_test_slot(camera_id: int) -> None:
    with _test_registry_lock:
        if camera_id in _active_camera_tests:
            raise AppError(
                409,
                "TEST_IN_PROGRESS",
                "A connectivity test is already running for this camera.",
            )
        _active_camera_tests.add(camera_id)


def release_camera_test_slot(camera_id: int) -> None:
    with _test_registry_lock:
        _active_camera_tests.discard(camera_id)


def prepare_camera_test(db: Session, camera_id: int, settings: Settings) -> dict[str, Any]:
    camera = _load_camera_or_404(db, camera_id)
    if not camera.is_enabled:
        raise AppError(409, "CAMERA_DISABLED", "Enable the camera before testing")

    acquire_camera_test_slot(camera.id)
    try:
        vs = camera.video_source
        protocol = vs.protocol if vs else "RTSP"
        secret_payload: dict[str, Any] | None = None
        if vs and vs.protected_config:
            secret_payload = decrypt_secret_payload(vs.protected_config.ciphertext, settings)

        media_path: Path | None = None
        if vs and vs.upload_media and vs.upload_media.is_active:
            store = build_media_store(settings)
            try:
                media_path = store.resolve_path("video", vs.upload_media.storage_key)
            except InvalidStorageKeyError:
                media_path = None

        return {
            "camera_db_id": camera.id,
            "camera_code": camera.camera_code,
            "source_type": camera.source_type,
            "source_mode": camera.source_mode,
            "protocol": protocol,
            "secret_payload": secret_payload,
            "media_path": media_path,
        }
    except Exception:
        release_camera_test_slot(camera.id)
        raise


def finalize_camera_test(
    db: Session,
    camera_id: int,
    probe_result: ProbeResult,
    actor: User,
) -> CameraTestResponse:
    camera = _load_camera_or_404(db, camera_id)
    tested_at = utc_now()

    camera.status = probe_result.status
    camera.last_tested_at = tested_at
    camera.last_test_message = probe_result.message
    camera.updated_at = tested_at

    record_audit_log(
        db,
        user_id=actor.id,
        action="CAMERA_TESTED",
        entity_type="camera",
        entity_id=camera.camera_code,
        details={
            "status": probe_result.status,
            "message": probe_result.message,
            "latency_ms": probe_result.latency_ms,
        },
    )
    db.commit()

    details_out = ProbeDetails(**probe_result.details) if probe_result.details else None
    return CameraTestResponse(
        status=probe_result.status,
        message=probe_result.message,
        latency_ms=probe_result.latency_ms,
        details=details_out,
        tested_at=to_utc_iso(tested_at) or "",
    )


def validate_upload_preconditions(db: Session, camera_id: int, filename: str | None) -> tuple[Camera, str]:
    camera = _load_camera_or_404(db, camera_id)
    if getattr(camera, "is_system", False):
        raise AppError(403, "SYSTEM_CAMERA_READONLY", "System virtual cameras cannot be modified.")
    if camera.source_mode != "RECORDED":
        raise AppError(
            422,
            "INVALID_SOURCE_MODE",
            "Only cameras with source_mode RECORDED accept video uploads.",
            {"file": "Video upload is only allowed for RECORDED cameras."},
        )

    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTENSIONS:
        raise AppError(
            422,
            "INVALID_FILE_EXTENSION",
            f"Unsupported video file extension. Allowed: {', '.join(sorted(ALLOWED_VIDEO_EXTENSIONS))}.",
            {"file": "Allowed extensions: .mp4, .avi, .mkv, .mov"},
        )
    return camera, ext


async def stream_upload_to_temp(
    file: UploadFile,
    dest: MediaStore | Path,
    max_upload_mb: int,
) -> tuple[Path, int, str]:
    if isinstance(dest, MediaStore):
        temp_path = dest.allocate_temp_path("video", prefix=".upload-")
    else:
        dest.mkdir(parents=True, exist_ok=True)
        temp_path = dest / f".upload-{uuid.uuid4().hex}.tmp"
    max_bytes = max(1, int(max_upload_mb)) * 1024 * 1024
    sha256 = hashlib.sha256()
    total_bytes = 0

    try:
        with temp_path.open("wb") as out_fh:
            while True:
                chunk = await file.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise AppError(
                        413,
                        "FILE_TOO_LARGE",
                        f"Uploaded video exceeds maximum allowed size of {max_upload_mb} MB.",
                        {"file": f"Maximum upload size is {max_upload_mb} MB."},
                    )
                sha256.update(chunk)
                out_fh.write(chunk)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise

    if total_bytes == 0:
        temp_path.unlink(missing_ok=True)
        raise AppError(422, "EMPTY_FILE", "Uploaded video file is empty.", {"file": "Uploaded file is empty."})

    return temp_path, total_bytes, sha256.hexdigest()


def commit_uploaded_media(
    db: Session,
    *,
    camera_id: int,
    temp_path: Path,
    ext: str,
    size_bytes: int,
    checksum: str,
    original_filename: str | None,
    mime_type: str | None,
    duration_seconds: float | None,
    metadata_json: dict[str, Any] | None = None,
    actor: User,
    settings: Settings,
    gateway: Any = None,
    stream_manager: Any = None,
) -> CameraOut:
    store = build_media_store(settings)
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

    try:
        with _write_lock, immediate_transaction(db, auto_commit=False):
            camera = _load_camera_or_404(db, camera_id)
            vs = camera.video_source
            if vs and vs.upload_media_id:
                old_media = db.scalar(select(MediaObject).where(MediaObject.id == vs.upload_media_id))
                if old_media:
                    old_media.is_active = False

            safe_name = _sanitize_client_filename(original_filename)
            media = MediaObject(
                storage_key=stored_media.storage_key,
                media_type="video",
                mime_type=(mime_type or "video/mp4")[:64],
                size_bytes=stored_media.size_bytes,
                checksum=stored_media.checksum,
                original_filename=safe_name,
                title=safe_name,
                duration_seconds=duration_seconds,
                recording_started_at=None,
                recording_time_unknown=True,
                metadata_json=metadata_json,
                is_active=True,
            )
            db.add(media)
            db.flush()

            if vs is None:
                vs = VideoSource(camera_id=camera.id, protocol="UPLOAD", enabled=camera.is_enabled)
                db.add(vs)
            vs.protocol = "UPLOAD"
            vs.upload_media = media
            vs.upload_media_id = media.id
            vs.masked_url = None
            vs.has_credentials = False

            camera.status = "configured" if camera.is_enabled else "disabled"
            camera.last_tested_at = None
            camera.last_test_message = "Video uploaded; run connectivity test to verify"
            camera.updated_at = utc_now()

            record_audit_log(
                db,
                user_id=actor.id,
                action="CAMERA_SOURCE_UPLOADED",
                entity_type="camera",
                entity_id=camera.camera_code,
                details={
                    "media_id": media.id,
                    "original_filename": safe_name,
                    "size_bytes": stored_media.size_bytes,
                    "duration_seconds": duration_seconds,
                },
            )
            db.commit()
    except Exception:
        db.rollback()
        try:
            store.delete("video", stored_media.storage_key)
        except OSError:
            pass
        raise
    db.expire_all()
    return get_camera(db, camera.id, current_user=actor, gateway=gateway, stream_manager=stream_manager)


def resolve_recorded_video_file(
    db: Session,
    *,
    camera_id: int,
    settings: Settings,
    store: MediaStore | None = None,
) -> tuple[Path, str, int]:
    """Resolve and verify an active uploaded recorded video file for streaming/playback."""
    from app.services import video_service

    camera = _load_camera_or_404(db, camera_id)
    if camera.source_mode != "RECORDED":
        raise AppError(
            409,
            "INVALID_CAMERA_MODE",
            "Video playback is only available for RECORDED cameras.",
        )
    vs = camera.video_source
    mo = vs.upload_media if vs else None
    if mo is None or not mo.is_active or mo.delete_state != "active":
        raise AppError(404, "MEDIA_NOT_FOUND", "No active uploaded video file is attached to this camera.")
    return video_service.resolve_media_video_file_by_object(
        mo,
        settings,
        store=store,
        require_is_active=True,
    )


def get_or_allocate_offline_video_camera(
    db: Session,
    *,
    actor: User,
    settings: Settings,
) -> Camera:
    """Lazily ensure and allocate a free system virtual camera (OFFLINE-VIDEO-1..8) under 'Offline videos'."""
    _ = settings
    ACTIVE = ("starting", "running", "reconnecting", "waiting_for_source", "stopping")

    with _write_lock, immediate_transaction(db, auto_commit=False):
        fac = db.scalar(select(Facility).where(func.lower(Facility.name) == "offline videos"))
        if fac is None:
            fac = Facility(
                name="Offline videos",
                facility_type="other",
                address_label="Local Offline Video Library",
            )
            db.add(fac)
            db.flush()
            record_audit_log(
                db,
                user_id=actor.id,
                action="FACILITY_CREATED",
                entity_type="facility",
                entity_id=fac.id,
                details={"name": fac.name, "facility_type": fac.facility_type, "source": "offline_videos_system"},
            )

        loc = db.scalar(
            select(Location).where(
                Location.facility_id == fac.id,
                func.lower(Location.name) == "offline library",
            )
        )
        if loc is None:
            loc = Location(
                facility_id=fac.id,
                parent_id=None,
                name="Offline Library",
                location_type="room",
                is_active=True,
            )
            db.add(loc)
            db.flush()
        elif not loc.is_active:
            loc.is_active = True
            db.flush()

        existing = {
            c.camera_code.upper(): c
            for c in db.scalars(
                select(Camera)
                .options(joinedload(Camera.location), joinedload(Camera.video_source))
                .where(
                    Camera.is_system.is_(True),
                    Camera.deleted_at.is_(None),
                    Camera.camera_code.like("OFFLINE-VIDEO-%"),
                )
            ).unique().all()
        }
        busy_ids = set(
            int(cid)
            for cid in db.scalars(
                select(ProcessingSession.camera_id).where(ProcessingSession.status.in_(ACTIVE))
            ).all()
        )

        selected: Camera | None = None
        for idx in range(1, 9):
            code = f"OFFLINE-VIDEO-{idx}"
            cam = existing.get(code)
            if cam is None:
                cam = Camera(
                    camera_code=code,
                    name=f"Offline Video {idx}",
                    source_type="CCTV",
                    source_mode="RECORDED",
                    location_id=loc.id,
                    is_enabled=True,
                    is_system=True,
                    status="configured",
                    last_test_message="System virtual camera for offline videos",
                )
                db.add(cam)
                db.flush()
                vs = VideoSource(
                    camera_id=cam.id,
                    protocol="UPLOAD",
                    enabled=True,
                )
                db.add(vs)
                db.flush()
                selected = cam
                break
            if cam.id not in busy_ids:
                selected = cam
                break

        if selected is None:
            selected = existing["OFFLINE-VIDEO-1"]

        db.commit()
        cam_id = int(selected.id)

    db.expire_all()
    return _load_camera_or_404(db, cam_id)


def get_camera_delete_preview_sync(db: Session, camera_id: int) -> CameraDeletePreviewResponse:
    camera = _load_camera_or_404(db, camera_id, include_deleted=True)
    if camera.deleted_at is not None:
        raise AppError(404, "CAMERA_NOT_FOUND", "Camera not found.")

    active_statuses = ("starting", "running", "reconnecting", "waiting_for_source", "stopping")
    detections_count = int(
        db.scalar(select(func.count(Detection.id)).where(Detection.camera_id == camera_id)) or 0
    )
    sessions_count = int(
        db.scalar(select(func.count(ProcessingSession.id)).where(ProcessingSession.camera_id == camera_id)) or 0
    )
    active_sessions_count = int(
        db.scalar(
            select(func.count(ProcessingSession.id)).where(
                ProcessingSession.camera_id == camera_id,
                ProcessingSession.status.in_(active_statuses),
            )
        )
        or 0
    )
    tracks_count = int(db.scalar(select(func.count(Track.id)).where(Track.camera_id == camera_id)) or 0)
    alerts_count = int(db.scalar(select(func.count(Alert.id)).where(Alert.camera_id == camera_id)) or 0)
    samples_count = int(
        db.scalar(select(func.count(DetectionSample.id)).where(DetectionSample.camera_id == camera_id)) or 0
    )
    exclusive_videos = _collect_camera_exclusive_video_ids(
        db,
        camera_id=camera_id,
        video_source=camera.video_source,
    )
    return CameraDeletePreviewResponse(
        camera_id=camera.id,
        camera_code=camera.camera_code,
        name=camera.name,
        is_system=bool(getattr(camera, "is_system", False)),
        detections_count=detections_count,
        sessions_count=sessions_count,
        active_sessions_count=active_sessions_count,
        videos_count=len(exclusive_videos),
        tracks_count=tracks_count,
        alerts_count=alerts_count,
        samples_count=samples_count,
    )


def archive_camera_sync(
    db: Session,
    *,
    camera_id: int,
    actor: User,
    settings: Settings,
    store: MediaStore | None = None,
) -> CameraArchiveDeleteResponse:
    """Default Delete = archive camera cleanly, free camera_code for reuse, keep detections."""
    active_statuses = ("starting", "running", "reconnecting", "waiting_for_source", "stopping")
    stream_active = ("connecting", "connected", "reconnecting")
    captured_video_ids: list[int] = []
    result_data: dict[str, Any] = {}

    with _write_lock, immediate_transaction(db, auto_commit=False):
        camera = _load_camera_or_404(db, camera_id, include_deleted=False)
        if getattr(camera, "is_system", False):
            db.rollback()
            raise AppError(403, "SYSTEM_CAMERA_READONLY", "System virtual cameras cannot be deleted.")

        now = utc_now()
        original_code = camera.original_code or camera.camera_code
        suffix = uuid.uuid4().hex[:8]
        archived_code = f"__DEL_{camera.id}_{suffix}"[:32]

        detections_kept = int(
            db.scalar(select(func.count(Detection.id)).where(Detection.camera_id == camera.id)) or 0
        )

        # Ensure any DB processing/stream rows not yet stopped are cleanly transitioned
        sess_res = db.execute(
            update(ProcessingSession)
            .where(
                ProcessingSession.camera_id == camera.id,
                ProcessingSession.status.in_(active_statuses),
            )
            .values(status="stopped", end_reason="camera_deleted", ended_at=now)
        )
        sessions_stopped = int(sess_res.rowcount or 0)
        db.execute(
            update(StreamSession)
            .where(
                StreamSession.camera_id == camera.id,
                StreamSession.status.in_(stream_active),
            )
            .values(status="ended", end_reason="camera_deleted", ended_at=now)
        )

        # Clear mobile assignments and restricted camera-scope grants
        assign_res = db.execute(delete(CameraAssignment).where(CameraAssignment.camera_id == camera.id))
        assignments_removed = int(assign_res.rowcount or 0)
        scope_res = db.execute(delete(UserCameraAccess).where(UserCameraAccess.camera_id == camera.id))
        scope_removed = int(scope_res.rowcount or 0)

        vs = camera.video_source
        exclusive_video_ids = _collect_camera_exclusive_video_ids(
            db,
            camera_id=camera.id,
            video_source=vs,
        )
        captured_video_ids.extend(exclusive_video_ids)

        if exclusive_video_ids:
            bound_sess_ids = list(
                db.scalars(
                    select(ProcessingSession.id).where(
                        ProcessingSession.camera_id == camera.id,
                        ProcessingSession.upload_media_id.in_(exclusive_video_ids),
                    )
                ).all()
            )
            if bound_sess_ids:
                db.execute(
                    delete(DetectionSample).where(DetectionSample.processing_session_id.in_(bound_sess_ids))
                )
            db.execute(
                update(ProcessingSession)
                .where(
                    ProcessingSession.camera_id == camera.id,
                    ProcessingSession.upload_media_id.in_(exclusive_video_ids),
                )
                .values(upload_media_id=None)
            )
            db.execute(
                update(MediaObject)
                .where(MediaObject.id.in_(exclusive_video_ids))
                .values(
                    delete_state="pending",
                    is_active=False,
                    deleted_at=now,
                    purge_reason="camera_deleted",
                )
            )

        if vs is not None:
            old_protected = vs.protected_config_ref
            vs.upload_media_id = None
            vs.masked_url = None
            vs.has_credentials = False
            vs.protected_config_ref = None
            vs.enabled = False
            if old_protected is not None:
                db.execute(delete(ProtectedConfig).where(ProtectedConfig.id == old_protected))

        camera.original_code = original_code
        camera.camera_code = archived_code
        camera.deleted_at = now
        camera.deleted_by = actor.id
        camera.is_enabled = False
        camera.status = "disabled"
        camera.last_test_message = "Camera deleted"
        camera.updated_at = now

        # Strict non-PII audit entry: IDs & counts only (never camera_code, name, or URL)
        record_audit_log(
            db,
            user_id=actor.id,
            action="camera_deleted",
            entity_type="camera",
            entity_id=str(camera.id),
            details={
                "camera_id": camera.id,
                "detections_kept": detections_kept,
                "sessions_stopped": sessions_stopped,
                "videos_marked": len(exclusive_video_ids),
                "assignments_removed": assignments_removed,
                "scope_removed": scope_removed,
            },
        )
        db.commit()

        result_data = {
            "deleted": True,
            "archived": True,
            "camera_id": camera.id,
            "original_code": original_code,
            "detections_kept": detections_kept,
            "sessions_stopped": sessions_stopped,
            "videos_marked": len(exclusive_video_ids),
            "assignments_removed": assignments_removed,
            "scope_removed": scope_removed,
        }

    if captured_video_ids:
        media_store = store or build_media_store(settings)
        purge_pending_media_sync(db, media_store, media_ids=captured_video_ids)

    return CameraArchiveDeleteResponse(**result_data)
