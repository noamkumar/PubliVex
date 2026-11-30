"""Phase 3 mobile streaming schema: camera_assignments, stream_sessions.

Revision ID: 0002_phase3_mobile_streaming
Revises: 0001_phase2_initial
Create Date: 2026-11-29 15:05:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002_phase3_mobile_streaming"
down_revision = "0001_phase2_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "camera_assignments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("camera_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("assigned_by", sa.Integer(), nullable=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["camera_id"], ["cameras.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["assigned_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("camera_id", "user_id", name="uq_camera_assignments_camera_user"),
    )
    op.create_index("ix_camera_assignments_camera_id", "camera_assignments", ["camera_id"], unique=False)
    op.create_index("ix_camera_assignments_user_id", "camera_assignments", ["user_id"], unique=False)

    op.create_table(
        "stream_sessions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("camera_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_reason", sa.String(length=64), nullable=True),
        sa.Column("last_frame_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("frames_received", sa.BigInteger(), nullable=False),
        sa.Column("reconnect_count", sa.Integer(), nullable=False),
        sa.Column("facing_mode", sa.String(length=16), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("user_agent", sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(["camera_id"], ["cameras.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_stream_sessions_camera_id", "stream_sessions", ["camera_id"], unique=False)
    op.create_index("ix_stream_sessions_user_id", "stream_sessions", ["user_id"], unique=False)
    op.create_index("ix_stream_sessions_status", "stream_sessions", ["status"], unique=False)
    op.create_index("ix_stream_sessions_camera_status", "stream_sessions", ["camera_id", "status"], unique=False)
    op.create_index("ix_stream_sessions_started_at", "stream_sessions", ["started_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_stream_sessions_started_at", table_name="stream_sessions")
    op.drop_index("ix_stream_sessions_camera_status", table_name="stream_sessions")
    op.drop_index("ix_stream_sessions_status", table_name="stream_sessions")
    op.drop_index("ix_stream_sessions_user_id", table_name="stream_sessions")
    op.drop_index("ix_stream_sessions_camera_id", table_name="stream_sessions")
    op.drop_table("stream_sessions")

    op.drop_index("ix_camera_assignments_user_id", table_name="camera_assignments")
    op.drop_index("ix_camera_assignments_camera_id", table_name="camera_assignments")
    op.drop_table("camera_assignments")
