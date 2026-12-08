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


def test_backup_concurrent_writer_videos_active_session_and_integrity_faults(app_ctx, tmp_path: Path) -> None:
    """Cover active-writer hot backup, --allow-active/--include-videos, CLI prune dry-run, corrupt cipher & raw enum faults."""
    import sqlite3
    import threading
    import time
    from datetime import timedelta

    settings: Settings = app_ctx["settings"]
    SessionLocal = app_ctx["SessionLocal"]
    client: TestClient = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-BAK2")
    store = build_media_store(settings)
    store.ensure_dirs()
    jpg_bytes = _sample_jpeg()
    passphrase = "ConcurrentBackupPass#2026"
    backup_dir = tmp_path / "bak_conc"

    # Seed video + encrypted ref + corrupt cipher file for integrity check later
    vid_obj = store.put_bytes("video", b"sample-video-raw-bytes", ext="mp4")
    enc_ref = encrypt_biometric_bytes(jpg_bytes, settings)
    ref_obj = store.put_bytes("reference_face", enc_ref, ext="bin")

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-CONC-BAK", display_name="Conc Backup")
        emb = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p.id))
        old_mo = db.get(MediaObject, emb.source_media_id)
        ref_mo = MediaObject(
            storage_key=ref_obj.storage_key,
            media_type="reference_face",
            mime_type="application/octet-stream",
            size_bytes=ref_obj.size_bytes,
            checksum=hashlib.sha256(jpg_bytes).hexdigest(),
            is_encrypted=True,
            is_active=True,
        )
        vid_mo = MediaObject(
            storage_key=vid_obj.storage_key,
            media_type="video",
            mime_type="video/mp4",
            size_bytes=vid_obj.size_bytes,
            checksum=vid_obj.checksum,
            is_encrypted=False,
            is_active=True,
        )
        db.add_all([ref_mo, vid_mo])
        db.flush()
        emb.source_media_id = ref_mo.id
        db.flush()
        if old_mo:
            db.delete(old_mo)
        db.add(
            ProcessingSession(
                id="s-bak-active",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="LIVE",
                status="running",
                sample_fps=2.0,
                max_frame_side=960,
                started_at=utc_now() - timedelta(hours=13),
                started_by=admin_user.id,
            )
        )
        db.commit()

    # Active session refused unless allow_active=True; videos excluded by default unless include_videos=True
    with pytest.raises(BackupError, match="Active"):
        create_backup(passphrase=passphrase, settings=settings, backup_dir=backup_dir)

    bak_no_vid = create_backup(
        passphrase=passphrase,
        settings=settings,
        backup_dir=backup_dir,
        allow_active=True,
        include_videos=False,
    )
    assert bak_no_vid["created_during_active_session"] is True
    assert bak_no_vid["media_counts"]["video"] == 0

    bak_with_vid = create_backup(
        passphrase=passphrase,
        settings=settings,
        backup_dir=backup_dir,
        allow_active=True,
        include_videos=True,
    )
    assert bak_with_vid["media_counts"]["video"] == 1

    # Dry-run CLI backup prune keeps both bundles until --execute is passed
    backend_dir = Path(__file__).resolve().parents[1]
    dry_p = subprocess.run(
        [sys.executable, "-m", "app.cli", "backup", "prune", "--keep", "1", "--backup-dir", str(backup_dir)],
        cwd=str(backend_dir),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "dry_run=True" in dry_p.stdout
    assert len(list_backups(backup_dir, settings=settings)) == 2

    # Concurrent writer thread during hot online backup still produces valid SQLite backup
    stop_writer = threading.Event()

    def _writer_loop() -> None:
        idx = 0
        while not stop_writer.is_set():
            with SessionLocal() as s:
                from app.database.session import run_with_sqlite_retry as _retry
                from app.models.audit import AuditLog as _AuditLog

                idx += 1
                _retry(
                    s,
                    lambda sess: sess.add(_AuditLog(action="hot_bak_tick", entity_type="system", entity_id=str(idx))),
                    immediate=True,
                )
            time.sleep(0.02)

    wt = threading.Thread(target=_writer_loop, daemon=True)
    wt.start()
    try:
        bak_hot = create_backup(
            passphrase=passphrase,
            settings=settings,
            backup_dir=backup_dir,
            allow_active=True,
        )
    finally:
        stop_writer.set()
        wt.join(timeout=3.0)
    assert verify_backup(Path(bak_hot["backup_path"]), passphrase=passphrase)["sqlite_integrity_ok"] is True

    # Integrity checker: detects stuck >12h session & corrupted ciphertext in deep mode
    ref_file = store.resolve_path("reference_face", ref_obj.storage_key)
    ref_file.write_bytes(b"corrupted-not-fernet")
    with SessionLocal() as db:
        rep_corrupt = check_integrity_sync(db, settings=settings, store=store, deep=True, record_result=False)
        assert rep_corrupt["healthy"] is False
        assert rep_corrupt["decrypt_failures_count"] == 1
        assert rep_corrupt["stale_active_sessions_count"] == 1

    # Enum violation check on a copy where SQLite CHECK was bypassed
    enum_db = tmp_path / "enum_fault.db"
    enum_url = f"sqlite:///{enum_db.as_posix()}"
    enum_cfg = settings.model_copy(update={"DATABASE_URL": enum_url})
    eng_enum = build_engine(enum_url, settings=enum_cfg)
    try:
        from app.database.base import Base as _Base

        _Base.metadata.create_all(eng_enum)
    finally:
        eng_enum.dispose()

    conn = sqlite3.connect(str(enum_db))
    try:
        conn.execute(
            "CREATE TABLE _tmp_users (id INTEGER PRIMARY KEY, username TEXT NOT NULL, password_hash TEXT NOT NULL, "
            "role TEXT NOT NULL, is_active INTEGER NOT NULL, created_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO _tmp_users (id, username, password_hash, role, is_active, created_at) "
            "VALUES (1, 'rogue', 'hash', 'superuser', 1, '2026-12-02T00:00:00.000000Z')"
        )
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("DROP TABLE users")
        conn.execute("ALTER TABLE _tmp_users RENAME TO users")
        conn.commit()
    finally:
        conn.close()

    eng_enum2 = build_engine(enum_url, settings=enum_cfg)
    try:
        from sqlalchemy.orm import sessionmaker as _sm

        LocalEnum = _sm(bind=eng_enum2, autoflush=False, autocommit=False, expire_on_commit=False)
        with LocalEnum() as db_enum:
            rep_enum = check_integrity_sync(db_enum, settings=enum_cfg, store=store, deep=False, record_result=False)
            assert rep_enum["healthy"] is False
            assert rep_enum["enum_violations_count"] >= 1
            assert rep_enum["required_indexes_present"] is False
            assert "users.ix_users_username" in rep_enum["missing_required_indexes"]
    finally:
        eng_enum2.dispose()


def test_backup_restore_refuses_non_empty_target_and_newer_alembic_revision(tmp_path: Path) -> None:
    """Restore must refuse non-empty targets without --force and archives from newer Alembic revisions."""
    db_file = tmp_path / "src.db"
    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "src_storage"),
        BACKUP_DIR=str(tmp_path / "backups"),
    )
    app, engine, SessionLocal = make_client_for_settings(settings)
    try:
        pass
    finally:
        engine.dispose()

    bak = create_backup(passphrase="Pass#Backup2026!", settings=settings, backup_dir=tmp_path / "backups")
    bundle = Path(bak["backup_path"])

    # 1) Non-empty target DB without force=True -> rejected
    from app.database.base import Base

    non_empty_db = tmp_path / "non_empty.db"
    eng2 = build_engine(f"sqlite:///{non_empty_db.as_posix()}", settings=settings)
    try:
        Base.metadata.create_all(eng2)
    finally:
        eng2.dispose()

    with pytest.raises(BackupError, match="already exists"):
        restore_backup(
            bundle,
            passphrase="Pass#Backup2026!",
            target_database_url=f"sqlite:///{non_empty_db.as_posix()}",
            target_storage_root=tmp_path / "ne_storage",
            settings=settings,
            force=False,
        )

    # 2) Backup taken from DB stamped with newer/unknown Alembic revision inside archive must be refused cleanly
    import sqlite3

    conn = sqlite3.connect(str(db_file))
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
        conn.execute("DELETE FROM alembic_version")
        conn.execute("INSERT INTO alembic_version (version_num) VALUES ('9999_future_unrecognized_rev')")
        conn.commit()
    finally:
        conn.close()

    future_bak = create_backup(passphrase="Pass#Backup2026!", settings=settings, backup_dir=tmp_path / "backups")
    with pytest.raises(BackupError, match="newer or unsupported"):
        restore_backup(
            Path(future_bak["backup_path"]),
            passphrase="Pass#Backup2026!",
            target_database_url=f"sqlite:///{(tmp_path / 'future_target.db').as_posix()}",
            target_storage_root=tmp_path / "future_storage",
            settings=settings,
            force=True,
        )



def test_detection_samples_backup_verify_restore_and_overlay_replay(tmp_path: Path) -> None:
    """Seed detections + varied detection_samples, backup, verify, restore into empty target, and serve overlay."""
    from datetime import datetime, timezone
    from app.models.biometric import Person
    from app.models.camera import Camera, MediaObject
    from app.models.detection import Detection, DetectionSample
    from app.models.facility import Facility, Location
    from app.models.processing import ProcessingSession
    from app.models.user import User

    db_file = tmp_path / "ds_src.db"
    src_storage = tmp_path / "ds_src_storage"
    backup_dir = tmp_path / "ds_backups"
    passphrase = "Samples#BackupPass2026!"

    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(src_storage),
        BACKUP_DIR=str(backup_dir),
    )
    app, engine, SessionLocal = make_client_for_settings(settings)
    try:
        store = build_media_store(settings)
        store.ensure_dirs()
        vid_obj = store.put_bytes("video", b"\x00\x00\x00\x18ftypmp42backup-clip", ext="mp4")
        t_ref = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)

        with SessionLocal() as db:
            admin_user = db.scalar(select(User).where(User.username == "admin"))
            assert admin_user is not None
            fac = Facility(name="DS Backup Facility", facility_type="airport")
            db.add(fac)
            db.flush()
            loc = Location(facility_id=fac.id, name="Gate B", location_type="gate")
            db.add(loc)
            db.flush()
            cam = Camera(
                camera_code="CAM-DSB-1",
                name="Recorded Clip Cam",
                location_id=loc.id,
                source_type="CCTV",
                source_mode="RECORDED",
                status="configured",
                is_enabled=True,
            )
            db.add(cam)
            db.flush()
            video_mo = MediaObject(
                storage_key=vid_obj.storage_key,
                media_type="video",
                mime_type="video/mp4",
                size_bytes=vid_obj.size_bytes,
                checksum=vid_obj.checksum,
                original_filename="clip.mp4",
                title="Backup Replay Clip",
                recording_time_unknown=True,
                is_encrypted=False,
                delete_state="active",
                is_active=True,
                created_at=t_ref,
            )
            db.add(video_mo)
            db.flush()
            person = Person(
                case_ref="CASE-DSB-1",
                display_name="Backup Subject",
                case_type="missing_child",
                status="active",
                created_by=admin_user.id,
                created_at=t_ref,
            )
            db.add(person)
            db.flush()
            sess = ProcessingSession(
                id="sess-ds-backup-1",
                camera_id=cam.id,
                source_type="CCTV",
                source_mode="RECORDED",
                upload_media_id=video_mo.id,
                status="completed",
                sample_fps=2.0,
                max_frame_side=960,
                started_at=t_ref,
                ended_at=t_ref,
                started_by=admin_user.id,
            )
            db.add(sess)
            db.flush()
            det = Detection(
                processing_session_id=sess.id,
                camera_id=cam.id,
                location_id=loc.id,
                camera_code_snapshot=cam.camera_code,
                camera_name_snapshot=cam.name,
                facility_snapshot=fac.name,
                location_path_snapshot=loc.name,
                person_id=person.id,
                case_ref_snapshot="CASE-DSB-1",
                event_time=t_ref,
                first_seen_at=t_ref,
                last_seen_at=t_ref,
                video_pts_ms_first=125.0,
                video_pts_ms_last=125.0,
                timestamp_source="recording_start_plus_pts",
                ingested_at=t_ref,
                similarity_score=0.875,
                threshold_used=0.55,
                model_name="buffalo_l/w600k_r50",
                model_version="v1",
                detector_version="det",
                alignment_spec="arcface",
                face_px=120.0,
                det_score=0.95,
                bbox_json={"x1": 0.11, "y1": 0.22, "x2": 0.33, "y2": 0.44},
                review_status="verified",
            )
            db.add(det)
            db.flush()
            det_unc = Detection(
                processing_session_id=sess.id,
                camera_id=cam.id,
                location_id=loc.id,
                camera_code_snapshot=cam.camera_code,
                camera_name_snapshot=cam.name,
                facility_snapshot=fac.name,
                location_path_snapshot=loc.name,
                person_id=person.id,
                case_ref_snapshot="CASE-DSB-1",
                event_time=t_ref,
                first_seen_at=t_ref,
                last_seen_at=t_ref,
                video_pts_ms_first=250.0,
                video_pts_ms_last=250.0,
                timestamp_source="recording_start_plus_pts",
                ingested_at=t_ref,
                similarity_score=0.51,
                threshold_used=0.55,
                uncertain=True,
                model_name="buffalo_l/w600k_r50",
                model_version="v1",
                detector_version="det",
                alignment_spec="arcface",
                face_px=100.0,
                det_score=0.88,
                bbox_json={"x1": 0.4, "y1": 0.1, "x2": 0.6, "y2": 0.5},
                review_status="pending",
            )
            db.add(det_unc)
            db.flush()

            samples = [
                DetectionSample(
                    processing_session_id=sess.id,
                    camera_id=cam.id,
                    person_id=person.id,
                    detection_id=det.id,
                    video_time_ms=125.0,
                    frame_index=1,
                    kind="candidate",
                    score=0.875,
                    ambiguous=False,
                    uncertain=False,
                    bbox_x1=0.11,
                    bbox_y1=0.22,
                    bbox_x2=0.33,
                    bbox_y2=0.44,
                ),
                DetectionSample(
                    processing_session_id=sess.id,
                    camera_id=cam.id,
                    person_id=person.id,
                    detection_id=det_unc.id,
                    video_time_ms=250.0,
                    frame_index=2,
                    kind="uncertain",
                    score=0.51,
                    ambiguous=False,
                    uncertain=True,
                    bbox_x1=0.4,
                    bbox_y1=0.1,
                    bbox_x2=0.6,
                    bbox_y2=0.5,
                ),
                DetectionSample(
                    processing_session_id=sess.id,
                    camera_id=cam.id,
                    person_id=None,
                    detection_id=None,
                    video_time_ms=500.0,
                    frame_index=4,
                    kind="no_match",
                    score=None,
                    ambiguous=False,
                    uncertain=False,
                    bbox_x1=0.65,
                    bbox_y1=0.25,
                    bbox_x2=0.85,
                    bbox_y2=0.75,
                ),
            ]
            db.add_all(samples)
            db.commit()
            video_media_id = video_mo.id
            expected_rows = [
                (
                    s.processing_session_id,
                    s.camera_id,
                    s.person_id,
                    s.detection_id,
                    s.video_time_ms,
                    s.frame_index,
                    s.kind,
                    s.score,
                    bool(s.ambiguous),
                    bool(s.uncertain),
                    s.bbox_x1,
                    s.bbox_y1,
                    s.bbox_x2,
                    s.bbox_y2,
                )
                for s in db.scalars(select(DetectionSample).order_by(DetectionSample.video_time_ms.asc())).all()
            ]
    finally:
        engine.dispose()

    bak = create_backup(passphrase=passphrase, settings=settings, backup_dir=backup_dir)
    bundle_path = Path(bak["backup_path"])
    ver = verify_backup(bundle_path, passphrase=passphrase)
    assert ver["sqlite_integrity_ok"] is True

    restored_db = tmp_path / "ds_restored.db"
    restored_storage = tmp_path / "ds_restored_storage"
    restored_url = f"sqlite:///{restored_db.as_posix()}"
    restore_res = restore_backup(
        bundle_path,
        passphrase=passphrase,
        target_database_url=restored_url,
        target_storage_root=restored_storage,
        settings=settings,
        force=False,
    )
    assert restore_res["restored"] is True

    restored_settings = settings.model_copy(
        update={
            "DATABASE_URL": restored_url,
            "STORAGE_ROOT": str(restored_storage),
        }
    )
    r_app, r_engine, RSessionLocal = make_client_for_settings(restored_settings)
    try:
        from sqlalchemy import text as _sa_text

        with RSessionLocal() as rdb:
            fk_issues = rdb.execute(_sa_text("PRAGMA foreign_key_check")).fetchall()
            assert fk_issues == []
            actual_rows = [
                (
                    s.processing_session_id,
                    s.camera_id,
                    s.person_id,
                    s.detection_id,
                    s.video_time_ms,
                    s.frame_index,
                    s.kind,
                    s.score,
                    bool(s.ambiguous),
                    bool(s.uncertain),
                    s.bbox_x1,
                    s.bbox_y1,
                    s.bbox_x2,
                    s.bbox_y2,
                )
                for s in rdb.scalars(select(DetectionSample).order_by(DetectionSample.video_time_ms.asc())).all()
            ]
            assert actual_rows == expected_rows

        with TestClient(r_app) as client:
            hdr = auth_header(client, "admin", "admin123")
            ov = client.get(f"/api/videos/{video_media_id}/overlay?session_id=sess-ds-backup-1", headers=hdr)
            assert ov.status_code == 200, ov.text
            ov_data = ov.json()
            assert ov_data["source"] == "database"
            frames = ov_data["frames"]
            assert len(frames) == 3
            assert [f["video_time_ms"] for f in frames] == [125.0, 250.0, 500.0]
            assert frames[0]["faces"][0]["kind"] == "candidate"
            assert frames[0]["faces"][0]["score"] == 0.875
            assert frames[0]["faces"][0]["bbox_norm"] == {"x1": 0.11, "y1": 0.22, "x2": 0.33, "y2": 0.44}
            assert frames[1]["faces"][0]["kind"] == "uncertain"
            assert frames[2]["faces"][0]["kind"] == "no_match"
    finally:
        r_engine.dispose()


def test_integrity_checks_detect_all_seven_detection_sample_faults_without_mutation(tmp_path: Path) -> None:
    """Verify healthy DB passes and each of the 7 injected detection_samples faults is detected read-only."""
    import sqlite3
    from datetime import datetime, timezone
    from sqlalchemy import text as _sa_text
    from sqlalchemy.orm import sessionmaker as _sm
    from app.models.biometric import Person
    from app.models.camera import Camera, MediaObject
    from app.models.detection import Detection, DetectionSample
    from app.models.facility import Facility, Location
    from app.models.processing import ProcessingSession
    from app.models.user import User

    base_db = tmp_path / "integrity_base.db"
    storage_dir = tmp_path / "integrity_storage"
    base_url = f"sqlite:///{base_db.as_posix()}"
    settings = Settings(
        DATABASE_URL=base_url,
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(storage_dir),
    )
    app, engine, SessionLocal = make_client_for_settings(settings)
    try:
        store = build_media_store(settings)
        store.ensure_dirs()
        vid_obj = store.put_bytes("video", b"\x00\x00\x00\x18ftypmp42clean-video", ext="mp4")
        t_ref = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
        with SessionLocal() as db:
            admin_user = db.scalar(select(User).where(User.username == "admin"))
            assert admin_user is not None
            fac = Facility(name="Integrity 7 Facility", facility_type="airport")
            db.add(fac)
            db.flush()
            loc = Location(facility_id=fac.id, name="Hall", location_type="hall")
            db.add(loc)
            db.flush()
            cam1 = Camera(
                camera_code="CAM-INT7-1",
                name="Cam 1",
                location_id=loc.id,
                source_type="CCTV",
                source_mode="RECORDED",
                status="configured",
                is_enabled=True,
            )
            cam2 = Camera(
                camera_code="CAM-INT7-2",
                name="Cam 2",
                location_id=loc.id,
                source_type="CCTV",
                source_mode="RECORDED",
                status="configured",
                is_enabled=True,
            )
            db.add_all([cam1, cam2])
            db.flush()
            vmo = MediaObject(
                storage_key=vid_obj.storage_key,
                media_type="video",
                mime_type="video/mp4",
                size_bytes=vid_obj.size_bytes,
                checksum=vid_obj.checksum,
                original_filename="clean.mp4",
                is_encrypted=False,
                delete_state="active",
                is_active=True,
                created_at=t_ref,
            )
            db.add(vmo)
            db.flush()
            p1 = Person(
                case_ref="CASE-INT7-A",
                display_name="Person Alpha",
                case_type="missing_child",
                status="active",
                created_by=admin_user.id,
            )
            p2 = Person(
                case_ref="CASE-INT7-B",
                display_name="Person Beta",
                case_type="missing_child",
                status="active",
                created_by=admin_user.id,
            )
            db.add_all([p1, p2])
            db.flush()
            sess = ProcessingSession(
                id="sess-int7-1",
                camera_id=cam1.id,
                source_type="CCTV",
                source_mode="RECORDED",
                upload_media_id=vmo.id,
                status="completed",
                sample_fps=2.0,
                max_frame_side=960,
                started_at=t_ref,
                ended_at=t_ref,
                started_by=admin_user.id,
            )
            db.add(sess)
            db.flush()
            det = Detection(
                processing_session_id=sess.id,
                camera_id=cam1.id,
                location_id=loc.id,
                camera_code_snapshot=cam1.camera_code,
                camera_name_snapshot=cam1.name,
                facility_snapshot=fac.name,
                location_path_snapshot=loc.name,
                person_id=p1.id,
                case_ref_snapshot=p1.case_ref,
                event_time=t_ref,
                first_seen_at=t_ref,
                last_seen_at=t_ref,
                video_pts_ms_first=100.0,
                video_pts_ms_last=100.0,
                timestamp_source="recording_start_plus_pts",
                ingested_at=t_ref,
                similarity_score=0.9,
                threshold_used=0.55,
                model_name="buffalo_l/w600k_r50",
                model_version="v1",
                detector_version="det",
                alignment_spec="arcface",
                face_px=120.0,
                det_score=0.95,
                bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.4, "y2": 0.4},
                review_status="verified",
            )
            db.add(det)
            db.flush()
            s_cand = DetectionSample(
                processing_session_id=sess.id,
                camera_id=cam1.id,
                person_id=p1.id,
                detection_id=det.id,
                video_time_ms=100.0,
                frame_index=1,
                kind="candidate",
                score=0.9,
                bbox_x1=0.1,
                bbox_y1=0.1,
                bbox_x2=0.4,
                bbox_y2=0.4,
            )
            s_nomatch = DetectionSample(
                processing_session_id=sess.id,
                camera_id=cam1.id,
                person_id=None,
                detection_id=None,
                video_time_ms=200.0,
                frame_index=2,
                kind="no_match",
                score=None,
                bbox_x1=0.5,
                bbox_y1=0.5,
                bbox_x2=0.7,
                bbox_y2=0.8,
            )
            db.add_all([s_cand, s_nomatch])
            db.commit()

            rep_clean = check_integrity_sync(db, settings=settings, store=store, deep=False, record_result=False)
            assert rep_clean["healthy"] is True
            assert rep_clean["detection_samples_checked"] == 2
            assert rep_clean["detection_samples_faults_count"] == 0
            for chk in rep_clean["detection_samples_checks"].values():
                assert chk == {"count": 0, "example_ids": []}

            cam2_id, p2_id, vmo_id, cand_id = cam2.id, p2.id, vmo.id, s_cand.id
    finally:
        engine.dispose()

    def _run_fault_case(name: str, mutate_sql: list[str], expected_fault_key: str) -> None:
        fault_db = tmp_path / f"fault_{name}.db"
        fault_db.write_bytes(base_db.read_bytes())
        conn = sqlite3.connect(str(fault_db))
        try:
            conn.execute("PRAGMA foreign_keys=OFF")
            for stmt in mutate_sql:
                conn.execute(stmt)
            conn.commit()
            rows_before = conn.execute("SELECT * FROM detection_samples ORDER BY id ASC").fetchall()
        finally:
            conn.close()

        fault_url = f"sqlite:///{fault_db.as_posix()}"
        fault_cfg = settings.model_copy(update={"DATABASE_URL": fault_url})
        f_eng = build_engine(fault_url, settings=fault_cfg)
        try:
            FLocal = _sm(bind=f_eng, autoflush=False, autocommit=False, expire_on_commit=False)
            with FLocal() as fdb:
                rep = check_integrity_sync(fdb, settings=fault_cfg, store=store, deep=False, record_result=False)
            assert rep["healthy"] is False, f"{name}: expected unhealthy"
            chk = rep["detection_samples_checks"][expected_fault_key]
            assert chk["count"] >= 1, f"{name}: expected {expected_fault_key} >= 1, got {rep['detection_samples_checks']}"
            assert len(chk["example_ids"]) >= 1
            assert "Person Alpha" not in str(rep["detection_samples_checks"])
            assert "CASE-INT7" not in str(rep["detection_samples_checks"])
            with FLocal() as fdb_after:
                rows_after = fdb_after.execute(
                    _sa_text("SELECT * FROM detection_samples ORDER BY id ASC")
                ).fetchall()
            assert rows_after == [tuple(r) for r in rows_before], f"{name}: integrity check mutated rows!"
        finally:
            f_eng.dispose()

    # 1a) Missing detection via dangling detection_id
    _run_fault_case(
        "missing_det_dangling",
        [f"UPDATE detection_samples SET detection_id = 999999 WHERE id = {cand_id}"],
        "missing_detection",
    )
    # 1b) Missing detection via candidate with NULL detection_id
    _run_fault_case(
        "missing_det_null",
        [f"UPDATE detection_samples SET detection_id = NULL WHERE id = {cand_id}"],
        "missing_detection",
    )
    # 2) person_id / camera_id mismatch with linked detection
    _run_fault_case(
        "det_person_cam_mismatch",
        [f"UPDATE detection_samples SET person_id = {p2_id}, camera_id = {cam2_id} WHERE id = {cand_id}"],
        "detection_mismatch",
    )
    # 3) Missing processing_session
    _run_fault_case(
        "missing_session",
        [f"UPDATE detection_samples SET processing_session_id = 'no-such-session' WHERE id = {cand_id}"],
        "missing_processing_session",
    )
    # 4) Invalid kind (bypass CHECK by rebuilding table without check)
    _run_fault_case(
        "invalid_kind",
        [
            "CREATE TABLE _tmp_ds AS SELECT * FROM detection_samples",
            "DROP TABLE detection_samples",
            "ALTER TABLE _tmp_ds RENAME TO detection_samples",
            f"UPDATE detection_samples SET kind = 'bogus_kind' WHERE id = {cand_id}",
        ],
        "invalid_kind",
    )
    # 5) Invalid bbox_norm (outside 0..1 or width <= 0)
    _run_fault_case(
        "invalid_bbox",
        [f"UPDATE detection_samples SET bbox_x1 = 0.8, bbox_x2 = 0.2 WHERE id = {cand_id}"],
        "invalid_bbox",
    )
    # 6) Negative video_time_ms (bypass CHECK by rebuilding table without check)
    _run_fault_case(
        "negative_time",
        [
            "CREATE TABLE _tmp_ds AS SELECT * FROM detection_samples",
            "DROP TABLE detection_samples",
            "ALTER TABLE _tmp_ds RENAME TO detection_samples",
            f"UPDATE detection_samples SET video_time_ms = -15.5 WHERE id = {cand_id}",
        ],
        "negative_video_time",
    )
    # 7) Missing or purged source video media
    _run_fault_case(
        "purged_source_video",
        [f"UPDATE media_objects SET delete_state = 'purged', is_active = 0 WHERE id = {vmo_id}"],
        "missing_or_purged_source_video",
    )
