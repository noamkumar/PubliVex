"""Redact free-text reasons and export notes in erasure_records and report_exports.

Revision ID: 0009_phase9_tombstone_redaction
Revises: 0008_phase9_ops_maps_reports
Create Date: 2026-12-02 21:35:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = "0009_phase9_tombstone_redaction"
down_revision = "0008_phase9_ops_maps_reports"
branch_labels = None
depends_on = None

SQLITE_NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def _ensure_tombstone_indexes() -> None:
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
        text(
            "CREATE INDEX IF NOT EXISTS ix_report_exports_user_id "
            "ON report_exports (user_id)"
        )
    )
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_report_exports_created_at "
            "ON report_exports (created_at)"
        )
    )


def upgrade() -> None:
    conn = op.get_bind()

    with op.batch_alter_table("erasure_records", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_erasure_records_reason_min_len", type_="check")
    conn.execute(text("UPDATE erasure_records SET reason = 'redacted'"))
    with op.batch_alter_table("erasure_records", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint("ck_erasure_records_reason_redacted", "reason = 'redacted'")

    with op.batch_alter_table("report_exports", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_report_exports_note_len", type_="check")
    conn.execute(text("UPDATE report_exports SET note = 'redacted' WHERE note IS NOT NULL"))
    with op.batch_alter_table("report_exports", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint(
            "ck_report_exports_note_redacted",
            "note IS NULL OR note = 'redacted'",
        )

    _ensure_tombstone_indexes()


def downgrade() -> None:
    conn = op.get_bind()
    with op.batch_alter_table("report_exports", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_report_exports_note_redacted", type_="check")
        batch_op.create_check_constraint("ck_report_exports_note_len", "note IS NULL OR length(note) <= 100")

    with op.batch_alter_table("erasure_records", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_erasure_records_reason_redacted", type_="check")
    conn.execute(
        text(
            "UPDATE erasure_records SET reason = 'redacted in migration' "
            "WHERE length(trim(reason)) < 10"
        )
    )
    with op.batch_alter_table("erasure_records", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint("ck_erasure_records_reason_min_len", "length(trim(reason)) >= 10")

    _ensure_tombstone_indexes()
