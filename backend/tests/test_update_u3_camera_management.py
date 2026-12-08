from __future__ import annotations

from datetime import timedelta
import io
import json
from pathlib import Path
import sqlite3
import uuid

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select, text

from app.auth.security import hash_password
from app.config import Settings
from app.database.base import utc_now
from app.models.audit import AuditLog
from app.models.camera import Camera, MediaObject, ProtectedConfig, VideoSource
from app.models.mobile import CameraAssignment, StreamSession
from app.models.detection import Detection, DetectionReview, DetectionSample, Track, TrackEvent
from app.models.processing import ProcessingSession
from app.models.retention import Alert, ErasureRecord
from app.models.user import User, UserCameraAccess
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.integrity_service import check_integrity_sync
from app.services.retention_service import purge_pending_media_sync
from app.storage import build_media_store
from tests.conftest import auth_header, clear_test_must_change_password, make_client_for_settings
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec
from tests.test_phase7_timeline_and_api import _seed_detection


def _jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 120), (80, 140, 200)).save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def test_u3_camera_add_edit_derived_source_behavior_and_cap_removed(app_ctx) -> None:
    """Part 1: Simpler camera schema/API derives live vs offline behavior, keeps test/edit/toggle working, and has no enabled-camera cap."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    admin_hdr = auth_header(client, "admin", "admin123")

    fac = client.post("/api/facilities", headers=admin_hdr, json={"name": "U3 Hub", "facility_type": "railway_station"}).json()
    loc = client.post(f"/api/facilities/{fac['id']}/locations", headers=admin_hdr, json={"name": "Gate A", "location_type": "zone"}).json()

    # 1. Create CCTV camera WITHOUT source_mode, protocol, or stream_url -> derived streamless offline-video-only
    r_offline = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-U3-OFF",
            "name": "Offline Yard",
            "source_type": "CCTV",
            "facility_id": fac["id"],
            "location_id": loc["id"],
        },
    )
    assert r_offline.status_code == 201, r_offline.text
    c_off = r_offline.json()
    assert c_off["source_mode"] == "RECORDED"
    assert c_off["has_live_stream"] is False
    assert c_off["stream_status_label"] == "No live stream (offline videos only)"
    assert c_off["status"] == "configured"

    # Connectivity probe on streamless CCTV returns clear non-error message
    probe_off = client.post(f"/api/cameras/{c_off['id']}/test", headers=admin_hdr)
    assert probe_off.status_code == 200, probe_off.text
    assert probe_off.json()["status"] == "configured"
    assert "No live stream (offline videos only)" in probe_off.json()["message"]

    # 2. Create CCTV camera WITH RTSP stream + credentials -> derived LIVE, creds protected and never returned
    r_live = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-U3-LIVE",
            "name": "Live Concourse",
            "source_type": "CCTV",
            "facility_id": fac["id"],
            "location_id": loc["id"],
            "protocol": "RTSP",
            "stream_url": "rtsp://127.0.0.1:8554/u3gate",
            "username": "camuser",
            "password": "SuperSecretCamPassword#9",
        },
    )
    assert r_live.status_code == 201, r_live.text
    c_live = r_live.json()
    assert c_live["source_mode"] == "LIVE"
    assert c_live["has_live_stream"] is True
    assert c_live["stream_status_label"] == "Live stream configured"
    assert "SuperSecretCamPassword#9" not in json.dumps(c_live)

    # 3. Create Mobile camera without source_mode -> derived LIVE WebRTC
    r_mob = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "MOB-U3-1",
            "name": "Patrol Phone",
            "source_type": "MOBILE",
            "facility_id": fac["id"],
            "location_id": loc["id"],
        },
    )
    assert r_mob.status_code == 201, r_mob.text
    assert r_mob.json()["source_mode"] == "LIVE"
    assert r_mob.json()["has_live_stream"] is True

    # 4. Edit streamless CCTV to add RTSP stream -> switches cleanly to LIVE; then clear_stream=True reverts to streamless
    u1 = client.patch(
        f"/api/cameras/{c_off['id']}",
        headers=admin_hdr,
        json={"protocol": "RTSP", "stream_url": "rtsp://127.0.0.1:8554/added"},
    )
    assert u1.status_code == 200, u1.text
    assert u1.json()["has_live_stream"] is True
    assert u1.json()["source_mode"] == "LIVE"

    u2 = client.patch(
        f"/api/cameras/{c_off['id']}",
        headers=admin_hdr,
        json={"clear_stream": True},
    )
    assert u2.status_code == 200, u2.text
    assert u2.json()["has_live_stream"] is False
    assert u2.json()["source_mode"] == "RECORDED"
    assert u2.json()["stream_status_label"] == "No live stream (offline videos only)"

    # Enable/Disable keeps working and >4 enabled non-system cameras are allowed (enabled cap stays removed)
    assert client.post(f"/api/cameras/{c_off['id']}/disable", headers=admin_hdr).json()["is_enabled"] is False
    assert client.post(f"/api/cameras/{c_off['id']}/enable", headers=admin_hdr).json()["is_enabled"] is True

    for i in range(1, 5):
        r_extra = client.post(
            "/api/cameras",
            headers=admin_hdr,
            json={
                "camera_code": f"CAM-CAP-{i}",
                "name": f"Cap Free {i}",
                "source_type": "CCTV",
                "facility_id": fac["id"],
                "location_id": loc["id"],
                "is_enabled": True,
            },
        )
        assert r_extra.status_code == 201, r_extra.text

    with SessionLocal() as db:
        active_cnt = db.query(Camera).filter(Camera.is_enabled.is_(True), Camera.is_system.is_(False), Camera.deleted_at.is_(None)).count()
        assert active_cnt >= 7


def test_u3_camera_archive_delete_reuse_sessions_history_and_media(app_ctx) -> None:
    """Part 1: Default camera DELETE archives row, frees camera_code, stops sessions without offline alert, cleans scope/videos, keeps labeled history."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings: Settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    store = build_media_store(settings)

    fac = client.post("/api/facilities", headers=admin_hdr, json={"name": "Archive Hub", "facility_type": "custom"}).json()
    loc = client.post(f"/api/facilities/{fac['id']}/locations", headers=admin_hdr, json={"name": "Gate Del", "location_type": "zone"}).json()

    cam1 = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={"camera_code": "CAM-DEL-01", "name": "Target Gate Cam", "source_type": "MOBILE", "facility_id": fac["id"], "location_id": loc["id"]},
    ).json()
    cam2 = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={"camera_code": "CAM-KEEP-02", "name": "Surviving Cam", "source_type": "CCTV", "facility_id": fac["id"], "location_id": loc["id"]},
    ).json()

    # Seed restricted operator, scope access, assignment, person, exclusive + shared videos, running session, samples, detection, alert
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        op_user = User(
            username="op_del_scope",
            display_name="Scoped Del Op",
            password_hash=hash_password("StrongDelPass#1"),
            role="operator",
            is_active=True,
            must_change_password=False,
            camera_scope="restricted",
        )
        db.add(op_user)
        db.flush()
        db.add(UserCameraAccess(user_id=op_user.id, camera_id=cam1["id"]))
        db.add(CameraAssignment(camera_id=cam1["id"], user_id=op_user.id, assigned_by=admin.id))

        from app.models.biometric import FaceEmbedding

        person = _seed_person_with_embedding(db, settings, case_ref="CASE-ARCH-1", display_name="Person Archive", vector=_unit_vec(7))
        emb = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == person.id))
        ref_mo = db.get(MediaObject, emb.source_media_id)
        ref_s = store.put_bytes("reference_face", encrypt_biometric_bytes(_jpeg_bytes(), settings), ext="bin")
        ref_mo.media_type = "reference_face"
        ref_mo.storage_key = ref_s.storage_key
        ref_mo.size_bytes = ref_s.size_bytes
        ref_mo.checksum = ref_s.checksum

        excl_vid = store.put_bytes("video", b"fake-mp4-exclusive", ext="mp4")
        shared_vid = store.put_bytes("video", b"fake-mp4-shared", ext="mp4")
        m_excl = MediaObject(
            storage_key=excl_vid.storage_key,
            media_type="video",
            mime_type="video/mp4",
            size_bytes=excl_vid.size_bytes,
            checksum=excl_vid.checksum,
            original_filename="cam1_only.mp4",
            title="Cam1 Only Clip",
            is_encrypted=False,
            is_active=True,
        )
        m_shared = MediaObject(
            storage_key=shared_vid.storage_key,
            media_type="video",
            mime_type="video/mp4",
            size_bytes=shared_vid.size_bytes,
            checksum=shared_vid.checksum,
            original_filename="shared.mp4",
            title="Shared Clip",
            is_encrypted=False,
            is_active=True,
        )
        db.add_all([m_excl, m_shared])
        db.flush()

        # Bind m_excl via VideoSource AND a finished session on cam1; bind m_shared across BOTH cam1 and cam2
        vs1 = db.scalar(select(VideoSource).where(VideoSource.camera_id == cam1["id"]))
        if vs1 is not None:
            vs1.upload_media_id = m_excl.id
        now = utc_now()
        ps_run = ProcessingSession(
            id="sess-arch-run",
            camera_id=cam1["id"],
            source_type="MOBILE",
            source_mode="LIVE",
            status="running",
            sample_fps=2.0,
            max_frame_side=960,
            started_at=now - timedelta(minutes=2),
            started_by=admin.id,
        )
        ps_excl = ProcessingSession(
            id="sess-arch-vid1",
            camera_id=cam1["id"],
            source_type="MOBILE",
            source_mode="RECORDED",
            session_mode="batch",
            status="completed",
            sample_fps=2.0,
            max_frame_side=960,
            upload_media_id=m_excl.id,
            started_at=now - timedelta(minutes=10),
            ended_at=now - timedelta(minutes=9),
            started_by=admin.id,
        )
        ps_shared_1 = ProcessingSession(
            id="sess-shared-1",
            camera_id=cam1["id"],
            source_type="MOBILE",
            source_mode="RECORDED",
            session_mode="batch",
            status="completed",
            sample_fps=2.0,
            max_frame_side=960,
            upload_media_id=m_shared.id,
            started_at=now - timedelta(minutes=8),
            ended_at=now - timedelta(minutes=7),
            started_by=admin.id,
        )
        ps_shared_2 = ProcessingSession(
            id="sess-shared-2",
            camera_id=cam2["id"],
            source_type="CCTV",
            source_mode="RECORDED",
            session_mode="batch",
            status="completed",
            sample_fps=2.0,
            max_frame_side=960,
            upload_media_id=m_shared.id,
            started_at=now - timedelta(minutes=6),
            ended_at=now - timedelta(minutes=5),
            started_by=admin.id,
        )
        db.add_all([ps_run, ps_excl, ps_shared_1, ps_shared_2])
        db.flush()

        det = _seed_detection(
            db,
            person_id=person.id,
            case_ref=person.case_ref,
            cam=cam1,
            session_id=ps_run.id,
            event_time=now - timedelta(minutes=1),
            score=0.86,
        )
        ev_stored = store.put_bytes("detection_evidence", encrypt_biometric_bytes(_jpeg_bytes(), settings), ext="bin")
        ev_mo = db.get(MediaObject, det.media_id)
        ev_mo.storage_key = ev_stored.storage_key
        ev_mo.size_bytes = ev_stored.size_bytes
        ev_mo.checksum = ev_stored.checksum

        tr = Track(processing_session_id=ps_run.id, camera_id=cam1["id"], local_track_id=1, frame_count=5)
        db.add(tr)
        db.flush()
        db.add(TrackEvent(track_id=tr.id, detection_id=det.id))
        db.add(
            DetectionSample(
                processing_session_id=ps_excl.id,
                camera_id=cam1["id"],
                person_id=person.id,
                detection_id=det.id,
                video_time_ms=100.0,
                frame_index=1,
                kind="candidate",
                score=0.86,
                bbox_x1=0.1,
                bbox_y1=0.1,
                bbox_x2=0.3,
                bbox_y2=0.4,
            )
        )
        al = Alert(
            detection_id=det.id,
            camera_id=cam1["id"],
            person_id=person.id,
            alert_type="potential_match",
            priority="normal",
            severity="medium",
            status="open",
            occurrence_count=1,
            created_at=now,
            updated_at=now,
        )
        db.add(al)
        db.commit()
        ids = {
            "cam1": cam1["id"],
            "cam2": cam2["id"],
            "person_id": person.id,
            "det_id": det.id,
            "al_id": al.id,
            "m_excl_id": m_excl.id,
            "m_shared_id": m_shared.id,
            "excl_key": excl_vid.storage_key,
            "shared_key": shared_vid.storage_key,
        }

    # Preview returns accurate counts before deletion
    prev = client.get(f"/api/cameras/{ids['cam1']}/delete-preview", headers=admin_hdr)
    assert prev.status_code == 200, prev.text
    pv = prev.json()
    assert pv["camera_code"] == "CAM-DEL-01"
    assert pv["detections_count"] == 1
    assert pv["sessions_count"] == 3
    assert pv["active_sessions_count"] == 1
    assert pv["videos_count"] == 1
    assert pv["tracks_count"] == 1
    assert pv["alerts_count"] == 1
    assert pv["samples_count"] == 1

    # Archive delete (default DELETE)
    d_res = client.delete(f"/api/cameras/{ids['cam1']}", headers=admin_hdr)
    assert d_res.status_code == 200, d_res.text
    dr = d_res.json()
    assert dr["deleted"] is True and dr["archived"] is True
    assert dr["original_code"] == "CAM-DEL-01"
    assert dr["detections_kept"] == 1
    assert dr["sessions_stopped"] == 1
    assert dr["videos_marked"] == 1
    assert dr["assignments_removed"] == 1
    assert dr["scope_removed"] == 1

    # Camera excluded from active endpoints
    assert all(c["id"] != ids["cam1"] for c in client.get("/api/cameras", headers=admin_hdr).json())
    assert client.get(f"/api/cameras/{ids['cam1']}", headers=admin_hdr).status_code == 404
    assert all(c["camera_id"] != ids["cam1"] for c in client.get("/api/timeline/cameras", headers=admin_hdr).json()["items"])
    assert all(c["id"] != ids["cam1"] for c in client.get("/api/mobile/cameras", headers=admin_hdr).json())
    assert all(r["camera_id"] != ids["cam1"] for r in client.get("/api/reports/camera", headers=admin_hdr).json()["rows"])

    # Historical detections, evidence image, alerts, timeline, and first-last report preserve records with "(deleted camera)"
    dets = client.get("/api/detections", headers=admin_hdr).json()["items"]
    assert len(dets) == 1
    assert dets[0]["camera_deleted"] is True
    assert dets[0]["camera_name_snapshot"].endswith("(deleted camera)")
    assert dets[0]["camera_code_snapshot"] == "CAM-DEL-01"
    det_detail = client.get(f"/api/detections/{ids['det_id']}", headers=admin_hdr).json()
    assert det_detail["camera_deleted"] is True
    assert det_detail["camera_name_snapshot"].endswith("(deleted camera)")
    assert client.get(f"/api/detections/{ids['det_id']}/evidence", headers=admin_hdr).status_code == 200

    als = client.get("/api/alerts", headers=admin_hdr).json()["items"]
    assert len(als) == 1 and als[0]["camera_deleted"] is True and "(deleted camera)" in als[0]["camera_name"]

    tl = client.get(f"/api/persons/{ids['person_id']}/timeline?status_filter=all", headers=admin_hdr).json()
    assert len(tl["visits"]) == 1
    assert tl["visits"][0]["camera_deleted"] is True
    assert "(deleted camera)" in tl["visits"][0]["camera_name"]

    fl = client.get("/api/reports/first-last", headers=admin_hdr).json()
    assert fl["rows"][0]["first_sighting"]["camera_deleted"] is True
    assert "(deleted camera)" in fl["rows"][0]["first_sighting"]["camera_name"]

    # Freed camera_code CAN immediately be reused for a new camera
    reuse = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={"camera_code": "CAM-DEL-01", "name": "Replacement Gate", "source_type": "CCTV", "facility_id": fac["id"], "location_id": loc["id"]},
    )
    assert reuse.status_code == 201, reuse.text
    assert reuse.json()["camera_id"] == "CAM-DEL-01"

    # DB & purge worker checks
    with SessionLocal() as db:
        archived_cam = db.get(Camera, ids["cam1"])
        assert archived_cam is not None and archived_cam.deleted_at is not None
        assert archived_cam.original_code == "CAM-DEL-01"
        assert archived_cam.camera_code.startswith("__DEL_")
        assert archived_cam.is_enabled is False and archived_cam.status == "disabled"
        ps = db.get(ProcessingSession, "sess-arch-run")
        assert ps.status == "stopped" and ps.end_reason == "camera_deleted"
        assert db.scalar(select(Alert).where(Alert.camera_id == ids["cam1"], Alert.alert_type == "camera_offline")) is None
        assert db.scalar(select(UserCameraAccess).where(UserCameraAccess.camera_id == ids["cam1"])) is None
        assert db.scalar(select(CameraAssignment).where(CameraAssignment.camera_id == ids["cam1"])) is None
        assert db.get(MediaObject, ids["m_excl_id"]) is None
        assert db.get(MediaObject, ids["m_shared_id"]).delete_state == "active"

        purge_pending_media_sync(db, store, limit=50)
        db.commit()
        assert not (store.dir_for("video") / ids["excl_key"]).exists()
        assert (store.dir_for("video") / ids["shared_key"]).is_file()
        assert check_integrity_sync(db, settings=settings, deep=True)["healthy"] is True

        del_aud = db.scalar(select(AuditLog).where(AuditLog.action == "camera_deleted"))
        assert del_aud is not None
        d_json = json.dumps(del_aud.details or {})
        assert "Target Gate Cam" not in d_json
        assert "CAM-DEL-01" not in d_json


def test_u3_camera_delete_rbac_and_system_camera_guard(app_ctx) -> None:
    """Operators receive 403 on delete endpoints; OFFLINE-VIDEO-* virtual cameras return 403 SYSTEM_CAMERA_READONLY."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    fac = client.post("/api/facilities", headers=admin_hdr, json={"name": "Guard Hub", "facility_type": "custom"}).json()
    loc = client.post(f"/api/facilities/{fac['id']}/locations", headers=admin_hdr, json={"name": "Zone G", "location_type": "zone"}).json()
    cam = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={"camera_code": "CAM-RBAC-1", "name": "Guard Cam", "source_type": "CCTV", "facility_id": fac["id"], "location_id": loc["id"]},
    ).json()

    # Operator 403
    assert client.get(f"/api/cameras/{cam['id']}/delete-preview", headers=op_hdr).status_code == 403
    assert client.delete(f"/api/cameras/{cam['id']}", headers=op_hdr).status_code == 403
    assert (
        client.post(
            f"/api/cameras/{cam['id']}/erase",
            headers=op_hdr,
            json={"confirm_camera_code": "CAM-RBAC-1", "reason_category": "request", "reason": "Unauthorized attempt"},
        ).status_code
        == 403
    )

    # Virtual OFFLINE-VIDEO-* system camera 403 SYSTEM_CAMERA_READONLY
    with SessionLocal() as db:
        sys_cam = Camera(
            camera_code="OFFLINE-VIDEO-99",
            name="Offline Video Virtual",
            source_type="CCTV",
            source_mode="RECORDED",
            is_system=True,
            location_id=loc["id"],
            is_enabled=True,
            status="configured",
        )
        db.add(sys_cam)
        db.commit()
        sys_id = sys_cam.id

    # Preview reports is_system=True on OFFLINE-VIDEO-*; DELETE and POST /erase reject with 403 SYSTEM_CAMERA_READONLY
    pv_sys = client.get(f"/api/cameras/{sys_id}/delete-preview", headers=admin_hdr)
    assert pv_sys.status_code == 200 and pv_sys.json()["is_system"] is True

    for method, url, payload in (
        ("DELETE", f"/api/cameras/{sys_id}", None),
        ("POST", f"/api/cameras/{sys_id}/erase", {"confirm_camera_code": "OFFLINE-VIDEO-99", "reason_category": "request", "reason": "Should fail system guard"}),
    ):
        resp = client.request(method, url, headers=admin_hdr, json=payload)
        assert resp.status_code == 403, resp.text
        assert resp.json()["error"]["code"] == "SYSTEM_CAMERA_READONLY"


def test_u3_camera_permanent_erasure_raw_scan_and_integrity(tmp_path: Path) -> None:
    """Permanent camera erasure deletes all linked entities, purges files, scrubs DB/WAL raw bytes, writes counts-only tombstone, keeps others intact."""
    db_file = tmp_path / "cam_erase.db"
    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY="test-key-not-used-directly",
        BIOMETRIC_ENCRYPTION_KEY="test-key-not-used-directly",
        STORAGE_ROOT=str(tmp_path / "storage"),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
    )
    from cryptography.fernet import Fernet

    settings = settings.model_copy(
        update={
            "SECRETS_ENCRYPTION_KEY": Fernet.generate_key().decode("utf-8"),
            "BIOMETRIC_ENCRYPTION_KEY": Fernet.generate_key().decode("utf-8"),
        }
    )
    app, engine, SessionLocal = make_client_for_settings(settings)
    store = build_media_store(settings)
    try:
        with TestClient(app) as client:
            admin_hdr = auth_header(client, "admin", "admin123")
            fac = client.post("/api/facilities", headers=admin_hdr, json={"name": "Erase Hub", "facility_type": "custom"}).json()
            loc = client.post(f"/api/facilities/{fac['id']}/locations", headers=admin_hdr, json={"name": "Zone E", "location_type": "zone"}).json()

            secret_code = "CAM-ERASE-SEC77"
            secret_name = "ERASE_SECRET_CAMERA_77"
            secret_url = "rtsp://erase-cam-secret-77.local:554/stream"
            secret_pw = "EraseCamSecretPassword#77"
            secret_reason = "SECRET_CAMERA_ERASURE_REASON_99"

            target_cam = client.post(
                "/api/cameras",
                headers=admin_hdr,
                json={
                    "camera_code": secret_code,
                    "name": secret_name,
                    "source_type": "CCTV",
                    "facility_id": fac["id"],
                    "location_id": loc["id"],
                    "protocol": "RTSP",
                    "stream_url": secret_url,
                    "username": "erase_user",
                    "password": secret_pw,
                },
            ).json()
            keep_cam = client.post(
                "/api/cameras",
                headers=admin_hdr,
                json={"camera_code": "CAM-SURVIVE-1", "name": "Surviving Cam", "source_type": "CCTV", "facility_id": fac["id"], "location_id": loc["id"]},
            ).json()

            with SessionLocal() as db:
                admin = db.scalar(select(User).where(User.username == "admin"))
                clear_test_must_change_password(db)
                from app.models.biometric import FaceEmbedding

                person = _seed_person_with_embedding(db, settings, case_ref="CASE-KEPT-P1", display_name="Kept Person", vector=_unit_vec(11))
                emb = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == person.id))
                ref_mo = db.get(MediaObject, emb.source_media_id)
                ref_s = store.put_bytes("reference_face", encrypt_biometric_bytes(_jpeg_bytes(), settings), ext="bin")
                ref_mo.media_type = "reference_face"
                ref_mo.storage_key = ref_s.storage_key
                ref_mo.size_bytes = ref_s.size_bytes
                ref_mo.checksum = ref_s.checksum

                # Create exclusive video, session, detection + encrypted evidence, review, track, sample, alert, stream session
                vid_s = store.put_bytes("video", b"erase-video-bytes", ext="mp4")
                vid_mo = MediaObject(
                    storage_key=vid_s.storage_key,
                    media_type="video",
                    mime_type="video/mp4",
                    size_bytes=vid_s.size_bytes,
                    checksum=vid_s.checksum,
                    original_filename="erase_clip.mp4",
                    is_encrypted=False,
                    is_active=True,
                )
                db.add(vid_mo)
                db.flush()

                ps = ProcessingSession(
                    id="sess-erase-1",
                    camera_id=target_cam["id"],
                    source_type="CCTV",
                    source_mode="RECORDED",
                    session_mode="batch",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=960,
                    upload_media_id=vid_mo.id,
                    started_by=admin.id,
                )
                db.add(ps)
                db.flush()

                det_e = _seed_detection(
                    db,
                    person_id=person.id,
                    case_ref=person.case_ref,
                    cam=target_cam,
                    session_id=ps.id,
                    event_time=utc_now(),
                    score=0.91,
                )
                ev_s = store.put_bytes("detection_evidence", encrypt_biometric_bytes(_jpeg_bytes(), settings), ext="bin")
                ev_mo = db.get(MediaObject, det_e.media_id)
                ev_mo.storage_key = ev_s.storage_key
                ev_mo.size_bytes = ev_s.size_bytes
                ev_mo.checksum = ev_s.checksum

                db.add(
                    DetectionReview(
                        detection_id=det_e.id,
                        reviewer_id=admin.id,
                        decision="verified",
                        previous_status="pending",
                        reason="Verified before camera erase",
                    )
                )
                tr = Track(processing_session_id=ps.id, camera_id=target_cam["id"], local_track_id=1, frame_count=3)
                db.add(tr)
                db.flush()
                db.add(TrackEvent(track_id=tr.id, detection_id=det_e.id))
                db.add(
                    DetectionSample(
                        processing_session_id=ps.id,
                        camera_id=target_cam["id"],
                        person_id=person.id,
                        detection_id=det_e.id,
                        video_time_ms=250.0,
                        frame_index=2,
                        kind="candidate",
                        score=0.91,
                        bbox_x1=0.2,
                        bbox_y1=0.2,
                        bbox_x2=0.4,
                        bbox_y2=0.5,
                    )
                )
                db.add(
                    Alert(
                        detection_id=det_e.id,
                        camera_id=target_cam["id"],
                        person_id=person.id,
                        alert_type="potential_match",
                        priority="normal",
                        severity="medium",
                        status="open",
                        occurrence_count=1,
                    )
                )
                db.add(
                    StreamSession(
                        id=str(uuid.uuid4()),
                        camera_id=target_cam["id"],
                        user_id=admin.id,
                        status="ended",
                    )
                )
                db.add(CameraAssignment(camera_id=target_cam["id"], user_id=admin.id, assigned_by=admin.id))
                db.add(UserCameraAccess(user_id=admin.id, camera_id=target_cam["id"]))

                # Also seed surviving detection & session on keep_cam
                ps_keep = ProcessingSession(
                    id="sess-keep-1",
                    camera_id=keep_cam["id"],
                    source_type="CCTV",
                    source_mode="RECORDED",
                    session_mode="batch",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=960,
                    started_by=admin.id,
                )
                db.add(ps_keep)
                db.flush()
                det_keep = _seed_detection(
                    db,
                    person_id=person.id,
                    case_ref=person.case_ref,
                    cam=keep_cam,
                    session_id=ps_keep.id,
                    event_time=utc_now(),
                    score=0.88,
                )
                keep_ev_s = store.put_bytes("detection_evidence", encrypt_biometric_bytes(_jpeg_bytes(), settings), ext="bin")
                keep_ev_mo = db.get(MediaObject, det_keep.media_id)
                keep_ev_mo.storage_key = keep_ev_s.storage_key
                keep_ev_mo.size_bytes = keep_ev_s.size_bytes
                keep_ev_mo.checksum = keep_ev_s.checksum
                db.commit()

                vid_path = store.dir_for("video") / vid_s.storage_key
                ev_path = store.dir_for("detection_evidence") / ev_s.storage_key
                keep_ev_path = store.dir_for("detection_evidence") / keep_ev_s.storage_key

            # Wrong confirmation & short reason rejected
            bad_code = client.post(
                f"/api/cameras/{target_cam['id']}/erase",
                headers=admin_hdr,
                json={"confirm_camera_code": "WRONG", "reason_category": "test_data", "reason": secret_reason},
            )
            assert bad_code.status_code in (400, 422)
            bad_reason = client.post(
                f"/api/cameras/{target_cam['id']}/erase",
                headers=admin_hdr,
                json={"confirm_camera_code": secret_code, "reason_category": "test_data", "reason": "short"},
            )
            assert bad_reason.status_code in (400, 422)

            # Permanent erase succeeds
            er_resp = client.post(
                f"/api/cameras/{target_cam['id']}/erase",
                headers=admin_hdr,
                json={"confirm_camera_code": secret_code, "reason_category": "test_data", "reason": secret_reason},
            )
            assert er_resp.status_code == 200, er_resp.text
            er = er_resp.json()
            assert len(er["erasure_ref"]) == 36
            assert uuid.UUID(er["erasure_ref"])
            assert er["entity_type"] == "camera"
            assert er["erased_camera_id"] == target_cam["id"]
            assert er["detections_deleted"] == 1
            assert er["samples_deleted"] == 1
            assert er["reviews_deleted"] == 1
            assert er["tracks_deleted"] == 1
            assert er["alerts_deleted"] == 1
            assert er["sessions_deleted"] == 1
            assert er["videos_marked"] == 1
            assert er["media_files_purged"] >= 2
            assert er["media_files_failed"] == 0
            assert er["db_verified_clean"] is True
            assert er["raw_bytes_verified_clean"] is True

            assert not vid_path.exists()
            assert not ev_path.exists()
            assert keep_ev_path.is_file()

            with SessionLocal() as db:
                assert db.get(Camera, target_cam["id"]) is None
                assert db.get(Camera, keep_cam["id"]) is not None
                assert db.scalar(select(VideoSource).where(VideoSource.camera_id == target_cam["id"])) is None
                assert db.scalar(select(ProtectedConfig)) is None
                assert db.scalar(select(Detection).where(Detection.camera_id == target_cam["id"])) is None
                assert db.scalar(select(DetectionSample).where(DetectionSample.camera_id == target_cam["id"])) is None
                assert db.scalar(select(Detection).where(Detection.camera_id == keep_cam["id"])) is not None
                tomb = db.scalar(select(ErasureRecord).where(ErasureRecord.entity_type == "camera"))
                assert tomb is not None and tomb.erased_camera_id == target_cam["id"]
                assert tomb.detections_deleted == 1 and tomb.sessions_deleted == 1 and tomb.videos_marked == 1
                aud = db.scalar(select(AuditLog).where(AuditLog.action == "camera_erased"))
                assert aud is not None
                for marker in (secret_code, secret_name, secret_url, secret_pw, secret_reason):
                    assert marker not in json.dumps(aud.details or {})
                assert check_integrity_sync(db, settings=settings, deep=True)["healthy"] is True

        # Flush SQLite WAL + scan raw .db and -wal bytes directly
        conn = sqlite3.connect(db_file)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
        wal_file = Path(f"{db_file}-wal")
        raw_bytes = db_file.read_bytes() + (wal_file.read_bytes() if wal_file.is_file() else b"")
        for marker in (secret_code, secret_name, secret_url, secret_pw, secret_reason):
            assert marker.encode("utf-8") not in raw_bytes
    finally:
        engine.dispose()
