"""Phase 5 video ingestion schema: video_sources per-camera defaults & processing_sessions.

Note: Downgrading this revision removes Phase 5 processing_sessions history and per-camera
sample_fps / max_frame_side ingestion settings.

Revision ID: 0004_phase5_ingestion
Revises: 0003_phase4_biometrics
Create Date: 2026-11-30 08:25:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0004_phase5_ingestion"
down_revision = "0003_phase4_biometrics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("video_sources") as batch_op:
        batch_op.add_column(sa.Column("sample_fps", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("max_frame_side", sa.Integer(), nullable=True))

    op.create_table(
        "processing_sessions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("camera_id", sa.Integer(), nullable=False),
        sa.Column("source_type", sa.String(length=16), nullable=False),
        sa.Column("source_mode", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("sample_fps", sa.Float(), nullable=False),
        sa.Column("max_frame_side", sa.Integer(), nullable=False),
        sa.Column("playback_speed", sa.Float(), nullable=True),
        sa.Column("recording_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("recording_time_unknown", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("frames_decoded", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("frames_sampled", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("frames_dropped", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("timestamp_anomalies", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reconnect_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_reason", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.String(length=500), nullable=True),
        sa.Column("started_by", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["camera_id"], ["cameras.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["started_by"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_processing_sessions_camera_id", "processing_sessions", ["camera_id"], unique=False)
    op.create_index("ix_processing_sessions_status", "processing_sessions", ["status"], unique=False)
    op.create_index(
        "ix_processing_sessions_camera_status",
        "processing_sessions",
        ["camera_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_processing_sessions_started_at",
        "processing_sessions",
        ["started_at"],
        unique=False,
    )
    op.create_index(
        "ix_processing_sessions_started_by",
        "processing_sessions",
        ["started_by"],
        unique=False,
    )
    op.create_index(
        "uq_processing_sessions_one_active_per_camera",
        "processing_sessions",
        ["camera_id"],
        unique=True,
        sqlite_where=sa.text("status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"),
        postgresql_where=sa.text(
            "status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
        ),
    )


def downgrade() -> None:
    op.drop_index("uq_processing_sessions_one_active_per_camera", table_name="processing_sessions")
    op.drop_index("ix_processing_sessions_started_by", table_name="processing_sessions")
    op.drop_index("ix_processing_sessions_started_at", table_name="processing_sessions")
    op.drop_index("ix_processing_sessions_camera_status", table_name="processing_sessions")
    op.drop_index("ix_processing_sessions_status", table_name="processing_sessions")
    op.drop_index("ix_processing_sessions_camera_id", table_name="processing_sessions")
    op.drop_table("processing_sessions")

    with op.batch_alter_table("video_sources") as batch_op:
        batch_op.drop_column("max_frame_side")
        batch_op.drop_column("sample_fps")
