from __future__ import annotations

from datetime import timedelta
import hashlib
import json
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database.base import utc_now
from app.models.biometric import FaceEmbedding
from app.models.camera import MediaObject
from app.models.detection import Detection
from app.models.processing import ProcessingSession
from app.models.user import User
from app.ops.backup import create_backup
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.storage import build_media_store
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _assert_no_forbidden_fields, _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding


def test_phase8_admin_apis_rbac_stored_record_and_health(app_ctx, tmp_path: Path) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-API8")
    store = build_media_store(settings)
    store.ensure_dirs()

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-API8-1", display_name="API Eight")
        emb = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p.id))
        old_mo = db.get(MediaObject, emb.source_media_id)
        ref_obj = store.put_bytes("reference_face", encrypt_biometric_bytes(b"ref-bytes", settings), ext="bin")
        ref_mo = MediaObject(
            storage_key=ref_obj.storage_key,
            media_type="reference_face",
            mime_type="application/octet-stream",
            size_bytes=ref_obj.size_bytes,
            checksum=hashlib.sha256(b"ref-bytes").hexdigest(),
            is_encrypted=True,
            is_active=True,
        )
        db.add(ref_mo)
        db.flush()
        emb.source_media_id = ref_mo.id
        db.flush()
        if old_mo:
            db.delete(old_mo)

        ev_obj = store.put_bytes("detection_evidence", encrypt_biometric_bytes(b"ev-bytes", settings), ext="bin")
        old_t = utc_now() - timedelta(days=45)
        ev_mo = MediaObject(
            storage_key=ev_obj.storage_key,
            media_type="detection_evidence",
            mime_type="image/jpeg",
            size_bytes=ev_obj.size_bytes,
            checksum=ev_obj.checksum,
            is_encrypted=True,
            is_active=True,
            created_at=old_t,
        )
        db.add(ev_mo)
        db.add(
            ProcessingSession(
                id="s-api8",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="LIVE",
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
            processing_session_id="s-api8",
            media_id=ev_mo.id,
            event_time=old_t,
            timestamp_source="server_receive",
            ingested_at=old_t,
            similarity_score=0.87,
            threshold_used=0.55,
            model_name="buffalo_l/w600k_r50",
            model_version="v1",
            detector_version="det",
            alignment_spec="arcface",
            face_px=120.0,
            det_score=0.92,
            bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
            review_status="pending",
            created_at=old_t,
            updated_at=old_t,
        )
        db.add(det)
        db.flush()
        from app.models.retention import Alert

        db.add(
            Alert(
                detection_id=det.id,
                camera_id=cam["id"],
                person_id=p.id,
                alert_type="potential_match",
                priority="normal",
                severity="medium",
                status="open",
                occurrence_count=1,
                payload_json={"detection_id": det.id},
                created_at=old_t,
                updated_at=old_t,
            )
        )
        db.commit()
        p_id = p.id
        det_id = det.id

    # 1) RBAC checks: unauth -> 401, operator -> 403
    for method, url, body in [
        ("GET", "/api/admin/retention", None),
        ("PUT", "/api/admin/retention", {"evidence_unverified_days": 15}),
        ("POST", "/api/admin/retention/dry-run", {}),
        ("POST", "/api/admin/retention/execute", {"confirm_phrase": "RUN RETENTION"}),
        ("GET", "/api/admin/storage/summary", None),
        ("GET", "/api/admin/integrity", None),
        ("POST", "/api/admin/integrity/check", {"deep": False, "mark_missing": False}),
        ("POST", "/api/admin/db/maintenance", {"checkpoint_only": True}),
        ("GET", "/api/admin/backups", None),
        ("GET", f"/api/persons/{p_id}/erase/preview", None),
        ("POST", f"/api/persons/{p_id}/erase", {"confirm_case_ref": "X", "reason_category": "request", "reason": "x" * 12}),
    ]:
        r_unauth = client.request(method, url, json=body)
        assert r_unauth.status_code == 401
        r_op = client.request(method, url, headers=op_hdr, json=body)
        assert r_op.status_code == 403

    # 2) Stored record & DET-ref in /api/detections/{id} without leaking secrets
    det_res = client.get(f"/api/detections/{det_id}", headers=op_hdr)
    assert det_res.status_code == 200
    det_body = det_res.json()
    assert det_body["detection_ref"] == f"DET-{det_id:06d}"
    assert det_body["evidence_state"] == "active"
    sr = det_body["stored_record"]
    assert sr["detection_ref"] == f"DET-{det_id:06d}"
    assert sr["person_ref"] == "CASE-API8-1"
    assert sr["storage_backend"] == "local"
    assert "never a person identity" in sr["track_scope_note"]
    _assert_no_forbidden_fields(det_body)

    # 3) Admin retention policy update, dry-run, execute
    r_put = client.put("/api/admin/retention", headers=admin_hdr, json={"evidence_unverified_days": 20})
    assert r_put.status_code == 200
    assert r_put.json()["policy"]["evidence_unverified_days"] == 20
    assert r_put.json()["policy"]["autorun"] is False

    r_dry = client.post("/api/admin/retention/dry-run", headers=admin_hdr)
    assert r_dry.status_code == 200
    assert r_dry.json()["candidates"]["evidence_unverified"] == 1

    r_bad_exec = client.post("/api/admin/retention/execute", headers=admin_hdr, json={"confirm_phrase": "NOPE"})
    assert r_bad_exec.status_code == 422

    r_exec = client.post("/api/admin/retention/execute", headers=admin_hdr, json={"confirm_phrase": "RUN RETENTION"})
    assert r_exec.status_code == 200
    assert r_exec.json()["purge_result"]["purged"] == 1

    det_after = client.get(f"/api/detections/{det_id}", headers=op_hdr).json()
    assert det_after["evidence_state"] == "purged"
    assert det_after["has_evidence"] is False
    ev_404 = client.get(f"/api/detections/{det_id}/evidence", headers=op_hdr)
    assert ev_404.status_code == 404
    assert ev_404.json()["error"]["code"] == "MEDIA_MISSING"

    # 4) Integrity & maintenance + backups inventory & /api/system/health
    r_int = client.post("/api/admin/integrity/check", headers=admin_hdr, json={"deep": True, "mark_missing": False})
    assert r_int.status_code == 200
    assert r_int.json()["healthy"] is True

    r_maint = client.post("/api/admin/db/maintenance", headers=admin_hdr, json={"checkpoint_only": False})
    assert r_maint.status_code == 200
    assert r_maint.json()["vacuumed"] is True

    # Maintenance refused with 409 when active processing session exists
    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        db.add(
            ProcessingSession(
                id="s-api8-active",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="LIVE",
                status="running",
                sample_fps=2.0,
                max_frame_side=960,
                started_by=admin_user.id,
            )
        )
        db.commit()
    r_maint_blk = client.post("/api/admin/db/maintenance", headers=admin_hdr, json={"checkpoint_only": False})
    assert r_maint_blk.status_code == 409
    assert r_maint_blk.json()["error"]["code"] == "MAINTENANCE_BLOCKED"

    with SessionLocal() as db:
        sess_row = db.get(ProcessingSession, "s-api8-active")
        assert sess_row is not None
        sess_row.status = "completed"
        sess_row.ended_at = utc_now()
        db.commit()

    # Backup inventory + health check telemetry
    bak_dir = tmp_path / "bak_api_dir"
    settings_bak = settings.model_copy(update={"BACKUP_DIR": str(bak_dir)})
    create_backup(passphrase="ApiHealthPass#2026", settings=settings_bak, backup_dir=bak_dir)
    # Also check health without breaking app settings override
    r_health = client.get("/api/system/health")
    assert r_health.status_code == 200
    h = r_health.json()
    assert h["phase"] == "10A"
    assert h["database"]["status"] == "ok"
    assert h["database"]["journal_mode"] == "wal"
    assert h["storage"]["backend"] == "local"
    assert h["storage"]["readable_writable"] is True
    assert h["last_retention_run"] is not None
    assert h["last_integrity_run"] is not None

    r_sum = client.get("/api/admin/storage/summary", headers=admin_hdr)
    assert r_sum.status_code == 200
    _assert_no_forbidden_fields(r_sum.json())
    assert "CASE-API8-1" not in json.dumps(r_sum.json())

    # 5) Admin person erasure preview + execute via HTTP API
    prev = client.get(f"/api/persons/{p_id}/erase/preview", headers=admin_hdr)
    assert prev.status_code == 200
    assert prev.json()["detections_count"] == 1

    er = client.post(
        f"/api/persons/{p_id}/erase",
        headers=admin_hdr,
        json={
            "confirm_case_ref": "CASE-API8-1",
            "reason_category": "test_data",
            "reason": "Remove synthetic API test person.",
        },
    )
    assert er.status_code == 200
    assert er.json()["db_verified_clean"] is True
    assert er.json()["raw_bytes_verified_clean"] is True
    assert client.get(f"/api/persons/{p_id}/timeline", headers=op_hdr).status_code == 404


def test_repo_gitignore_and_tracked_secret_hygiene() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    # Ignored patterns must match all WAL/SHM/backup/storage paths
    for sample in (
        "test.db",
        "test.db-wal",
        "test.db-shm",
        "test.sqlite-wal",
        "test.sqlite-shm",
        "snapshot.bak",
        "backups/b1/manifest.json",
        "backend/backups/b1/manifest.json",
        "storage_bak/file.bin",
    ):
        chk = subprocess.run(
            ["git", "check-ignore", sample],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        assert chk.returncode == 0, f"Expected .gitignore to ignore {sample}"

    ls = subprocess.run(
        ["git", "ls-files"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    )
    tracked = [line.strip() for line in ls.stdout.splitlines() if line.strip()]
    for path_str in tracked:
        lower = path_str.lower()
        assert not (lower.endswith(".env") and not lower.endswith(".env.example")), f"Tracked .env: {path_str}"
        assert not lower.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".bak", ".pem", ".key")), f"Tracked secret/DB: {path_str}"
        assert not lower.startswith(("storage/", "backend/storage/", "backups/", "backend/backups/")), f"Tracked runtime dir: {path_str}"


def test_phase8_stored_record_all_10_and_restart_persistence(app_ctx) -> None:
    """Create full dataset, dispose engine, start brand new app instance & verify all 10 Stored Record items."""
    import io
    from PIL import Image
    from app.models.detection import DetectionReview, Track, TrackEvent
    from tests.conftest import make_client_for_settings

    client1: TestClient = app_ctx["client"]
    SessionLocal1 = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client1, "admin", "admin123")
    op_hdr = auth_header(client1, "operator", "operator123")
    _, _, cam = _setup_site_and_camera(client1, admin_hdr, code="CAM-PERSIST")

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (50, 90, 140)).save(buf, format="JPEG", quality=85)
    jpg_bytes = buf.getvalue()
    store = build_media_store(settings)
    store.ensure_dirs()

    with SessionLocal1() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-PERSIST-1", display_name="Persist User")
        emb = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p.id))
        old_ref_mo = db.get(MediaObject, emb.source_media_id)

        ref_obj = store.put_bytes("reference_face", encrypt_biometric_bytes(jpg_bytes, settings), ext="bin")
        ref_mo = MediaObject(
            storage_key=ref_obj.storage_key,
            media_type="reference_face",
            mime_type="application/octet-stream",
            size_bytes=ref_obj.size_bytes,
            checksum=hashlib.sha256(jpg_bytes).hexdigest(),
            is_encrypted=True,
            is_active=True,
        )
        db.add(ref_mo)
        db.flush()
        emb.source_media_id = ref_mo.id
        db.flush()
        if old_ref_mo is not None:
            db.delete(old_ref_mo)

        ev_obj = store.put_bytes("detection_evidence", encrypt_biometric_bytes(jpg_bytes, settings), ext="bin")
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
                id="s-persist-1",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="LIVE",
                status="completed",
                sample_fps=2.0,
                max_frame_side=960,
                started_by=admin_user.id,
            )
        )
        db.flush()
        t_ev = utc_now()
        det = Detection(
            person_id=p.id,
            case_ref_snapshot=p.case_ref,
            camera_id=cam["id"],
            location_id=cam["location"]["id"],
            camera_code_snapshot=cam["camera_id"],
            camera_name_snapshot=cam["name"],
            facility_snapshot=cam["facility"]["name"],
            location_path_snapshot=cam["location"]["path"],
            processing_session_id="s-persist-1",
            media_id=ev_mo.id,
            event_time=t_ev,
            first_seen_at=t_ev,
            last_seen_at=t_ev,
            timestamp_source="server_receive",
            ingested_at=t_ev,
            similarity_score=0.91,
            threshold_used=0.55,
            model_name="buffalo_l/w600k_r50",
            model_version="v1",
            detector_version="det",
            alignment_spec="arcface",
            face_px=112.0,
            det_score=0.93,
            bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
            review_status="verified",
            reviewed_by=admin_user.id,
            reviewed_at=t_ev,
            review_reason="Confirmed baseline review",
        )
        db.add(det)
        db.flush()
        trk = Track(processing_session_id="s-persist-1", camera_id=cam["id"], local_track_id=1)
        db.add(trk)
        db.flush()
        db.add(TrackEvent(track_id=trk.id, detection_id=det.id))
        db.add(
            DetectionReview(
                detection_id=det.id,
                reviewer_id=admin_user.id,
                decision="verified",
                reason="Confirmed baseline review",
                previous_status="pending",
            )
        )
        db.commit()
        p_id = p.id
        det_id = det.id

    # Create a brand new FastAPI app + SQLite engine simulating process restart
    new_app, new_engine, _ = make_client_for_settings(settings)
    try:
        with TestClient(new_app) as client2:
            op2 = auth_header(client2, "operator", "operator123")
            # 1) Reference photograph + person profile
            assert client2.get(f"/api/persons/{p_id}", headers=op2).json()["case_ref"] == "CASE-PERSIST-1"
            ref_img = client2.get(f"/api/persons/{p_id}/reference-image", headers=op2)
            assert ref_img.status_code == 200 and ref_img.content.startswith(b"\xff\xd8")
            # 2-10) Camera, facility, location, evidence crop, score/threshold, review history, track & timeline
            cams_r = client2.get("/api/cameras", headers=op2)
            assert any(c["camera_id"] == "CAM-PERSIST" for c in cams_r.json())

            ev_img = client2.get(f"/api/detections/{det_id}/evidence", headers=op2)
            assert ev_img.status_code == 200 and ev_img.content.startswith(b"\xff\xd8")

            det_r = client2.get(f"/api/detections/{det_id}", headers=op2).json()
            assert det_r["camera_code_snapshot"] == "CAM-PERSIST"
            assert det_r["facility_snapshot"]
            assert det_r["location_path_snapshot"]
            assert det_r["review_status"] == "verified"
            assert len(det_r["reviews"]) == 1
            assert det_r["stored_record"]["detection_ref"] == f"DET-{det_id:06d}"
            assert det_r["stored_record"]["person_ref"] == "CASE-PERSIST-1"
            assert det_r["stored_record"]["review_history_count"] == 1
            assert det_r["track_summary"]["local_track_id"] == 1

            tl_r = client2.get(f"/api/persons/{p_id}/timeline", headers=op2).json()
            assert tl_r["last_confirmed_sighting"]["id"] == det_id
    finally:
        new_engine.dispose()
