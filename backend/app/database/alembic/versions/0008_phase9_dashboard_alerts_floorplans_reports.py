"""Phase 9 live dashboard, alerts, floor plans, camera placements, and report exports schema.

Revision ID: 0008_phase9_ops_maps_reports
Revises: 0007_phase8_storage_retention
Create Date: 2026-12-02 15:50:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = "0008_phase9_ops_maps_reports"
down_revision = "0007_phase8_storage_retention"
branch_labels = None
depends_on = None

SQLITE_NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def upgrade() -> None:
    conn = op.get_bind()

    # 1) Allow 'floor_plan' media_type in media_objects
    with op.batch_alter_table("media_objects", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_media_objects_media_type", type_="check")
        batch_op.create_check_constraint(
            "ck_media_objects_media_type",
            "media_type IN ('video', 'reference_face', 'person_reference', 'detection_evidence', 'detected_face_crop', 'report', 'floor_plan')",
        )

    # 2) floor_plans & camera_placements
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
    op.create_index(
        "ix_floor_plans_facility_sort",
        "floor_plans",
        ["facility_id", "sort_order", "id"],
        unique=False,
    )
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

    # 3) Extend alerts table cleanly (nullable detection_id for camera_offline + lifecycle/dedup fields)
    conn.execute(text("UPDATE alerts SET status = 'resolved' WHERE status = 'dismissed'"))
    inspector = sa.inspect(conn)
    alert_fks = inspector.get_foreign_keys("alerts")
    with op.batch_alter_table("alerts", naming_convention=SQLITE_NAMING) as batch_op:
        for fk in alert_fks:
            if fk.get("referred_table") == "detections" and fk.get("constrained_columns") == ["detection_id"]:
                fk_name = fk.get("name") or "fk_alerts_detection_id_detections"
                batch_op.drop_constraint(fk_name, type_="foreignkey")
        batch_op.alter_column("detection_id", existing_type=sa.Integer(), nullable=True)
        batch_op.create_foreign_key(
            "fk_alerts_detection_id_detections",
            "detections",
            ["detection_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.drop_constraint("ck_alerts_status", type_="check")
        batch_op.add_column(
            sa.Column("alert_type", sa.String(length=24), nullable=False, server_default="potential_match")
        )
        batch_op.add_column(
            sa.Column("priority", sa.String(length=16), nullable=False, server_default="normal")
        )
        batch_op.add_column(sa.Column("dedup_key", sa.String(length=120), nullable=True))
        batch_op.add_column(
            sa.Column("occurrence_count", sa.Integer(), nullable=False, server_default="1")
        )
        batch_op.add_column(sa.Column("last_occurrence_at", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("payload_json", sa.JSON(), nullable=False, server_default="{}"))
        batch_op.add_column(sa.Column("resolved_by", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("resolved_at", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("resolution", sa.String(length=24), nullable=True))
        batch_op.create_foreign_key(
            "fk_alerts_resolved_by_users",
            "users",
            ["resolved_by"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_check_constraint(
            "ck_alerts_alert_type",
            "alert_type IN ('potential_match', 'camera_offline')",
        )
        batch_op.create_check_constraint(
            "ck_alerts_priority",
            "priority IN ('normal', 'elevated')",
        )
        batch_op.create_check_constraint(
            "ck_alerts_status",
            "status IN ('open', 'acknowledged', 'resolved')",
        )
        batch_op.create_check_constraint(
            "ck_alerts_occurrence_pos",
            "occurrence_count >= 1",
        )
        batch_op.create_check_constraint(
            "ck_alerts_resolution",
            "resolution IS NULL OR resolution IN ('reviewed_verified', 'reviewed_rejected', 'recovered', 'dismissed')",
        )

    op.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_alerts_one_potential_match_per_detection "
            "ON alerts (detection_id) WHERE alert_type = 'potential_match' AND detection_id IS NOT NULL"
        )
    )
    op.create_index("ix_alerts_dedup_status", "alerts", ["dedup_key", "status"], unique=False)
    op.create_index(
        "ix_alerts_cam_type_status",
        "alerts",
        ["camera_id", "alert_type", "status"],
        unique=False,
    )

    # 4) report_exports audit/log table (no PII, no file saved)
    op.create_table(
        "report_exports",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("report_type", sa.String(length=24), nullable=False),
        sa.Column("format", sa.String(length=8), nullable=False),
        sa.Column("filter_keys", sa.JSON(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("include_photos", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("include_names", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reason_category", sa.String(length=32), nullable=False),
        sa.Column("note", sa.String(length=100), nullable=True),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.CheckConstraint(
            "report_type IN ('person', 'camera', 'date', 'first_last')",
            name="ck_report_exports_report_type",
        ),
        sa.CheckConstraint("format IN ('csv', 'pdf')", name="ck_report_exports_format"),
        sa.CheckConstraint("row_count >= 0", name="ck_report_exports_row_count_nonneg"),
        sa.CheckConstraint(
            "reason_category IN ('case_investigation', 'supervisor_request', 'audit', 'other')",
            name="ck_report_exports_reason_category",
        ),
        sa.CheckConstraint("note IS NULL OR length(note) <= 100", name="ck_report_exports_note_len"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_report_exports_user_id", "report_exports", ["user_id"], unique=False)
    op.create_index("ix_report_exports_created_at", "report_exports", ["created_at"], unique=False)

    # 5) Track alerts_deleted on erasure_records tombstones
    with op.batch_alter_table("erasure_records", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.add_column(sa.Column("alerts_deleted", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    conn = op.get_bind()

    with op.batch_alter_table("erasure_records", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_column("alerts_deleted")

    op.drop_index("ix_report_exports_created_at", table_name="report_exports")
    op.drop_index("ix_report_exports_user_id", table_name="report_exports")
    op.drop_table("report_exports")

    op.drop_index("ix_alerts_cam_type_status", table_name="alerts")
    op.drop_index("ix_alerts_dedup_status", table_name="alerts")
    op.execute(text("DROP INDEX IF EXISTS uq_alerts_one_potential_match_per_detection"))

    # Pre-Phase-9 alerts schema requires detection_id NOT NULL
    conn.execute(text("DELETE FROM alerts WHERE detection_id IS NULL"))
    inspector = sa.inspect(conn)
    alert_fks = inspector.get_foreign_keys("alerts")
    with op.batch_alter_table("alerts", naming_convention=SQLITE_NAMING) as batch_op:
        for fk in alert_fks:
            if fk.get("referred_table") == "users" and fk.get("constrained_columns") == ["resolved_by"]:
                fk_name = fk.get("name") or "fk_alerts_resolved_by_users"
                batch_op.drop_constraint(fk_name, type_="foreignkey")
            if fk.get("referred_table") == "detections" and fk.get("constrained_columns") == ["detection_id"]:
                fk_name = fk.get("name") or "fk_alerts_detection_id_detections"
                batch_op.drop_constraint(fk_name, type_="foreignkey")
        batch_op.drop_constraint("ck_alerts_resolution", type_="check")
        batch_op.drop_constraint("ck_alerts_occurrence_pos", type_="check")
        batch_op.drop_constraint("ck_alerts_status", type_="check")
        batch_op.drop_constraint("ck_alerts_priority", type_="check")
        batch_op.drop_constraint("ck_alerts_alert_type", type_="check")
        batch_op.drop_column("resolution")
        batch_op.drop_column("resolved_at")
        batch_op.drop_column("resolved_by")
        batch_op.drop_column("payload_json")
        batch_op.drop_column("last_occurrence_at")
        batch_op.drop_column("occurrence_count")
        batch_op.drop_column("dedup_key")
        batch_op.drop_column("priority")
        batch_op.drop_column("alert_type")
        batch_op.alter_column("detection_id", existing_type=sa.Integer(), nullable=False)
        batch_op.create_foreign_key(
            "fk_alerts_detection_id_detections",
            "detections",
            ["detection_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_check_constraint(
            "ck_alerts_status",
            "status IN ('open', 'acknowledged', 'dismissed', 'resolved')",
        )

    op.drop_index("ix_camera_placements_floor_plan_id", table_name="camera_placements")
    op.drop_table("camera_placements")

    op.execute(text("DROP INDEX IF EXISTS uq_floor_plans_one_active_per_location"))
    op.drop_index("ix_floor_plans_facility_sort", table_name="floor_plans")
    op.drop_index("ix_floor_plans_location_id", table_name="floor_plans")
    op.drop_index("ix_floor_plans_facility_id", table_name="floor_plans")
    op.drop_table("floor_plans")

    conn.execute(text("DELETE FROM media_objects WHERE media_type = 'floor_plan'"))
    with op.batch_alter_table("media_objects", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_media_objects_media_type", type_="check")
        batch_op.create_check_constraint(
            "ck_media_objects_media_type",
            "media_type IN ('video', 'reference_face', 'person_reference', 'detection_evidence', 'detected_face_crop', 'report')",
        )
