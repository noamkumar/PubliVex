from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path
import threading
from typing import Any
from urllib.parse import urlsplit

from fastapi import UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.auth.access import CameraScope
from app.config import Settings
from app.database.backend import (
    begin_write as immediate_transaction,
    write_with_retry as run_with_sqlite_retry,
)
from app.database.base import utc_now
from app.errors import AppError
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, MediaObject, VideoSource
from app.models.facility import Facility, Location
from app.models.mobile import CameraAssignment
from app.models.processing import ProcessingSession
from app.models.user import User
from app.schemas.demo import (
    DemoClearVideoResponse,
    DemoPhoneUrlItem,
    DemoQuickPhoneOut,
    DemoQuickVideoOut,
    DemoStatusOut,
)
from app.schemas.detection import LiveOverlaySettingsOut
from app.schemas.processing import ProcessingStartRequest
from app.services import camera_service, processing_service
from app.services.analysis.settings_store import (
    LiveOverlaySettingsManager,
    get_effective_review_policy,
)
from app.services.audit_service import record_audit_log
from app.services.network_info import (
    is_private_or_loopback_ip,
    list_lan_ipv4_interfaces,
)
from app.services.retention_service import purge_pending_media_sync
from app.storage import MediaStorageError, MediaStore, build_media_store
from camera_engine.mobile.gateway import check_webrtc_available
from camera_engine.recorded.validate import validate_recorded_video

DEMO_FACILITY_NAME = "Demo"
DEMO_LOCATION_NAME = "Demo Room"
DEMO_VIDEO_CAMERA_CODE = "DEMO-VIDEO"
DEMO_PHONE_CAMERA_CODE = "DEMO-PHONE"
ACTIVE_PROCESSING_STATUSES = processing_service.ACTIVE_PROCESSING_STATUSES

_write_lock = threading.Lock()


def require_demo_mode(
    db: Session,
    *,
    settings: Settings,
    actor: User,
    gate_name: str,
) -> None:
    if (settings.DEPLOYMENT_MODE or "").strip().lower() == "demo":
        return

    actor_id = int(actor.id)

    def _audit(session: Session) -> None:
        record_audit_log(
            session,
            user_id=actor_id,
            action="OPERATIONAL_MODE_GATE_REFUSED",
            entity_type="demo_mode",
            entity_id=gate_name,
            details={"gate": gate_name, "deployment_mode": settings.DEPLOYMENT_MODE},
        )
        session.flush()

    run_with_sqlite_retry(db, _audit, immediate=True)
    raise AppError(
        403,
        "DEMO_ONLY",
        "Quick Start demo tools are only available when DEPLOYMENT_MODE=demo.",
    )


def require_unrestricted_scope(scope: CameraScope) -> None:
    if scope.is_all:
        return
    raise AppError(
        403,
        "CAMERA_SCOPE_RESTRICTED",
        "Quick Start requires unrestricted camera access.",
    )


def _count_enrolled_persons(db: Session) -> int:
    stmt = (
        select(func.count(func.distinct(Person.id)))
        .join(FaceEmbedding, FaceEmbedding.person_id == Person.id)
        .where(Person.status == "active", FaceEmbedding.is_active.is_(True))
    )
    return int(db.scalar(stmt) or 0)


def _ensure_demo_facility_and_location(session: Session, actor_id: int) -> tuple[Facility, Location]:
    fac = session.scalar(
        select(Facility).where(func.lower(Facility.name) == DEMO_FACILITY_NAME.lower())
    )
    if fac is None:
        fac = Facility(
            name=DEMO_FACILITY_NAME,
            facility_type="other",
            address_label="Local Demonstration Workspace",
        )
        session.add(fac)
        session.flush()
        record_audit_log(
            session,
            user_id=actor_id,
            action="FACILITY_CREATED",
            entity_type="facility",
            entity_id=fac.id,
            details={"name": fac.name, "facility_type": fac.facility_type, "source": "demo_quick_start"},
        )

    loc = session.scalar(
        select(Location).where(
            Location.facility_id == fac.id,
            func.lower(Location.name) == DEMO_LOCATION_NAME.lower(),
        )
    )
    if loc is None:
        loc = Location(
            facility_id=fac.id,
            parent_id=None,
            name=DEMO_LOCATION_NAME,
            location_type="room",
            is_active=True,
        )
        session.add(loc)
        session.flush()
        record_audit_log(
            session,
            user_id=actor_id,
            action="LOCATION_CREATED",
            entity_type="location",
            entity_id=loc.id,
            details={"facility_id": fac.id, "name": loc.name, "location_type": loc.location_type, "source": "demo_quick_start"},
        )
    elif not loc.is_active:
        loc.is_active = True
        session.flush()

    return fac, loc


def resolve_phone_url_bundle(
    settings: Settings,
    *,
    request_base_url: str | None = None,
    forwarded_host: str | None = None,
    forwarded_proto: str | None = None,
    camera_code: str = DEMO_PHONE_CAMERA_CODE,
) -> tuple[list[DemoPhoneUrlItem], str, str | None, list[str], str, str | None]:
    tls_enabled = bool((settings.TLS_CERT_FILE or "").strip() and (settings.TLS_KEY_FILE or "").strip())
    parsed_req = urlsplit((request_base_url or "").strip())
    lan_interfaces = list_lan_ipv4_interfaces(use_cache=False)
    lan_ips = [ip for _iface, ip in lan_interfaces]

    scheme = parsed_req.scheme.lower() if parsed_req.scheme in {"http", "https"} else ("https" if tls_enabled else "http")
    port = parsed_req.port or (443 if scheme == "https" else (80 if parsed_req.scheme == "http" and parsed_req.netloc and ":" not in parsed_req.netloc else int(settings.PORT or 8443)))

    fwd_host_raw = (forwarded_host or "").split(",", 1)[0].strip()
    fwd_proto_raw = (forwarded_proto or "").split(",", 1)[0].strip().lower()
    if fwd_host_raw:
        parsed_fwd = urlsplit(f"//{fwd_host_raw}")
        fwd_hostname = (parsed_fwd.hostname or "").lower()
        if fwd_hostname and (is_private_or_loopback_ip(fwd_hostname) or fwd_hostname in lan_ips or fwd_hostname == (parsed_req.hostname or "").lower()):
            if fwd_proto_raw in {"http", "https"}:
                scheme = fwd_proto_raw
            if parsed_fwd.port:
                port = int(parsed_fwd.port)
            elif fwd_proto_raw == "https":
                port = 443
            elif fwd_proto_raw == "http":
                port = 80

    phone_path = f"/mobile-camera?camera={camera_code}"

    def _fmt_url(host: str) -> str:
        default_port = (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
        port_part = "" if default_port else f":{port}"
        return f"{scheme}://{host}{port_part}{phone_path}"

    urls: list[DemoPhoneUrlItem] = []
    seen_urls: set[str] = set()

    def _add(label: str, url: str, *, interface: str | None = None, ip: str | None = None) -> None:
        if url in seen_urls:
            return
        seen_urls.add(url)
        urls.append(DemoPhoneUrlItem(label=label, url=url, interface=interface, ip=ip))

    public_frontend = settings.effective_public_frontend_url
    if public_frontend:
        _add("Configured Public URL", f"{public_frontend}{phone_path}")

    for iface_name, ip_str in lan_interfaces:
        _add(f"{iface_name} ({ip_str})", _fmt_url(ip_str), interface=iface_name, ip=ip_str)

    if not urls:
        req_host = parsed_req.hostname or "localhost"
        _add("Local Host", _fmt_url(req_host))

    qr_url = urls[0].url
    https_note: str | None = None
    if not public_frontend and scheme == "http" and not qr_url.startswith("http://localhost") and not qr_url.startswith("http://127.0.0.1"):
        https_note = (
            "Mobile browsers require HTTPS (or a local TLS certificate) to access the phone camera on LAN IP addresses. "
            "Open the frontend over HTTPS on LAN or configure PUBLIC_FRONTEND_URL / TLS_CERT_FILE."
        )
    return urls, qr_url, https_note, lan_ips, phone_path, (public_frontend or None)


def enumerate_phone_urls(
    settings: Settings,
    *,
    request_base_url: str | None = None,
    camera_code: str = DEMO_PHONE_CAMERA_CODE,
) -> tuple[list[DemoPhoneUrlItem], str, str | None]:
    urls, qr_url, https_note, _lan_ips, _phone_path, _pub = resolve_phone_url_bundle(
        settings,
        request_base_url=request_base_url,
        camera_code=camera_code,
    )
    return urls, qr_url, https_note


async def quick_video_setup_and_start(
    db: Session,
    *,
    file: UploadFile,
    sample_fps: float | None,
    recording_started_at: str | None = None,
    recording_time_unknown: bool = True,
    actor: User,
    scope: CameraScope,
    settings: Settings,
    runtime: Any,
) -> DemoQuickVideoOut:
    require_demo_mode(db, settings=settings, actor=actor, gate_name="quick_video")
    require_unrestricted_scope(scope)

    filename = file.filename or "demo.mp4"
    ext = Path(filename).suffix.lower()
    if ext not in camera_service.ALLOWED_VIDEO_EXTENSIONS:
        raise AppError(
            422,
            "INVALID_FILE_EXTENSION",
            f"Unsupported video file extension. Allowed: {', '.join(sorted(camera_service.ALLOWED_VIDEO_EXTENSIONS))}.",
            {"file": f"Allowed extensions: {', '.join(sorted(camera_service.ALLOWED_VIDEO_EXTENSIONS))}"},
        )

    eff_fps = float(settings.DEMO_VIDEO_SAMPLE_FPS) if sample_fps is None else float(sample_fps)
    if eff_fps < 0.2 or eff_fps > 15.0:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "sample_fps must be between 0.2 and 15.0.",
            {"sample_fps": "Must be between 0.2 and 15.0."},
        )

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

    # Close read snapshot before checking/stopping any running DEMO-VIDEO session
    if db.in_transaction():
        db.commit()

    existing_cam = db.scalar(
        select(Camera).where(
            func.upper(Camera.camera_code) == DEMO_VIDEO_CAMERA_CODE,
            Camera.deleted_at.is_(None),
        )
    )
    if existing_cam is not None:
        live_proc = runtime.stream_manager.get_camera_processing_summary(existing_cam.id)
        has_db_active = (
            db.scalar(
                select(ProcessingSession.id).where(
                    ProcessingSession.camera_id == existing_cam.id,
                    ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
                )
            )
            is not None
        )
        if live_proc.get("session_id") or has_db_active:
            try:
                await processing_service.stop_processing(
                    db,
                    camera_id=existing_cam.id,
                    actor=actor,
                    runtime=runtime,
                )
            except Exception:
                pass
        if getattr(runtime, "frame_hub", None) is not None:
            runtime.frame_hub.clear_camera_overlays(existing_cam.id)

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
        raise AppError(500, "VIDEO_STORAGE_ERROR", "Unable to store uploaded demo video file cleanly.") from exc

    old_media_id: int | None = None
    actor_id = int(actor.id)
    guessed_mime, _ = mimetypes.guess_type(f"video{ext}")
    mime_type = (file.content_type or guessed_mime or "video/mp4")[:64]

    safe_orig = camera_service._sanitize_client_filename(filename)  # noqa: SLF001
    from app.services import video_service

    parsed_start_dt = video_service._parse_validated_iso_utc(recording_started_at, settings=settings)  # noqa: SLF001
    eff_unknown = bool(recording_time_unknown) if parsed_start_dt is None else False
    meta_dict = dict(validation.details or {})

    def _upsert_tx(session: Session) -> int:
        nonlocal old_media_id
        _fac, loc = _ensure_demo_facility_and_location(session, actor_id)
        cam = session.scalar(
            select(Camera)
            .options(joinedload(Camera.video_source))
            .where(
                func.upper(Camera.camera_code) == DEMO_VIDEO_CAMERA_CODE,
                Camera.deleted_at.is_(None),
            )
        )

        media = MediaObject(
            storage_key=stored_media.storage_key,
            media_type="video",
            mime_type=mime_type,
            size_bytes=stored_media.size_bytes,
            checksum=stored_media.checksum,
            original_filename=safe_orig,
            title=safe_orig,
            duration_seconds=validation.duration_seconds,
            recording_started_at=parsed_start_dt,
            recording_time_unknown=eff_unknown,
            metadata_json=meta_dict,
            is_active=True,
            delete_state="active",
        )
        session.add(media)
        session.flush()

        now = utc_now()
        if cam is None:
            cam = Camera(
                camera_code=DEMO_VIDEO_CAMERA_CODE,
                name="Demo Video",
                source_type="CCTV",
                source_mode="RECORDED",
                location_id=loc.id,
                is_enabled=True,
                status="online",
                last_tested_at=now,
                last_test_message="Demo video ready",
            )
            session.add(cam)
            session.flush()
            vs = VideoSource(
                camera_id=cam.id,
                protocol="UPLOAD",
                upload_media_id=media.id,
                sample_fps=eff_fps,
                max_frame_side=settings.MAX_FRAME_SIDE,
                enabled=True,
            )
            session.add(vs)
        else:
            vs = cam.video_source
            if vs is not None and vs.upload_media_id:
                prev = session.get(MediaObject, vs.upload_media_id)
                if prev is not None and prev.id != media.id:
                    prev.is_active = False
                    prev.delete_state = "pending"
                    prev.deleted_at = now
                    prev.purge_reason = "demo_quick_video_replaced"
                    old_media_id = int(prev.id)
            cam.source_type = "CCTV"
            cam.source_mode = "RECORDED"
            cam.location_id = loc.id
            cam.is_enabled = True
            cam.status = "online"
            cam.last_tested_at = now
            cam.last_test_message = "Demo video ready"
            cam.updated_at = now
            if vs is None:
                vs = VideoSource(
                    camera_id=cam.id,
                    protocol="UPLOAD",
                    upload_media_id=media.id,
                    sample_fps=eff_fps,
                    max_frame_side=settings.MAX_FRAME_SIDE,
                    enabled=True,
                )
                session.add(vs)
            else:
                vs.protocol = "UPLOAD"
                vs.upload_media = media
                vs.upload_media_id = media.id
                vs.masked_url = None
                vs.has_credentials = False
                vs.sample_fps = eff_fps
                vs.enabled = True

        # IDs and sizes only (never log client filename)
        record_audit_log(
            session,
            user_id=actor_id,
            action="demo_quick_video_started",
            entity_type="camera",
            entity_id=cam.camera_code,
            details={
                "camera_id": cam.id,
                "media_id": media.id,
                "size_bytes": stored_media.size_bytes,
                "duration_seconds": validation.duration_seconds,
                "sample_fps": eff_fps,
            },
        )
        session.flush()
        return int(cam.id)

    try:
        with _write_lock:
            cam_id = run_with_sqlite_retry(db, _upsert_tx, immediate=True)
    except Exception:
        try:
            store.delete("video", stored_media.storage_key)
        except OSError:
            pass
        raise

    if old_media_id is not None:
        purge_pending_media_sync(db, store, media_ids=[old_media_id])

    sess_out = await processing_service.start_processing(
        db,
        camera_id=cam_id,
        payload=ProcessingStartRequest(
            sample_fps=eff_fps,
            playback_speed=1.0,
            recording_started_at=recording_started_at if not eff_unknown else None,
            recording_time_unknown=eff_unknown,
            analysis_enabled=True,
        ),
        actor=actor,
        settings=settings,
        runtime=runtime,
    )

    if db.in_transaction():
        db.commit()
    db.expire_all()
    cam_out = camera_service.get_camera(
        db,
        cam_id,
        current_user=actor,
        gateway=runtime.gateway,
        stream_manager=runtime.stream_manager,
    )
    enrolled_count = _count_enrolled_persons(db)
    proc_sum = dict(runtime.stream_manager.get_camera_processing_summary(cam_id))
    if getattr(runtime, "analysis_scheduler", None) is not None:
        proc_sum["analysis"] = runtime.analysis_scheduler.get_camera_analysis_summary(cam_id)

    return DemoQuickVideoOut(
        camera_id=cam_id,
        camera_code=cam_out.camera_id,
        session_id=sess_out.id,
        status=sess_out.status,
        sample_fps=eff_fps,
        enrolled_person_count=enrolled_count,
        stream_video_url=f"/api/cameras/{cam_id}/video",
        camera=cam_out,
        processing=proc_sum,
        message="Demo video uploaded and analysis started.",
    )


async def clear_quick_video(
    db: Session,
    *,
    actor: User,
    scope: CameraScope,
    settings: Settings,
    runtime: Any,
) -> DemoClearVideoResponse:
    require_demo_mode(db, settings=settings, actor=actor, gate_name="clear_quick_video")
    require_unrestricted_scope(scope)

    cam = db.scalar(
        select(Camera).where(
            func.upper(Camera.camera_code) == DEMO_VIDEO_CAMERA_CODE,
            Camera.deleted_at.is_(None),
        )
    )
    if cam is None:
        return DemoClearVideoResponse(
            cleared=False,
            message="No quick demo video camera exists.",
        )

    cam_id = int(cam.id)
    live_proc = runtime.stream_manager.get_camera_processing_summary(cam_id)
    has_db_active = (
        db.scalar(
            select(ProcessingSession.id).where(
                ProcessingSession.camera_id == cam_id,
                ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
            )
        )
        is not None
    )
    if live_proc.get("session_id") or has_db_active:
        try:
            await processing_service.stop_processing(
                db,
                camera_id=cam_id,
                actor=actor,
                runtime=runtime,
            )
        except Exception:
            pass

    if getattr(runtime, "frame_hub", None) is not None:
        runtime.frame_hub.clear_camera_overlays(cam_id)

    actor_id = int(actor.id)

    def _clear_tx(session: Session) -> list[int]:
        cam_row = session.scalar(
            select(Camera)
            .options(joinedload(Camera.video_source))
            .where(Camera.id == cam_id)
        )
        if cam_row is None:
            return []
        now = utc_now()
        marked_ids: list[int] = []
        vs = cam_row.video_source
        if vs is not None and vs.upload_media_id is not None:
            m_obj = session.get(MediaObject, vs.upload_media_id)
            if m_obj is not None:
                m_obj.is_active = False
                m_obj.delete_state = "pending"
                m_obj.deleted_at = now
                m_obj.purge_reason = "demo_quick_video_cleared"
                marked_ids.append(int(m_obj.id))
            vs.upload_media_id = None
            vs.enabled = False
        cam_row.is_enabled = False
        cam_row.status = "disabled"
        cam_row.last_test_message = "Demo video cleared"
        cam_row.updated_at = now
        record_audit_log(
            session,
            user_id=actor_id,
            action="demo_quick_video_cleared",
            entity_type="camera",
            entity_id=cam_row.camera_code,
            details={"camera_id": cam_id, "marked_media_count": len(marked_ids)},
        )
        session.flush()
        return marked_ids

    with _write_lock:
        marked_ids = run_with_sqlite_retry(db, _clear_tx, immediate=True)

    store: MediaStore = getattr(runtime, "media_store", None) or build_media_store(settings)
    purge_res = {"purged": 0, "failed": 0}
    if marked_ids:
        purge_res = purge_pending_media_sync(db, store, media_ids=marked_ids)

    return DemoClearVideoResponse(
        cleared=True,
        camera_id=cam_id,
        camera_code=DEMO_VIDEO_CAMERA_CODE,
        media_purged=int(purge_res.get("purged") or 0),
        media_pending=int(purge_res.get("failed") or 0),
        message="Demo video stopped and deleted.",
    )


async def quick_phone_setup_and_start(
    db: Session,
    *,
    sample_fps: float | None,
    request_base_url: str | None,
    forwarded_host: str | None = None,
    forwarded_proto: str | None = None,
    actor: User,
    scope: CameraScope,
    settings: Settings,
    runtime: Any,
) -> DemoQuickPhoneOut:
    require_demo_mode(db, settings=settings, actor=actor, gate_name="quick_phone")
    require_unrestricted_scope(scope)

    webrtc_ok, webrtc_err = check_webrtc_available()
    if not webrtc_ok:
        raise AppError(
            503,
            "WEBRTC_UNAVAILABLE",
            f"Mobile WebRTC streaming is unavailable on this server ({webrtc_err}).",
        )

    eff_fps = float(settings.DEFAULT_SAMPLE_FPS) if sample_fps is None else float(sample_fps)
    if eff_fps < 0.2 or eff_fps > 15.0:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "sample_fps must be between 0.2 and 15.0.",
            {"sample_fps": "Must be between 0.2 and 15.0."},
        )

    actor_id = int(actor.id)

    def _upsert_phone_tx(session: Session) -> int:
        _fac, loc = _ensure_demo_facility_and_location(session, actor_id)
        cam = session.scalar(
            select(Camera)
            .options(joinedload(Camera.video_source))
            .where(
                func.upper(Camera.camera_code) == DEMO_PHONE_CAMERA_CODE,
                Camera.deleted_at.is_(None),
            )
        )
        now = utc_now()
        if cam is None:
            cam = Camera(
                camera_code=DEMO_PHONE_CAMERA_CODE,
                name="Demo Phone",
                source_type="MOBILE",
                source_mode="LIVE",
                location_id=loc.id,
                is_enabled=True,
                status="offline",
                last_test_message="Waiting for phone stream",
            )
            session.add(cam)
            session.flush()
            vs = VideoSource(
                camera_id=cam.id,
                protocol="WEBRTC",
                sample_fps=eff_fps,
                max_frame_side=settings.MAX_FRAME_SIDE,
                enabled=True,
            )
            session.add(vs)
        else:
            cam.source_type = "MOBILE"
            cam.source_mode = "LIVE"
            cam.location_id = loc.id
            cam.is_enabled = True
            cam.updated_at = now
            if cam.video_source is None:
                session.add(
                    VideoSource(
                        camera_id=cam.id,
                        protocol="WEBRTC",
                        sample_fps=eff_fps,
                        max_frame_side=settings.MAX_FRAME_SIDE,
                        enabled=True,
                    )
                )
            else:
                cam.video_source.protocol = "WEBRTC"
                cam.video_source.sample_fps = eff_fps
                cam.video_source.enabled = True

        # Ensure actor + active unrestricted operators/admins can open /mobile-camera?camera=DEMO-PHONE
        existing_user_ids = {
            int(uid)
            for uid in session.scalars(
                select(CameraAssignment.user_id).where(CameraAssignment.camera_id == cam.id)
            ).all()
        }
        eligible_users = list(
            session.scalars(
                select(User).where(
                    User.is_active.is_(True),
                    (User.role == "admin") | (User.camera_scope == "all"),
                )
            ).all()
        )
        for u in eligible_users:
            if u.role in {"admin", "operator"} and int(u.id) not in existing_user_ids:
                session.add(
                    CameraAssignment(
                        camera_id=cam.id,
                        user_id=u.id,
                        assigned_by=actor_id,
                    )
                )
        if actor_id not in existing_user_ids and not any(int(u.id) == actor_id for u in eligible_users):
            session.add(CameraAssignment(camera_id=cam.id, user_id=actor_id, assigned_by=actor_id))

        session.flush()
        return int(cam.id)

    with _write_lock:
        cam_id = run_with_sqlite_retry(db, _upsert_phone_tx, immediate=True)

    live_proc = runtime.stream_manager.get_camera_processing_summary(cam_id)
    active_row = db.scalar(
        select(ProcessingSession)
        .options(joinedload(ProcessingSession.user))
        .where(
            ProcessingSession.camera_id == cam_id,
            ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES),
        )
        .order_by(ProcessingSession.started_at.desc())
    )
    if live_proc.get("session_id") and active_row is not None:
        session_id = str(active_row.id)
        sess_status = str(live_proc.get("state") or active_row.status)
    else:
        sess_out = await processing_service.start_processing(
            db,
            camera_id=cam_id,
            payload=ProcessingStartRequest(sample_fps=eff_fps, analysis_enabled=True),
            actor=actor,
            settings=settings,
            runtime=runtime,
            allow_waiting_for_mobile=True,
        )
        session_id = sess_out.id
        sess_status = sess_out.status

    def _audit_phone(session: Session) -> None:
        record_audit_log(
            session,
            user_id=actor_id,
            action="demo_quick_phone_started",
            entity_type="camera",
            entity_id=DEMO_PHONE_CAMERA_CODE,
            details={"camera_id": cam_id, "session_id": session_id, "status": sess_status},
        )
        session.flush()

    run_with_sqlite_retry(db, _audit_phone, immediate=True)

    if db.in_transaction():
        db.commit()
    db.expire_all()
    cam_out = camera_service.get_camera(
        db,
        cam_id,
        current_user=actor,
        gateway=runtime.gateway,
        stream_manager=runtime.stream_manager,
    )
    enrolled_count = _count_enrolled_persons(db)
    proc_sum = dict(runtime.stream_manager.get_camera_processing_summary(cam_id))
    if getattr(runtime, "analysis_scheduler", None) is not None:
        proc_sum["analysis"] = runtime.analysis_scheduler.get_camera_analysis_summary(cam_id)

    urls, qr_url, https_note, lan_ips, phone_path, public_frontend = resolve_phone_url_bundle(
        settings,
        request_base_url=request_base_url,
        forwarded_host=forwarded_host,
        forwarded_proto=forwarded_proto,
        camera_code=DEMO_PHONE_CAMERA_CODE,
    )
    return DemoQuickPhoneOut(
        camera_id=cam_id,
        camera_code=cam_out.camera_id,
        session_id=session_id,
        status=sess_status,
        sample_fps=eff_fps,
        enrolled_person_count=enrolled_count,
        urls=urls,
        qr_url=qr_url,
        lan_ips=lan_ips,
        phone_path=phone_path,
        public_frontend_url=public_frontend,
        https_note=https_note,
        requires_login=True,
        camera=cam_out,
        processing=proc_sum,
        message="Demo phone camera is ready and waiting for your phone to connect.",
    )


def get_demo_status(
    db: Session,
    *,
    request_base_url: str | None,
    forwarded_host: str | None = None,
    forwarded_proto: str | None = None,
    actor: User,
    scope: CameraScope,
    settings: Settings,
    runtime: Any,
) -> DemoStatusOut:
    require_demo_mode(db, settings=settings, actor=actor, gate_name="demo_status")

    overlay_mgr = getattr(runtime, "overlay_settings_manager", None) or LiveOverlaySettingsManager(settings)
    overlay_dict = overlay_mgr.ensure_loaded(runtime.session_factory).as_dict()
    review_policy = get_effective_review_policy(db, settings)
    enrolled_count = _count_enrolled_persons(db)
    active_cam_count = int(
        db.scalar(
            select(func.count(Camera.id)).where(
                Camera.is_enabled.is_(True),
                Camera.is_system.is_(False),
                Camera.deleted_at.is_(None),
            )
        )
        or 0
    )

    def _cam_bundle(code: str) -> tuple[Any, dict[str, Any] | None]:
        cam = db.scalar(
            select(Camera).where(
                func.upper(Camera.camera_code) == code,
                Camera.deleted_at.is_(None),
            )
        )
        if cam is None or not scope.allows(cam.id):
            return None, None
        cam_out = camera_service.get_camera(
            db,
            cam.id,
            current_user=actor,
            gateway=runtime.gateway,
            stream_manager=runtime.stream_manager,
        )
        proc = dict(runtime.stream_manager.get_camera_processing_summary(cam.id))
        if getattr(runtime, "analysis_scheduler", None) is not None:
            proc["analysis"] = runtime.analysis_scheduler.get_camera_analysis_summary(cam.id)
        return cam_out, proc

    ph_cam, ph_proc = _cam_bundle(DEMO_PHONE_CAMERA_CODE)
    urls, qr_url, https_note, lan_ips, phone_path, public_frontend = resolve_phone_url_bundle(
        settings,
        request_base_url=request_base_url,
        forwarded_host=forwarded_host,
        forwarded_proto=forwarded_proto,
        camera_code=DEMO_PHONE_CAMERA_CODE,
    )

    return DemoStatusOut(
        deployment_mode=settings.DEPLOYMENT_MODE,
        demo_available=True,
        review_policy=review_policy,
        live_overlay=LiveOverlaySettingsOut(**overlay_dict),
        enrolled_person_count=enrolled_count,
        active_camera_count=active_cam_count,
        max_active_sources=None,
        quick_video_camera=None,
        quick_video_processing=None,
        quick_phone_camera=ph_cam,
        quick_phone_processing=ph_proc,
        phone_urls=urls,
        phone_qr_url=qr_url,
        lan_ips=lan_ips,
        phone_path=phone_path,
        camera_code=DEMO_PHONE_CAMERA_CODE,
        public_frontend_url=public_frontend,
        https_note=https_note,
    )
