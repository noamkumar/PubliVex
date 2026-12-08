from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import tarfile

from alembic import command as alembic_cmd
from alembic.config import Config as AlembicConfig
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from app import cli as app_cli
from app.config import Settings
from app.database import backend as db_backend
from app.database.base import utc_now
from app.database.schema_expectations import (
    EXPECTED_INDEXES_BY_TABLE,
    EXPECTED_UNIQUE_SIGNATURES_BY_TABLE,
)
from app.models.camera import MediaObject
from app.ops.backup import (
    SCRYPT_N,
    SCRYPT_P,
    SCRYPT_R,
    _derive_fernet_key,
    _encrypt_file_stream,
    _sha256_file,
    create_backup,
    key_fingerprint,
    restore_backup,
    verify_backup,
)
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.integrity_service import check_integrity_sync
from app.services.maintenance_service import db_upgrade
from app.services.retention_service import purge_pending_media_sync
from app.storage import VALID_MEDIA_KINDS, build_media_store
from tests.conftest import auth_header, clear_test_must_change_password, make_client_for_settings
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec
from tests.test_phase7_timeline_and_api import _seed_detection


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (220, 230, 240)).save(buf, format="PNG")
    return buf.getvalue()


def _jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (96, 96), (90, 140, 180)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def test_u3_no_floorplan_routes_cli_and_no_unused_references(app_ctx, tmp_path: Path) -> None:
    """Part 2: Assert zero floor-plan routes, modules, CLI commands, config keys, and stale codebase references."""
    app = app_ctx["app"]
    settings: Settings = app_ctx["settings"]
    route_paths = [getattr(r, "path", "") for r in app.routes]
    for p in route_paths:
        low = p.lower()
        assert "floor" not in low, f"Unexpected floor-plan route left in app: {p}"
        assert "/placement" not in low, f"Unexpected placement route left in app: {p}"
        assert "/timeline/map" not in low, f"Unexpected timeline map route left in app: {p}"

    for mod_name in ("app.api.floor_plans", "app.services.floorplan_service", "app.models.floor_plan"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(mod_name)

    for removed_key in ("FLOORPLAN_MAX_MB", "FLOORPLAN_MAX_WIDTH", "FLOORPLAN_MAX_HEIGHT"):
        assert not hasattr(settings, removed_key)
    assert "floor_plan" not in VALID_MEDIA_KINDS

    # CLI subcommand removed -> exits non-zero cleanly
    with pytest.raises(SystemExit) as sys_ex:
        app_cli.main(["sample-floorplans", "--help"])
    assert sys_ex.value.code != 0

    # Repository grep across active code & docs (excluding Alembic migrations, backup compatibility, tests, and historical coverage/schema docs)
    repo_root = Path(__file__).resolve().parents[2]
    legacy_rx = re.compile(
        r"floor.?plan|camera.?placement|FloorPlan|CameraPlacement|sample.?floorplan|compact_floor|timeline/map|TimelineMap|sighting.?map"
    )
    allowed_doc_names = {
        "data-model.md",  # Documents historical 0008 schema change alongside 0014 removal
        "update-u1-findings.md",
        "update-u4-findings.md",
        "update-u4-test-coverage.md",
    }
    search_targets = [
        repo_root / "backend" / "app",
        repo_root / "frontend" / "src",
        repo_root / "ai_engine",
        repo_root / "camera_engine",
        repo_root / "deploy",
        repo_root / "docs",
        repo_root / "README.md",
    ]
    leftover_hits: list[str] = []
    for root in search_targets:
        if not root.exists():
            continue
        files = [root] if root.is_file() else [p for p in root.rglob("*") if p.is_file()]
        for fp in files:
            rel = fp.relative_to(repo_root).as_posix()
            if (
                rel.startswith("backend/app/database/alembic/versions/")
                or rel == "backend/app/ops/backup.py"
                or rel.startswith("frontend/src/test/")
                or "/__pycache__/" in rel
                or "/.venv/" in rel
                or "/node_modules/" in rel
                or "/dist/" in rel
                or (rel.startswith("docs/") and (fp.name in allowed_doc_names or fp.name.endswith("-test-coverage.md")))
            ):
                continue
            try:
                content = fp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for idx, line in enumerate(content.splitlines(), start=1):
                if legacy_rx.search(line):
                    leftover_hits.append(f"{rel}:{idx}: {line.strip()[:120]}")
    assert leftover_hits == [], f"Found unexpected legacy floor-plan/placement references:\n" + "\n".join(leftover_hits)


def test_u3_migration_0014_populated_db_purges_plan_files_and_downgrades(tmp_path: Path, monkeypatch) -> None:
    """Part 2: Seed 0013 DB with floor_plans/camera_placements/media + active PNG on disk -> upgrade 0014 -> purge -> verify -> downgrade 0013."""
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "mig_0014.db"
    storage_root = tmp_path / "storage"
    fp_dir = storage_root / "floor_plans"
    fp_dir.mkdir(parents=True, exist_ok=True)
    fp_key = "a1b2c3d4e5f611112222333344445555.png"
    fp_file = fp_dir / fp_key
    fp_bytes = _png_bytes()
    fp_file.write_bytes(fp_bytes)

    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cmd.upgrade(cfg, "0013_phase10u2_overlays_ocr_profiles")

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("INSERT INTO users (id, username, password_hash, role, is_active, created_at) VALUES (1, 'admin', 'h', 'admin', 1, '2026-12-01T08:00:00Z')")
        conn.execute("INSERT INTO facilities (id, name, facility_type, created_at) VALUES (1, 'Hub', 'custom', '2026-12-01T08:00:00Z')")
        conn.execute("INSERT INTO locations (id, facility_id, name, location_type, is_active, created_at) VALUES (1, 1, 'Concourse', 'zone', 1, '2026-12-01T08:00:00Z')")
        conn.execute(
            "INSERT INTO cameras (id, camera_code, name, source_type, source_mode, location_id, is_enabled, status, clock_offset_seconds, created_at, updated_at) "
            "VALUES (1, 'CAM-M14', 'Concourse Cam', 'CCTV', 'RECORDED', 1, 1, 'configured', 0, '2026-12-01T08:00:00Z', '2026-12-01T08:00:00Z')"
        )
        conn.execute(
            "INSERT INTO media_objects (id, storage_key, media_type, mime_type, size_bytes, checksum, is_encrypted, is_active, delete_state, created_at) "
            "VALUES (1, ?, 'floor_plan', 'image/png', ?, 'fpchk1', 0, 1, 'active', '2026-12-01T08:00:00Z')",
            (fp_key, len(fp_bytes)),
        )
        conn.execute(
            "INSERT INTO floor_plans (id, facility_id, location_id, name, media_id, width_px, height_px, sort_order, is_active, created_by, created_at, updated_at) "
            "VALUES (1, 1, 1, 'Legacy Concourse Plan', 1, 64, 48, 0, 1, 1, '2026-12-01T08:00:00Z', '2026-12-01T08:00:00Z')"
        )
        conn.execute(
            "INSERT INTO camera_placements (camera_id, floor_plan_id, x_norm, y_norm, placed_by, placed_at) "
            "VALUES (1, 1, 0.5, 0.5, 1, '2026-12-01T08:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()

    # Upgrade 0013 -> 0014
    alembic_cmd.upgrade(cfg, "0014_phase10u3_camera_delete_drop_floorplans")

    settings = Settings(
        DATABASE_URL=db_url,
        JWT_SECRET="x" * 32,
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(storage_root),
    )
    eng = create_engine(db_url)
    try:
        SL = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
        with SL() as db:
            rev = db.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()
            assert rev == "0014_phase10u3_camera_delete_drop_floorplans"
            tables = {r[0] for r in db.execute(text("SELECT name FROM sqlite_master WHERE type='table'")).fetchall()}
            assert "floor_plans" not in tables
            assert "camera_placements" not in tables
            assert db.execute(text("PRAGMA foreign_key_check")).fetchall() == []
            u3_expected_idx = {
                **EXPECTED_INDEXES_BY_TABLE,
                "detections": EXPECTED_INDEXES_BY_TABLE["detections"]
                - {"ix_detections_created_id", "ix_detections_event_created_id"},
                "alerts": EXPECTED_INDEXES_BY_TABLE["alerts"] - {"ix_alerts_created_id"},
            }
            assert db_backend.check_required_indexes(db, u3_expected_idx, EXPECTED_UNIQUE_SIGNATURES_BY_TABLE) == []

            legacy_mo = db.get(MediaObject, 1)
            assert legacy_mo is not None
            assert legacy_mo.media_type == "legacy_asset"
            assert legacy_mo.delete_state == "pending"
            assert legacy_mo.purge_reason == "feature_removed"
            assert legacy_mo.metadata_json.get("legacy_subdir") == "floor_plans"

            # Purge worker deletes physical legacy floor_plan PNG from storage_root/floor_plans cleanly
            purge_res = purge_pending_media_sync(db, build_media_store(settings), media_ids=[1])
            db.commit()
            assert purge_res["purged"] == 1
            assert not fp_file.exists()
            assert db.get(MediaObject, 1) is None
    finally:
        eng.dispose()

    # Clean downgrade back to 0013 restores empty floor_plans and camera_placements tables cleanly
    alembic_cmd.downgrade(cfg, "0013_phase10u2_overlays_ocr_profiles")
    conn_d = sqlite3.connect(db_path)
    try:
        tables_d = {r[0] for r in conn_d.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "floor_plans" in tables_d and "camera_placements" in tables_d
        assert conn_d.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn_d.close()


def test_u3_restore_legacy_backup_ignores_floorplans_cleanly(tmp_path: Path, monkeypatch) -> None:
    """Part 2: Old encrypted backups containing floor_plans, camera_placements, and floor_plan files restore cleanly."""
    backend_dir = Path(__file__).resolve().parents[1]
    sec_key = Fernet.generate_key().decode("utf-8")
    bio_key = Fernet.generate_key().decode("utf-8")
    passphrase = "legacy-backup-passphrase-2026"

    legacy_db = tmp_path / "legacy_0013.db"
    db_url = f"sqlite:///{legacy_db.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cmd.upgrade(cfg, "0013_phase10u2_overlays_ocr_profiles")

    ev_bytes = _jpeg_bytes()
    s_leg = Settings(
        DATABASE_URL=db_url,
        JWT_SECRET="x" * 32,
        SECRETS_ENCRYPTION_KEY=sec_key,
        BIOMETRIC_ENCRYPTION_KEY=bio_key,
        STORAGE_ROOT=str(tmp_path / "legacy_storage"),
    )
    ev_cipher = encrypt_biometric_bytes(ev_bytes, s_leg)
    ev_key = "11112222333344445555666677778888.bin"
    fp_key = "aaaa2222333344445555666677778888.png"
    fp_bytes = _png_bytes()

    conn = sqlite3.connect(legacy_db)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("INSERT INTO users (id, username, password_hash, role, is_active, created_at) VALUES (1, 'admin', 'h', 'admin', 1, '2026-12-01T08:00:00Z')")
        conn.execute("INSERT INTO facilities (id, name, facility_type, created_at) VALUES (1, 'Legacy Hub', 'custom', '2026-12-01T08:00:00Z')")
        conn.execute("INSERT INTO locations (id, facility_id, name, location_type, is_active, created_at) VALUES (1, 1, 'Hall 1', 'zone', 1, '2026-12-01T08:00:00Z')")
        conn.execute(
            "INSERT INTO cameras (id, camera_code, name, source_type, source_mode, location_id, is_enabled, status, clock_offset_seconds, created_at, updated_at) "
            "VALUES (1, 'CAM-LEG-1', 'Legacy Hall', 'CCTV', 'RECORDED', 1, 1, 'configured', 0, '2026-12-01T08:00:00Z', '2026-12-01T08:00:00Z')"
        )
        conn.execute("INSERT INTO persons (id, case_ref, display_name, case_type, status, created_by, created_at, updated_at) VALUES (1, 'CASE-LEG-1', 'Legacy Person', 'other', 'active', 1, '2026-12-01T08:00:00Z', '2026-12-01T08:00:00Z')")
        ev_sha = hashlib.sha256(ev_cipher).hexdigest()
        fp_sha = hashlib.sha256(fp_bytes).hexdigest()
        conn.execute(
            "INSERT INTO media_objects (id, storage_key, media_type, mime_type, size_bytes, checksum, is_encrypted, is_active, delete_state, created_at) "
            "VALUES (1, ?, 'detection_evidence', 'image/jpeg', ?, ?, 1, 1, 'active', '2026-12-01T08:00:00Z'), "
            "       (2, ?, 'floor_plan', 'image/png', ?, ?, 0, 1, 'active', '2026-12-01T08:00:00Z')",
            (ev_key, len(ev_cipher), ev_sha, fp_key, len(fp_bytes), fp_sha),
        )
        conn.execute(
            "INSERT INTO floor_plans (id, facility_id, location_id, name, media_id, width_px, height_px, sort_order, is_active, created_by, created_at, updated_at) "
            "VALUES (1, 1, 1, 'Old Plan', 2, 64, 48, 0, 1, 1, '2026-12-01T08:00:00Z', '2026-12-01T08:00:00Z')"
        )
        conn.execute("INSERT INTO camera_placements (camera_id, floor_plan_id, x_norm, y_norm, placed_by, placed_at) VALUES (1, 1, 0.2, 0.3, 1, '2026-12-01T08:00:00Z')")
        conn.execute(
            "INSERT INTO processing_sessions (id, camera_id, source_type, source_mode, session_mode, status, sample_fps, max_frame_side, "
            "recording_time_unknown, frames_decoded, frames_sampled, frames_dropped, timestamp_anomalies, reconnect_count, "
            "started_at, started_by, analysis_enabled, frames_analyzed, frames_dropped_before_analysis, frames_skipped_busy, "
            "faces_detected, faces_evaluated, faces_low_quality, faces_skipped_cap, no_match_count, candidates_created, engine_errors, "
            "tracks_created, tracks_with_events, tracker_resets, analysis_state) "
            "VALUES ('sess-leg-1', 1, 'CCTV', 'RECORDED', 'batch', 'completed', 2.0, 960, 0, 10, 10, 0, 0, 0, "
            "'2026-12-01T08:09:00Z', 1, 1, 10, 0, 0, 1, 1, 0, 0, 0, 1, 0, 0, 0, 0, 'stopped')"
        )
        conn.execute(
            "INSERT INTO detections (id, person_id, case_ref_snapshot, camera_id, location_id, camera_code_snapshot, camera_name_snapshot, facility_snapshot, location_path_snapshot, processing_session_id, event_time, timestamp_source, ingested_at, similarity_score, threshold_used, ambiguous, uncertain, model_name, model_version, detector_version, alignment_spec, face_px, det_score, bbox_json, sighting_count, evidence_replacements, track_conflict, evidence_state, review_status, media_id, created_at, updated_at) "
            "VALUES (1, 1, 'CASE-LEG-1', 1, 1, 'CAM-LEG-1', 'Legacy Hall', 'Legacy Hub', 'Legacy Hub / Hall 1', 'sess-leg-1', '2026-12-01T08:10:00Z', 'recording_start', '2026-12-01T08:10:01Z', 0.88, 0.55, 0, 0, 'buffalo_l', 'v1', 'det', 'arcface', 96.0, 0.9, '{}', 1, 0, 0, 'active', 'pending', 1, '2026-12-01T08:10:01Z', '2026-12-01T08:10:01Z')"
        )
        conn.execute(
            "INSERT INTO alerts (id, detection_id, camera_id, person_id, alert_type, priority, severity, status, occurrence_count, payload_json, created_at, updated_at) "
            "VALUES (1, 1, 1, 1, 'potential_match', 'normal', 'medium', 'open', 1, '{}', '2026-12-01T08:10:01Z', '2026-12-01T08:10:01Z')"
        )
        conn.commit()
    finally:
        conn.close()

    # Pack authentic backup bundle matching ops/backup.py format
    bundle_dir = tmp_path / "legacy_bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    raw_tar = tmp_path / "legacy_payload.tar"
    sqlite_sha = _sha256_file(legacy_db)
    files_manifest = {
        "files": [
            {"arcname": f"media/detection_evidence/{ev_key}", "kind": "detection_evidence", "sha256": ev_sha, "size_bytes": len(ev_cipher), "storage_key": ev_key},
            {"arcname": f"media/floor_plans/{fp_key}", "kind": "floor_plan", "sha256": fp_sha, "size_bytes": len(fp_bytes), "storage_key": fp_key},
        ],
        "sqlite_sha256": sqlite_sha,
    }
    fm_bytes = json.dumps(files_manifest, sort_keys=True).encode("utf-8")
    with tarfile.open(raw_tar, "w") as tf:
        tf.add(legacy_db, arcname="publivex.db")
        ti_ev = tarfile.TarInfo(name=f"media/detection_evidence/{ev_key}")
        ti_ev.size = len(ev_cipher)
        tf.addfile(ti_ev, io.BytesIO(ev_cipher))
        ti_fp = tarfile.TarInfo(name=f"media/floor_plans/{fp_key}")
        ti_fp.size = len(fp_bytes)
        tf.addfile(ti_fp, io.BytesIO(fp_bytes))
        ti_fm = tarfile.TarInfo(name="files_manifest.json")
        ti_fm.size = len(fm_bytes)
        tf.addfile(ti_fm, io.BytesIO(fm_bytes))

    salt = os.urandom(16)
    fernet = _derive_fernet_key(passphrase, salt)
    cipher_sha, cipher_bytes = _encrypt_file_stream(raw_tar, bundle_dir / "archive.enc", fernet)
    manifest = {
        "backup_id": "legacy_bundle",
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "schema_version": "0013_phase10u2_overlays_ocr_profiles",
        "include_videos": False,
        "created_during_active_session": False,
        "kdf": "scrypt",
        "scrypt_params": {"n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P},
        "salt_b64": base64.b64encode(salt).decode("ascii"),
        "secrets_key_fingerprint": key_fingerprint(sec_key),
        "biometric_key_fingerprint": key_fingerprint(bio_key),
        "sqlite_sha256": sqlite_sha,
        "plaintext_bytes": raw_tar.stat().st_size,
        "ciphertext_bytes": cipher_bytes,
        "ciphertext_sha256": cipher_sha,
        "file_count": 3,
        "media_counts": {"detection_evidence": 1, "floor_plan": 1},
    }
    (bundle_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Restore into fresh U3 target DB + storage
    restored_db = tmp_path / "restored.db"
    restored_storage = tmp_path / "restored_storage"
    restored_url = f"sqlite:///{restored_db.as_posix()}"
    restore_settings = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'live_unused.db').as_posix()}",
        JWT_SECRET="x" * 32,
        SECRETS_ENCRYPTION_KEY=sec_key,
        BIOMETRIC_ENCRYPTION_KEY=bio_key,
        STORAGE_ROOT=str(tmp_path / "live_unused_storage"),
    )
    res = restore_backup(
        bundle_dir,
        target_database_url=restored_url,
        target_storage_root=restored_storage,
        settings=restore_settings,
        passphrase=passphrase,
    )
    assert res["restored"] is True
    assert set(res["ignored_tables"]) == {"camera_placements", "floor_plans"}
    assert res["ignored_legacy_files"] == 1
    assert len(res["warnings"]) >= 1
    assert "floor-plan" in res["message"].lower()

    # Legacy PNG was skipped; real evidence binary was restored cleanly
    assert not (restored_storage / "floor_plans").exists()
    assert (restored_storage / "detected_faces" / ev_key).is_file()

    # Upgrade restored 0013 snapshot to 0014 head cleanly (even though tables were already dropped during restore)
    upg = db_upgrade(
        settings=Settings(
            DATABASE_URL=restored_url,
            JWT_SECRET="x" * 32,
            SECRETS_ENCRYPTION_KEY=sec_key,
            BIOMETRIC_ENCRYPTION_KEY=bio_key,
            STORAGE_ROOT=str(restored_storage),
        ),
        database_url=restored_url,
        backup_dir=tmp_path / "upgrade_bk",
        allow_active=True,
    )
    assert upg["integrity_ok"] is True and upg["foreign_key_ok"] is True

    eng = create_engine(restored_url)
    try:
        SL = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
        post_upg_settings = Settings(
            DATABASE_URL=restored_url,
            JWT_SECRET="x" * 32,
            SECRETS_ENCRYPTION_KEY=sec_key,
            BIOMETRIC_ENCRYPTION_KEY=bio_key,
            STORAGE_ROOT=str(restored_storage),
        )
        with SL() as rdb:
            tables = {r[0] for r in rdb.execute(text("SELECT name FROM sqlite_master WHERE type='table'")).fetchall()}
            assert "floor_plans" not in tables and "camera_placements" not in tables
            assert rdb.execute(text("SELECT COUNT(*) FROM cameras WHERE camera_code='CAM-LEG-1'")).scalar() == 1
            assert rdb.execute(text("SELECT COUNT(*) FROM detections WHERE case_ref_snapshot='CASE-LEG-1'")).scalar() == 1
            assert check_integrity_sync(rdb, settings=post_upg_settings, deep=True)["healthy"] is True
    finally:
        eng.dispose()


def test_u3_timeline_dashboard_integrity_backup_without_floorplans(tmp_path: Path) -> None:
    """Part 2: Timeline, Dashboard, Integrity, and Backup/Restore operate cleanly without floor plans."""
    db_file = tmp_path / "clean_u3.db"
    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        BACKUP_DIR=str(tmp_path / "backups"),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
    )
    app, engine, SessionLocal = make_client_for_settings(settings)
    store = build_media_store(settings)
    try:
        with TestClient(app) as client:
            admin_hdr = auth_header(client, "admin", "admin123")
            _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-NOFP-1", source_mode="LIVE")
            assert "placement" not in cam
            assert client.patch(f"/api/cameras/{cam['id']}/clock", headers=admin_hdr, json={"clock_offset_seconds": 45}).status_code == 200

            with SessionLocal() as db:
                from app.models.biometric import FaceEmbedding
                from app.models.processing import ProcessingSession

                clear_test_must_change_password(db)
                person = _seed_person_with_embedding(db, settings, case_ref="CASE-NOFP", display_name="No Floorplan Person", vector=_unit_vec(19))
                emb = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == person.id))
                ref_mo = db.get(MediaObject, emb.source_media_id)
                ref_s = store.put_bytes("reference_face", encrypt_biometric_bytes(_jpeg_bytes(), settings), ext="bin")
                ref_mo.media_type = "reference_face"
                ref_mo.storage_key = ref_s.storage_key
                ref_mo.size_bytes = ref_s.size_bytes
                ref_mo.checksum = ref_s.checksum

                ps = ProcessingSession(
                    id="sess-nofp-1",
                    camera_id=cam["id"],
                    source_type="CCTV",
                    source_mode="LIVE",
                    session_mode="live_paced",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=960,
                    started_by=1,
                )
                db.add(ps)
                db.flush()

                det = _seed_detection(
                    db,
                    person_id=person.id,
                    case_ref=person.case_ref,
                    cam=cam,
                    session_id=ps.id,
                    event_time=utc_now(),
                    score=0.87,
                )
                ev_s = store.put_bytes("detection_evidence", encrypt_biometric_bytes(_jpeg_bytes(), settings), ext="bin")
                ev_mo = db.get(MediaObject, det.media_id)
                ev_mo.media_type = "detection_evidence"
                ev_mo.storage_key = ev_s.storage_key
                ev_mo.size_bytes = ev_s.size_bytes
                ev_mo.checksum = ev_s.checksum
                db.commit()
                pid = person.id

            tl = client.get(f"/api/persons/{pid}/timeline?status_filter=all", headers=admin_hdr)
            assert tl.status_code == 200, tl.text
            assert len(tl.json()["visits"]) == 1
            assert client.get(f"/api/persons/{pid}/timeline/map", headers=admin_hdr).status_code == 404

            dash = client.get("/api/dashboard/summary?tz=UTC", headers=admin_hdr)
            assert dash.status_code == 200, dash.text
            assert "compact_floor_plans" not in dash.json()

            with SessionLocal() as db:
                rep = check_integrity_sync(db, settings=settings, deep=True)
                assert rep["healthy"] is True
                for obsolete_key in ("floor_plans_missing_media_count", "stale_placements_count", "placements_broken_refs_count"):
                    assert obsolete_key not in rep

            bak = create_backup(settings=settings, passphrase="clean-u3-passphrase")
            assert verify_backup(Path(bak["backup_path"]), passphrase="clean-u3-passphrase")["valid"] is True
    finally:
        engine.dispose()
