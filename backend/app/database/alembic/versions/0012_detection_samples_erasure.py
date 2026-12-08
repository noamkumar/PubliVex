"""Add samples_deleted to erasure_records tombstones.

Revision ID: 0012_detection_samples_erasure
Revises: 0011_phase10u1_video_processing
Create Date: 2026-12-05 08:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = "0012_detection_samples_erasure"
down_revision = "0011_phase10u1_video_processing"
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
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_erasure_records_erasure_ref "
            "ON erasure_records (erasure_ref)"
        )
    )
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_erasure_records_erased_by "
            "ON erasure_records (erased_by)"
        )
    )
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_erasure_records_created_at "
            "ON erasure_records (created_at)"
        )
    )
    op.execute(
        text("CREATE UNIQUE INDEX IF NOT EXISTS ix_media_objects_storage_key ON media_objects (storage_key)")
    )
    op.execute(
        text("CREATE UNIQUE INDEX IF NOT EXISTS uq_persons_case_ref_lower ON persons (lower(case_ref))")
    )
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_detections_sort_time_id "
            "ON detections (detected_at DESC, id DESC)"
        )
    )
    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_processing_sessions_one_active_per_camera "
            "ON processing_sessions (camera_id) "
            "WHERE status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
        )
    )


def upgrade() -> None:
    with op.batch_alter_table("erasure_records", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.add_column(
            sa.Column(
                "samples_deleted",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
    _ensure_preserved_indexes()


def downgrade() -> None:
    with op.batch_alter_table("erasure_records", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_column("samples_deleted")
    _ensure_preserved_indexes()
