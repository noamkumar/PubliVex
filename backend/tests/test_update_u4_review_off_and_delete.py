from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import time
from pathlib import Path

from alembic import command as alembic_cmd
from alembic.config import Config as AlembicConfig
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
from sqlalchemy import func, select, text
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.database.base import utc_now
from app.database.session import build_engine
from app.models.audit import AuditLog
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import MediaObject
from app.models.detection import Detection, DetectionSample, SystemSetting, Track, TrackEvent
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.analysis.event_writer import CandidateWriteTask
from app.services.analysis.settings_store import MATCHING_CALIBRATION_KEY
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.person_service import check_biometric_storage_integrity
from app.services.seed_service import seed_initial_data
from app.storage import build_media_store
from tests.conftest import auth_header, clear_test_must_change_password, make_client_for_settings
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding


def _png_bytes(color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    img = Image.new("RGB", (64, 64), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _unit_vec(seed: int, dim: int = 512) -> np.ndarray:
    rng = np.random.default_rng(seed)
    vec = rng.normal(size=dim).astype(np.float32)
    vec /= max(1e-8, float(np.linalg.norm(vec)))
    return vec


def test_part_c_review_off_end_to_end_migration_apis_and_exports(tmp_path: Path, monkeypatch) -> None:
    """Verify migration 0015 normalizes stored 'optional' -> 'off' in demo mode & blocks review surfaces."""
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "u4_partc.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cmd.upgrade(cfg, "0014_phase10u3_camera_delete_drop_floorplans")

    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO system_settings (key, value_json, updated_at) VALUES ('review_policy', '{\"policy\":\"optional\",\"value\":\"optional\"}', '2026-12-01T08:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()

    alembic_cmd.upgrade(cfg, "head")

    settings = Settings(
        DATABASE_URL=db_url,
        JWT_SECRET="u4-partc-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        DEPLOYMENT_MODE="demo",
        STORAGE_DIR=str(tmp_path / "storage" / "videos"),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
    )
    app, engine, SessionLocal = make_client_for_settings(settings)
    try:
        with SessionLocal() as db:
            raw_val = db.execute(text("SELECT value_json FROM system_settings WHERE key='review_policy'")).scalar()
            parsed = json.loads(raw_val)
            assert parsed["policy"] == "off"
            mig_aud = db.scalar(select(AuditLog).where(AuditLog.action == "review_policy_migrated"))
            assert mig_aud is not None

        with TestClient(app) as client:
            admin_hdr = auth_header(client, "admin", "admin123")
            me = client.get("/api/auth/me", headers=admin_hdr).json()
            assert me["review_policy"] == "off"
            assert "review is optional" not in json.dumps(me).lower()

            _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-U4-C")
            store = build_media_store(settings)
            store.ensure_dirs()
            with SessionLocal() as db:
                admin_user = db.scalar(select(User).where(User.username == "admin"))
                p = _seed_person_with_embedding(db, settings, case_ref="CASE-U4C-1", display_name="Part C Person")
                ev_obj = store.put_bytes("detection_evidence", encrypt_biometric_bytes(b"img", settings), ext="bin")
                ev_mo = MediaObject(
                    storage_key=ev_obj.storage_key,
                    media_type="detection_evidence",
                    mime_type="image/jpeg",
                    size_bytes=ev_obj.size_bytes,
                    checksum=ev_obj.checksum,
                    is_encrypted=True,
                    is_active=True,
                )
                db.add(ev_mo)
                db.add(
                    ProcessingSession(
                        id="sess-u4c",
                        camera_id=cam["id"],
                        source_type="CCTV",
                        source_mode="RECORDED",
                        status="completed",
                        sample_fps=2.0,
                        max_frame_side=960,
                        started_by=admin_user.id,
                    )
                )
                db.flush()
                det = Detection(
                    person_id=p.id,
                    case_ref_snapshot=p.case_ref,
                    camera_id=cam["id"],
                    location_id=cam["location"]["id"],
                    camera_code_snapshot=cam["camera_id"],
                    camera_name_snapshot=cam["name"],
                    facility_snapshot=cam["facility"]["name"],
                    location_path_snapshot=cam["location"]["path"],
                    processing_session_id="sess-u4c",
                    media_id=ev_mo.id,
                    event_time=utc_now(),
                    timestamp_source="server_receive",
                    ingested_at=utc_now(),
                    similarity_score=0.81,
                    threshold_used=0.55,
                    model_name="buffalo_l/w600k_r50",
                    model_version="v1",
                    detector_version="det",
                    alignment_spec="arcface",
                    face_px=100.0,
                    det_score=0.90,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.4, "y2": 0.5},
                    review_status="pending",
                )
                db.add(det)
                db.commit()
                det_id = det.id

            rev = client.post(
                f"/api/detections/{det_id}/review",
                headers=admin_hdr,
                json={
                    "decision": "verified",
                    "reason": "attempt review when disabled",
                    "expected_review_status": "pending",
                },
            )
            assert rev.status_code == 409
            assert rev.json()["error"]["code"] == "REVIEW_DISABLED"

            tl = client.get("/api/timeline/persons", headers=admin_hdr).json()
            assert len(tl["items"]) == 1
            assert tl["items"][0]["total_events"] == 1
            assert tl["items"][0]["verified_count"] == 0
            assert tl["items"][0]["pending_count"] == 0
            assert tl["items"][0]["rejected_count"] == 0

            csv_resp = client.post(
                "/api/reports/export",
                headers=admin_hdr,
                json={"report_type": "person", "format": "csv", "reason_category": "audit"},
            )
            assert csv_resp.status_code == 200, csv_resp.text
            csv_lines = [l for l in csv_resp.content.decode("utf-8-sig").splitlines() if l and not l.startswith("#")]
            header_line = csv_lines[0]
            assert "Verified" not in header_line
            assert "Rejected" not in header_line
            assert "Pending" not in header_line
            assert "Last Confirmed" not in header_line
    finally:
        engine.dispose()


def test_part_d_demo_delete_permissions_physical_cleanup_and_operational_guard(app_ctx) -> None:
    """Verify demo Delete face modes, RBAC without enroll, physical reference file cleanup, and operational block."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings: Settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    # Create operator WITHOUT enroll permission
    r_no_enroll = client.post(
        "/api/users",
        headers=admin_hdr,
        json={
            "username": "viewer_op",
            "display_name": "Viewer Only Op",
            "password": "StrongPassword#2026!",
            "role": "operator",
            "permissions": ["biometric_view"],
        },
    )
    assert r_no_enroll.status_code == 201
    # Clear forced password change for test convenience
    with SessionLocal() as db:
        u = db.scalar(select(User).where(User.username == "viewer_op"))
        assert u is not None
        u.must_change_password = False
        db.commit()
    no_enroll_hdr = auth_header(client, "viewer_op", "StrongPassword#2026!")

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-U4D-1")
    store = build_media_store(settings)
    store.ensure_dirs()

    def _create_person_with_photo_and_det(ref_code: str, name: str) -> tuple[int, int]:
        with SessionLocal() as db:
            admin_u = db.scalar(select(User).where(User.username == "admin"))
            p = _seed_person_with_embedding(db, settings, case_ref=ref_code, display_name=name)
            emb = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p.id))
            # Ensure physical reference file exists matching Fake store pattern
            old_mo = db.get(MediaObject, emb.source_media_id)
            ref_obj = store.put_bytes("reference_face", encrypt_biometric_bytes(b"real-ref", settings), ext="bin")
            ref_mo = MediaObject(
                storage_key=ref_obj.storage_key,
                media_type="reference_face",
                mime_type="application/octet-stream",
                size_bytes=ref_obj.size_bytes,
                checksum=hashlib.sha256(b"real-ref").hexdigest(),
                is_encrypted=True,
                is_active=True,
            )
            db.add(ref_mo)
            db.flush()
            emb.source_media_id = ref_mo.id
            db.flush()
            if old_mo is not None:
                db.delete(old_mo)

            ev_obj = store.put_bytes("detection_evidence", encrypt_biometric_bytes(b"ev-img", settings), ext="bin")
            ev_mo = MediaObject(
                storage_key=ev_obj.storage_key,
                media_type="detection_evidence",
                mime_type="image/jpeg",
                size_bytes=ev_obj.size_bytes,
                checksum=ev_obj.checksum,
                is_encrypted=True,
                is_active=True,
            )
            db.add(ev_mo)
            sess_id = f"sess-{ref_code}"
            db.add(
                ProcessingSession(
                    id=sess_id,
                    camera_id=cam["id"],
                    source_type="CCTV",
                    source_mode="LIVE",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=960,
                    started_by=admin_u.id,
                )
            )
            db.flush()
            det = Detection(
                person_id=p.id,
                case_ref_snapshot=p.case_ref,
                camera_id=cam["id"],
                location_id=cam["location"]["id"],
                camera_code_snapshot=cam["camera_id"],
                camera_name_snapshot=cam["name"],
                facility_snapshot=cam["facility"]["name"],
                location_path_snapshot=cam["location"]["path"],
                processing_session_id=sess_id,
                media_id=ev_mo.id,
                event_time=utc_now(),
                timestamp_source="server_receive",
                ingested_at=utc_now(),
                similarity_score=0.84,
                threshold_used=0.55,
                model_name="buffalo_l/w600k_r50",
                model_version="buffalo_l-fake00000001",
                detector_version="det",
                alignment_spec="arcface_112_5pt_similarity",
                face_px=110.0,
                det_score=0.91,
                bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.4, "y2": 0.4},
                review_status="pending",
            )
            db.add(det)
            db.flush()
            db.add(
                DetectionSample(
                    detection_id=det.id,
                    processing_session_id=sess_id,
                    camera_id=cam["id"],
                    person_id=p.id,
                    video_time_ms=100.0,
                    frame_index=1,
                    kind="candidate",
                    score=0.84,
                    bbox_x1=0.1,
                    bbox_y1=0.1,
                    bbox_x2=0.4,
                    bbox_y2=0.4,
                )
            )
            db.commit()
            return int(p.id), int(emb.id)

    p1_id, p1_emb_id = _create_person_with_photo_and_det("CASE-U4D-1", "Delete All Person")
    p2_id, p2_emb_id = _create_person_with_photo_and_det("CASE-U4D-2", "Remove Reco Only")

    # 1) Operator WITHOUT enroll cannot preview/delete/deactivate/reactivate/remove photo
    assert client.get(f"/api/persons/{p1_id}/delete-preview", headers=no_enroll_hdr).status_code == 403
    assert client.delete(f"/api/persons/{p1_id}?mode=all", headers=no_enroll_hdr).status_code == 403
    assert client.post(
        f"/api/persons/{p1_id}/deactivate", headers=no_enroll_hdr, json={"reason": "no permission"}
    ).status_code == 403
    assert client.post(f"/api/persons/{p1_id}/reactivate", headers=no_enroll_hdr).status_code == 403
    assert client.delete(
        f"/api/persons/{p1_id}/embeddings/{p1_emb_id}", headers=no_enroll_hdr
    ).status_code == 403

    # 2) Demo operator WITH enroll sees delete-preview counts & can DELETE mode=all without typed case_ref
    prev = client.get(f"/api/persons/{p1_id}/delete-preview", headers=op_hdr)
    assert prev.status_code == 200
    pb = prev.json()
    assert pb["embeddings_count"] == 1
    assert pb["detections_count"] == 1
    assert pb["samples_count"] == 1

    del_all = client.delete(f"/api/persons/{p1_id}?mode=all", headers=op_hdr)
    assert del_all.status_code == 200, del_all.text
    dab = del_all.json()
    assert dab["mode"] == "all"
    assert dab["person_deleted"] is True
    assert dab["detections_deleted"] == 1
    assert dab["samples_deleted"] == 1
    assert client.get(f"/api/persons/{p1_id}", headers=op_hdr).status_code == 404

    # 3) Demo operator WITH enroll can run DELETE mode=recognition_only: removes ref photo/files, keeps detections
    del_rec = client.delete(f"/api/persons/{p2_id}?mode=recognition_only", headers=op_hdr)
    assert del_rec.status_code == 200, del_rec.text
    drb = del_rec.json()
    assert drb["mode"] == "recognition_only"
    assert drb["person_deleted"] is False
    assert drb["embeddings_deleted"] == 1
    assert drb["media_purged"] == 1
    assert drb["detections_deleted"] == 0
    assert drb["enrollment_status"] == "not_enrolled"
    assert drb["audit_action"] == "person_removed_recognition"

    p2_get = client.get(f"/api/persons/{p2_id}", headers=op_hdr)
    assert p2_get.status_code == 200
    assert p2_get.json()["enrollment_status"] == "not_enrolled"
    assert p2_get.json()["active_photo_count"] == 0

    with SessionLocal() as db:
        assert (db.scalar(select(func.count(Detection.id)).where(Detection.person_id == p2_id)) or 0) == 1
        integ = check_biometric_storage_integrity(db, settings)
        assert integ["missing_files"] == []
        assert integ["orphan_files"] == []
        # Ensure counts-only audit for person_removed_recognition contains zero PII
        rec_aud = db.scalar(select(AuditLog).where(AuditLog.action == "person_removed_recognition"))
        assert rec_aud is not None
        assert "CASE-U4D-2" not in (rec_aud.details or "")
        assert "Remove Reco Only" not in (rec_aud.details or "")

    # 4) Removing individual reference photo cleans physical .bin file on disk
    p3_id, p3_emb_id = _create_person_with_photo_and_det("CASE-U4D-3", "Single Photo Remove")
    rm = client.delete(f"/api/persons/{p3_id}/embeddings/{p3_emb_id}?reason=bad_lighting", headers=op_hdr)
    assert rm.status_code == 200
    assert rm.json()["enrollment_status"] == "not_enrolled"
    with SessionLocal() as db:
        integ3 = check_biometric_storage_integrity(db, settings)
        assert integ3["missing_files"] == []
        assert integ3["orphan_files"] == []


def test_part_d_operational_mode_blocks_quick_delete(tmp_path: Path) -> None:
    """Operational mode rejects DELETE /api/persons/{id} and keeps /erase admin-only with full confirmation."""
    from app.auth.security import hash_password
    from app.main import create_app

    db_file = tmp_path / "op_del.db"
    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="op-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        DEPLOYMENT_MODE="operational",
        STORAGE_DIR=str(tmp_path / "storage" / "videos"),
        SEED_ADMIN_PASSWORD="AdminPassword#U4!2026",
        SEED_OPERATOR_PASSWORD="OperatorPassword#U4!2026",
    )
    engine = build_engine(settings.DATABASE_URL)
    from app.database.base import Base

    Base.metadata.create_all(bind=engine)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    try:
        with SL() as db:
            seed_initial_data(db, settings)
            for u in db.scalars(select(User)).all():
                u.password_hash = hash_password(f"StrongOp#{u.username}!2026")
                u.must_change_password = False
            db.add(
                SystemSetting(
                    key=MATCHING_CALIBRATION_KEY,
                    value_json={"genuine_comparisons": 12, "impostor_comparisons": 24, "eer_threshold": 0.54},
                )
            )
            p = _seed_person_with_embedding(db, settings, case_ref="CASE-OPDEL-1", display_name="Op Person")
            pid = p.id
            db.commit()
        app = create_app(custom_settings=settings)
        with TestClient(app) as client:
            admin_hdr = auth_header(client, "admin", "StrongOp#admin!2026")
            r = client.delete(f"/api/persons/{pid}?mode=all", headers=admin_hdr)
            assert r.status_code == 403
            assert r.json()["error"]["code"] == "OPERATIONAL_ERASURE_REQUIRED"
    finally:
        engine.dispose()


def test_part_d_mid_session_delete_evicts_caches_stops_naming_fast_and_notifies_ws(app_ctx) -> None:
    """Deleting a person mid-stream invalidates gallery, recorded overlays, scheduler, event writer, and notifies WS < 1s."""
    client: TestClient = app_ctx["client"]
    app = app_ctx["app"]
    SessionLocal = app_ctx["SessionLocal"]
    settings: Settings = app_ctx["settings"]
    runtime = app.state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-LIVE-DEL")
    cam_id = int(cam["id"])

    with SessionLocal() as db:
        p = _seed_person_with_embedding(
            db, settings, case_ref="CASE-EVICT-1", display_name="Evicted Live Person"
        )
        pid = int(p.id)
        db.commit()

    # Warm gallery cache + inject simulated recorded overlay + dedup state + scheduler cache
    snap = runtime.gallery_cache.get_snapshot(
        SessionLocal,
        engine_meta={"model_name": "buffalo_l/w600k_r50", "model_version": "buffalo_l-fake00000001", "dimension": 512},
    )
    assert snap.size == 1 and pid in snap.person_ids

    runtime.frame_hub._recorded_overlays[cam_id] = (
        "sess-live-del",
        runtime.frame_hub._recorded_overlays.get(cam_id, (None, []))[1]
        if cam_id in runtime.frame_hub._recorded_overlays
        else __import__("collections").deque(
            [
                {
                    "type": "analysis_result",
                    "camera_id": cam_id,
                    "session_id": "sess-live-del",
                    "faces": [
                        {
                            "bbox_norm": {"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                            "kind": "candidate",
                            "person_id": pid,
                            "person_ref": "CASE-EVICT-1",
                            "label": "Evicted Live Person",
                            "score": 0.88,
                            "uncertain": False,
                            "ambiguous": False,
                        }
                    ],
                }
            ],
            maxlen=10,
        ),
    )

    t_resp = client.post("/api/ws-ticket", headers=admin_hdr, json={"purpose": "notifications"})
    assert t_resp.status_code == 200
    ticket = t_resp.json()["ticket"]

    with client.websocket_connect(f"/ws/notifications?ticket={ticket}") as ws:
        initial = ws.receive_json()
        assert initial["type"] == "snapshot"

        t0 = time.perf_counter()
        del_r = client.delete(f"/api/persons/{pid}?mode=all", headers=admin_hdr)
        elapsed = time.perf_counter() - t0
        assert del_r.status_code == 200
        assert elapsed < 1.0

        # Check notification broadcast without PII
        notif = ws.receive_json()
        assert notif["type"] == "person_deleted"
        assert notif["person_id"] == pid
        assert "Evicted Live Person" not in json.dumps(notif)
        assert "CASE-EVICT-1" not in json.dumps(notif)

    # FrameHub recorded overlays immediately stop naming the deleted person
    ov = runtime.frame_hub.get_recorded_overlays(
        cam_id, session_id="sess-live-del", can_view_biometric=True
    )
    assert len(ov) == 1
    assert ov[0]["faces"][0]["kind"] == "no_match"
    assert ov[0]["faces"][0]["label"] is None
    assert ov[0]["faces"][0]["person_ref"] is None

    # Gallery reloads empty without deleted person
    snap_after = runtime.gallery_cache.get_snapshot(
        SessionLocal,
        engine_meta={"model_name": "buffalo_l/w600k_r50", "model_version": "buffalo_l-fake00000001", "dimension": 512},
    )
    assert snap_after.size == 0

    # EventWriter rejects any late in-flight write for evicted person
    late_task = CandidateWriteTask(
        session_id="sess-live-del",
        camera_id=cam_id,
        person_id=pid,
        case_ref="CASE-EVICT-1",
        event_time=utc_now(),
        first_seen_at=utc_now(),
        last_seen_at=utc_now(),
        video_pts_ms=None,
        timestamp_source="server_receive",
        time_meta_json={},
        ingested_at=utc_now(),
        similarity_score=0.90,
        threshold_used=0.55,
        second_best_score=None,
        ambiguous=False,
        uncertain=False,
        ambiguity_margin=0.05,
        uncertain_margin=0.05,
        dedup_window_seconds=30.0,
        model_name="buffalo_l/w600k_r50",
        model_version="buffalo_l-fake00000001",
        detector_version="det",
        alignment_spec="arcface",
        face_px=100.0,
        det_score=0.9,
        bbox_json={},
        evidence_jpeg=None,
        seen_mono=time.monotonic(),
        source_mode="LIVE",
    )
    assert runtime.event_writer._write_one_sync(late_task) is None


def test_part_d_1000_detections_snapshots_samples_erasure_under_2_seconds(app_ctx) -> None:
    """Deleting a person with 1,000 detections, 1,000 encrypted snapshots, 1,000 samples & noisy logs finishes < 2.0 s."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings: Settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-PERF-DEL")
    store = build_media_store(settings)
    store.ensure_dirs()

    with SessionLocal() as db:
        admin_u = db.scalar(select(User).where(User.username == "admin"))
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-PERF-1000", display_name="Perf Delete 1000")
        pid = int(p.id)
        db.add(
            ProcessingSession(
                id="sess-perf-1000",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="RECORDED",
                status="completed",
                sample_fps=2.0,
                max_frame_side=960,
                started_by=admin_u.id,
            )
        )
        db.flush()
        now = utc_now()
        cipher = encrypt_biometric_bytes(b"tiny-snap", settings)
        chk = hashlib.sha256(cipher).hexdigest()
        sz = len(cipher)

        media_objs: list[MediaObject] = []
        for idx in range(1000):
            put_res = store.put_bytes("detection_evidence", cipher, ext="bin")
            mo = MediaObject(
                storage_key=put_res.storage_key,
                media_type="detection_evidence",
                mime_type="image/jpeg",
                size_bytes=sz,
                checksum=chk,
                is_encrypted=True,
                is_active=True,
                created_at=now,
            )
            media_objs.append(mo)
        db.add_all(media_objs)
        db.flush()

        dets: list[Detection] = []
        for idx, mo in enumerate(media_objs):
            dets.append(
                Detection(
                    person_id=pid,
                    case_ref_snapshot="CASE-PERF-1000",
                    camera_id=cam["id"],
                    location_id=cam["location"]["id"],
                    camera_code_snapshot=cam["camera_id"],
                    camera_name_snapshot=cam["name"],
                    facility_snapshot=cam["facility"]["name"],
                    location_path_snapshot=cam["location"]["path"],
                    processing_session_id="sess-perf-1000",
                    media_id=mo.id,
                    event_time=now,
                    timestamp_source="server_receive",
                    ingested_at=now,
                    similarity_score=0.81,
                    threshold_used=0.55,
                    model_name="buffalo_l/w600k_r50",
                    model_version="buffalo_l-fake00000001",
                    detector_version="det",
                    alignment_spec="arcface",
                    face_px=96.0,
                    det_score=0.88,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.3},
                    review_status="pending",
                )
            )
        db.add_all(dets)
        db.flush()

        samples = [
            DetectionSample(
                detection_id=d.id,
                processing_session_id="sess-perf-1000",
                camera_id=cam["id"],
                person_id=pid,
                video_time_ms=float(i * 50),
                frame_index=i,
                kind="candidate",
                score=0.81,
                bbox_x1=0.1,
                bbox_y1=0.1,
                bbox_x2=0.3,
                bbox_y2=0.3,
            )
            for i, d in enumerate(dets)
        ]
        db.add_all(samples)

        noisy_audits = [
            AuditLog(user_id=admin_u.id, action="auth_login_ok", entity_type="auth", entity_id=str(i))
            for i in range(1500)
        ]
        db.add_all(noisy_audits)
        db.commit()

    t0 = time.perf_counter()
    res = client.delete(f"/api/persons/{pid}?mode=all", headers=admin_hdr)
    elapsed_s = time.perf_counter() - t0
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["detections_deleted"] == 1000
    assert body["samples_deleted"] == 1000
    assert body["media_purged"] >= 1000
    assert elapsed_s < 2.0, f"1000-detection erase took {elapsed_s:.3f}s (expected < 2.0s)"

    with SessionLocal() as db:
        assert (db.scalar(select(func.count(Detection.id))) or 0) == 0
        assert (db.scalar(select(func.count(DetectionSample.id))) or 0) == 0
        assert (db.scalar(select(func.count(MediaObject.id))) or 0) == 0
    assert store.list_keys("detection_evidence") == []
