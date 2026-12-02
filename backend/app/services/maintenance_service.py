from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config

from app.config import BACKEND_DIR, Settings, get_settings
from app.database import backend as db_backend
from app.database.base import format_utc_iso_micros

logger = logging.getLogger(__name__)

ACTIVE_PROC_STATUSES = ("starting", "running", "reconnecting", "waiting_for_source", "stopping")
ACTIVE_STREAM_STATUSES = ("connecting", "connected", "reconnecting")

MaintenanceBlockedError = db_backend.SqliteMaintenanceBlockedError
resolve_sqlite_db_path = db_backend.resolve_sqlite_path
create_premigration_backup = db_backend.pre_migration_backup


def db_upgrade(
    *,
    settings: Settings | None = None,
    database_url: str | None = None,
    backup_dir: Path | None = None,
    revision: str = "head",
    vacuum: bool | None = None,
    allow_active: bool = False,
) -> dict[str, Any]:
    """Safely snapshot DB, run Alembic upgrade, verify integrity, and compact storage."""
    cfg = settings or get_settings()
    target_url = database_url or cfg.DATABASE_URL
    db_path = db_backend.resolve_sqlite_path(target_url)
    effective_backup_dir = (backup_dir or cfg.backup_dir_path).resolve()

    db_backend.check_upgrade_preconditions(
        db_path,
        allow_active=allow_active,
        active_proc_statuses=ACTIVE_PROC_STATUSES,
        active_stream_statuses=ACTIVE_STREAM_STATUSES,
    )

    premig_backup_path: Path | None = None
    if db_path.is_file():
        premig_backup_path = db_backend.pre_migration_backup(db_path, effective_backup_dir)

    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "app" / "database" / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", target_url)

    prev_env = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = target_url
    try:
        command.upgrade(alembic_cfg, revision)
    finally:
        if prev_env is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_env

    checks = db_backend.check_snapshot_integrity(db_path)
    if not checks["integrity_ok"] or not checks["foreign_key_ok"]:
        raise RuntimeError(f"Post-upgrade database checks failed: {checks}")

    should_compact = cfg.DB_VACUUM_ON_UPGRADE if vacuum is None else bool(vacuum)
    size_before = db_path.stat().st_size if db_path.is_file() else 0
    compacted = False
    if should_compact and db_path.is_file():
        run_sqlite_maintenance(
            database_url=target_url,
            settings=cfg,
            vacuum=True,
            analyze=True,
            allow_active=True,
        )
        compacted = True
    size_after = db_path.stat().st_size if db_path.is_file() else 0

    return {
        "database_path": str(db_path),
        "premigration_backup": str(premig_backup_path) if premig_backup_path else None,
        "revision": revision,
        "integrity_ok": checks["integrity_ok"],
        "foreign_key_ok": checks["foreign_key_ok"],
        "vacuumed": compacted,
        "size_before_bytes": size_before,
        "size_after_bytes": size_after,
        "timestamp": format_utc_iso_micros(datetime.now(timezone.utc)),
    }


def run_sqlite_maintenance(
    *,
    database_url: str | None = None,
    settings: Settings | None = None,
    vacuum: bool = True,
    analyze: bool = True,
    allow_active: bool = False,
) -> dict[str, Any]:
    """Run checkpoint, optional compaction, and statistics refresh via database backend."""
    cfg = settings or get_settings()
    target_url = database_url or cfg.DATABASE_URL
    db_path = db_backend.resolve_sqlite_path(target_url)
    if not db_path.is_file():
        raise FileNotFoundError(f"Database file not found: {db_path}")

    db_backend.check_maintenance_preconditions(
        db_path,
        compact=vacuum,
        allow_active=allow_active,
        active_proc_statuses=ACTIVE_PROC_STATUSES,
        active_stream_statuses=ACTIVE_STREAM_STATUSES,
    )
    return db_backend.run_compaction_maintenance(
        db_path,
        busy_timeout_ms=int(cfg.SQLITE_BUSY_TIMEOUT_MS),
        compact=vacuum,
        analyze=analyze,
    )
