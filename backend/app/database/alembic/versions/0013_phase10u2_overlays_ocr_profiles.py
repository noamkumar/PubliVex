"""Update Pass U2: system cameras, multi-photo embeddings, live_paced/batch sessions, OCR clock fields & profile tracking.

Revision ID: 0013_phase10u2_overlays_ocr_profiles
Revises: 0012_detection_samples_erasure
Create Date: 2026-12-05 14:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = "0013_phase10u2_overlays_ocr_profiles"
down_revision = "0012_detection_samples_erasure"
branch_labels = None
depends_on = None

SQLITE_NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def _ensure_common_preserved_indexes() -> None:
    op.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_persons_case_ref_lower ON persons (lower(case_ref))"))
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_detections_sort_time_id "
            "ON detections (coalesce(event_time, ingested_at), id)"
        )
    )
    op.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_media_objects_storage_key ON media_objects (storage_key)"))


def upgrade() -> None:
    conn = op.get_bind()

    # 1) cameras.is_system
    with op.batch_alter_table("cameras", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.add_column(
            sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.text("0"))
        )
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_cameras_is_system ON cameras (is_system)"))

    # 2) face_embeddings: replace one-active-per-person index with unique (person_id, source_media_id)
    op.execute(text("DROP INDEX IF EXISTS uq_face_embeddings_one_active_per_person"))
    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_face_embeddings_person_source_media "
            "ON face_embeddings (person_id, source_media_id)"
        )
    )

    # 3) processing_sessions: add session_mode, match_profile, OCR fields; split partial active-session indexes
    op.execute(text("DROP INDEX IF EXISTS uq_processing_sessions_one_active_per_camera"))
    with op.batch_alter_table("processing_sessions", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.add_column(
            sa.Column("session_mode", sa.String(length=16), nullable=False, server_default=sa.text("'batch'"))
        )
        batch_op.add_column(sa.Column("match_profile", sa.String(length=24), nullable=True))
        batch_op.add_column(
            sa.Column("ocr_enabled", sa.Boolean(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.add_column(sa.Column("ocr_roi_json", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("ocr_date_format", sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column("ocr_timezone", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("ocr_verdict", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("ocr_fit_json", sa.JSON(), nullable=True))
        batch_op.create_check_constraint(
            "ck_processing_sessions_session_mode",
            "session_mode IN ('batch', 'live_paced')",
        )
        batch_op.create_check_constraint(
            "ck_processing_sessions_match_profile",
            "match_profile IS NULL OR match_profile IN ('strict', 'balanced', 'cctv_relaxed')",
        )

    conn.execute(text("UPDATE processing_sessions SET session_mode = 'live_paced' WHERE source_mode = 'LIVE'"))
    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_processing_sessions_one_active_live_per_camera "
            "ON processing_sessions (camera_id) "
            "WHERE upload_media_id IS NULL AND status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
        )
    )
    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_processing_sessions_one_active_video_per_pair "
            "ON processing_sessions (camera_id, upload_media_id) "
            "WHERE upload_media_id IS NOT NULL AND status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
        )
    )

    # 4) detections: allow 'video_overlay_ocr' timestamp_source and add time_meta_json
    with op.batch_alter_table("detections", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_detections_timestamp_source", type_="check")
        batch_op.add_column(sa.Column("time_meta_json", sa.JSON(), nullable=True))
        batch_op.create_check_constraint(
            "ck_detections_timestamp_source",
            "timestamp_source IN ('server_receive', 'recording_start', 'recording_start_plus_pts', "
            "'recording_clock_unknown', 'unknown_clock', 'video_overlay_ocr')",
        )

    _ensure_common_preserved_indexes()


def downgrade() -> None:
    conn = op.get_bind()

    # 4) detections: revert timestamp_source & drop time_meta_json
    conn.execute(
        text(
            "UPDATE detections SET timestamp_source = 'unknown_clock' "
            "WHERE timestamp_source = 'video_overlay_ocr'"
        )
    )
    with op.batch_alter_table("detections", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_detections_timestamp_source", type_="check")
        batch_op.drop_column("time_meta_json")
        batch_op.create_check_constraint(
            "ck_detections_timestamp_source",
            "timestamp_source IN ('server_receive', 'recording_start', 'recording_start_plus_pts', "
            "'recording_clock_unknown', 'unknown_clock')",
        )

    # 3) processing_sessions: collapse multiple active sessions per camera before recreating legacy index
    op.execute(text("DROP INDEX IF EXISTS uq_processing_sessions_one_active_live_per_camera"))
    op.execute(text("DROP INDEX IF EXISTS uq_processing_sessions_one_active_video_per_pair"))
    conn.execute(
        text(
            "UPDATE processing_sessions "
            "SET status = 'stopped', end_reason = 'downgrade' "
            "WHERE status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping') "
            "AND id NOT IN ("
            "  SELECT MAX(id) FROM processing_sessions "
            "  WHERE status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping') "
            "  GROUP BY camera_id"
            ")"
        )
    )
    with op.batch_alter_table("processing_sessions", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_processing_sessions_match_profile", type_="check")
        batch_op.drop_constraint("ck_processing_sessions_session_mode", type_="check")
        batch_op.drop_column("ocr_fit_json")
        batch_op.drop_column("ocr_verdict")
        batch_op.drop_column("ocr_timezone")
        batch_op.drop_column("ocr_date_format")
        batch_op.drop_column("ocr_roi_json")
        batch_op.drop_column("ocr_enabled")
        batch_op.drop_column("match_profile")
        batch_op.drop_column("session_mode")
    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_processing_sessions_one_active_per_camera "
            "ON processing_sessions (camera_id) "
            "WHERE status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
        )
    )

    # 2) face_embeddings: deactivate extra active embeddings per person before restoring 1-active-per-person index
    op.execute(text("DROP INDEX IF EXISTS uq_face_embeddings_person_source_media"))
    conn.execute(
        text(
            "UPDATE face_embeddings "
            "SET is_active = 0, deactivated_reason = 'downgrade_limit' "
            "WHERE is_active = 1 "
            "AND id NOT IN (SELECT MAX(id) FROM face_embeddings WHERE is_active = 1 GROUP BY person_id)"
        )
    )
    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_face_embeddings_one_active_per_person "
            "ON face_embeddings (person_id) WHERE is_active = 1"
        )
    )

    # 1) cameras.is_system
    op.execute(text("DROP INDEX IF EXISTS ix_cameras_is_system"))
    with op.batch_alter_table("cameras", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_column("is_system")

    _ensure_common_preserved_indexes()
