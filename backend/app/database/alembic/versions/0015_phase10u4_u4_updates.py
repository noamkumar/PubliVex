"""Update Pass U4: detection list/summary indexes and demo review_policy normalization.

Revision ID: 0015_phase10u4_u4_updates
Revises: 0014_phase10u3_camera_delete_drop_floorplans
Create Date: 2026-12-06 13:45:00
"""
from __future__ import annotations

import json
import os
from typing import Any

from alembic import op
from sqlalchemy import text

from app.config import Settings
from app.database.base import format_utc_iso_micros, utc_now

revision = "0015_phase10u4_u4_updates"
down_revision = "0014_phase10u3_camera_delete_drop_floorplans"
branch_labels = None
depends_on = None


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


def _is_operational_env() -> bool:
    raw = os.getenv("DEPLOYMENT_MODE")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() == "operational"
    try:
        return Settings().is_operational
    except Exception:
        return False


def _extract_policy_str(raw: Any) -> str | None:
    parsed = raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.startswith("{") or stripped.startswith('"'):
            try:
                parsed = json.loads(stripped)
            except Exception:
                parsed = stripped
    if isinstance(parsed, str):
        val = parsed.strip().lower()
        return val if val in {"off", "required", "optional"} else None
    if isinstance(parsed, dict):
        for k in ("policy", "value", "review_policy"):
            v = parsed.get(k)
            if isinstance(v, str) and v.strip().lower() in {"off", "required", "optional"}:
                return v.strip().lower()
    return None


def upgrade() -> None:
    conn = op.get_bind()

    # 1) High-volume covering/ordering indexes for Detection History and Dashboard summary
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_detections_created_id "
            "ON detections (created_at, id)"
        )
    )
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_detections_event_created_id "
            "ON detections (event_time, created_at, id)"
        )
    )
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_alerts_created_id "
            "ON alerts (created_at, id)"
        )
    )

    # 2) One-time demo data normalization: stored 'optional' review_policy -> 'off'
    if not _is_operational_env():
        row = conn.execute(
            text("SELECT value_json FROM system_settings WHERE key = 'review_policy'")
        ).fetchone()
        if row is not None and _extract_policy_str(row[0]) == "optional":
            now_iso = format_utc_iso_micros(utc_now())
            new_payload = json.dumps({"policy": "off", "value": "off"})
            conn.execute(
                text(
                    "UPDATE system_settings "
                    "SET value_json = :val, updated_by = NULL, updated_at = :now "
                    "WHERE key = 'review_policy'"
                ),
                {"val": new_payload, "now": now_iso},
            )
            conn.execute(
                text(
                    "INSERT INTO audit_logs "
                    "(user_id, action, entity_type, entity_id, event_time, details) "
                    "VALUES (NULL, :action, :etype, :eid, :now, :details)"
                ),
                {
                    "action": "review_policy_migrated",
                    "etype": "system_settings",
                    "eid": "review_policy",
                    "now": now_iso,
                    "details": json.dumps({"old": "optional", "new": "off", "converted_count": 1}),
                },
            )

    _ensure_common_preserved_indexes()


def downgrade() -> None:
    op.execute(text("DROP INDEX IF EXISTS ix_alerts_created_id"))
    op.execute(text("DROP INDEX IF EXISTS ix_detections_event_created_id"))
    op.execute(text("DROP INDEX IF EXISTS ix_detections_created_id"))
    _ensure_common_preserved_indexes()
