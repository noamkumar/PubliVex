"""Phase 8 storage, constraints, timestamps, retention, erasure, and alerts schema.

Note: Downgrading removes alerts, erasure_records, retention_runs tables,
Phase 8 retention/evidence tracking columns, and Phase 8 CHECK/performance constraints.

Revision ID: 0007_phase8_storage_retention
Revises: 0006_phase7_tracking_timeline
Create Date: 2026-12-02 01:30:00
"""
from __future__ import annotations

from typing import Any

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

from app.database.base import format_utc_iso_micros

revision = "0007_phase8_storage_retention"
down_revision = "0006_phase7_tracking_timeline"
branch_labels = None
depends_on = None

SQLITE_NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

_TIMESTAMP_COLUMNS: list[tuple[str, str, tuple[str, ...]]] = [
    ("users", "id", ("created_at",)),
    ("facilities", "id", ("created_at",)),
    ("locations", "id", ("created_at",)),
    ("protected_configs", "id", ("created_at",)),
    ("media_objects", "id", ("created_at",)),
    ("cameras", "id", ("last_tested_at", "created_at", "updated_at")),
    ("camera_assignments", "id", ("assigned_at",)),
    ("stream_sessions", "id", ("started_at", "connected_at", "ended_at", "last_frame_at")),
    ("persons", "id", ("created_at", "updated_at")),
    ("face_embeddings", "id", ("created_at", "deactivated_at")),
    ("processing_sessions", "id", ("recording_started_at", "started_at", "ended_at")),
    ("detections", "id", ("event_time", "first_seen_at", "last_seen_at", "ingested_at", "reviewed_at", "created_at", "updated_at")),
    ("detection_reviews", "id", ("created_at",)),
    ("tracks", "id", ("started_at", "ended_at", "created_at", "updated_at")),
    ("track_events", "id", ("created_at",)),
    ("system_settings", "key", ("updated_at",)),
    ("audit_logs", "id", ("event_time",)),
]


def _normalize_existing_data(conn: sa.Connection) -> None:
    conn.execute(text("UPDATE processing_sessions SET status = 'failed' WHERE lower(status) = 'error'"))
    conn.execute(text("UPDATE media_objects SET media_type = 'reference_face' WHERE media_type = 'person_reference'"))
    conn.execute(
        text("UPDATE media_objects SET media_type = 'detection_evidence' WHERE media_type = 'detected_face_crop'")
    )
    conn.execute(text("UPDATE cameras SET clock_offset_seconds = 86400 WHERE clock_offset_seconds > 86400"))
    conn.execute(text("UPDATE cameras SET clock_offset_seconds = -86400 WHERE clock_offset_seconds < -86400"))

    for table, pk_col, ts_cols in _TIMESTAMP_COLUMNS:
        cols_sql = ", ".join([pk_col, *ts_cols])
        rows = conn.execute(text(f"SELECT {cols_sql} FROM {table}")).mappings().all()
        for row in rows:
            updates: dict[str, Any] = {}
            for col in ts_cols:
                raw_val = row[col]
                if raw_val is not None:
                    norm = format_utc_iso_micros(raw_val)
                    if norm != raw_val:
                        updates[col] = norm
            if updates:
                set_clause = ", ".join(f"{col} = :{col}" for col in updates)
                updates["_pk"] = row[pk_col]
                conn.execute(text(f"UPDATE {table} SET {set_clause} WHERE {pk_col} = :_pk"), updates)


def upgrade() -> None:
    conn = op.get_bind()
    _normalize_existing_data(conn)

    # 1) media_objects additions + CHECKs + indexes
    with op.batch_alter_table("media_objects", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.add_column(sa.Column("delete_state", sa.String(length=16), nullable=False, server_default="active"))
        batch_op.add_column(sa.Column("deleted_at", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("purge_reason", sa.String(length=64), nullable=True))
        batch_op.create_check_constraint(
            "ck_media_objects_media_type",
            "media_type IN ('video', 'reference_face', 'person_reference', 'detection_evidence', 'detected_face_crop', 'report')",
        )
        batch_op.create_check_constraint(
            "ck_media_objects_delete_state",
            "delete_state IN ('active', 'pending', 'purged', 'failed')",
        )
        batch_op.create_check_constraint("ck_media_objects_size_nonneg", "size_bytes >= 0")

    op.create_index("ix_media_objects_delete_state", "media_objects", ["delete_state", "deleted_at"], unique=False)
    op.create_index(
        "ix_media_objects_type_state_created",
        "media_objects",
        ["media_type", "delete_state", "created_at"],
        unique=False,
    )

    # 2) Core enum / domain CHECK constraints
    with op.batch_alter_table("users", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint("ck_users_role", "role IN ('admin', 'operator')")

    with op.batch_alter_table("cameras", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint("ck_cameras_source_type", "source_type IN ('CCTV', 'MOBILE')")
        batch_op.create_check_constraint("ck_cameras_source_mode", "source_mode IN ('LIVE', 'RECORDED')")
        batch_op.create_check_constraint(
            "ck_cameras_status",
            "status IN ('configured', 'online', 'offline', 'error', 'disabled', 'connecting', 'reconnecting')",
        )
        batch_op.create_check_constraint(
            "ck_cameras_clock_offset",
            "clock_offset_seconds >= -86400 AND clock_offset_seconds <= 86400",
        )

    with op.batch_alter_table("video_sources", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint(
            "ck_video_sources_protocol",
            "protocol IN ('RTSP', 'ONVIF', 'WEBRTC', 'UPLOAD', 'FILE')",
        )

    with op.batch_alter_table("stream_sessions", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint(
            "ck_stream_sessions_status",
            "status IN ('connecting', 'connected', 'reconnecting', 'ended')",
        )

    with op.batch_alter_table("persons", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint("ck_persons_case_type", "case_type IN ('missing_child', 'criminal', 'other')")
        batch_op.create_check_constraint(
            "ck_persons_status", "status IN ('active', 'inactive', 'archived', 'resolved')"
        )
    op.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_persons_case_ref_lower ON persons (lower(case_ref))"))

    with op.batch_alter_table("face_embeddings", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint("ck_face_embeddings_dimension_pos", "dimension > 0")
    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_face_embeddings_one_active_per_person "
            "ON face_embeddings (person_id) WHERE is_active = 1"
        )
    )

    with op.batch_alter_table("processing_sessions", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint("ck_processing_sessions_source_type", "source_type IN ('CCTV', 'MOBILE')")
        batch_op.create_check_constraint("ck_processing_sessions_source_mode", "source_mode IN ('LIVE', 'RECORDED')")
        batch_op.create_check_constraint(
            "ck_processing_sessions_status",
            "status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping', "
            "'completed', 'completed_with_errors', 'failed', 'stopped')",
        )
        batch_op.create_check_constraint(
            "ck_processing_sessions_sample_fps",
            "sample_fps >= 0.2 AND sample_fps <= 15.0",
        )
    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_processing_sessions_one_active_per_camera "
            "ON processing_sessions (camera_id) "
            "WHERE status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
        )
    )

    # 3) detections: nullable media_id SET NULL + evidence_state + CHECKs + indexes
    inspector = sa.inspect(conn)
    det_fks = inspector.get_foreign_keys("detections")
    with op.batch_alter_table("detections", naming_convention=SQLITE_NAMING) as batch_op:
        for fk in det_fks:
            if fk.get("referred_table") == "media_objects" and fk.get("constrained_columns") == ["media_id"]:
                fk_name = fk.get("name") or "fk_detections_media_id_media_objects"
                batch_op.drop_constraint(fk_name, type_="foreignkey")
        batch_op.alter_column("media_id", existing_type=sa.Integer(), nullable=True)
        batch_op.create_foreign_key(
            "fk_detections_media_id_media_objects",
            "media_objects",
            ["media_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.add_column(sa.Column("evidence_state", sa.String(length=16), nullable=False, server_default="active"))
        batch_op.create_check_constraint(
            "ck_detections_similarity_range",
            "similarity_score >= -1.0 AND similarity_score <= 1.0",
        )
        batch_op.create_check_constraint(
            "ck_detections_threshold_range",
            "threshold_used >= 0.0 AND threshold_used <= 1.0",
        )
        batch_op.create_check_constraint("ck_detections_sighting_count_pos", "sighting_count >= 1")
        batch_op.create_check_constraint("ck_detections_ev_repl_nonneg", "evidence_replacements >= 0")
        batch_op.create_check_constraint(
            "ck_detections_review_status",
            "review_status IN ('pending', 'verified', 'rejected')",
        )
        batch_op.create_check_constraint(
            "ck_detections_evidence_state",
            "evidence_state IN ('active', 'purged', 'missing')",
        )
        batch_op.create_check_constraint(
            "ck_detections_timestamp_source",
            "timestamp_source IN ('server_receive', 'recording_start', 'recording_start_plus_pts', "
            "'recording_clock_unknown', 'unknown_clock')",
        )

    op.create_index("ix_detections_review_created", "detections", ["review_status", "created_at"], unique=False)
    op.create_index("ix_detections_person_time_id", "detections", ["person_id", "event_time", "id"], unique=False)
    op.create_index("ix_detections_score_status", "detections", ["similarity_score", "review_status"], unique=False)
    op.create_index(
        "ix_detections_cam_status_score",
        "detections",
        ["camera_id", "review_status", "similarity_score"],
        unique=False,
    )
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_detections_sort_time_id "
            "ON detections (coalesce(event_time, ingested_at), id)"
        )
    )

    with op.batch_alter_table("tracks", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint("ck_tracks_frame_count_pos", "frame_count >= 1")

    with op.batch_alter_table("detection_reviews", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint("ck_detection_reviews_decision", "decision IN ('verified', 'rejected')")
        batch_op.create_check_constraint(
            "ck_detection_reviews_prev_status", "previous_status IN ('pending', 'verified', 'rejected')"
        )

    op.create_index("ix_audit_logs_event_time", "audit_logs", ["event_time"], unique=False)

    # 4) New Phase 8 tables: alerts, erasure_records, retention_runs
    op.create_table(
        "alerts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("detection_id", sa.Integer(), nullable=False),
        sa.Column("camera_id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=True),
        sa.Column("severity", sa.String(length=16), nullable=False, server_default="medium"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
        sa.Column("acknowledged_by", sa.Integer(), nullable=True),
        sa.Column("acknowledged_at", sa.String(length=32), nullable=True),
        sa.Column("notes", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.Column("updated_at", sa.String(length=32), nullable=False),
        sa.CheckConstraint("severity IN ('low', 'medium', 'high', 'critical')", name="ck_alerts_severity"),
        sa.CheckConstraint("status IN ('open', 'acknowledged', 'dismissed', 'resolved')", name="ck_alerts_status"),
        sa.ForeignKeyConstraint(["acknowledged_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["camera_id"], ["cameras.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["detection_id"], ["detections.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["person_id"], ["persons.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_alerts_detection_id", "alerts", ["detection_id"], unique=False)
    op.create_index("ix_alerts_camera_id", "alerts", ["camera_id"], unique=False)
    op.create_index("ix_alerts_person_id", "alerts", ["person_id"], unique=False)
    op.create_index("ix_alerts_status_created", "alerts", ["status", "created_at"], unique=False)

    op.create_table(
        "erasure_records",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("erasure_ref", sa.String(length=36), nullable=False),
        sa.Column("erased_person_id", sa.Integer(), nullable=False),
        sa.Column("erased_by", sa.Integer(), nullable=False),
        sa.Column("reason_category", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("embeddings_deleted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("media_marked", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("detections_deleted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reviews_deleted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tracks_deleted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("db_verified_clean", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("raw_bytes_verified_clean", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.CheckConstraint(
            "reason_category IN ('request', 'error_entry', 'court_order', 'test_data', 'retention_policy', 'other')",
            name="ck_erasure_records_reason_category",
        ),
        sa.CheckConstraint("length(trim(reason)) >= 10", name="ck_erasure_records_reason_min_len"),
        sa.ForeignKeyConstraint(["erased_by"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("erasure_ref"),
    )
    op.create_index("ix_erasure_records_erasure_ref", "erasure_records", ["erasure_ref"], unique=True)
    op.create_index("ix_erasure_records_erased_by", "erasure_records", ["erased_by"], unique=False)
    op.create_index("ix_erasure_records_created_at", "erasure_records", ["created_at"], unique=False)

    op.create_table(
        "retention_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("run_type", sa.String(length=16), nullable=False),
        sa.Column("triggered_by", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.String(length=32), nullable=False),
        sa.Column("ended_at", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="running"),
        sa.Column("candidates_json", sa.JSON(), nullable=False),
        sa.Column("purged_counts_json", sa.JSON(), nullable=False),
        sa.Column("error_message", sa.String(length=500), nullable=True),
        sa.Column("dry_run", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.CheckConstraint(
            "run_type IN ('dry_run', 'execute', 'purge_worker', 'scheduled')",
            name="ck_retention_runs_run_type",
        ),
        sa.CheckConstraint("status IN ('running', 'completed', 'failed')", name="ck_retention_runs_status"),
        sa.ForeignKeyConstraint(["triggered_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_retention_runs_started_at", "retention_runs", ["started_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_retention_runs_started_at", table_name="retention_runs")
    op.drop_table("retention_runs")

    op.drop_index("ix_erasure_records_created_at", table_name="erasure_records")
    op.drop_index("ix_erasure_records_erased_by", table_name="erasure_records")
    op.drop_index("ix_erasure_records_erasure_ref", table_name="erasure_records")
    op.drop_table("erasure_records")

    op.drop_index("ix_alerts_status_created", table_name="alerts")
    op.drop_index("ix_alerts_person_id", table_name="alerts")
    op.drop_index("ix_alerts_camera_id", table_name="alerts")
    op.drop_index("ix_alerts_detection_id", table_name="alerts")
    op.drop_table("alerts")

    op.drop_index("ix_audit_logs_event_time", table_name="audit_logs")

    with op.batch_alter_table("detection_reviews", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_detection_reviews_prev_status", type_="check")
        batch_op.drop_constraint("ck_detection_reviews_decision", type_="check")

    with op.batch_alter_table("tracks", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_tracks_frame_count_pos", type_="check")

    op.execute(text("DROP INDEX IF EXISTS ix_detections_sort_time_id"))
    op.drop_index("ix_detections_cam_status_score", table_name="detections")
    op.drop_index("ix_detections_score_status", table_name="detections")
    op.drop_index("ix_detections_person_time_id", table_name="detections")
    op.drop_index("ix_detections_review_created", table_name="detections")

    # Purged detections have media_id IS NULL which cannot satisfy pre-Phase-8 NOT NULL constraint
    op.get_bind().execute(text("DELETE FROM detections WHERE media_id IS NULL"))
    with op.batch_alter_table("detections", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_detections_timestamp_source", type_="check")
        batch_op.drop_constraint("ck_detections_evidence_state", type_="check")
        batch_op.drop_constraint("ck_detections_review_status", type_="check")
        batch_op.drop_constraint("ck_detections_ev_repl_nonneg", type_="check")
        batch_op.drop_constraint("ck_detections_sighting_count_pos", type_="check")
        batch_op.drop_constraint("ck_detections_threshold_range", type_="check")
        batch_op.drop_constraint("ck_detections_similarity_range", type_="check")
        batch_op.drop_column("evidence_state")
        batch_op.drop_constraint("fk_detections_media_id_media_objects", type_="foreignkey")
        batch_op.alter_column("media_id", existing_type=sa.Integer(), nullable=False)
        batch_op.create_foreign_key(
            "fk_detections_media_id_media_objects",
            "media_objects",
            ["media_id"],
            ["id"],
            ondelete="RESTRICT",
        )

    with op.batch_alter_table("processing_sessions", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_processing_sessions_sample_fps", type_="check")
        batch_op.drop_constraint("ck_processing_sessions_status", type_="check")
        batch_op.drop_constraint("ck_processing_sessions_source_mode", type_="check")
        batch_op.drop_constraint("ck_processing_sessions_source_type", type_="check")
    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_processing_sessions_one_active_per_camera "
            "ON processing_sessions (camera_id) "
            "WHERE status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
        )
    )

    with op.batch_alter_table("face_embeddings", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_face_embeddings_dimension_pos", type_="check")
    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_face_embeddings_one_active_per_person "
            "ON face_embeddings (person_id) WHERE is_active = 1"
        )
    )

    with op.batch_alter_table("persons", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_persons_status", type_="check")
        batch_op.drop_constraint("ck_persons_case_type", type_="check")
    op.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_persons_case_ref_lower ON persons (lower(case_ref))"))

    with op.batch_alter_table("stream_sessions", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_stream_sessions_status", type_="check")

    with op.batch_alter_table("video_sources", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_video_sources_protocol", type_="check")

    with op.batch_alter_table("cameras", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_cameras_clock_offset", type_="check")
        batch_op.drop_constraint("ck_cameras_status", type_="check")
        batch_op.drop_constraint("ck_cameras_source_mode", type_="check")
        batch_op.drop_constraint("ck_cameras_source_type", type_="check")

    with op.batch_alter_table("users", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_users_role", type_="check")

    op.drop_index("ix_media_objects_type_state_created", table_name="media_objects")
    op.drop_index("ix_media_objects_delete_state", table_name="media_objects")
    with op.batch_alter_table("media_objects", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_media_objects_size_nonneg", type_="check")
        batch_op.drop_constraint("ck_media_objects_delete_state", type_="check")
        batch_op.drop_constraint("ck_media_objects_media_type", type_="check")
        batch_op.drop_column("purge_reason")
        batch_op.drop_column("deleted_at")
        batch_op.drop_column("delete_state")
