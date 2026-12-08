"""Update Pass U1 Part 5: video metadata fields on media_objects, upload_media_id on processing_sessions, detection_samples table.

Revision ID: 0011_phase10u1_video_processing
Revises: 0010_phase10a_security_hardening
Create Date: 2026-12-03 18:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = "0011_phase10u1_video_processing"
down_revision = "0010_phase10a_security_hardening"
branch_labels = None
depends_on = None

SQLITE_NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def _ensure_preserved_indexes() -> None:
    op.execute(
        text("CREATE UNIQUE INDEX IF NOT EXISTS ix_media_objects_storage_key ON media_objects (storage_key)")
    )
    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_processing_sessions_one_active_per_camera "
            "ON processing_sessions (camera_id) "
            "WHERE status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
        )
    )


def upgrade() -> None:
    with op.batch_alter_table("media_objects", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.add_column(sa.Column("title", sa.String(length=200), nullable=True))
        batch_op.add_column(sa.Column("recording_started_at", sa.String(length=40), nullable=True))
        batch_op.add_column(
            sa.Column(
                "recording_time_unknown",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )
        batch_op.add_column(sa.Column("metadata_json", sa.JSON(), nullable=True))

    with op.batch_alter_table("processing_sessions", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.add_column(sa.Column("upload_media_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_processing_sessions_upload_media_id_media_objects",
            "media_objects",
            ["upload_media_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index("ix_processing_sessions_upload_media_id", ["upload_media_id"])

    _ensure_preserved_indexes()

    op.create_table(
        "detection_samples",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "processing_session_id",
            sa.String(length=36),
            sa.ForeignKey("processing_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "camera_id",
            sa.Integer(),
            sa.ForeignKey("cameras.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "person_id",
            sa.Integer(),
            sa.ForeignKey("persons.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "detection_id",
            sa.Integer(),
            sa.ForeignKey("detections.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("video_time_ms", sa.Float(), nullable=False),
        sa.Column("frame_index", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("ambiguous", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("uncertain", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("bbox_x1", sa.Float(), nullable=False),
        sa.Column("bbox_y1", sa.Float(), nullable=False),
        sa.Column("bbox_x2", sa.Float(), nullable=False),
        sa.Column("bbox_y2", sa.Float(), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.CheckConstraint(
            "kind IN ('candidate', 'uncertain', 'no_match', 'low_quality')",
            name="ck_detection_samples_kind",
        ),
        sa.CheckConstraint("video_time_ms >= 0.0", name="ck_detection_samples_video_time_nonneg"),
        sa.CheckConstraint("frame_index >= 0", name="ck_detection_samples_frame_index_nonneg"),
    )
    op.create_index(
        "ix_detection_samples_session_time",
        "detection_samples",
        ["processing_session_id", "video_time_ms", "id"],
    )
    op.create_index("ix_detection_samples_camera_id", "detection_samples", ["camera_id"])
    op.create_index("ix_detection_samples_person_id", "detection_samples", ["person_id"])
    op.create_index("ix_detection_samples_detection_id", "detection_samples", ["detection_id"])


def downgrade() -> None:
    op.drop_index("ix_detection_samples_detection_id", table_name="detection_samples")
    op.drop_index("ix_detection_samples_person_id", table_name="detection_samples")
    op.drop_index("ix_detection_samples_camera_id", table_name="detection_samples")
    op.drop_index("ix_detection_samples_session_time", table_name="detection_samples")
    op.drop_table("detection_samples")

    with op.batch_alter_table("processing_sessions", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_index("ix_processing_sessions_upload_media_id")
        batch_op.drop_constraint("fk_processing_sessions_upload_media_id_media_objects", type_="foreignkey")
        batch_op.drop_column("upload_media_id")

    with op.batch_alter_table("media_objects", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_column("metadata_json")
        batch_op.drop_column("recording_time_unknown")
        batch_op.drop_column("recording_started_at")
        batch_op.drop_column("title")

    _ensure_preserved_indexes()
