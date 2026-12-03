from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import subprocess
import sys

from alembic import command
from alembic.config import Config
import pytest

from app.config import Settings
from app.services.maintenance_service import MaintenanceBlockedError, db_upgrade, run_sqlite_maintenance


def test_alembic_upgrade_head_and_downgrade_base(tmp_path: Path, monkeypatch):
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "alembic_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")

    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))

    command.upgrade(cfg, "head")

    conn = sqlite3.connect(db_path)
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        expected = {
            "users",
            "facilities",
            "locations",
            "cameras",
            "video_sources",
            "protected_configs",
            "media_objects",
            "persons",
            "face_embeddings",
            "processing_sessions",
            "detections",
            "detection_reviews",
            "tracks",
            "track_events",
            "system_settings",
            "audit_logs",
            "alerts",
            "erasure_records",
            "retention_runs",
            "floor_plans",
            "camera_placements",
            "report_exports",
            "alembic_version",
        }
        assert expected.issubset(tables)
        vs_cols = {row[1] for row in conn.execute("PRAGMA table_info(video_sources)").fetchall()}
        assert {"sample_fps", "max_frame_side"}.issubset(vs_cols)
        cam_cols = {row[1] for row in conn.execute("PRAGMA table_info(cameras)").fetchall()}
        assert {"clock_offset_seconds", "clock_note"}.issubset(cam_cols)
        mo_cols = {row[1] for row in conn.execute("PRAGMA table_info(media_objects)").fetchall()}
        assert {"delete_state", "deleted_at", "purge_reason"}.issubset(mo_cols)
        ps_cols = {row[1] for row in conn.execute("PRAGMA table_info(processing_sessions)").fetchall()}
        assert {
            "analysis_enabled",
            "frames_analyzed",
            "frames_dropped_before_analysis",
            "tracks_created",
            "tracks_with_events",
            "tracker_resets",
            "candidates_created",
            "analysis_state",
        }.issubset(ps_cols)
        det_cols = {row[1] for row in conn.execute("PRAGMA table_info(detections)").fetchall()}
        assert {"track_conflict", "evidence_state"}.issubset(det_cols)
        det_idx = {row[1] for row in conn.execute("PRAGMA index_list(detections)").fetchall()}
        assert {
            "ix_detections_person_id",
            "ix_detections_camera_id",
            "ix_detections_event_time",
            "ix_detections_review_status",
            "ix_detections_dedup",
            "ix_detections_person_event_time",
            "ix_detections_review_created",
            "ix_detections_person_time_id",
        }.issubset(det_idx)
    finally:
        conn.close()

    command.downgrade(cfg, "base")

    conn = sqlite3.connect(db_path)
    try:
        tables_after = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "alerts" not in tables_after
        assert "erasure_records" not in tables_after
        assert "retention_runs" not in tables_after
        assert "floor_plans" not in tables_after
        assert "camera_placements" not in tables_after
        assert "report_exports" not in tables_after
        assert "cameras" not in tables_after
        assert "persons" not in tables_after
        assert "face_embeddings" not in tables_after
        assert "processing_sessions" not in tables_after
        assert "detections" not in tables_after
        assert "detection_reviews" not in tables_after
        assert "tracks" not in tables_after
        assert "track_events" not in tables_after
        assert "system_settings" not in tables_after
        assert "users" not in tables_after
    finally:
        conn.close()


def test_populated_0006_to_0007_upgrade_checks_db_upgrade_and_downgrade(tmp_path: Path, monkeypatch) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "populated_0006.db"
    backup_dir = tmp_path / "backups"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "0006_phase7_tracking_timeline")

    # Seed realistic pre-Phase-8 data (including space-separated timestamps & legacy 'error' status)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, is_active, created_at) "
            "VALUES (1, 'admin', 'hash', 'admin', 1, '2026-12-01 08:00:00.123456')"
        )
        conn.execute(
            "INSERT INTO facilities (id, name, facility_type, created_at) "
            "VALUES (1, 'Site A', 'custom', '2026-12-01 08:00:00')"
        )
        conn.execute(
            "INSERT INTO locations (id, facility_id, name, location_type, is_active, created_at) "
            "VALUES (1, 1, 'Gate 1', 'zone', 1, '2026-12-01 08:00:00')"
        )
        conn.execute(
            "INSERT INTO cameras (id, camera_code, name, source_type, source_mode, location_id, is_enabled, status, clock_offset_seconds, created_at, updated_at) "
            "VALUES (1, 'CAM-01', 'North', 'CCTV', 'RECORDED', 1, 1, 'online', 0, '2026-12-01 08:00:00', '2026-12-01 08:00:00')"
        )
        conn.execute(
            "INSERT INTO media_objects (id, storage_key, media_type, mime_type, size_bytes, checksum, is_encrypted, is_active, created_at) "
            "VALUES (1, '11111111111111111111111111111111.bin', 'person_reference', 'application/octet-stream', 120, 'c1', 1, 1, '2026-12-01 08:00:00'), "
            "       (2, '22222222222222222222222222222222.bin', 'detected_face_crop', 'image/jpeg', 64, 'c2', 1, 1, '2026-12-01 09:00:00.5')"
        )
        conn.execute(
            "INSERT INTO persons (id, case_ref, display_name, case_type, status, created_by, created_at, updated_at) "
            "VALUES (1, 'CASE-MIG-1', 'Migrated Person', 'missing_child', 'active', 1, '2026-12-01 08:00:00', '2026-12-01 08:00:00')"
        )
        conn.execute(
            "INSERT INTO processing_sessions (id, camera_id, source_type, source_mode, status, sample_fps, max_frame_side, "
            "recording_time_unknown, frames_decoded, frames_sampled, frames_dropped, timestamp_anomalies, reconnect_count, "
            "started_at, ended_at, started_by, analysis_enabled, frames_analyzed, frames_dropped_before_analysis, "
            "frames_skipped_busy, faces_detected, faces_evaluated, faces_low_quality, faces_skipped_cap, no_match_count, "
            "candidates_created, engine_errors, tracks_created, tracks_with_events, tracker_resets, analysis_state) "
            "VALUES ('sess-mig-1', 1, 'CCTV', 'RECORDED', 'error', 2.0, 960, 0, 10, 10, 0, 0, 0, "
            "'2026-12-01 08:55:00', '2026-12-01 09:05:00', 1, 1, 10, 0, 0, 1, 1, 0, 0, 0, 1, 0, 1, 1, 0, 'stopped')"
        )
        conn.execute(
            "INSERT INTO detections (id, person_id, case_ref_snapshot, camera_id, location_id, camera_code_snapshot, "
            "camera_name_snapshot, facility_snapshot, location_path_snapshot, processing_session_id, media_id, event_time, "
            "timestamp_source, ingested_at, similarity_score, threshold_used, ambiguous, uncertain, model_name, "
            "model_version, detector_version, alignment_spec, face_px, det_score, bbox_json, sighting_count, "
            "evidence_replacements, track_conflict, review_status, created_at, updated_at) "
            "VALUES (1, 1, 'CASE-MIG-1', 1, 1, 'CAM-01', 'North', 'Site A', 'Site A / Gate 1', 'sess-mig-1', 2, "
            "'2026-12-01 09:00:00.250000', 'recording_start', '2026-12-01 09:00:01', 0.85, 0.55, 0, 0, 'buffalo_l', "
            "'v1', 'det', 'arcface', 100.0, 0.9, '{}', 1, 0, 0, 'pending', '2026-12-01 09:00:01', '2026-12-01 09:00:01')"
        )
        conn.commit()
    finally:
        conn.close()

    # Active processing session blocks db-upgrade safely
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO processing_sessions (id, camera_id, source_type, source_mode, status, sample_fps, max_frame_side, "
            "recording_time_unknown, frames_decoded, frames_sampled, frames_dropped, timestamp_anomalies, reconnect_count, "
            "started_at, started_by, analysis_enabled, frames_analyzed, frames_dropped_before_analysis, "
            "frames_skipped_busy, faces_detected, faces_evaluated, faces_low_quality, faces_skipped_cap, no_match_count, "
            "candidates_created, engine_errors, tracks_created, tracks_with_events, tracker_resets, analysis_state) "
            "VALUES ('sess-active', 1, 'CCTV', 'LIVE', 'running', 2.0, 960, 0, 0, 0, 0, 0, 0, "
            "'2026-12-01 10:00:00', 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 'off')"
        )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(MaintenanceBlockedError, match="Active sessions detected"):
        db_upgrade(database_url=db_url, backup_dir=backup_dir, vacuum=True)

    # Mark session ended -> db-upgrade backs up and upgrades cleanly
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE processing_sessions SET status = 'completed', ended_at = '2026-12-01 10:01:00' WHERE id = 'sess-active'")
        conn.commit()
    finally:
        conn.close()

    settings = Settings(DATABASE_URL=db_url, BACKUP_DIR=str(backup_dir), DB_VACUUM_ON_UPGRADE=True)
    res = db_upgrade(settings=settings, database_url=db_url, backup_dir=backup_dir)
    assert res["integrity_ok"] is True
    assert res["foreign_key_ok"] is True
    assert res["vacuumed"] is True
    assert res["premigration_backup"] and Path(res["premigration_backup"]).is_file()

    # Check normalized timestamps, normalized statuses, CHECK constraints, and db-maintenance CLI
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        assert conn.execute("SELECT status FROM processing_sessions WHERE id='sess-mig-1'").fetchone()[0] == "failed"
        assert conn.execute("SELECT created_at FROM users WHERE id=1").fetchone()[0] == "2026-12-01T08:00:00.123456Z"
        assert conn.execute("SELECT event_time FROM detections WHERE id=1").fetchone()[0] == "2026-12-01T09:00:00.250000Z"
        assert conn.execute("SELECT evidence_state FROM detections WHERE id=1").fetchone()[0] == "active"

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE persons SET status = 'bogus' WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE detections SET similarity_score = 1.75 WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO erasure_records (erasure_ref, erased_person_id, erased_by, reason_category, reason, "
                "embeddings_deleted, media_marked, detections_deleted, reviews_deleted, tracks_deleted, "
                "db_verified_clean, raw_bytes_verified_clean, created_at) "
                "VALUES ('ref-1', 1, 1, 'request', 'too short', 0, 0, 0, 0, 0, 1, 1, '2026-12-02T00:00:00.000000Z')"
            )
    finally:
        conn.close()

    maint = run_sqlite_maintenance(database_url=db_url, settings=settings, vacuum=True)
    assert maint["vacuumed"] is True and maint["page_count"] >= 1

    cli_proc = subprocess.run(
        [sys.executable, "-m", "app.cli", "db-maintenance", "--database-url", db_url, "--checkpoint-only"],
        cwd=str(backend_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli_proc.returncode == 0, cli_proc.stderr
    assert "db_maintenance ok" in cli_proc.stdout

    # Downgrade 0007 -> 0006 cleanly preserves core data
    command.downgrade(cfg, "0006_phase7_tracking_timeline")
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0] == 1
        assert "erasure_records" not in {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    finally:
        conn.close()


def test_alembic_db_upgrade_aborts_on_foreign_key_check_failure(tmp_path: Path, monkeypatch) -> None:
    """Verify db-upgrade aborts cleanly if PRAGMA foreign_key_check fails after upgrade."""
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "broken_fk_0006.db"
    backup_dir = tmp_path / "backups"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "0006_phase7_tracking_timeline")

    # Insert orphan camera referencing missing location_id=999 while foreign_keys=OFF
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            "INSERT INTO cameras (id, camera_code, name, source_type, source_mode, location_id, is_enabled, status, clock_offset_seconds, created_at, updated_at) "
            "VALUES (1, 'CAM-BROKEN', 'Broken Cam', 'CCTV', 'RECORDED', 999, 1, 'online', 0, '2026-12-01 08:00:00', '2026-12-01 08:00:00')"
        )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(RuntimeError, match="Post-upgrade database checks failed"):
        db_upgrade(database_url=db_url, backup_dir=backup_dir, vacuum=False)


def test_populated_0007_to_0008_upgrade_and_downgrade(tmp_path: Path, monkeypatch) -> None:
    """Verify migration 0008 upgrades a populated 0007 DB, enforces new constraints/indexes, and downgrades cleanly."""
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "populated_0007.db"
    backup_dir = tmp_path / "backups"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "0007_phase8_storage_retention")

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, is_active, created_at) "
            "VALUES (1, 'admin', 'hash', 'admin', 1, '2026-12-01T08:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO facilities (id, name, facility_type, created_at) "
            "VALUES (1, 'Central Station', 'station', '2026-12-01T08:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO locations (id, facility_id, name, location_type, is_active, created_at) "
            "VALUES (1, 1, 'Platform 1', 'platform', 1, '2026-12-01T08:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO cameras (id, camera_code, name, source_type, source_mode, location_id, is_enabled, status, clock_offset_seconds, created_at, updated_at) "
            "VALUES (1, 'CAM-01', 'Gate', 'CCTV', 'RECORDED', 1, 1, 'online', 0, '2026-12-01T08:00:00.000000Z', '2026-12-01T08:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO media_objects (id, storage_key, media_type, mime_type, size_bytes, checksum, is_encrypted, is_active, delete_state, created_at) "
            "VALUES (1, '11111111111111111111111111111111.bin', 'detection_evidence', 'image/jpeg', 64, 'c1', 1, 1, 'active', '2026-12-01T08:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO persons (id, case_ref, display_name, case_type, status, created_by, created_at, updated_at) "
            "VALUES (1, 'CASE-9-MIG', 'Test Profile', 'missing_child', 'active', 1, '2026-12-01T08:00:00.000000Z', '2026-12-01T08:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO processing_sessions (id, camera_id, source_type, source_mode, status, sample_fps, max_frame_side, "
            "recording_time_unknown, frames_decoded, frames_sampled, frames_dropped, timestamp_anomalies, reconnect_count, "
            "started_at, ended_at, started_by, analysis_enabled, frames_analyzed, frames_dropped_before_analysis, "
            "frames_skipped_busy, faces_detected, faces_evaluated, faces_low_quality, faces_skipped_cap, no_match_count, "
            "candidates_created, engine_errors, tracks_created, tracks_with_events, tracker_resets, analysis_state) "
            "VALUES ('sess-9', 1, 'CCTV', 'RECORDED', 'completed', 2.0, 960, 0, 10, 10, 0, 0, 0, "
            "'2026-12-01T08:55:00.000000Z', '2026-12-01T09:05:00.000000Z', 1, 1, 10, 0, 0, 1, 1, 0, 0, 0, 1, 0, 1, 1, 0, 'stopped')"
        )
        conn.execute(
            "INSERT INTO detections (id, person_id, case_ref_snapshot, camera_id, location_id, camera_code_snapshot, "
            "camera_name_snapshot, facility_snapshot, location_path_snapshot, processing_session_id, media_id, event_time, "
            "timestamp_source, ingested_at, similarity_score, threshold_used, ambiguous, uncertain, model_name, "
            "model_version, detector_version, alignment_spec, face_px, det_score, bbox_json, sighting_count, "
            "evidence_replacements, track_conflict, evidence_state, review_status, created_at, updated_at) "
            "VALUES (1, 1, 'CASE-9-MIG', 1, 1, 'CAM-01', 'Gate', 'Central Station', 'Central Station / Platform 1', 'sess-9', 1, "
            "'2026-12-01T09:00:00.000000Z', 'recording_start', '2026-12-01T09:00:01.000000Z', 0.85, 0.55, 0, 0, 'buffalo_l', "
            "'v1', 'det', 'arcface', 100.0, 0.9, '{}', 1, 0, 0, 'active', 'pending', '2026-12-01T09:00:01.000000Z', '2026-12-01T09:00:01.000000Z')"
        )
        conn.execute(
            "INSERT INTO alerts (id, detection_id, camera_id, person_id, severity, status, created_at, updated_at) "
            "VALUES (1, 1, 1, 1, 'medium', 'dismissed', '2026-12-01T09:00:01.000000Z', '2026-12-01T09:00:01.000000Z')"
        )
        conn.commit()
    finally:
        conn.close()

    res = db_upgrade(
        settings=Settings(DATABASE_URL=db_url, BACKUP_DIR=str(backup_dir), DB_VACUUM_ON_UPGRADE=True),
        database_url=db_url,
        backup_dir=backup_dir,
    )
    assert res["integrity_ok"] is True
    assert res["foreign_key_ok"] is True

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # Legacy 'dismissed' normalized to 'resolved', alert_type defaulted to 'potential_match'
        row_a = conn.execute("SELECT alert_type, priority, status, occurrence_count FROM alerts WHERE id = 1").fetchone()
        assert row_a == ("potential_match", "normal", "resolved", 1)

        # Partial unique index rejects duplicate potential_match for detection 1
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO alerts (detection_id, camera_id, person_id, alert_type, priority, severity, status, occurrence_count, payload_json, created_at, updated_at) "
                "VALUES (1, 1, 1, 'potential_match', 'normal', 'medium', 'open', 1, '{}', '2026-12-01T09:01:00.000000Z', '2026-12-01T09:01:00.000000Z')"
            )
        # Nullable detection_id works for camera_offline
        conn.execute(
            "INSERT INTO alerts (detection_id, camera_id, person_id, alert_type, priority, severity, status, dedup_key, occurrence_count, payload_json, created_at, updated_at) "
            "VALUES (NULL, 1, NULL, 'camera_offline', 'elevated', 'high', 'open', 'camera_offline:1', 1, '{}', '2026-12-01T09:02:00.000000Z', '2026-12-01T09:02:00.000000Z')"
        )
        # Bad enums / placement range / report export enum rejected by CHECKs
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO alerts (detection_id, camera_id, alert_type, priority, severity, status, occurrence_count, payload_json, created_at, updated_at) "
                "VALUES (NULL, 1, 'bad_type', 'normal', 'medium', 'open', 1, '{}', '2026-12-01T09:02:00.000000Z', '2026-12-01T09:02:00.000000Z')"
            )
        conn.execute(
            "INSERT INTO media_objects (id, storage_key, media_type, mime_type, size_bytes, checksum, is_encrypted, is_active, delete_state, created_at) "
            "VALUES (2, '22222222222222222222222222222222.png', 'floor_plan', 'image/png', 100, 'fp1', 0, 1, 'active', '2026-12-01T09:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO floor_plans (id, facility_id, location_id, name, media_id, width_px, height_px, sort_order, is_active, created_by, created_at, updated_at) "
            "VALUES (1, 1, 1, 'Platform 1 Schematic', 2, 1200, 800, 0, 1, 1, '2026-12-01T09:00:00.000000Z', '2026-12-01T09:00:00.000000Z')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO camera_placements (camera_id, floor_plan_id, x_norm, y_norm, placed_by, placed_at) "
                "VALUES (1, 1, 1.5, 0.5, 1, '2026-12-01T09:00:00.000000Z')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO report_exports (user_id, report_type, format, filter_keys, row_count, include_photos, include_names, reason_category, file_sha256, created_at) "
                "VALUES (1, 'invalid', 'csv', '[]', 0, 0, 0, 'audit', 'abc', '2026-12-01T09:00:00.000000Z')"
            )
        conn.commit()
    finally:
        conn.close()

    # Downgrade cleanly restores 0007 schema
    command.downgrade(cfg, "0007_phase8_storage_retention")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "floor_plans" not in tables
        assert "camera_placements" not in tables
        assert "report_exports" not in tables
        assert conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0] == 1
    finally:
        conn.close()


def test_outdated_database_refuses_app_startup_at_0007(tmp_path: Path, monkeypatch) -> None:
    """App lifespan must refuse startup when database revision is behind Alembic head."""
    from cryptography.fernet import Fernet
    from fastapi.testclient import TestClient
    from app.main import create_app

    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "stale_0007.db"
    backup_dir = tmp_path / "backups"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "0007_phase8_storage_retention")

    settings = Settings(
        DATABASE_URL=db_url,
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        BACKUP_DIR=str(backup_dir),
    )

    app = create_app(custom_settings=settings)
    with pytest.raises(RuntimeError, match="Database needs an upgrade. Run: python -m app.cli db-upgrade"):
        with TestClient(app):
            pass

    # Running db_upgrade brings it to head so startup succeeds
    up_res = db_upgrade(settings=settings, database_url=db_url, backup_dir=backup_dir, vacuum=False)
    assert up_res["integrity_ok"] is True
    app_ok = create_app(custom_settings=settings)
    with TestClient(app_ok) as client:
        r = client.get("/api/system/health")
        assert r.status_code == 200


def test_index_survival_empty_vs_populated_0006_and_query_plan(tmp_path: Path, monkeypatch) -> None:
    """Prove every named index, unique constraint, case-insensitive uniqueness, and sort query plan survive upgrade."""
    import json
    from app.database.base import Base
    from app.database.schema_expectations import (
        EXPECTED_INDEXES_BY_TABLE,
        EXPECTED_UNIQUE_SIGNATURES_BY_TABLE,
    )
    from app.database.sqlite_support import sqlite_inspect_schema_indexes
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    backend_dir = Path(__file__).resolve().parents[1]
    empty_db = tmp_path / "empty_head.db"
    pop_db = tmp_path / "pop_0006_head.db"

    # Also verify expected schema dictionary stays aligned with ORM Base.metadata
    orm_indexes = {t.name: {i.name for i in t.indexes if i.name} for t in Base.metadata.sorted_tables}
    assert orm_indexes == EXPECTED_INDEXES_BY_TABLE

    for is_pop, db_path in ((False, empty_db), (True, pop_db)):
        db_url = f"sqlite:///{db_path.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
        cfg.set_main_option("sqlalchemy.url", db_url)
        if is_pop:
            command.upgrade(cfg, "0006_phase7_tracking_timeline")
            conn = sqlite3.connect(db_path)
            try:
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute(
                    "INSERT INTO users (id, username, password_hash, role, is_active, created_at) "
                    "VALUES (1, 'admin', 'hash', 'admin', 1, '2026-12-01 08:00:00')"
                )
                conn.execute(
                    "INSERT INTO facilities (id, name, facility_type, created_at) "
                    "VALUES (1, 'Fac', 'station', '2026-12-01 08:00:00')"
                )
                conn.execute(
                    "INSERT INTO locations (id, facility_id, name, location_type, is_active, created_at) "
                    "VALUES (1, 1, 'Gate', 'zone', 1, '2026-12-01 08:00:00')"
                )
                conn.execute(
                    "INSERT INTO cameras (id, camera_code, name, source_type, source_mode, location_id, is_enabled, status, clock_offset_seconds, created_at, updated_at) "
                    "VALUES (1, 'CAM-IDX', 'Cam', 'CCTV', 'RECORDED', 1, 1, 'online', 0, '2026-12-01 08:00:00', '2026-12-01 08:00:00')"
                )
                conn.execute(
                    "INSERT INTO persons (id, case_ref, display_name, case_type, status, created_by, created_at, updated_at) "
                    "VALUES (1, 'Case-DUP-001', 'Seed', 'other', 'active', 1, '2026-12-01 08:00:00', '2026-12-01 08:00:00')"
                )
                conn.execute(
                    "INSERT INTO media_objects (id, storage_key, media_type, mime_type, size_bytes, checksum, is_encrypted, is_active, created_at) "
                    "VALUES (1, '11111111111111111111111111111111.bin', 'detected_face_crop', 'image/jpeg', 64, 'c2', 1, 1, '2026-12-01 08:00:00')"
                )
                conn.execute(
                    "INSERT INTO processing_sessions (id, camera_id, source_type, source_mode, status, sample_fps, max_frame_side, "
                    "recording_time_unknown, frames_decoded, frames_sampled, frames_dropped, timestamp_anomalies, reconnect_count, "
                    "started_at, started_by, analysis_enabled, frames_analyzed, frames_dropped_before_analysis, frames_skipped_busy, "
                    "faces_detected, faces_evaluated, faces_low_quality, faces_skipped_cap, no_match_count, candidates_created, "
                    "engine_errors, tracks_created, tracks_with_events, tracker_resets, analysis_state) "
                    "VALUES ('s-idx', 1, 'CCTV', 'RECORDED', 'completed', 2.0, 960, 0, 5, 5, 0, 0, 0, '2026-12-01 08:00:00', 1, 1, 5, 0, 0, 1, 1, 0, 0, 0, 1, 0, 0, 0, 0, 'stopped')"
                )
                conn.execute(
                    "INSERT INTO detections (id, person_id, case_ref_snapshot, camera_id, location_id, camera_code_snapshot, "
                    "camera_name_snapshot, facility_snapshot, location_path_snapshot, processing_session_id, media_id, event_time, timestamp_source, "
                    "ingested_at, similarity_score, threshold_used, ambiguous, uncertain, model_name, model_version, detector_version, "
                    "alignment_spec, face_px, det_score, bbox_json, sighting_count, evidence_replacements, track_conflict, review_status, "
                    "created_at, updated_at) "
                    "VALUES (1, 1, 'Case-DUP-001', 1, 1, 'CAM-IDX', 'Cam', 'Fac', 'Fac / Gate', 's-idx', 1, '2026-12-01 08:05:00', "
                    "'recording_start', '2026-12-01 08:05:01', 0.85, 0.55, 0, 0, 'buffalo_l', 'v1', 'det', 'arcface', 100.0, 0.9, '{}', "
                    "1, 0, 0, 'pending', '2026-12-01 08:05:01', '2026-12-01 08:05:01')"
                )
                conn.commit()
            finally:
                conn.close()
        command.upgrade(cfg, "head")

    for label, db_path in (("empty_to_head", empty_db), ("populated_0006_to_head", pop_db)):
        eng = create_engine(f"sqlite:///{db_path.as_posix()}")
        try:
            SL = sessionmaker(bind=eng)
            with SL() as s:
                inspected = sqlite_inspect_schema_indexes(s)
            printable = {
                tbl: {
                    "indexes": sorted(inspected[tbl]["named_indexes"].keys()),
                    "uniques": sorted(inspected[tbl]["unique_signatures"]),
                }
                for tbl in sorted(EXPECTED_INDEXES_BY_TABLE)
            }
            print(f"DB_INDEX_REPORT[{label}]=" + json.dumps(printable, sort_keys=True))

            for tbl, exp_idx in EXPECTED_INDEXES_BY_TABLE.items():
                assert tbl in inspected, f"Missing table {tbl} in {label}"
                got_idx = set(inspected[tbl]["named_indexes"].keys())
                assert got_idx == exp_idx, f"{label} {tbl} index mismatch: got={got_idx} exp={exp_idx}"
                exp_uq = EXPECTED_UNIQUE_SIGNATURES_BY_TABLE.get(tbl, set())
                got_uq = set(inspected[tbl]["unique_signatures"])
                assert got_uq == exp_uq, f"{label} {tbl} unique mismatch: got={got_uq} exp={exp_uq}"
        finally:
            eng.dispose()

        # Verify duplicate case_ref differing only by case fails & EXPLAIN QUERY PLAN uses ix_detections_sort_time_id
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            if label == "empty_to_head":
                conn.execute(
                    "INSERT INTO users (id, username, password_hash, role, is_active, created_at) "
                    "VALUES (1, 'admin', 'hash', 'admin', 1, '2026-12-01T08:00:00.000000Z')"
                )
                conn.execute(
                    "INSERT INTO persons (id, case_ref, display_name, case_type, status, created_by, created_at, updated_at) "
                    "VALUES (1, 'Case-DUP-001', 'Seed', 'other', 'active', 1, '2026-12-01T08:00:00.000000Z', '2026-12-01T08:00:00.000000Z')"
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO persons (id, case_ref, display_name, case_type, status, created_by, created_at, updated_at) "
                    "VALUES (2, 'case-dup-001', 'Dup Lower', 'other', 'active', 1, '2026-12-01T08:01:00.000000Z', '2026-12-01T08:01:00.000000Z')"
                )
            eqp = [
                list(r)
                for r in conn.execute(
                    "EXPLAIN QUERY PLAN SELECT id FROM detections ORDER BY coalesce(event_time, ingested_at) DESC, id DESC LIMIT 50"
                ).fetchall()
            ]
            print(f"EQP_NEWEST[{label}]={eqp}")
            assert any("ix_detections_sort_time_id" in str(r[-1]) for r in eqp), f"Expected ix_detections_sort_time_id in {eqp}"
        finally:
            conn.close()


def test_migration_0008_to_0009_redacts_tombstones_and_export_notes(tmp_path: Path, monkeypatch) -> None:
    """Verify migration 0009 redacts existing erasure_records.reason and report_exports.note and preserves indexes."""
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "pop_0008.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "0008_phase9_ops_maps_reports")

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, is_active, created_at) "
            "VALUES (1, 'admin', 'hash', 'admin', 1, '2026-12-01T08:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO erasure_records (erasure_ref, erased_person_id, erased_by, reason_category, reason, "
            "embeddings_deleted, media_marked, detections_deleted, reviews_deleted, tracks_deleted, alerts_deleted, "
            "db_verified_clean, raw_bytes_verified_clean, created_at) "
            "VALUES ('ER-0008', 9, 1, 'request', 'Free text with sensitive name >= 10 chars', 1, 1, 1, 0, 0, 0, 1, 1, '2026-12-01T09:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO report_exports (user_id, report_type, format, filter_keys, row_count, include_photos, "
            "include_names, reason_category, note, file_sha256, created_at) "
            "VALUES (1, 'person', 'csv', '[]', 2, 0, 0, 'audit', 'Sensitive ticket note', 'abcd', '2026-12-01T09:05:00.000000Z')"
        )
        conn.commit()
    finally:
        conn.close()

    command.upgrade(cfg, "0009_phase9_tombstone_redaction")

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        assert conn.execute("SELECT reason FROM erasure_records WHERE erasure_ref = 'ER-0008'").fetchone()[0] == "redacted"
        assert conn.execute("SELECT note FROM report_exports WHERE file_sha256 = 'abcd'").fetchone()[0] == "redacted"
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO erasure_records (erasure_ref, erased_person_id, erased_by, reason_category, reason, "
                "embeddings_deleted, media_marked, detections_deleted, reviews_deleted, tracks_deleted, alerts_deleted, "
                "db_verified_clean, raw_bytes_verified_clean, created_at) "
                "VALUES ('ER-BAD', 10, 1, 'request', 'Unredacted long text reason', 0, 0, 0, 0, 0, 0, 1, 1, '2026-12-01T09:10:00.000000Z')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO report_exports (user_id, report_type, format, filter_keys, row_count, include_photos, "
                "include_names, reason_category, note, file_sha256, created_at) "
                "VALUES (1, 'date', 'pdf', '[]', 0, 0, 0, 'audit', 'Free text note', 'efgh', '2026-12-01T09:15:00.000000Z')"
            )
    finally:
        conn.close()

    command.downgrade(cfg, "0008_phase9_ops_maps_reports")
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT reason FROM erasure_records WHERE erasure_ref = 'ER-0008'").fetchone()[0] == "redacted in migration"
    finally:
        conn.close()


def test_migration_0009_to_0010_populates_operator_scope_permissions_and_downgrades(
    tmp_path: Path, monkeypatch
) -> None:
    """Verify populated 0009 -> 0010 upgrades existing operators to scope='all' + 4 permissions, preserves indexes, and downgrades cleanly."""
    from app.database.base import Base
    from app.database.schema_expectations import EXPECTED_INDEXES_BY_TABLE
    from app.models.user import ALL_USER_PERMISSIONS

    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "pop_0009.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "0009_phase9_tombstone_redaction")

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, is_active, created_at) "
            "VALUES (1, 'admin', 'h1', 'admin', 1, '2026-12-01T08:00:00Z'), "
            "(2, 'op1', 'h2', 'operator', 1, '2026-12-01T08:01:00Z')"
        )
        conn.commit()
    finally:
        conn.close()

    command.upgrade(cfg, "head")

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        for expected_tbl in (
            "auth_sessions",
            "auth_failures",
            "user_permissions",
            "user_camera_access",
            "authorization_records",
        ):
            assert expected_tbl in tables
        op_scope = conn.execute("SELECT camera_scope FROM users WHERE id = 2").fetchone()[0]
        assert op_scope == "all"
        op_perms = {
            r[0]
            for r in conn.execute("SELECT permission FROM user_permissions WHERE user_id = 2").fetchall()
        }
        assert op_perms == set(ALL_USER_PERMISSIONS)
        # Check schema expectations vs ORM
        orm_indexes = {t.name: {i.name for i in t.indexes if i.name} for t in Base.metadata.sorted_tables}
        assert orm_indexes == EXPECTED_INDEXES_BY_TABLE
    finally:
        conn.close()

    command.downgrade(cfg, "0009_phase9_tombstone_redaction")
    conn = sqlite3.connect(db_path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "auth_sessions" not in tables
        assert "authorization_records" not in tables
        assert conn.execute("SELECT username FROM users WHERE id = 2").fetchone()[0] == "op1"
    finally:
        conn.close()

