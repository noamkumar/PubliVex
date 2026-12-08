"""Update Pass U3: camera archive/erasure columns and complete removal of floor plans.

Revision ID: 0014_phase10u3_camera_delete_drop_floorplans
Revises: 0013_phase10u2_overlays_ocr_profiles
Create Date: 2026-12-05 20:00:00
"""
from __future__ import annotations

import json

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

from app.database.base import format_utc_iso_micros, utc_now

revision = "0014_phase10u3_camera_delete_drop_floorplans"
down_revision = "0013_phase10u2_overlays_ocr_profiles"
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
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_media_objects_delete_state ON media_objects (delete_state, deleted_at)"))
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_media_objects_type_state_created "
            "ON media_objects (media_type, delete_state, created_at)"
        )
    )
    op.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_cameras_camera_code ON cameras (camera_code)"))
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_cameras_is_system ON cameras (is_system)"))
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_cameras_location_id ON cameras (location_id)"))
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_cameras_deleted_at ON cameras (deleted_at)"))
    op.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_erasure_records_erasure_ref ON erasure_records (erasure_ref)"))
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_erasure_records_erased_by ON erasure_records (erased_by)"))
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_erasure_records_created_at ON erasure_records (created_at)"))


def upgrade() -> None:
    conn = op.get_bind()
    now_iso = format_utc_iso_micros(utc_now())

    # 1) Archive/soft-delete columns on cameras
    with op.batch_alter_table("cameras", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.add_column(sa.Column("original_code", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("deleted_at", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("deleted_by", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_cameras_deleted_by_users",
            "users",
            ["deleted_by"],
            ["id"],
            ondelete="SET NULL",
        )

    # 2) Extend erasure_records to record camera erasures as non-PII tombstones too
    with op.batch_alter_table("erasure_records", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.add_column(
            sa.Column("entity_type", sa.String(length=16), nullable=False, server_default=sa.text("'person'"))
        )
        batch_op.alter_column("erased_person_id", existing_type=sa.Integer(), nullable=True)
        batch_op.add_column(sa.Column("erased_camera_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("sessions_deleted", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.add_column(
            sa.Column("videos_marked", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.create_check_constraint(
            "ck_erasure_records_entity_type",
            "entity_type IN ('person', 'camera')",
        )

    # 3) Widen/drop media_type check FIRST so existing 'floor_plan' rows can transition to 'legacy_asset'
    with op.batch_alter_table("media_objects", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_media_objects_media_type", type_="check")

    # 4) Queue all floor_plan media_objects as pending_delete and convert legacy media_type before dropping tables
    fp_rows = conn.execute(
        text(
            "SELECT id, delete_state, deleted_at, purge_reason, metadata_json "
            "FROM media_objects WHERE media_type = 'floor_plan'"
        )
    ).fetchall()
    for row in fp_rows:
        m_id = int(row[0])
        cur_state = str(row[1] or "active")
        cur_deleted_at = row[2]
        cur_reason = row[3]
        raw_meta = row[4]
        meta_dict: dict = {}
        if isinstance(raw_meta, dict):
            meta_dict = dict(raw_meta)
        elif isinstance(raw_meta, str) and raw_meta.strip():
            try:
                parsed = json.loads(raw_meta)
                if isinstance(parsed, dict):
                    meta_dict = parsed
            except ValueError:
                meta_dict = {}
        meta_dict["legacy_subdir"] = "floor_plans"
        next_state = "purged" if cur_state == "purged" else "pending"
        next_reason = cur_reason if cur_state == "purged" else "feature_removed"
        conn.execute(
            text(
                "UPDATE media_objects "
                "SET delete_state = :st, is_active = 0, deleted_at = :dt, "
                "    purge_reason = :pr, media_type = 'legacy_asset', metadata_json = :mj "
                "WHERE id = :id"
            ),
            {
                "st": next_state,
                "dt": cur_deleted_at or now_iso,
                "pr": next_reason,
                "mj": json.dumps(meta_dict),
                "id": m_id,
            },
        )

    # 4) Drop camera_placements and floor_plans (FK-safe order; idempotent if pre-cleaned on restore)
    op.execute(text("DROP INDEX IF EXISTS ix_camera_placements_floor_plan_id"))
    op.execute(text("DROP TABLE IF EXISTS camera_placements"))
    op.execute(text("DROP INDEX IF EXISTS uq_floor_plans_one_active_per_location"))
    op.execute(text("DROP INDEX IF EXISTS ix_floor_plans_facility_sort"))
    op.execute(text("DROP INDEX IF EXISTS ix_floor_plans_location_id"))
    op.execute(text("DROP INDEX IF EXISTS ix_floor_plans_facility_id"))
    op.execute(text("DROP TABLE IF EXISTS floor_plans"))

    # 5) Restore media_objects CHECK constraint without 'floor_plan' and allowing 'legacy_asset'
    with op.batch_alter_table("media_objects", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint(
            "ck_media_objects_media_type",
            "media_type IN ('video', 'reference_face', 'person_reference', 'detection_evidence', 'detected_face_crop', 'report', 'legacy_asset')",
        )

    _ensure_common_preserved_indexes()


def downgrade() -> None:
    conn = op.get_bind()

    # 5) Drop current check, convert legacy_asset rows back to 'floor_plan', and restore 0013 check
    with op.batch_alter_table("media_objects", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_media_objects_media_type", type_="check")
    conn.execute(text("UPDATE media_objects SET media_type = 'floor_plan' WHERE media_type = 'legacy_asset'"))
    with op.batch_alter_table("media_objects", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.create_check_constraint(
            "ck_media_objects_media_type",
            "media_type IN ('video', 'reference_face', 'person_reference', 'detection_evidence', 'detected_face_crop', 'report', 'floor_plan')",
        )

    # 4) Recreate empty floor_plans and camera_placements tables + indexes
    op.create_table(
        "floor_plans",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("facility_id", sa.Integer(), nullable=False),
        sa.Column("location_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("media_id", sa.Integer(), nullable=False),
        sa.Column("width_px", sa.Integer(), nullable=False),
        sa.Column("height_px", sa.Integer(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.Column("updated_at", sa.String(length=32), nullable=False),
        sa.CheckConstraint("width_px > 0", name="ck_floor_plans_width_pos"),
        sa.CheckConstraint("height_px > 0", name="ck_floor_plans_height_pos"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["facility_id"], ["facilities.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["location_id"], ["locations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["media_id"], ["media_objects.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_floor_plans_facility_id", "floor_plans", ["facility_id"], unique=False)
    op.create_index("ix_floor_plans_location_id", "floor_plans", ["location_id"], unique=False)
    op.create_index("ix_floor_plans_facility_sort", "floor_plans", ["facility_id", "sort_order", "id"], unique=False)
    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_floor_plans_one_active_per_location "
            "ON floor_plans (location_id) WHERE is_active = 1"
        )
    )

    op.create_table(
        "camera_placements",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("camera_id", sa.Integer(), nullable=False),
        sa.Column("floor_plan_id", sa.Integer(), nullable=False),
        sa.Column("x_norm", sa.Float(), nullable=False),
        sa.Column("y_norm", sa.Float(), nullable=False),
        sa.Column("note", sa.String(length=100), nullable=True),
        sa.Column("placed_by", sa.Integer(), nullable=False),
        sa.Column("placed_at", sa.String(length=32), nullable=False),
        sa.CheckConstraint("x_norm >= 0.0 AND x_norm <= 1.0", name="ck_camera_placements_x_norm"),
        sa.CheckConstraint("y_norm >= 0.0 AND y_norm <= 1.0", name="ck_camera_placements_y_norm"),
        sa.CheckConstraint("note IS NULL OR length(note) <= 100", name="ck_camera_placements_note_len"),
        sa.ForeignKeyConstraint(["camera_id"], ["cameras.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["floor_plan_id"], ["floor_plans.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["placed_by"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("camera_id"),
    )
    op.create_index("ix_camera_placements_floor_plan_id", "camera_placements", ["floor_plan_id"], unique=False)

    # 2) Revert erasure_records camera extensions
    conn.execute(text("DELETE FROM erasure_records WHERE entity_type = 'camera' OR erased_person_id IS NULL"))
    with op.batch_alter_table("erasure_records", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_erasure_records_entity_type", type_="check")
        batch_op.drop_column("videos_marked")
        batch_op.drop_column("sessions_deleted")
        batch_op.drop_column("erased_camera_id")
        batch_op.alter_column("erased_person_id", existing_type=sa.Integer(), nullable=False)
        batch_op.drop_column("entity_type")

    # 1) Revert cameras archive columns
    op.execute(text("DROP INDEX IF EXISTS ix_cameras_deleted_at"))
    with op.batch_alter_table("cameras", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("fk_cameras_deleted_by_users", type_="foreignkey")
        batch_op.drop_column("deleted_by")
        batch_op.drop_column("deleted_at")
        batch_op.drop_column("original_code")

    op.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_cameras_camera_code ON cameras (camera_code)"))
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_cameras_is_system ON cameras (is_system)"))
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_cameras_location_id ON cameras (location_id)"))
    op.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_erasure_records_erasure_ref ON erasure_records (erasure_ref)"))
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_erasure_records_erased_by ON erasure_records (erased_by)"))
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_erasure_records_created_at ON erasure_records (created_at)"))
    op.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_persons_case_ref_lower ON persons (lower(case_ref))"))
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_detections_sort_time_id "
            "ON detections (coalesce(event_time, ingested_at), id)"
        )
    )
    op.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_media_objects_storage_key ON media_objects (storage_key)"))
    op.execute(text("CREATE INDEX IF NOT EXISTS ix_media_objects_delete_state ON media_objects (delete_state, deleted_at)"))
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_media_objects_type_state_created "
            "ON media_objects (media_type, delete_state, created_at)"
        )
    )
