"""Phase 7 tracking and multi-camera timeline schema.

Note: Downgrading removes tracks, track_events, detections.track_conflict,
cameras clock_offset_seconds/clock_note, and Phase 7 tracking/coverage telemetry columns.

Revision ID: 0006_phase7_tracking_timeline
Revises: 0005_phase6_matching
Create Date: 2026-12-01 16:30:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0006_phase7_tracking_timeline"
down_revision = "0005_phase6_matching"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("cameras") as batch_op:
        batch_op.add_column(sa.Column("clock_offset_seconds", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("clock_note", sa.String(length=255), nullable=True))

    with op.batch_alter_table("processing_sessions") as batch_op:
        batch_op.add_column(
            sa.Column("frames_dropped_before_analysis", sa.BigInteger(), nullable=False, server_default="0")
        )
        batch_op.add_column(sa.Column("tracks_created", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("tracks_with_events", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("tracker_resets", sa.Integer(), nullable=False, server_default="0"))

    with op.batch_alter_table("detections") as batch_op:
        batch_op.add_column(sa.Column("track_conflict", sa.Boolean(), nullable=False, server_default=sa.false()))

    op.create_index("ix_detections_person_event_time", "detections", ["person_id", "event_time"], unique=False)

    op.create_table(
        "tracks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("processing_session_id", sa.String(length=36), nullable=False),
        sa.Column("camera_id", sa.Integer(), nullable=False),
        sa.Column("local_track_id", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("first_pts_ms", sa.Float(), nullable=True),
        sa.Column("last_pts_ms", sa.Float(), nullable=True),
        sa.Column("frame_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("had_candidate", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["camera_id"], ["cameras.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["processing_session_id"], ["processing_sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "processing_session_id",
            "camera_id",
            "local_track_id",
            name="uq_tracks_session_camera_local",
        ),
    )
    op.create_index("ix_tracks_processing_session_id", "tracks", ["processing_session_id"], unique=False)
    op.create_index("ix_tracks_camera_id", "tracks", ["camera_id"], unique=False)
    op.create_index("ix_tracks_session_camera", "tracks", ["processing_session_id", "camera_id"], unique=False)

    op.create_table(
        "track_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("track_id", sa.Integer(), nullable=False),
        sa.Column("detection_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["detection_id"], ["detections.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("track_id", "detection_id", name="uq_track_events_track_detection"),
    )
    op.create_index("ix_track_events_track_id", "track_events", ["track_id"], unique=False)
    op.create_index("ix_track_events_detection_id", "track_events", ["detection_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_track_events_detection_id", table_name="track_events")
    op.drop_index("ix_track_events_track_id", table_name="track_events")
    op.drop_table("track_events")

    op.drop_index("ix_tracks_session_camera", table_name="tracks")
    op.drop_index("ix_tracks_camera_id", table_name="tracks")
    op.drop_index("ix_tracks_processing_session_id", table_name="tracks")
    op.drop_table("tracks")

    op.drop_index("ix_detections_person_event_time", table_name="detections")
    with op.batch_alter_table("detections") as batch_op:
        batch_op.drop_column("track_conflict")

    with op.batch_alter_table("processing_sessions") as batch_op:
        batch_op.drop_column("tracker_resets")
        batch_op.drop_column("tracks_with_events")
        batch_op.drop_column("tracks_created")
        batch_op.drop_column("frames_dropped_before_analysis")

    with op.batch_alter_table("cameras") as batch_op:
        batch_op.drop_column("clock_note")
        batch_op.drop_column("clock_offset_seconds")
