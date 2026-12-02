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

