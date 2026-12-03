from __future__ import annotations

import hashlib
import mimetypes
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from fastapi import UploadFile
from sqlalchemy import func, or_, select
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
from app.models.facility import Facility, Location
from app.models.floor_plan import CameraPlacement, FloorPlan
from app.models.mobile import CameraAssignment
from app.models.user import User
from app.schemas.camera import (
    CameraClockUpdate,
    CameraCreate,
    CameraOut,
    CameraTestResponse,
    CameraUpdate,
    FacilityRef,
    LocationRef,
    MediaRef,
    PlacementRef,
    ProbeDetails,
    SourceOut,
)
from app.schemas.mobile import AssignedOperatorOut, StreamSummaryOut
from app.schemas.processing import ProcessingSummaryOut
from app.services.audit_service import record_audit_log
from app.services.facility_service import build_location_path
from app.services.floorplan_service import evaluate_placement_status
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


def _enforce_active_source_limit(
    db: Session,
    settings: Settings,
    will_be_enabled: bool,
    exclude_camera_id: int | None = None,
) -> None:
    if not will_be_enabled:
        return
    stmt = select(func.count(Camera.id)).where(Camera.is_enabled.is_(True))
    if exclude_camera_id is not None:
        stmt = stmt.where(Camera.id != exclude_camera_id)
    enabled_count = db.scalar(stmt) or 0
    if enabled_count >= settings.MAX_ACTIVE_SOURCES:
        raise AppError(
            409,
            "ACTIVE_SOURCE_LIMIT",
            f"Maximum of {settings.MAX_ACTIVE_SOURCES} enabled cameras reached. Disable another camera or save as disabled.",
            {"is_enabled": f"Maximum of {settings.MAX_ACTIVE_SOURCES} enabled cameras reached."},
        )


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
    assignments_override: list[tuple[CameraAssignment, User]] | None = None,
    placement_override: tuple[CameraPlacement | None, FloorPlan | None] | None = None,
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
        processing_dict = stream_manager.get_camera_processing_summary(camera.id)
        processing_out = ProcessingSummaryOut(**processing_dict)

    if placement_override is not None:
        pl_row, fp_row = placement_override
    else:
        pl_row = db.scalar(select(CameraPlacement).where(CameraPlacement.camera_id == camera.id))
        fp_row = db.get(FloorPlan, pl_row.floor_plan_id) if pl_row is not None else None
    eval_pl = evaluate_placement_status(camera, pl_row, fp_row, by_id)
    placement_out = PlacementRef(**eval_pl)

    return CameraOut(
        id=camera.id,
        camera_id=camera.camera_code,
        name=camera.name,
        source_type=camera.source_type,
        source_mode=camera.source_mode,
        is_enabled=camera.is_enabled,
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
        placement=placement_out,
    )


def _load_camera_or_404(db: Session, camera_id: int) -> Camera:
    cam = db.scalar(
        select(Camera)
        .options(
            joinedload(Camera.location),
            joinedload(Camera.video_source).joinedload(VideoSource.upload_media),
            joinedload(Camera.video_source).joinedload(VideoSource.protected_config),
        )
        .where(Camera.id == camera_id)
    )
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
) -> list[CameraOut]:
    stmt = (
        select(Camera)
        .join(Location, Camera.location_id == Location.id)
        .options(
            joinedload(Camera.location),
            joinedload(Camera.video_source).joinedload(VideoSource.upload_media),
        )
    )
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
    pl_rows = (
        list(db.scalars(select(CameraPlacement).where(CameraPlacement.camera_id.in_(cam_ids))).all())
        if cam_ids
        else []
    )
    fp_ids = sorted({p.floor_plan_id for p in pl_rows})
    fp_map = (
        {fp.id: fp for fp in db.scalars(select(FloorPlan).where(FloorPlan.id.in_(fp_ids))).all()}
        if fp_ids
        else {}
    )
    pl_by_cam = {p.camera_id: (p, fp_map.get(p.floor_plan_id)) for p in pl_rows}
    return [
        serialize_camera(
            db,
            cam,
            current_user=current_user,
            gateway=gateway,
            stream_manager=stream_manager,
            assignments_override=assignments_map.get(cam.id, []),
            placement_override=pl_by_cam.get(cam.id, (None, None)),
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
) -> CameraOut:
    if current_user is not None:
        load_camera_scope(db, current_user).require_camera(camera_id)
    return serialize_camera(
        db,
        _load_camera_or_404(db, camera_id),
        current_user=current_user,
        gateway=gateway,
        stream_manager=stream_manager,
    )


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
        dup = db.scalar(select(Camera).where(func.upper(Camera.camera_code) == payload.camera_code))
        if dup:
            db.rollback()
            raise AppError(
                409,
                "DUPLICATE_CAMERA_CODE",
                f'Camera ID "{payload.camera_code}" already exists.',
                {"camera_code": f'Camera ID "{payload.camera_code}" already exists.'},
            )

        _validate_location_for_camera(db, payload.facility_id, payload.location_id)
        _enforce_active_source_limit(db, settings, payload.is_enabled)

        protocol, masked_url, has_credentials, secret_payload = _resolve_source_config(
            source_type=payload.source_type,
            source_mode=payload.source_mode,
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
        initial_msg = "No video uploaded" if (payload.source_mode == "RECORDED" and payload.is_enabled) else None

        camera = Camera(
            camera_code=payload.camera_code,
            name=payload.name,
            source_type=payload.source_type,
            source_mode=payload.source_mode,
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
        if next_enabled and not camera.is_enabled:
            _enforce_active_source_limit(db, settings, True, exclude_camera_id=camera.id)

        next_type = payload.source_type or camera.source_type
        next_mode = payload.source_mode or camera.source_mode
        if gateway is not None and gateway.get_session_info(camera.id) is not None:
            if next_type != camera.source_type or next_mode != camera.source_mode:
                db.rollback()
                raise AppError(
                    409,
                    "STREAM_ACTIVE",
                    "Stop or release the active mobile stream before changing camera source type or mode.",
                )

        stream_changed = any(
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
        )

        vs = camera.video_source
        if stream_changed:
            protocol, masked_url, has_credentials, secret_payload = _resolve_source_config(
                source_type=next_type,
                source_mode=next_mode,
                protocol=payload.protocol,
                stream_url=payload.stream_url,
                host=payload.host,
                port=payload.port,
                username=payload.username,
                password=payload.password,
                existing_source=vs,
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
            camera.last_test_message = "No video uploaded" if (next_mode == "RECORDED" and not vs.upload_media_id) else None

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

        if enabled and not camera.is_enabled:
            _enforce_active_source_limit(db, settings, True, exclude_camera_id=camera.id)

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
            return ProbeResult(status="error", message="No video uploaded", latency_ms=0, details=None)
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
                duration_seconds=duration_seconds,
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
