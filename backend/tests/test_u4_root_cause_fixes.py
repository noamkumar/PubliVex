from __future__ import annotations

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import threading
import time
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw
import pytest
from sqlalchemy import func, select

from ai_engine.feature_extraction.pipeline import QualityThresholds
from ai_engine.worker import FaceEngineClient, FaceEngineConfig, FakeFaceEngine
from app.database.base import utc_now
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, MediaObject
from app.models.detection import Detection, DetectionSample
from app.models.facility import Facility, Location
from app.models.mobile import CameraAssignment
from app.models.processing import ProcessingSession
from app.models.user import User, UserPermission
from app.services import person_service, retention_service, video_service
from app.services.analysis.event_writer import (
    EventWriter,
    FrameSampleItem,
    FrameSamplesWriteTask,
    _extract_bbox_coords,
)
from app.services.analysis.gallery_cache import GalleryCache
from app.services.analysis.scheduler import AnalysisScheduler
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.biometric_crypto import encrypt_biometric_bytes, encrypt_embedding_vector
from app.services.erasure_service import erase_person_sync
from app.services.frame_hub import FramePreviewHub
from app.services.thumb_cache import get_thumb_cache
from app.storage import MediaStorageError, build_media_store
from camera_engine.frame_bus import FramePacket
from tests.conftest import auth_header


def _uvec(seed: int, dim: int = 512) -> np.ndarray:
    v = np.random.default_rng(seed).normal(0.0, 1.0, size=dim).astype(np.float32)
    v /= np.linalg.norm(v)
    return v


def _make_jpeg_bytes(color: tuple[int, int, int] = (80, 120, 160)) -> bytes:
    img = Image.new("RGB", (240, 240), color)
    draw = ImageDraw.Draw(img)
    draw.ellipse((60, 50, 180, 190), fill=(210, 180, 150))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_mp4(path: Path, *, frames: int = 8, fps: float = 4.0) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), float(fps), (320, 240))
    assert writer.isOpened()
    try:
        for i in range(frames):
            frame = np.full((240, 320, 3), 40 + i * 5, dtype=np.uint8)
            cv2.circle(frame, (160, 120), 48, (200, 180, 150), -1)
            writer.write(frame)
    finally:
        writer.release()
    return path


def _seed_facility_and_camera(
    SessionLocal,
    *,
    code: str,
    source_type: str = "CCTV",
    source_mode: str = "LIVE",
) -> int:
    with SessionLocal() as db:
        fac = db.scalar(select(Facility).limit(1))
        if fac is None:
            fac = Facility(name="U4 Test Site", facility_type="custom")
            db.add(fac)
            db.flush()
        loc = db.scalar(select(Location).where(Location.facility_id == fac.id).limit(1))
        if loc is None:
            loc = Location(facility_id=fac.id, name="Hall A", location_type="zone")
            db.add(loc)
            db.flush()
        cam = Camera(
            camera_code=code,
            name=f"Camera {code}",
            source_type=source_type,
            source_mode=source_mode,
            location_id=loc.id,
            is_enabled=True,
            status="online",
        )
        db.add(cam)
        db.commit()
        return int(cam.id)


def _seed_person(
    SessionLocal,
    settings,
    *,
    case_ref: str,
    display_name: str,
    seed: int = 42,
) -> tuple[int, int, int, str]:
    store = build_media_store(settings)
    jpeg = _make_jpeg_bytes()
    enc = encrypt_biometric_bytes(jpeg, settings)
    stored = store.put_bytes("reference_face", enc, ext="bin")
    emb_bytes = encrypt_embedding_vector(_uvec(seed).astype("<f4").tobytes(), 512, settings)
    with SessionLocal() as db:
        admin_user = db.scalar(select(User).order_by(User.id.asc()).limit(1))
        admin_id = int(admin_user.id)
        p = Person(
            case_ref=case_ref,
            case_type="other",
            display_name=display_name,
            status="active",
            created_by=admin_id,
        )
        db.add(p)
        db.flush()
        mo = MediaObject(
            media_type="reference_face",
            storage_key=stored.storage_key,
            mime_type="application/octet-stream",
            size_bytes=stored.size_bytes,
            checksum=stored.checksum,
            is_encrypted=True,
            is_active=True,
            delete_state="active",
        )
        db.add(mo)
        db.flush()
        emb = FaceEmbedding(
            person_id=p.id,
            source_media_id=mo.id,
            vector_data=emb_bytes,
            dimension=512,
            model_name="buffalo_l/w600k_r50",
            model_version="buffalo_l-fake00000001",
            detector_name="buffalo_l/det_10g",
            detector_version="det_10g",
            alignment_spec="arcface_112_5pt_similarity",
            embedding_normalization="l2",
            similarity_metric="cosine",
            det_score=0.95,
            bbox_json={"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.5},
            quality_json={"quality_ok": True},
            enrolled_by=admin_id,
            authorization_confirmed=True,
            is_active=True,
        )
        db.add(emb)
        db.commit()
        return int(p.id), int(emb.id), int(mo.id), stored.storage_key


def test_part1_cameras_and_bootstrap_preserve_processing_analysis(app_ctx) -> None:
    """ProcessingSummaryOut + /api/cameras + /api/dashboard/bootstrap all keep processing.analysis intact."""
    client = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    runtime = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    cam_id = _seed_facility_and_camera(SessionLocal, code="U4-CCTV-01")

    orig_sum = runtime.stream_manager.get_camera_processing_summary
    orig_an = runtime.analysis_scheduler.get_camera_analysis_summary
    runtime.stream_manager.get_camera_processing_summary = lambda cid: (
        {
            "state": "running",
            "session_id": "sess-u4-1",
            "session_mode": "live_paced",
            "frames_decoded": 20,
            "frames_sampled": 6,
            "frames_dropped": 0,
            "timestamp_anomalies": 0,
            "reconnect_count": 0,
            "actual_fps": 3.0,
        }
        if cid == cam_id
        else orig_sum(cid)
    )
    runtime.analysis_scheduler.get_camera_analysis_summary = lambda cid: (
        {
            "enabled": True,
            "session_id": "sess-u4-1",
            "state": "running",
            "counters": {"frames_analyzed": 6, "candidates_created": 2},
        }
        if cid == cam_id
        else orig_an(cid)
    )
    try:
        cams_res = client.get("/api/cameras", headers=admin_hdr)
        assert cams_res.status_code == 200
        cam_entry = next(c for c in cams_res.json() if c["id"] == cam_id)
        assert cam_entry["processing"]["state"] == "running"
        assert cam_entry["processing"]["analysis"]["enabled"] is True
        assert cam_entry["processing"]["analysis"]["counters"]["frames_analyzed"] == 6

        boot_res = client.get("/api/dashboard/bootstrap", headers=admin_hdr)
        assert boot_res.status_code == 200
        boot = boot_res.json()
        strip_cam = next(c for c in boot["summary"]["camera_strip"] if c["id"] == cam_id)
        rich_cam = next(c for c in boot["cameras"] if c["id"] == cam_id)
        assert strip_cam["processing"]["analysis"]["enabled"] is True
        assert rich_cam["processing"]["analysis"]["enabled"] is True
    finally:
        runtime.stream_manager.get_camera_processing_summary = orig_sum
        runtime.analysis_scheduler.get_camera_analysis_summary = orig_an


def test_part2_mobile_offer_auto_starts_processing_respects_auth_and_reconnect_dedup(
    app_ctx,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mobile offer auto-starts ProcessingSession, enforces NOT_ASSIGNED 403, avoids duplicate sessions on reconnect, and adopts explicit start."""
    client = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    runtime = app_ctx["app"].state.mobile_runtime
    monkeypatch.setenv("TESTING", "1")
    cam_id = _seed_facility_and_camera(SessionLocal, code="U4-MOB-01", source_type="MOBILE", source_mode="LIVE")

    with SessionLocal() as db:
        op_user = db.scalar(select(User).where(User.username == "operator"))
        assert op_user is not None
        op_id = int(op_user.id)
        db.add(CameraAssignment(camera_id=cam_id, user_id=op_id, assigned_by=op_id, assigned_at=utc_now()))
        db.commit()

    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    # 1) Unassigned admin receives 403 NOT_ASSIGNED (auth preserved)
    unassigned_res = client.post(
        f"/api/cameras/{cam_id}/mobile/offer",
        headers=admin_hdr,
        json={"sdp": "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n", "type": "offer"},
    )
    assert unassigned_res.status_code == 403
    assert unassigned_res.json()["error"]["code"] == "NOT_ASSIGNED"

    # 2) Mock WebRTC gateway offer + fake processing start to test auto-start, adopt, 409, and reconnect dedup cleanly
    import app.api.mobile as mobile_api
    import app.services.processing_service as proc_svc

    monkeypatch.setattr(mobile_api, "check_webrtc_available", lambda: (True, None))
    monkeypatch.setattr(proc_svc, "check_webrtc_available", lambda: (True, None))

    gw_state = {"state": "connected", "session_id": "mob-gw-1"}

    async def _fake_offer(**kwargs):
        return {
            "session_id": gw_state["session_id"],
            "camera_id": kwargs["camera_id"],
            "sdp": "v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n",
            "type": "answer",
            "ice_servers": [],
            "resumed": bool(kwargs.get("session_id")),
            "reconnect_count": 1 if kwargs.get("session_id") else 0,
        }

    async def _fake_start_session(**kwargs):
        return {
            "state": "running",
            "session_id": kwargs["session_id"],
            "session_mode": kwargs.get("session_mode", "live_paced"),
            "frames_decoded": 0,
            "frames_sampled": 0,
            "frames_dropped": 0,
            "timestamp_anomalies": 0,
            "reconnect_count": 0,
            "actual_fps": 0.0,
        }

    async def _fake_stop_session(cid, **_kwargs):
        return {"session_id": runtime.auto_started_mobile_sessions.get(cid)}

    fake_fe = FakeFaceEngine()
    orig_fe = runtime.face_engine
    fake_client = FaceEngineClient(testing_fake=fake_fe)
    runtime.face_engine = fake_client
    runtime.analysis_scheduler._face_engine = fake_client  # type: ignore[attr-defined]
    monkeypatch.setattr(runtime.gateway, "accept_publisher_offer", _fake_offer)
    monkeypatch.setattr(runtime.gateway, "get_session_info", lambda cid: dict(gw_state) if cid == cam_id else None)
    monkeypatch.setattr(runtime.stream_manager, "start_session", _fake_start_session)
    monkeypatch.setattr(runtime.stream_manager, "stop_session", _fake_stop_session)
    monkeypatch.setattr(
        runtime.stream_manager,
        "get_session_processing_summary",
        lambda sid: {"state": "running", "session_id": sid, "frames_sampled": 1, "actual_fps": 3.0},
    )

    try:
        # First offer auto-starts ProcessingSession
        off1 = client.post(
            f"/api/cameras/{cam_id}/mobile/offer",
            headers=op_hdr,
            json={"sdp": "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n", "type": "offer"},
        )
        assert off1.status_code == 200, off1.text
        proc_sid = off1.json()["processing_session_id"]
        assert proc_sid is not None

        # Explicit first /processing/start adopts the auto-started session without duplicate
        adopt_res = client.post(f"/api/cameras/{cam_id}/processing/start", headers=op_hdr, json={})
        assert adopt_res.status_code == 200, adopt_res.text
        assert adopt_res.json()["id"] == proc_sid

        # Subsequent duplicate /processing/start enforces 409 ALREADY_PROCESSING
        dup_res = client.post(f"/api/cameras/{cam_id}/processing/start", headers=op_hdr, json={})
        assert dup_res.status_code == 409
        assert dup_res.json()["error"]["code"] == "ALREADY_PROCESSING"

        # Reconnect offer attaches to SAME active ProcessingSession without creating a duplicate row
        off2 = client.post(
            f"/api/cameras/{cam_id}/mobile/offer",
            headers=op_hdr,
            json={"sdp": "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n", "type": "offer", "session_id": "mob-gw-1"},
        )
        assert off2.status_code == 200
        assert off2.json()["processing_session_id"] == proc_sid

        with SessionLocal() as db:
            rows = list(db.scalars(select(ProcessingSession).where(ProcessingSession.camera_id == cam_id)).all())
            assert len(rows) == 1
    finally:
        runtime.face_engine = orig_fe


def test_part3_event_writer_bbox_conversion_and_validation(app_ctx) -> None:
    """_extract_bbox_coords converts {x,y,w,h} to normalized [0,1] (x1,y1,x2,y2) and rejects zero-area/pixel coords."""
    assert _extract_bbox_coords({"x": 0.25, "y": 0.30, "w": 0.20, "h": 0.40}) == (0.25, 0.3, 0.45, 0.7)
    assert _extract_bbox_coords({"x1": 0.1, "y1": 0.2, "x2": 0.5, "y2": 0.6}) == (0.1, 0.2, 0.5, 0.6)
    assert _extract_bbox_coords([0.1, 0.2, 0.5, 0.6]) == (0.1, 0.2, 0.5, 0.6)

    # Boundary tolerance clamped cleanly, pixel/zero-area/NaN rejected
    assert _extract_bbox_coords({"x": -0.01, "y": 0.1, "w": 0.3, "h": 0.4}) == (0.0, 0.1, 0.29, 0.5)
    assert _extract_bbox_coords({"x": 61.0, "y": 228.0, "w": 50.0, "h": 72.0}) is None
    assert _extract_bbox_coords({"x1": 0.0, "y1": 0.0, "x2": 0.0, "y2": 0.0}) is None
    assert _extract_bbox_coords({"x": 0.2, "y": 0.2, "w": 0.0, "h": 0.3}) is None
    assert _extract_bbox_coords({"x1": 0.6, "y1": 0.2, "x2": 0.3, "y2": 0.5}) is None
    assert _extract_bbox_coords({"x": float("nan"), "y": 0.2, "w": 0.2, "h": 0.2}) is None

    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    cam_id = _seed_facility_and_camera(SessionLocal, code="U4-REC-01", source_mode="RECORDED")
    with SessionLocal() as db:
        admin_user = db.scalar(select(User).order_by(User.id.asc()).limit(1))
        admin_id = int(admin_user.id)
        db.add(
            ProcessingSession(
                id="sess-u4-bbox",
                camera_id=cam_id,
                source_type="CCTV",
                source_mode="RECORDED",
                session_mode="batch",
                status="running",
                sample_fps=3.0,
                max_frame_side=640,
                playback_speed=1.0,
                started_at=utc_now(),
                started_by=admin_id,
            )
        )
        db.commit()

    ew = EventWriter(session_factory=SessionLocal, settings=settings)
    written = ew._write_frame_samples_sync(
        FrameSamplesWriteTask(
            session_id="sess-u4-bbox",
            camera_id=cam_id,
            video_time_ms=500.0,
            frame_index=2,
            samples=[
                FrameSampleItem(kind="candidate", bbox_norm={"x": 0.15, "y": 0.25, "w": 0.3, "h": 0.4}, score=0.9),
                FrameSampleItem(kind="no_match", bbox_norm={"x": 0.2, "y": 0.2, "w": 0.0, "h": 0.2}, score=0.1),
            ],
        )
    )
    assert written == 1
    with SessionLocal() as db:
        rows = list(db.scalars(select(DetectionSample).where(DetectionSample.processing_session_id == "sess-u4-bbox")).all())
        assert len(rows) == 1
        assert (rows[0].bbox_x1, rows[0].bbox_y1, rows[0].bbox_x2, rows[0].bbox_y2) == (0.15, 0.25, 0.45, 0.65)


def test_part4_ocr_isolation_and_concurrent_db_pool_safety(
    app_ctx,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OCR uses isolated _ocr_slot without blocking FACE_WORKERS and releases DB connections cleanly under concurrent evidence/thumbnail bursts."""
    monkeypatch.setenv("TESTING", "1")
    ocr_started = threading.Event()
    release_ocr = threading.Event()
    fake = FakeFaceEngine()

    def _slow_ocr(_img, _roi, _df, _tz):
        ocr_started.set()
        release_ocr.wait(timeout=3.0)
        return {"found": False, "ocr_available": True, "lines": []}

    fake._ocr_handler = _slow_ocr
    client_eng = FaceEngineClient(config=FaceEngineConfig(workers=1, max_pending_jobs=1), testing_fake=fake)
    img = np.zeros((120, 160, 3), dtype=np.uint8)

    with ThreadPoolExecutor(max_workers=2) as pool:
        ocr_fut = pool.submit(client_eng.ocr_region, img)
        assert ocr_started.wait(timeout=2.0)
        # Even while OCR is running inside _ocr_slot and max_pending_jobs=1, analyze_rgb runs unblocked on self._slots!
        face_res = client_eng.analyze_rgb(img, QualityThresholds())
        assert "engine" in face_res
        release_ocr.set()
        assert ocr_fut.result(timeout=2.0)["ocr_available"] is True

    # Verify concurrent /evidence, /thumbnail, and /time-overlay/detect never starve QueuePool
    client = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    p_id, _, _, _ = _seed_person(SessionLocal, settings, case_ref="U4-POOL-1", display_name="Pool Person")
    cam_id = _seed_facility_and_camera(SessionLocal, code="U4-POOL-CAM")
    store = build_media_store(settings)
    stored_ev = store.put_bytes("detection_evidence", encrypt_biometric_bytes(_make_jpeg_bytes(), settings), ext="bin")
    with SessionLocal() as db:
        admin_user = db.scalar(select(User).order_by(User.id.asc()).limit(1))
        admin_id = int(admin_user.id)
        ev_mo = MediaObject(
            media_type="detection_evidence",
            storage_key=stored_ev.storage_key,
            mime_type="application/octet-stream",
            checksum=stored_ev.checksum,
            size_bytes=stored_ev.size_bytes,
            is_encrypted=True,
            is_active=True,
            delete_state="active",
        )
        db.add(ev_mo)
        db.flush()
        ps_pool = ProcessingSession(
            id="sess-u4-pool",
            camera_id=cam_id,
            source_type="CCTV",
            source_mode="LIVE",
            session_mode="live_paced",
            status="running",
            sample_fps=3.0,
            max_frame_side=640,
            playback_speed=1.0,
            started_at=utc_now(),
            started_by=admin_id,
        )
        db.add(ps_pool)
        db.flush()
        det = Detection(
            person_id=p_id,
            case_ref_snapshot="U4-POOL-1",
            camera_id=cam_id,
            camera_code_snapshot="U4-POOL-CAM",
            camera_name_snapshot="U4 Pool Cam",
            facility_snapshot="U4 Test Site",
            location_path_snapshot="Hall A",
            processing_session_id="sess-u4-pool",
            media_id=ev_mo.id,
            timestamp_source="server_receive",
            ingested_at=utc_now(),
            similarity_score=0.9,
            threshold_used=0.55,
            model_name="buffalo_l/w600k_r50",
            model_version="buffalo_l-test",
            detector_version="det",
            alignment_spec="arcface",
            face_px=100.0,
            det_score=0.9,
            bbox_json={"bbox_norm": {"x": 0.1, "y": 0.1, "w": 0.3, "h": 0.3}},
            review_status="pending",
        )
        db.add(det)
        db.commit()
        det_id = int(det.id)

    clip = _make_mp4(tmp_path / "ocr_pool.mp4", frames=4)
    with clip.open("rb") as fh:
        up = client.post("/api/videos/upload", headers=admin_hdr, files={"file": ("pool.mp4", fh, "video/mp4")})
    assert up.status_code == 201
    mid = int(up.json()["id"])

    # Fast synthetic OCR to exercise DB release + QueuePool reuse under parallel burst
    import ai_engine.ocr.clock_reader as cr

    monkeypatch.setattr(cr, "is_ocr_available", lambda: True)
    monkeypatch.setattr(app_ctx["app"].state.mobile_runtime.face_engine, "ocr_region", lambda *a, **kw: {"found": False, "ocr_available": True, "lines": []})

    def _hit(kind: str):
        if kind == "ev":
            return client.get(f"/api/detections/{det_id}/evidence?max_side=128", headers=admin_hdr).status_code
        if kind == "th":
            return client.get(f"/api/persons/{p_id}/thumbnail", headers=admin_hdr).status_code
        return client.post(f"/api/videos/{mid}/time-overlay/detect", headers=admin_hdr, json={}).status_code

    work = ["ev"] * 12 + ["th"] * 12 + ["ocr"] * 4
    with ThreadPoolExecutor(max_workers=10) as ex:
        statuses = list(ex.map(_hit, work))
    assert all(s == 200 for s in statuses), statuses


def test_part5_and_part6_real_active_session_ref_photo_permissions_eviction_and_retry(
    app_ctx,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify live/recorded ref-photo person_id gating, biometric_view checks, real active-session eviction, and physical file failure/retry."""
    monkeypatch.setenv("TESTING", "1")
    client = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    runtime = app_ctx["app"].state.mobile_runtime

    p_id, emb_id, _mo_id, skey = _seed_person(SessionLocal, settings, case_ref="U4-EVICT-1", display_name="Evict Real Person", seed=17)
    _seed_person(SessionLocal, settings, case_ref="U4-KEEP-2", display_name="Unmatched Active Person", seed=99)
    cam_id = _seed_facility_and_camera(SessionLocal, code="U4-EVICT-CAM", source_mode="RECORDED")
    admin_hdr = auth_header(client, "admin", "admin123")

    # Create operator without biometric_view
    with SessionLocal() as db:
        nobio = User(username="nobio_op", password_hash="x", role="operator", camera_scope="all", is_active=True, must_change_password=False)
        from app.auth.security import hash_password

        nobio.password_hash = hash_password("OperatorPass123!")
        db.add(nobio)
        db.flush()
        db.add(UserPermission(user_id=nobio.id, permission="processing_control"))
        db.commit()
    nobio_hdr = auth_header(client, "nobio_op", "OperatorPass123!")

    # Create uploaded video + completed session with candidate, uncertain, and no_match samples
    clip = _make_mp4(tmp_path / "rec_overlay.mp4", frames=4)
    with clip.open("rb") as fh:
        up = client.post("/api/videos/upload", headers=admin_hdr, files={"file": ("ovl.mp4", fh, "video/mp4")})
    assert up.status_code == 201
    mid = int(up.json()["id"])

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).order_by(User.id.asc()).limit(1))
        admin_id = int(admin_user.id)
        db.add(
            ProcessingSession(
                id="sess-u4-ovl",
                camera_id=cam_id,
                source_type="CCTV",
                source_mode="RECORDED",
                session_mode="batch",
                upload_media_id=mid,
                status="running",
                sample_fps=3.0,
                max_frame_side=640,
                playback_speed=1.0,
                started_at=utc_now(),
                started_by=admin_id,
                analysis_enabled=True,
                analysis_state="running",
            )
        )
        db.flush()
        db.add_all(
            [
                DetectionSample(processing_session_id="sess-u4-ovl", camera_id=cam_id, person_id=p_id, video_time_ms=100.0, frame_index=1, kind="candidate", score=0.91, bbox_x1=0.1, bbox_y1=0.1, bbox_x2=0.35, bbox_y2=0.4),
                DetectionSample(processing_session_id="sess-u4-ovl", camera_id=cam_id, person_id=p_id, video_time_ms=200.0, frame_index=2, kind="uncertain", uncertain=True, score=0.56, bbox_x1=0.4, bbox_y1=0.1, bbox_x2=0.6, bbox_y2=0.4),
                DetectionSample(processing_session_id="sess-u4-ovl", camera_id=cam_id, person_id=None, video_time_ms=300.0, frame_index=3, kind="no_match", score=0.2, bbox_x1=0.7, bbox_y1=0.1, bbox_x2=0.9, bbox_y2=0.4),
            ]
        )
        db.commit()

    # 1) Authorized viewer receives person_id ONLY on confirmed candidate (NOT on uncertain/no_match); unauthorized viewer gets person_id=None
    ov_auth = client.get(f"/api/videos/{mid}/overlay?session_id=sess-u4-ovl", headers=admin_hdr).json()
    assert ov_auth["frames"][0]["faces"][0]["person_id"] == p_id
    assert ov_auth["frames"][1]["faces"][0]["person_id"] is None  # uncertain must NOT show ref photo
    assert ov_auth["frames"][2]["faces"][0]["person_id"] is None

    ov_nobio = client.get(f"/api/videos/{mid}/overlay?session_id=sess-u4-ovl", headers=nobio_hdr).json()
    assert all(f["person_id"] is None for fr in ov_nobio["frames"] for f in fr["faces"])
    assert client.get(f"/api/persons/{p_id}/thumbnail", headers=nobio_hdr).status_code == 403

    # Warm ThumbCache cleanly and verify exact entry presence
    assert client.get(f"/api/persons/{p_id}/thumbnail", headers=admin_hdr).status_code == 200
    tcache = get_thumb_cache()
    assert any(entry_pid == p_id for (entry_pid, _did, _blob, _etag) in tcache._entries.values())

    # 2) Drive a REAL AnalysisScheduler + FramePreviewHub active session, emit candidate, then evict MID-SESSION
    hub = FramePreviewHub()
    emitted_msgs: list[dict[str, Any]] = []

    async def _cap_result(cid: int, msg: dict[str, Any]) -> None:
        emitted_msgs.append(msg)
        await hub.broadcast_analysis_result(cid, msg)

    match_bytes = _uvec(17).astype("<f4").tobytes()

    class _ActiveFakeEngine:
        def warmup(self):
            return {
                "state": "ready",
                "model_name": "buffalo_l/w600k_r50",
                "model_version": "buffalo_l-fake00000001",
                "dimension": 512,
                "detector_name": "buffalo_l/det_10g",
                "detector_version": "det_10g",
                "alignment_spec": "arcface_112_5pt_similarity",
                "embedding_normalization": "l2",
                "similarity_metric": "cosine",
            }

        def status(self):
            return self.warmup()

        def analyze_frame(self, bgr_image, **_kwargs):
            return {
                "engine": self.warmup(),
                "faces_detected": 1,
                "faces_skipped_cap": 0,
                "timings_ms": {"total": 5.0},
                "faces": [
                    {
                        "bbox": [40.0, 40.0, 140.0, 180.0],
                        "bbox_norm": {"x": 0.125, "y": 0.1667, "w": 0.3125, "h": 0.5833},
                        "landmarks_norm": [],
                        "det_score": 0.94,
                        "face_px": 100.0,
                        "quality_ok": True,
                        "embedding_bytes": match_bytes,
                    }
                ],
            }

    class _EngineWrap:
        def warmup(self):
            return _ActiveFakeEngine().warmup()

        def status(self):
            return _ActiveFakeEngine().status()

        def analyze_frame(self, *args, **kwargs):
            return _ActiveFakeEngine().analyze_frame(*args, **kwargs)

    async def _exercise_live_eviction() -> None:
        gallery_cache = GalleryCache(settings)
        settings_mgr = MatchingSettingsManager(settings)
        ew = EventWriter(session_factory=SessionLocal, settings=settings, media_store=build_media_store(settings))
        scheduler = AnalysisScheduler(
            settings=settings,
            session_factory=SessionLocal,
            face_engine=_EngineWrap(),  # type: ignore[arg-type]
            gallery_cache=gallery_cache,
            settings_manager=settings_mgr,
            event_writer=ew,
            on_analysis_result=_cap_result,
        )
        scheduler.register_session(
            session_id="sess-u4-ovl",
            camera_id=cam_id,
            camera_code="U4-EVICT-CAM",
            source_mode="RECORDED",
            initial_state="running",
            session_mode="batch",
        )
        try:
            frame_a = np.full((240, 320, 3), 90, dtype=np.uint8)
            pkt1 = FramePacket(
                camera_id=cam_id,
                camera_code="U4-EVICT-CAM",
                source_type="CCTV",
                source_mode="RECORDED",
                session_id="sess-u4-ovl",
                seq=1,
                captured_at=utc_now(),
                video_pts_ms=100.0,
                frame_bgr=frame_a,
                width=320,
                height=240,
                original_width=320,
                original_height=240,
                timestamp_known=True,
                timestamp_source="recording_start_plus_pts",
                sampled_mono=1.0,
            )
            await scheduler.enqueue_packet(pkt1)
            await scheduler.drain_session("sess-u4-ovl", timeout=10.0)
            assert len(emitted_msgs) == 1
            assert emitted_msgs[0]["faces"][0]["kind"] == "candidate"
            assert emitted_msgs[0]["faces"][0]["person_id"] == p_id
            assert hub.get_recorded_overlays(cam_id, can_view_biometric=True, session_id="sess-u4-ovl")[0]["faces"][0]["person_id"] == p_id
            assert hub.get_recorded_overlays(cam_id, can_view_biometric=False, session_id="sess-u4-ovl")[0]["faces"][0]["person_id"] is None

            # Deactivate + evict mid-session: DB, gallery cache, ThumbCache, scheduler, AND FramePreviewHub must clear
            def _deact() -> None:
                client.post(f"/api/persons/{p_id}/deactivate", headers=admin_hdr, json={"reason": "test"}).raise_for_status()

            await asyncio.to_thread(_deact)
            assert not any(entry_pid == p_id for (entry_pid, _did, _blob, _etag) in tcache._entries.values())
            scheduler.evict_person(p_id)
            gallery_cache.invalidate()
            hub.evict_person(p_id)
            assert hub.get_recorded_overlays(cam_id, can_view_biometric=True, session_id="sess-u4-ovl")[0]["faces"][0]["person_id"] is None

            # Subsequent frame on the STILL-ACTIVE processing session must NOT match evicted person_id
            frame_b = np.full((240, 320, 3), 130, dtype=np.uint8)
            pkt2 = FramePacket(
                camera_id=cam_id,
                camera_code="U4-EVICT-CAM",
                source_type="CCTV",
                source_mode="RECORDED",
                session_id="sess-u4-ovl",
                seq=2,
                captured_at=utc_now(),
                video_pts_ms=400.0,
                frame_bgr=frame_b,
                width=320,
                height=240,
                original_width=320,
                original_height=240,
                timestamp_known=True,
                timestamp_source="recording_start_plus_pts",
                sampled_mono=2.0,
            )
            await scheduler.enqueue_packet(pkt2)
            await scheduler.drain_session("sess-u4-ovl", timeout=10.0)
            assert len(emitted_msgs) == 2
            assert emitted_msgs[1]["faces"][0]["kind"] == "no_match"
            assert emitted_msgs[1]["faces"][0].get("person_id") is None
        finally:
            await scheduler.stop()

    asyncio.run(_exercise_live_eviction())
    ov_deact = client.get(f"/api/videos/{mid}/overlay?session_id=sess-u4-ovl", headers=admin_hdr).json()
    assert ov_deact["frames"][0]["faces"][0]["person_id"] is None

    # Simulate physical file delete failure -> delete_state='failed', then retry succeeds via purge_pending_media_sync
    store = build_media_store(settings)
    orig_delete = store.delete
    fail_once = {"hit": True}

    def _flaky_delete(kind: str, key: str) -> None:
        if key == skey and fail_once["hit"]:
            fail_once["hit"] = False
            raise MediaStorageError("simulated unlink lock")
        orig_delete(kind, key)

    monkeypatch.setattr(runtime, "media_store", store)
    store.delete = _flaky_delete  # type: ignore[method-assign]
    hub.evict_person(p_id)
    assert hub.get_recorded_overlays(cam_id, can_view_biometric=True, session_id="sess-u4-ovl")[0]["faces"][0]["person_id"] is None

    del_res = client.delete(f"/api/persons/{p_id}?mode=all", headers=admin_hdr)
    assert del_res.status_code == 200
    assert store.exists("reference_face", skey)
    with SessionLocal() as db:
        mo_failed = db.scalar(select(MediaObject).where(MediaObject.storage_key == skey))
        assert mo_failed is not None and mo_failed.delete_state == "failed"
        retry = retention_service.purge_pending_media_sync(db, store)
        assert retry["purged"] == 1
        assert not store.exists("reference_face", skey)
        assert db.scalar(select(MediaObject).where(MediaObject.storage_key == skey)) is None
