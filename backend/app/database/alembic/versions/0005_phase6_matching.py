"""Phase 6 face matching schema: detections, detection_reviews, system_settings, and processing_sessions analysis columns.

Note: Downgrading removes Phase 6 detection history, human review records,
matching settings/calibration data, and processing_sessions analysis counters.

Revision ID: 0005_phase6_matching
Revises: 0004_phase5_ingestion
Create Date: 2026-11-30 19:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0005_phase6_matching"
down_revision = "0004_phase5_ingestion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("processing_sessions") as batch_op:
        batch_op.add_column(sa.Column("analysis_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column("frames_analyzed", sa.BigInteger(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("frames_skipped_busy", sa.BigInteger(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("faces_detected", sa.BigInteger(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("faces_evaluated", sa.BigInteger(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("faces_low_quality", sa.BigInteger(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("faces_skipped_cap", sa.BigInteger(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("no_match_count", sa.BigInteger(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("candidates_created", sa.BigInteger(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("engine_errors", sa.BigInteger(), nullable=False, server_default="0"))
        batch_op.add_column(
            sa.Column("analysis_state", sa.String(length=32), nullable=False, server_default="off")
        )
        batch_op.add_column(sa.Column("analysis_last_error", sa.String(length=500), nullable=True))

    op.create_table(
        "detections",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=True),
        sa.Column("case_ref_snapshot", sa.String(length=64), nullable=False),
        sa.Column("camera_id", sa.Integer(), nullable=False),
        sa.Column("location_id", sa.Integer(), nullable=True),
        sa.Column("camera_code_snapshot", sa.String(length=32), nullable=False),
        sa.Column("camera_name_snapshot", sa.String(length=100), nullable=False),
        sa.Column("facility_snapshot", sa.String(length=120), nullable=False),
        sa.Column("location_path_snapshot", sa.String(length=300), nullable=False),
        sa.Column("processing_session_id", sa.String(length=36), nullable=False),
        sa.Column("media_id", sa.Integer(), nullable=False),
        sa.Column("event_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("video_pts_ms_first", sa.Float(), nullable=True),
        sa.Column("video_pts_ms_last", sa.Float(), nullable=True),
        sa.Column("timestamp_source", sa.String(length=32), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("similarity_score", sa.Float(), nullable=False),
        sa.Column("threshold_used", sa.Float(), nullable=False),
        sa.Column("second_best_score", sa.Float(), nullable=True),
        sa.Column("ambiguous", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("uncertain", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("model_version", sa.String(length=128), nullable=False),
        sa.Column("detector_version", sa.String(length=128), nullable=False),
        sa.Column("alignment_spec", sa.String(length=64), nullable=False),
        sa.Column("face_px", sa.Float(), nullable=False),
        sa.Column("det_score", sa.Float(), nullable=False),
        sa.Column("bbox_json", sa.JSON(), nullable=False),
        sa.Column("sighting_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("evidence_replacements", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("review_status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("reviewed_by", sa.Integer(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_reason", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["person_id"], ["persons.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["camera_id"], ["cameras.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["location_id"], ["locations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["processing_session_id"], ["processing_sessions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["media_id"], ["media_objects.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["reviewed_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_detections_person_id", "detections", ["person_id"], unique=False)
    op.create_index("ix_detections_camera_id", "detections", ["camera_id"], unique=False)
    op.create_index("ix_detections_event_time", "detections", ["event_time"], unique=False)
    op.create_index("ix_detections_review_status", "detections", ["review_status"], unique=False)
    op.create_index("ix_detections_processing_session_id", "detections", ["processing_session_id"], unique=False)
    op.create_index("ix_detections_dedup", "detections", ["camera_id", "person_id", "last_seen_at"], unique=False)

    op.create_table(
        "detection_reviews",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("detection_id", sa.Integer(), nullable=False),
        sa.Column("reviewer_id", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("previous_status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["detection_id"], ["detections.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reviewer_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_detection_reviews_detection_id", "detection_reviews", ["detection_id"], unique=False)
    op.create_index("ix_detection_reviews_reviewer_id", "detection_reviews", ["reviewer_id"], unique=False)

    op.create_table(
        "system_settings",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value_json", sa.JSON(), nullable=False),
        sa.Column("updated_by", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("key"),
    )


def downgrade() -> None:
    op.drop_table("system_settings")

    op.drop_index("ix_detection_reviews_reviewer_id", table_name="detection_reviews")
    op.drop_index("ix_detection_reviews_detection_id", table_name="detection_reviews")
    op.drop_table("detection_reviews")

    op.drop_index("ix_detections_dedup", table_name="detections")
    op.drop_index("ix_detections_processing_session_id", table_name="detections")
    op.drop_index("ix_detections_review_status", table_name="detections")
    op.drop_index("ix_detections_event_time", table_name="detections")
    op.drop_index("ix_detections_camera_id", table_name="detections")
    op.drop_index("ix_detections_person_id", table_name="detections")
    op.drop_table("detections")

    with op.batch_alter_table("processing_sessions") as batch_op:
        batch_op.drop_column("analysis_last_error")
        batch_op.drop_column("analysis_state")
        batch_op.drop_column("engine_errors")
        batch_op.drop_column("candidates_created")
        batch_op.drop_column("no_match_count")
        batch_op.drop_column("faces_skipped_cap")
        batch_op.drop_column("faces_low_quality")
        batch_op.drop_column("faces_evaluated")
        batch_op.drop_column("faces_detected")
        batch_op.drop_column("frames_skipped_busy")
        batch_op.drop_column("frames_analyzed")
        batch_op.drop_column("analysis_enabled")
