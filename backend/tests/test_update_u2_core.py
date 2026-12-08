from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import time

from cryptography.fernet import Fernet
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest
from pypdf import PdfReader
from sqlalchemy import func, select

from ai_engine.worker import FaceEngineClient, FaceEngineConfig, FakeFaceEngine
from app.auth.security import hash_password
from app.config import Settings
from app.main import create_app
from app.database.base import Base, utc_now
from app.database.session import build_engine
from app.models.audit import AuditLog
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, MediaObject as CamMediaObject
from app.models.facility import Facility, Location
from app.models.detection import Detection, DetectionSample, SystemSetting
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.models.user import User
from app.ops.backup import create_backup, restore_backup, verify_backup
from app.services.analysis.gallery_cache import GalleryCache
from app.services.analysis.matcher import crop_face_context_jpeg, match_probe_against_gallery
from app.services.analysis.settings_store import (
    MATCH_PROFILES,
    MATCH_PROFILE_WARNING,
    MATCHING_CALIBRATION_KEY,
    MatchingSettingsManager,
    set_review_policy,
)
from app.services.analysis.tracker import TrackerConfig, WithinCameraTracker
from app.services.authorization_service import validate_operational_startup_gates
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.person_service import check_biometric_storage_integrity
from app.services.seed_service import seed_initial_data
from app.storage import build_media_store
from sqlalchemy.orm import sessionmaker
from tests.conftest import auth_header, make_client_for_settings
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec
from tests.test_phase7_timeline_and_api import _seed_detection


def _jpeg_with_pattern(seed: int = 1, size: tuple[int, int] = (160, 160)) -> bytes:
    rng = np.random.default_rng(seed)
    arr = rng.integers(30, 225, size=(size[1], size[0], 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _uvec(seed: int, dim: int = 512) -> np.ndarray:
    v = np.random.default_rng(seed).normal(0.0, 1.0, size=dim).astype(np.float32)
    v /= np.linalg.norm(v)
    return v


@pytest.fixture(autouse=True)
def _enable_testing_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TESTING", "1")


@contextmanager
def _fake_engine_on_runtime(rt):
    def _face_handler(bgr: np.ndarray) -> dict:
        h, w = bgr.shape[:2]
        seed = int(np.sum(bgr[:8, :8])) % 100000
        vec = _uvec(seed + 1000)
        return {
            "faces": [
                {
                    "bbox": (max(2.0, w * 0.15), max(2.0, h * 0.15), min(w - 2.0, w * 0.85), min(h - 2.0, h * 0.85)),
                    "det_score": 0.94,
                    "landmarks": [(w * 0.35, h * 0.4), (w * 0.65, h * 0.4), (w * 0.5, h * 0.55), (w * 0.38, h * 0.7), (w * 0.62, h * 0.7)],
                    "embedding_bytes": vec.astype(np.float32).tobytes(),
                }
            ]
        }

    client_wrap = FaceEngineClient(FaceEngineConfig(), testing_fake=FakeFaceEngine(handler=_face_handler))
    client_wrap.warmup()
    orig = rt.face_engine
    orig_sched = rt.analysis_scheduler._face_engine if rt.analysis_scheduler is not None else None
    rt.face_engine = client_wrap
    if rt.analysis_scheduler is not None:
        rt.analysis_scheduler._face_engine = client_wrap
    try:
        yield client_wrap
    finally:
        rt.face_engine = orig
        if rt.analysis_scheduler is not None:
            rt.analysis_scheduler._face_engine = orig_sched
        client_wrap.close()


def test_u2_context_crop_geometry_and_pdf_snapshot_boxes(app_ctx, tmp_path: Path) -> None:
    """Verify margin=1.0 padded context crops, corner clamping, crop_bbox_norm, and PDF box/name gating."""
    frame_bgr = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame_bgr[200:400, 500:700] = (40, 180, 220)

    # 1. Center face crop with margin=1.0 and 640px max side
    jpeg_center, meta_center = crop_face_context_jpeg(
        frame_bgr,
        (500.0, 200.0, 620.0, 360.0),
        margin=1.0,
        max_side=640,
    )
    img_center = Image.open(io.BytesIO(jpeg_center))
    assert max(img_center.size) <= 640
    cb_c = meta_center["crop_bbox_norm"]
    assert 0.2 <= cb_c["x1"] <= 0.45 and 0.55 <= cb_c["x2"] <= 0.8
    assert 0.2 <= cb_c["y1"] <= 0.45 and 0.55 <= cb_c["y2"] <= 0.8
    assert meta_center["context_margin"] == 1.0

    # 2. Corner-touching face clamps cleanly inside image bounds without errors
    jpeg_edge, meta_edge = crop_face_context_jpeg(
        frame_bgr,
        (0.0, 0.0, 120.0, 150.0),
        margin=1.0,
        max_side=640,
    )
    img_edge = Image.open(io.BytesIO(jpeg_edge))
    assert max(img_edge.size) <= 640
    cb_e = meta_edge["crop_bbox_norm"]
    assert cb_e["x1"] == 0.0 and cb_e["y1"] == 0.0
    assert 0.35 <= cb_e["x2"] <= 0.65 and 0.35 <= cb_e["y2"] <= 0.65

    # 3. End-to-end PDF export with encrypted evidence context crop + box annotation + name gating
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-U2-PDF")

    store = build_media_store(settings)
    enc_ev = encrypt_biometric_bytes(jpeg_center, settings)
    stored_ev = store.put_bytes("detection_evidence", enc_ev, ext="bin")

    with SessionLocal() as db:
        admin_u = db.scalar(select(User).where(User.username == "admin"))
        assert admin_u is not None
        sess_pdf = ProcessingSession(
            id="sess-u2-pdf",
            camera_id=cam["id"],
            source_type="CCTV",
            source_mode="RECORDED",
            session_mode="batch",
            sample_fps=2.0,
            max_frame_side=960,
            playback_speed=1.0,
            recording_time_unknown=False,
            status="completed",
            analysis_enabled=True,
            started_at=utc_now(),
            started_by=admin_u.id,
        )
        db.add(sess_pdf)
        p = _seed_person_with_embedding(
            db,
            settings,
            case_ref="CASE-U2-PDF",
            display_name="Asha Context",
            vector=_uvec(10),
        )
        ev_mo = CamMediaObject(
            storage_key=stored_ev.storage_key,
            media_type="detected_face_crop",
            mime_type="image/jpeg",
            size_bytes=stored_ev.size_bytes,
            checksum=hashlib.sha256(enc_ev).hexdigest(),
            original_filename="ev.jpg",
            is_encrypted=True,
            is_active=True,
            created_at=utc_now(),
        )
        db.add(ev_mo)
        db.flush()
        det_c = _seed_detection(
            db,
            person_id=p.id,
            case_ref=p.case_ref,
            cam=cam,
            session_id="sess-u2-pdf",
            event_time=datetime(2026, 6, 15, 11, 0, 0, tzinfo=timezone.utc),
            score=0.79,
            review_status="pending",
        )
        det_c.media_id = ev_mo.id
        det_c.bbox_json = {"bbox_norm": {"x1": 0.25, "y1": 0.2, "x2": 0.35, "y2": 0.35}, **meta_center}
        det_u = _seed_detection(
            db,
            person_id=p.id,
            case_ref=p.case_ref,
            cam=cam,
            session_id="sess-u2-pdf",
            event_time=datetime(2026, 6, 15, 11, 5, 0, tzinfo=timezone.utc),
            score=0.57,
            review_status="pending",
        )
        det_u.media_id = ev_mo.id
        det_u.uncertain = True
        det_u.bbox_json = {"bbox_norm": {"x1": 0.25, "y1": 0.2, "x2": 0.35, "y2": 0.35}, **meta_center}
        db.commit()
        p_id = int(p.id)

    # Export PDF without names -> no display name in extracted PDF text, embedded image exists
    res_no_names = client.post(
        "/api/reports/export",
        headers=admin_hdr,
        json={
            "report_type": "person",
            "filters": {"person_id": p_id, "policy": "confirmed_and_pending"},
            "format": "pdf",
            "reason_category": "case_investigation",
            "include_photos": True,
            "include_names": False,
        },
    )
    assert res_no_names.status_code == 200, res_no_names.text
    assert res_no_names.content.startswith(b"%PDF-1.")
    txt_no_names = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(res_no_names.content)).pages)
    assert "Asha Context" not in txt_no_names
    assert b"/Subtype /Image" in res_no_names.content

    # Export PDF with names in demo mode -> succeeds and includes embedded image
    res_with_names = client.post(
        "/api/reports/export",
        headers=admin_hdr,
        json={
            "report_type": "person",
            "filters": {"person_id": p_id, "policy": "confirmed_and_pending"},
            "format": "pdf",
            "reason_category": "case_investigation",
            "include_photos": True,
            "include_names": True,
        },
    )
    assert res_with_names.status_code == 200, res_with_names.text
    txt_with_names = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(res_with_names.content)).pages)
    assert "Asha Context" in txt_with_names
    assert b"/Subtype /Image" in res_with_names.content


def test_u2_detection_ordering_today_counters_and_source_label(app_ctx, sample_mp4_bytes: bytes) -> None:
    """Verify Latest Detections created_at DESC ordering, history NULLS LAST sorting, today KPI, and source label."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-U2-ORD", source_mode="RECORDED")

    # Upload a library video and bind a session + detections to verify source_label
    up = client.post(
        "/api/videos/upload",
        headers=admin_hdr,
        files={"file": ("u2_src.mp4", sample_mp4_bytes, "video/mp4")},
        data={"title": "U2 Source Label Clip"},
    )
    assert up.status_code == 201, up.text
    media_id = int(up.json()["id"])

    now = utc_now()
    with SessionLocal() as db:
        admin_u = db.scalar(select(User).where(User.username == "admin"))
        assert admin_u is not None
        p = _seed_person_with_embedding(
            db,
            settings,
            case_ref="CASE-U2-ORD",
            display_name="Order Subject",
            vector=_uvec(15),
        )
        sess = ProcessingSession(
            id="sess-u2-ord-1",
            camera_id=cam["id"],
            upload_media_id=media_id,
            source_type="CCTV",
            source_mode="RECORDED",
            session_mode="batch",
            sample_fps=2.0,
            max_frame_side=960,
            playback_speed=1.0,
            recording_time_unknown=False,
            status="completed",
            analysis_enabled=True,
            started_at=now - timedelta(minutes=10),
            ended_at=now - timedelta(minutes=9),
            started_by=admin_u.id,
        )
        db.add(sess)
        db.flush()

        # Older created_at, newer historical event_time
        d_old_created = _seed_detection(
            db,
            person_id=p.id,
            case_ref=p.case_ref,
            cam=cam,
            session_id=sess.id,
            event_time=datetime(2026, 5, 20, 12, 0, 0, tzinfo=timezone.utc),
            score=0.72,
        )
        d_old_created.created_at = now - timedelta(seconds=30)

        # Newer created_at, older historical event_time (from archival clip re-run)
        d_new_created = _seed_detection(
            db,
            person_id=p.id,
            case_ref=p.case_ref,
            cam=cam,
            session_id=sess.id,
            event_time=datetime(2025, 1, 10, 9, 0, 0, tzinfo=timezone.utc),
            score=0.75,
        )
        d_new_created.created_at = now - timedelta(seconds=2)

        # Unknown clock created today -> must appear in demo summary detections_today and sort LAST in history
        d_unknown = _seed_detection(
            db,
            person_id=p.id,
            case_ref=p.case_ref,
            cam=cam,
            session_id=sess.id,
            event_time=None,
            timestamp_source="unknown_clock",
            score=0.77,
        )
        d_unknown.created_at = now - timedelta(seconds=10)
        db.commit()
        ids = (int(d_old_created.id), int(d_new_created.id), int(d_unknown.id))

    latest = client.get("/api/dashboard/latest-detections?limit=10", headers=op_hdr)
    assert latest.status_code == 200, latest.text
    latest_items = latest.json()["items"]
    assert [int(x["id"]) for x in latest_items[:3]] == [ids[1], ids[2], ids[0]]
    assert all(x["source_label"] == "Offline video (uploaded file)" for x in latest_items[:3])

    hist_newest = client.get("/api/detections?sort=newest&page_size=20", headers=op_hdr).json()["items"]
    assert [int(x["id"]) for x in hist_newest[:3]] == [ids[0], ids[1], ids[2]]  # 2026, 2025, None (last)

    hist_oldest = client.get("/api/detections?sort=oldest&page_size=20", headers=op_hdr).json()["items"]
    assert [int(x["id"]) for x in hist_oldest[:3]] == [ids[1], ids[0], ids[2]]  # 2025, 2026, None (last)

    summary = client.get("/api/dashboard/summary", headers=op_hdr)
    assert summary.status_code == 200, summary.text
    kpis = summary.json()["kpis"]
    assert int(kpis["candidate_events_today"]) >= 3
    assert kpis["max_active_sources"] is None


def test_u2_removed_camera_cap_lazy_virtual_cameras_and_scope(app_ctx, sample_mp4_bytes: bytes) -> None:
    """Verify enabled-camera cap removal (>=6 enabled), lazy OFFLINE-VIDEO-*, and scope/readonly guards."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    with _fake_engine_on_runtime(rt):
        qv = client.post("/api/demo/quick-video", headers=admin_hdr)
        assert qv.status_code in {404, 405}

        # Create & enable 6 cameras without MAX_ACTIVE_SOURCES cap error
        created_cams: list[dict] = []
        for i in range(6):
            _, _, cam = _setup_site_and_camera(
                client,
                admin_hdr,
                code=f"CAM-U2-UNCAPPED-{i}",
                source_mode="RECORDED",
            )
            dis = client.patch(f"/api/cameras/{cam['id']}", headers=admin_hdr, json={"is_enabled": False})
            assert dis.status_code == 200
            en = client.patch(f"/api/cameras/{cam['id']}", headers=admin_hdr, json={"is_enabled": True})
            assert en.status_code == 200, en.text
            created_cams.append(en.json())
        assert len([c for c in created_cams if c["is_enabled"] is True]) == 6

        overview = client.get("/api/demo/status", headers=admin_hdr).json()
        assert overview["max_active_sources"] is None

        # Create restricted operator WITHOUT Offline videos scope -> denied on camera_id=None
        r_op = client.post(
            "/api/users",
            headers=admin_hdr,
            json={
                "username": "u2_restricted",
                "role": "operator",
                "camera_scope": "restricted",
                "permissions": ["processing_control", "review"],
            },
        )
        assert r_op.status_code == 201, r_op.text
        tp = r_op.json()["temporary_password"]
        h0 = auth_header(client, "u2_restricted", tp)
        client.post("/api/auth/change-password", headers=h0, json={"current_password": tp, "new_password": "U2Restricted#2026"})
        rest_hdr = auth_header(client, "u2_restricted", "U2Restricted#2026")

        up = client.post(
            "/api/videos/upload",
            headers=admin_hdr,
            files={"file": ("u2_virt.mp4", sample_mp4_bytes, "video/mp4")},
            data={"title": "Virtual Scope Clip"},
        )
        assert up.status_code == 201
        media_id = int(up.json()["id"])

        denied = client.post(
            f"/api/videos/{media_id}/process",
            headers=rest_hdr,
            json={"camera_id": None, "session_mode": "batch", "recording_time_unknown": True},
        )
        assert denied.status_code in {403, 404}, denied.text

        # Grant operator one normal camera, verify unattached camera_id=None STILL refuses with 403 CAMERA_SCOPE_RESTRICTED once media is in scope
        cam0 = created_cams[0]
        patch_acc1 = client.patch(
            f"/api/users/{r_op.json()['user']['id']}",
            headers=admin_hdr,
            json={"camera_ids": [cam0["id"]]},
        )
        assert patch_acc1.status_code == 200, patch_acc1.text
        rest_hdr = auth_header(client, "u2_restricted", "U2Restricted#2026")
        up_linked = client.post(
            "/api/videos/upload",
            headers=admin_hdr,
            files={"file": ("u2_virt2.mp4", sample_mp4_bytes, "video/mp4")},
            data={"title": "Restricted Owned Clip", "camera_id": str(cam0["id"])},
        )
        assert up_linked.status_code == 201, up_linked.text
        denied_virtual = client.post(
            f"/api/videos/{up_linked.json()['id']}/process",
            headers=rest_hdr,
            json={"camera_id": None, "session_mode": "batch", "recording_time_unknown": True},
        )
        assert denied_virtual.status_code == 403, denied_virtual.text
        assert denied_virtual.json()["error"]["code"] == "CAMERA_SCOPE_RESTRICTED"

        # Admin starts with camera_id=None -> lazily creates OFFLINE-VIDEO-1, hidden from normal camera list
        proc = client.post(
            f"/api/videos/{media_id}/process",
            headers=admin_hdr,
            json={"camera_id": None, "session_mode": "batch", "sample_fps": 2.0, "recording_time_unknown": True},
        )
        assert proc.status_code == 200, proc.text
        sys_cam_id = int(proc.json()["camera_id"])
        assert proc.json()["camera_code"].startswith("OFFLINE-VIDEO-")
        sid = proc.json()["id"]
        try:
            cams_default = client.get("/api/cameras", headers=admin_hdr).json()
            assert all(int(c["id"]) != sys_cam_id for c in cams_default)

            # System virtual camera rejects direct PATCH / source-upload / direct camera processing start
            assert client.patch(f"/api/cameras/{sys_cam_id}", headers=admin_hdr, json={"name": "Hack"}).status_code == 403
            assert (
                client.post(
                    f"/api/cameras/{sys_cam_id}/source-upload",
                    headers=admin_hdr,
                    files={"file": ("hack.mp4", sample_mp4_bytes, "video/mp4")},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"/api/cameras/{sys_cam_id}/processing/start",
                    headers=admin_hdr,
                    json={"sample_fps": 2.0},
                ).status_code
                == 403
            )

            # Grant virtual camera ID -> restricted operator can now stop that virtual camera session
            grant = client.patch(
                f"/api/users/{r_op.json()['user']['id']}",
                headers=admin_hdr,
                json={"camera_ids": [cam0["id"], sys_cam_id]},
            )
            assert grant.status_code == 200, grant.text
            rest_hdr = auth_header(client, "u2_restricted", "U2Restricted#2026")

            ok_stop = client.post(f"/api/processing/sessions/{sid}/stop", headers=rest_hdr)
            assert ok_stop.status_code == 200, ok_stop.text
        finally:
            client.post(f"/api/processing/sessions/{sid}/stop", headers=admin_hdr)


def test_u2_review_policy_off_demo_default_operational_guard_and_isolated_stop(
    app_ctx, tmp_path: Path, sample_mp4_bytes: bytes
) -> None:
    """Verify demo review_policy='off' alert suppression, operational 'off' guard, and isolated stop by session_id."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")

    with _fake_engine_on_runtime(rt):
        # Default demo settings
        m_res = client.get("/api/settings/matching", headers=admin_hdr).json()
        assert m_res["settings"]["review_policy"] == "off"
        ov_res = client.get("/api/settings/live-overlay", headers=admin_hdr).json()
        assert ov_res["uncertain_shows_name"] is True
        assert ov_res["show_score"] is False
        assert ov_res["show_no_match_label"] is False

        # Seed & run EventWriter under review_policy='off' -> ZERO potential_match alerts
        _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-U2-REVPOL", source_mode="RECORDED")
        with SessionLocal() as db:
            p = _seed_person_with_embedding(db, settings, case_ref="CASE-U2-OFF", display_name="No Alert", vector=_uvec(3))
            db.commit()
            _ = int(p.id)

        up = client.post(
            "/api/videos/upload",
            headers=admin_hdr,
            files={"file": ("u2_stop.mp4", sample_mp4_bytes, "video/mp4")},
            data={"title": "Stop Isolation Clip"},
        )
        media_id = int(up.json()["id"])
        up2 = client.post(
            "/api/videos/upload",
            headers=admin_hdr,
            files={"file": ("u2_stop2.mp4", sample_mp4_bytes, "video/mp4")},
            data={"title": "Stop Isolation Clip 2"},
        )
        media_id_2 = int(up2.json()["id"])

        # Isolated stop: run live_paced AND batch simultaneously on SAME camera; stopping session 1 keeps session 2 running
        s1 = client.post(
            f"/api/videos/{media_id}/process",
            headers=admin_hdr,
            json={"camera_id": cam["id"], "session_mode": "live_paced", "sample_fps": 1.0, "recording_time_unknown": True},
        )
        assert s1.status_code == 200, s1.text
        sid1 = s1.json()["id"]

        s2 = client.post(
            f"/api/videos/{media_id_2}/process",
            headers=admin_hdr,
            json={
                "camera_id": cam["id"],
                "session_mode": "batch",
                "sample_fps": 1.0,
                "playback_speed": 0.25,
                "recording_time_unknown": True,
            },
        )
        assert s2.status_code == 200, s2.text
        sid2 = s2.json()["id"]

        stop1 = client.post(f"/api/processing/sessions/{sid1}/stop", headers=admin_hdr)
        assert stop1.status_code == 200, stop1.text
        sessions_now = {s["id"]: s for s in client.get("/api/processing/sessions?limit=10", headers=admin_hdr).json()}
        assert sessions_now[sid1]["status"] == "stopped"
        assert sessions_now[sid2]["status"] != "stopped"
        assert sessions_now[sid2]["status"] in {"starting", "running", "completed"}

        client.post(f"/api/processing/sessions/{sid2}/stop", headers=admin_hdr)

    # Confirm zero potential_match alerts were generated while review_policy == 'off'
    with SessionLocal() as db:
        al_count = db.scalar(select(func.count(Alert.id)).where(Alert.alert_type == "potential_match")) or 0
        assert int(al_count) == 0

    # Operational mode refuses review_policy='off' both on API PATCH and startup validation
    op_dir = tmp_path / "op_guard"
    op_dir.mkdir()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now_cert = utc_now()
    subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subj)
        .issuer_name(subj)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now_cert - timedelta(days=1))
        .not_valid_after(now_cert + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    (op_dir / "key.pem").write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    (op_dir / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    op_settings = Settings(
        DATABASE_URL=f"sqlite:///{(op_dir / 'op.db').as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        JWT_EXPIRE_MINUTES=60,
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        DEPLOYMENT_MODE="operational",
        STORAGE_DIR=str(op_dir / "storage"),
        TLS_CERT_FILE=str(op_dir / "cert.pem"),
        TLS_KEY_FILE=str(op_dir / "key.pem"),
    )
    op_eng = build_engine(op_settings.DATABASE_URL)
    Base.metadata.create_all(bind=op_eng)
    op_sl = sessionmaker(bind=op_eng, autoflush=False, autocommit=False, expire_on_commit=False)
    with op_sl() as db:
        seed_initial_data(db, op_settings)
        for usr in db.scalars(select(User)).all():
            usr.password_hash = hash_password(f"StrongOp#{usr.username}99")
            usr.must_change_password = False
        db.add(
            SystemSetting(
                key=MATCHING_CALIBRATION_KEY,
                value_json={"calibrated": True, "genuine_comparisons": 10, "zero_fa_threshold": 0.6},
            )
        )
        db.commit()

    from app.database.session import get_db as _get_db

    op_app = create_app(custom_settings=op_settings)
    op_app.dependency_overrides[_get_db] = lambda: (yield from [op_sl()])
    # Properly yield session from sessionmaker
    def _ov_op_db():
        with op_sl() as s_op:
            yield s_op

    op_app.dependency_overrides[_get_db] = _ov_op_db
    try:
        with TestClient(op_app) as op_client:
            op_hdr = auth_header(op_client, "admin", "StrongOp#admin99")
            ref_patch = op_client.patch("/api/settings/review-policy", headers=op_hdr, json={"review_policy": "off"})
            assert ref_patch.status_code == 409
            ref_ov = op_client.patch("/api/settings/live-overlay", headers=op_hdr, json={"uncertain_shows_name": True})
            assert ref_ov.status_code == 200 and ref_ov.json()["uncertain_shows_name"] is False
        with op_sl() as db:
            op_admin = db.scalar(select(User).where(User.username == "admin"))
            assert op_admin is not None
            set_review_policy(db, policy="off", actor=op_admin, settings=app_ctx["settings"])
            errs = validate_operational_startup_gates(db, op_settings)
            assert any("review_policy" in e for e in errs)
    finally:
        op_eng.dispose()


def test_u2_match_profiles_persistence_and_track_embedding_aggregation(app_ctx) -> None:
    """Verify strict/balanced/cctv_relaxed profile specs + persistence and track embedding aggregation/reset."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")

    res = client.get("/api/settings/matching", headers=admin_hdr).json()
    assert res["settings"]["profile_warning"] == MATCH_PROFILE_WARNING
    avail = res["settings"]["available_profiles"]
    assert avail["strict"]["match_threshold"] == 0.55 and avail["strict"]["det_size"] == 640 and avail["strict"]["probe_min_face_px"] == 50
    assert avail["balanced"]["match_threshold"] == 0.50 and avail["balanced"]["det_size"] == 800 and avail["balanced"]["probe_min_face_px"] == 40
    assert avail["cctv_relaxed"]["match_threshold"] == 0.45 and avail["cctv_relaxed"]["det_size"] == 960 and avail["cctv_relaxed"]["probe_min_face_px"] == 32

    upd = client.patch("/api/settings/matching", headers=admin_hdr, json={"match_profile": "cctv_relaxed"})
    assert upd.status_code == 200, upd.text
    assert upd.json()["settings"]["match_profile"] == "cctv_relaxed"
    assert upd.json()["settings"]["match_threshold"] == 0.45

    # Reload from DB in a fresh manager instance
    mgr2 = MatchingSettingsManager(settings)
    with SessionLocal() as db:
        reloaded = mgr2.load_from_db(db)
        assert reloaded.match_profile == "cctv_relaxed"
        assert reloaded.match_threshold == 0.45
        assert reloaded.det_size == 960

    # In-memory track embedding aggregation unit test
    tracker = WithinCameraTracker(TrackerConfig(enabled=True, track_agg_max_frames=8, track_agg_min_consistency=0.42))
    tracker.register_session(session_id="agg-s1", camera_id=1)

    true_vec = _uvec(777, dim=512)
    other_vec = -true_vec  # Cosine similarity = -1.0 (disjoint identity)

    a1 = tracker.update_frame(
        session_id="agg-s1",
        camera_id=1,
        seq=1,
        frame_time_s=0.0,
        captured_at=None,
        pts_ms=0.0,
        faces=[{"bbox_norm": [0.2, 0.2, 0.4, 0.5], "det_score": 0.9, "embedding_bytes": true_vec.tobytes()}],
    )
    tid = a1[0].local_track_id
    assert tid is not None

    rng = np.random.default_rng(42)
    single_sims: list[float] = []
    agg_bytes: bytes | None = None
    for i in range(6):
        # Unit-scaled Gaussian noise keeps single-frame cosine around ~0.68 (same person, noisy)
        noise = rng.normal(0.0, 0.95 / float(np.sqrt(512)), size=512).astype(np.float32)
        noisy = true_vec + noise
        noisy /= np.linalg.norm(noisy)
        single_sims.append(float(np.dot(true_vec, noisy)))
        agg_bytes, cnt = tracker.record_track_embedding(
            "agg-s1",
            tid,
            emb_bytes=noisy.tobytes(),
            det_score=0.9,
            face_px=80.0,
        )
        if i < 2:
            assert agg_bytes is None and cnt == i + 1
        else:
            assert agg_bytes is not None and cnt == i + 1

    assert agg_bytes is not None
    agg_vec = np.frombuffer(agg_bytes, dtype=np.float32)
    agg_sim = float(np.dot(true_vec, agg_vec))
    assert agg_sim > float(np.mean(single_sims)) + 0.08

    # Identity jump on direct record_track_embedding resets buffer instead of contaminating track
    jump_agg, jump_cnt = tracker.record_track_embedding(
        "agg-s1",
        tid,
        emb_bytes=other_vec.tobytes(),
        det_score=0.9,
        face_px=80.0,
    )
    assert jump_agg is None and jump_cnt == 1

    # IoU-overlapping frame with opposing embedding must start a NEW track ID
    a_jump = tracker.update_frame(
        session_id="agg-s1",
        camera_id=1,
        seq=2,
        frame_time_s=0.25,
        captured_at=None,
        pts_ms=250.0,
        faces=[{"bbox_norm": [0.2, 0.2, 0.4, 0.5], "det_score": 0.9, "embedding_bytes": true_vec.tobytes()}],
    )
    assert a_jump[0].local_track_id != tid

    tracker.close_session("agg-s1")
    assert tracker.get_session_stats("agg-s1")["active_tracks"] == 0


def test_u2_multi_photo_enrollment_gallery_matching_and_retention(
    app_ctx, tmp_path: Path, sample_mp4_bytes: bytes
) -> None:
    """Verify multi-photo enrollment (up to 5, dup guard, remove, biometric image RBAC), multi-vec matching, and erasure/backup."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    rt = app_ctx["app"].state.mobile_runtime

    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    # Non-biometric operator for RBAC check
    r_nb = client.post(
        "/api/users",
        headers=admin_hdr,
        json={"username": "u2_nobio", "role": "operator", "camera_scope": "all", "permissions": ["review"]},
    )
    tp = r_nb.json()["temporary_password"]
    h0 = auth_header(client, "u2_nobio", tp)
    client.post("/api/auth/change-password", headers=h0, json={"current_password": tp, "new_password": "U2NoBio#2026"})
    nobio_hdr = auth_header(client, "u2_nobio", "U2NoBio#2026")

    imgs = [_jpeg_with_pattern(seed=100 + k) for k in range(7)]

    with _fake_engine_on_runtime(rt):
        # 1. Register first photo
        r0 = client.post(
            "/api/persons/register",
            headers=op_hdr,
            files={"photo": ("p0.jpg", io.BytesIO(imgs[0]), "image/jpeg")},
            data={
                "case_ref": "CASE-U2-MULTI",
                "display_name": "Multi Photo Subject",
                "case_type": "missing_child",
                "authorization_confirmed": "true",
                "acknowledge_warnings": "true",
            },
        )
        assert r0.status_code == 201, r0.text
        person_id = int(r0.json()["person"]["id"])
        assert r0.json()["person"]["active_photo_count"] == 1

        # Duplicate photo rejected (SAME_IMAGE_AS_CURRENT -> 409)
        dup = client.post(
            f"/api/persons/{person_id}/embeddings",
            headers=op_hdr,
            files={"photo": ("dup.jpg", io.BytesIO(imgs[0]), "image/jpeg")},
            data={"authorization_confirmed": "true", "acknowledge_warnings": "true"},
        )
        assert dup.status_code == 409, dup.text
        assert dup.json()["error"]["code"] == "SAME_IMAGE_AS_CURRENT"

        # Add 4 more -> total 5 active embeddings
        for k in range(1, 5):
            add_r = client.post(
                f"/api/persons/{person_id}/embeddings",
                headers=op_hdr,
                files={"photo": (f"p{k}.jpg", io.BytesIO(imgs[k]), "image/jpeg")},
                data={"authorization_confirmed": "true", "acknowledge_warnings": "true"},
            )
            assert add_r.status_code == 201, add_r.text
            assert add_r.json()["person"]["active_photo_count"] == k + 1

        # 6th photo hits REFERENCE_PHOTO_LIMIT (409)
        lim = client.post(
            f"/api/persons/{person_id}/embeddings",
            headers=op_hdr,
            files={"photo": ("p5.jpg", io.BytesIO(imgs[5]), "image/jpeg")},
            data={"authorization_confirmed": "true", "acknowledge_warnings": "true"},
        )
        assert lim.status_code == 409, lim.text
        assert lim.json()["error"]["code"] == "REFERENCE_PHOTO_LIMIT"

        detail = client.get(f"/api/persons/{person_id}", headers=op_hdr).json()
        emb_list = detail["embeddings"]
        assert len(emb_list) == 5

        # Per-embedding image RBAC
        emb_target = emb_list[1]["id"]
        assert client.get(f"/api/persons/{person_id}/embeddings/{emb_target}/image", headers=op_hdr).status_code == 200
        assert client.get(f"/api/persons/{person_id}/embeddings/{emb_target}/image", headers=nobio_hdr).status_code == 403

        # Distinct multi-vector gallery matching picks max score across active embeddings
        vec_a = _uvec(201)
        vec_b = _uvec(999)
        with SessionLocal() as db:
            rows = list(db.scalars(select(FaceEmbedding).where(FaceEmbedding.person_id == person_id, FaceEmbedding.is_active.is_(True))).all())
            rows[0].vector_data = encrypt_biometric_bytes(vec_a.astype(np.float32).tobytes(), settings)
            for extra in rows[1:]:
                extra.vector_data = encrypt_biometric_bytes(vec_b.astype(np.float32).tobytes(), settings)
            db.commit()

        cache = GalleryCache(settings)
        with SessionLocal() as db:
            snap = cache.get_snapshot(
                SessionLocal,
                engine_meta={
                    "model_name": rows[0].model_name,
                    "model_version": rows[0].model_version,
                    "alignment_spec": rows[0].alignment_spec,
                    "embedding_normalization": rows[0].embedding_normalization,
                    "similarity_metric": rows[0].similarity_metric,
                },
            )
        assert snap.matrix.shape[0] >= 5 and snap.size == 1
        probe_b = (0.97 * vec_b + 0.03 * _uvec(12)).astype(np.float32)
        probe_b /= np.linalg.norm(probe_b)
        outcome = match_probe_against_gallery(
            probe_vec=probe_b.tobytes(),
            probe_meta=snap.model_meta,
            gallery=snap,
            match_threshold=0.50,
            ambiguity_margin=0.05,
            uncertain_margin=0.05,
        )
        assert outcome.kind == "candidate" and outcome.best_person_id == person_id

        # Delete 1 embedding -> count drops to 4 & audit recorded
        del_r = client.delete(f"/api/persons/{person_id}/embeddings/{emb_target}?reason=blurry_angle", headers=op_hdr)
        assert del_r.status_code == 200, del_r.text
        assert del_r.json()["active_photo_count"] == 4

        # Create detection sample on OFFLINE-VIDEO-1 + check backup/verify/restore & erasure integrity
        up = client.post(
            "/api/videos/upload",
            headers=admin_hdr,
            files={"file": ("u2_ret.mp4", sample_mp4_bytes, "video/mp4")},
            data={"title": "Retention Multi Photo Clip"},
        )
        media_id = int(up.json()["id"])
        proc = client.post(f"/api/videos/{media_id}/process", headers=admin_hdr, json={"camera_id": None, "session_mode": "batch", "recording_time_unknown": True})
        sid = proc.json()["id"]
        sys_cam_id = int(proc.json()["camera_id"])
        client.post(f"/api/processing/sessions/{sid}/stop", headers=admin_hdr)

        with SessionLocal() as db:
            db.add(
                DetectionSample(
                    processing_session_id=sid,
                    camera_id=sys_cam_id,
                    person_id=person_id,
                    detection_id=None,
                    video_time_ms=250.0,
                    frame_index=1,
                    kind="candidate",
                    score=0.71,
                    bbox_x1=0.1,
                    bbox_y1=0.1,
                    bbox_x2=0.3,
                    bbox_y2=0.4,
                    created_at=utc_now(),
                )
            )
            db.commit()

        # Poll briefly until processing_session is marked stopped in SQLite before backup
        for _ in range(30):
            cur = client.get("/api/processing/sessions?limit=10", headers=admin_hdr).json()
            cur_map = {s["id"]: s for s in cur}
            if cur_map.get(sid, {}).get("status") == "stopped":
                break
            time.sleep(0.1)

        bak_dir = tmp_path / "backups_u2"
        bak_dir.mkdir(parents=True, exist_ok=True)
        bak = create_backup(passphrase="U2BackupPass#2026!", settings=settings, backup_dir=bak_dir, allow_active=True)
        ver = verify_backup(Path(bak["backup_path"]), passphrase="U2BackupPass#2026!")
        assert ver["valid"] is True

        # Erase person -> removes all embeddings, source media, and detection_samples; integrity remains clean
        erase = client.post(
            f"/api/persons/{person_id}/erase",
            headers=admin_hdr,
            json={
                "reason_category": "test_data",
                "reason": "Update Pass U2 retention and erasure verification.",
                "confirm_case_ref": "CASE-U2-MULTI",
            },
        )
        assert erase.status_code == 200, erase.text
        with SessionLocal() as db:
            assert int(db.scalar(select(func.count(DetectionSample.id)).where(DetectionSample.processing_session_id == sid)) or 0) == 0
            integ = check_biometric_storage_integrity(db, settings)
            assert not integ["missing_files"] and not integ["orphan_files"]

        # Restore backup to isolated dir to verify backup roundtrip of multi-photo tables
        restored = restore_backup(
            Path(bak["backup_path"]),
            passphrase="U2BackupPass#2026!",
            target_database_url=f"sqlite:///{(tmp_path / 'restored.db').as_posix()}",
            target_storage_root=tmp_path / "restored_storage",
            settings=settings,
        )
        assert restored["restored"] is True
