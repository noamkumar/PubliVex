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
