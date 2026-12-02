from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import select

from app.config import Settings
from app.database.base import utc_now
from app.database.session import build_engine
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import MediaObject, ProtectedConfig
from app.models.detection import Detection
from app.models.processing import ProcessingSession
from app.models.user import User
from app.ops.backup import (
    BackupError,
    create_backup,
    list_backups,
    prune_backups,
    restore_backup,
    verify_backup,
)
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.integrity_service import check_integrity_sync
from app.services.secrets_service import encrypt_secret_payload
from app.storage import build_media_store
from tests.conftest import auth_header, make_client_for_settings
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding


def _sample_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (40, 120, 200)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def test_encrypted_backup_verify_tamper_wrong_key_restore_and_prune(
    app_ctx,
    tmp_path: Path,
) -> None:
    settings: Settings = app_ctx["settings"]
    SessionLocal = app_ctx["SessionLocal"]
    client: TestClient = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-BAK", source_mode="LIVE")

    store = build_media_store(settings)
    store.ensure_dirs()
    jpg_bytes = _sample_jpeg()
    plain_sha = hashlib.sha256(jpg_bytes).hexdigest()

    backup_dir = tmp_path / "backups"
    passphrase = "CorrectBackupPassphrase#2026"

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-BAK-001", display_name="Backup Target")
        emb = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p.id))
        old_mo = db.get(MediaObject, emb.source_media_id)

        enc_ref = encrypt_biometric_bytes(jpg_bytes, settings)
        ref_obj = store.put_bytes("reference_face", enc_ref, ext="bin")
        ref_mo = MediaObject(
            storage_key=ref_obj.storage_key,
            media_type="reference_face",
            mime_type="application/octet-stream",
            size_bytes=ref_obj.size_bytes,
            checksum=plain_sha,
            is_encrypted=True,
            is_active=True,
        )
        db.add(ref_mo)
        db.flush()
        emb.source_media_id = ref_mo.id
        db.flush()
        if old_mo:
            db.delete(old_mo)

        enc_ev = encrypt_biometric_bytes(jpg_bytes, settings)
        ev_obj = store.put_bytes("detection_evidence", enc_ev, ext="bin")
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
                id="s-bak-1",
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
            processing_session_id="s-bak-1",
            media_id=ev_mo.id,
            event_time=utc_now(),
            timestamp_source="server_receive",
            ingested_at=utc_now(),
            similarity_score=0.89,
            threshold_used=0.55,
            model_name="buffalo_l/w600k_r50",
            model_version="v1",
            detector_version="det",
            alignment_spec="arcface",
            face_px=120.0,
            det_score=0.92,
            bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
            review_status="verified",
        )
        db.add(det)
        # Protected config for canary secret check
        db.add(ProtectedConfig(ciphertext=encrypt_secret_payload({"rtsp_url": "rtsp://secret:pass@cam"}, settings)))
        db.commit()
        p_id = p.id
        det_id = det.id

    # Create encrypted backup bundle
    bak1 = create_backup(passphrase=passphrase, settings=settings, backup_dir=backup_dir)
    bundle_path = Path(bak1["backup_path"])
    manifest_text = (bundle_path / "manifest.json").read_text(encoding="utf-8")
    assert settings.BIOMETRIC_ENCRYPTION_KEY not in manifest_text
    assert settings.SECRETS_ENCRYPTION_KEY not in manifest_text
    assert "CASE-BAK-001" not in manifest_text
    assert "Backup Target" not in manifest_text
    assert passphrase not in manifest_text

    # Verify ok
    v_ok = verify_backup(bundle_path, passphrase=passphrase)
    assert v_ok["valid"] is True
    assert v_ok["sqlite_integrity_ok"] is True

    # Wrong passphrase fails
    with pytest.raises(BackupError, match="passphrase"):
        verify_backup(bundle_path, passphrase="WrongPassphraseValue!")

    # Tampered archive byte fails cleanly (leave copy intact, tamper copy)
    tampered_bundle = backup_dir / "backup_tampered_copy"
    shutil.copytree(bundle_path, tampered_bundle)
    enc_data = bytearray((tampered_bundle / "archive.enc").read_bytes())
    enc_data[-10] ^= 0xFF
    (tampered_bundle / "archive.enc").write_bytes(bytes(enc_data))
    with pytest.raises(BackupError):
        verify_backup(tampered_bundle, passphrase=passphrase)
    shutil.rmtree(tampered_bundle)

    # Restore refusal against wrong biometric key
    wrong_key_settings = settings.model_copy(update={"BIOMETRIC_ENCRYPTION_KEY": Fernet.generate_key().decode("utf-8")})
    with pytest.raises(BackupError, match="fingerprint mismatch"):
        restore_backup(
            bundle_path,
            passphrase=passphrase,
            target_database_url=f"sqlite:///{(tmp_path / 'wrong_key.db').as_posix()}",
            target_storage_root=tmp_path / "wrong_key_storage",
            settings=wrong_key_settings,
            force=True,
        )

    # Restore refusal against configured dev/live target
    with pytest.raises(BackupError, match="Refusing to overwrite"):
        restore_backup(
            bundle_path,
            passphrase=passphrase,
            target_database_url=settings.DATABASE_URL,
            target_storage_root=settings.storage_root_path,
            settings=settings,
            force=True,
        )

    # Restore cleanly into brand new isolated directory & verify end-to-end API decryption + timeline
    restored_db = tmp_path / "restored_env" / "restored.db"
    restored_storage = tmp_path / "restored_env" / "storage"
    restored_url = f"sqlite:///{restored_db.as_posix()}"

    r_res = restore_backup(
        bundle_path,
        passphrase=passphrase,
        target_database_url=restored_url,
        target_storage_root=restored_storage,
        settings=settings,
        force=True,
    )
    assert r_res["restored"] is True
    assert r_res["files_restored"] == 2

    restored_settings = settings.model_copy(
        update={
            "DATABASE_URL": restored_url,
            "STORAGE_ROOT": str(restored_storage),
            "STORAGE_DIR": "",
            "BIOMETRIC_STORAGE_DIR": "",
        }
    )
    restored_app, restored_eng, _ = make_client_for_settings(restored_settings)
    try:
        with TestClient(restored_app) as r_client:
            r_hdr = auth_header(r_client, "operator", "operator123")
            img_r = r_client.get(f"/api/persons/{p_id}/reference-image", headers=r_hdr)
            assert img_r.status_code == 200
            assert img_r.content.startswith(b"\xff\xd8")

            ev_r = r_client.get(f"/api/detections/{det_id}/evidence", headers=r_hdr)
            assert ev_r.status_code == 200
            assert ev_r.content.startswith(b"\xff\xd8")

            tl_r = r_client.get(f"/api/persons/{p_id}/timeline", headers=r_hdr)
            assert tl_r.status_code == 200
            assert tl_r.json()["last_confirmed_sighting"]["id"] == det_id
    finally:
        restored_eng.dispose()

    # Second backup + prune keeps only newest 1
    bak2 = create_backup(passphrase=passphrase, settings=settings, backup_dir=backup_dir)
    assert len(list_backups(backup_dir, settings=settings)) == 2
    pruned = prune_backups(backup_dir, keep_count=1, settings=settings)
    assert pruned["kept"] == 1
    assert len(pruned["pruned"]) == 1
    assert [b["backup_id"] for b in list_backups(backup_dir, settings=settings)] == [bak2["backup_id"]]


def test_integrity_checker_deep_orphan_missing_mark_missing_and_cli(
    app_ctx,
    tmp_path: Path,
) -> None:
    settings: Settings = app_ctx["settings"]
    SessionLocal = app_ctx["SessionLocal"]
    client: TestClient = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-INT")

    store = build_media_store(settings)
    store.ensure_dirs()
    jpg_bytes = _sample_jpeg()

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-INT-1", display_name="Integrity User")
        emb = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p.id))
        old_mo = db.get(MediaObject, emb.source_media_id)

        enc_ref = encrypt_biometric_bytes(jpg_bytes, settings)
        ref_obj = store.put_bytes("reference_face", enc_ref, ext="bin")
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
        if old_mo:
            db.delete(old_mo)

        enc_ev = encrypt_biometric_bytes(jpg_bytes, settings)
        ev_obj = store.put_bytes("detection_evidence", enc_ev, ext="bin")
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
                id="s-int-1",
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
            processing_session_id="s-int-1",
            media_id=ev_mo.id,
            event_time=utc_now(),
            timestamp_source="server_receive",
            ingested_at=utc_now(),
            similarity_score=0.84,
            threshold_used=0.55,
            model_name="buffalo_l/w600k_r50",
            model_version="v1",
            detector_version="det",
            alignment_spec="arcface",
            face_px=120.0,
            det_score=0.92,
            bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
            review_status="pending",
        )
        db.add(det)
        db.commit()
        p_id = p.id
        det_id = det.id

        # 1) Clean deep integrity check
        rep_clean = check_integrity_sync(db, settings=settings, store=store, deep=True)
        assert rep_clean["healthy"] is True
        assert rep_clean["missing_files_count"] == 0
        assert rep_clean["decrypt_failures_count"] == 0

    # 2) Corrupt/delete: delete evidence file + add orphan file
    assert store.delete("detection_evidence", ev_obj.storage_key) is True
    orphan = store.put_bytes("video", b"orphan-video-data", ext="mp4")

    # Missing file endpoints return 404 MEDIA_MISSING, never 500
    ev_resp = client.get(f"/api/detections/{det_id}/evidence", headers=op_hdr)
    assert ev_resp.status_code == 404
    assert ev_resp.json()["error"]["code"] == "MEDIA_MISSING"

    # Read-only integrity scan reports anomaly WITHOUT mutating orphan or Detection
    with SessionLocal() as db:
        rep_ro = check_integrity_sync(db, settings=settings, store=store, deep=True, mark_missing=False, record_result=False)
        assert rep_ro["healthy"] is False
        assert rep_ro["missing_files_count"] == 1
        assert rep_ro["orphan_files_count"] == 1
        assert store.exists("video", orphan.storage_key)
        assert db.get(Detection, det_id).evidence_state == "active"

        # --mark-missing sets evidence_state='missing' cleanly while orphan stays untouched
        rep_mark = check_integrity_sync(db, settings=settings, store=store, deep=False, mark_missing=True)
        assert rep_mark["marked_missing_detections"] == 1
        assert db.get(Detection, det_id).evidence_state == "missing"
        assert store.exists("video", orphan.storage_key)

    # Restore missing file so clean CLI drill succeeds via check-integrity CLI
    store.put_bytes("reference_face", encrypt_biometric_bytes(jpg_bytes, settings), ext="bin")  # extra orphan ok
    backend_dir = Path(__file__).resolve().parents[1]
    pass_file = tmp_path / "pass.txt"
    pass_file.write_text("CliPassphrase#2026\n", encoding="utf-8")
    cli_bak_dir = tmp_path / "cli_backups"
    cli_storage = settings.storage_root_path

    c1 = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.cli",
            "backup",
            "create",
            "--passphrase-file",
            str(pass_file),
            "--database-url",
            settings.DATABASE_URL,
            "--storage-root",
            str(cli_storage),
            "--backup-dir",
            str(cli_bak_dir),
        ],
        cwd=str(backend_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert c1.returncode == 0, c1.stderr
    assert "backup created" in c1.stdout
    bak_bundles = list_backups(cli_bak_dir, settings=settings)
    assert len(bak_bundles) == 1

    c2 = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.cli",
            "backup",
            "verify",
            "--backup",
            bak_bundles[0]["backup_path"],
            "--passphrase-file",
            str(pass_file),
        ],
        cwd=str(backend_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert c2.returncode == 0, c2.stderr
    assert "backup verify ok" in c2.stdout
