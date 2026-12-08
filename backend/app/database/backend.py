from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, TypeVar

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, func, inspect as sa_inspect, text
from sqlalchemy.orm import Session

from app.config import BACKEND_DIR, Settings, get_settings
from app.database import sqlite_support

_T = TypeVar("_T")

SqliteMaintenanceBlockedError = sqlite_support.SqliteMaintenanceBlockedError
short_sqlite_busy_timeout = sqlite_support.short_sqlite_busy_timeout


def is_sqlite_url(database_url: str | None) -> bool:
    return sqlite_support.is_sqlite_url(database_url)


def is_file_sqlite(database_url: str | None) -> bool:
    return sqlite_support.is_sqlite_url(database_url) and not sqlite_support.is_sqlite_memory_url(database_url)


def is_sqlite_dialect(dialect: Any) -> bool:
    return sqlite_support.is_sqlite_dialect(dialect)


def is_sqlite(target: Engine | Session | str | None = None, *, settings: Settings | None = None) -> bool:
    if isinstance(target, str):
        return sqlite_support.is_sqlite_url(target)
    if isinstance(target, Session):
        return sqlite_support.is_sqlite_session(target)
    if isinstance(target, Engine):
        return sqlite_support.is_sqlite_dialect(target.dialect)
    cfg = settings or get_settings()
    return sqlite_support.is_sqlite_url(cfg.DATABASE_URL)


def connect_args_for_url(database_url: str, settings: Settings) -> dict[str, Any]:
    if sqlite_support.is_sqlite_url(database_url):
        return sqlite_support.sqlite_connect_args(settings)
    return {}


def configure_engine(engine: Engine, *, database_url: str, settings: Settings) -> None:
    if sqlite_support.is_sqlite_url(database_url):
        sqlite_support.register_sqlite_listeners(engine, settings)


@contextmanager
def begin_write(session: Session, *, auto_commit: bool = True) -> Iterator[Session]:
    """Acquire an explicit write transaction (BEGIN IMMEDIATE on SQLite, standard transaction elsewhere)."""
    if sqlite_support.is_sqlite_session(session):
        with sqlite_support.sqlite_begin_immediate(session, auto_commit=auto_commit) as tx_sess:
            yield tx_sess
        return

    try:
        yield session
        if auto_commit:
            session.commit()
    except Exception:
        session.rollback()
        raise


def write_with_retry(
    db: Session,
    fn: Callable[[Session], _T],
    *,
    max_retries: int | None = None,
    immediate: bool = True,
    stop_event: Any = None,
) -> _T:
    """Execute a short write unit with retry handling on SQLite."""
    if sqlite_support.is_sqlite_session(db):
        return sqlite_support.sqlite_write_with_retry(
            db,
            fn,
            max_retries=max_retries,
            immediate=immediate,
            stop_event=stop_event,
        )

    try:
        res = fn(db)
        db.commit()
        return res
    except Exception:
        db.rollback()
        raise


def casefold_search(column: Any, raw_query: str) -> Any:
    """Unicode case-insensitive substring predicate using backend-appropriate SQL support."""
    if sqlite_support.is_sqlite_url(get_settings().DATABASE_URL):
        return sqlite_support.sqlite_casefold_contains(column, raw_query)
    escaped = sqlite_support._escape_like(raw_query.strip().lower())
    return func.lower(column).like(f"%{escaped}%", escape="\\")


def get_backend_stats() -> dict[str, int]:
    return sqlite_support.get_sqlite_stats()


def reset_backend_stats() -> None:
    sqlite_support.reset_sqlite_stats()


def resolve_sqlite_path(database_url: str) -> Path:
    return sqlite_support.resolve_sqlite_db_path(database_url)


def online_backup(src_db: Path, dst_db: Path, *, timeout: float = 5.0) -> None:
    sqlite_support.sqlite_online_backup(src_db, dst_db, timeout=timeout)


def pre_migration_backup(db_path: Path, backup_dir: Path) -> Path:
    return sqlite_support.sqlite_pre_migration_backup(db_path, backup_dir)


def checkpoint(db_path: Path, *, busy_timeout_ms: int = 10000, analyze: bool = False) -> dict[str, Any]:
    return sqlite_support.sqlite_maintenance(
        db_path,
        busy_timeout_ms=busy_timeout_ms,
        do_vacuum=False,
        analyze=analyze,
    )


def vacuum(db_path: Path, *, busy_timeout_ms: int = 10000, analyze: bool = True) -> dict[str, Any]:
    return sqlite_support.sqlite_maintenance(
        db_path,
        busy_timeout_ms=busy_timeout_ms,
        do_vacuum=True,
        analyze=analyze,
    )


def run_compaction_maintenance(
    db_path: Path,
    *,
    busy_timeout_ms: int = 10000,
    compact: bool = True,
    analyze: bool = True,
) -> dict[str, Any]:
    return sqlite_support.sqlite_maintenance(
        db_path,
        busy_timeout_ms=busy_timeout_ms,
        do_vacuum=compact,
        analyze=analyze,
    )


def check_snapshot_integrity(db_path: Path) -> dict[str, Any]:
    return sqlite_support.sqlite_integrity_checks(db_path)


def check_database_integrity(url_str: str) -> dict[str, Any]:
    if not is_file_sqlite(url_str):
        return {
            "integrity_ok": True,
            "integrity_messages": ["ok"],
            "foreign_key_ok": True,
            "foreign_key_violations": [],
            "journal_mode": "unknown",
        }
    try:
        db_path = sqlite_support.resolve_sqlite_db_path(url_str)
        return sqlite_support.sqlite_integrity_checks(db_path)
    except Exception as exc:
        return {
            "integrity_ok": False,
            "integrity_messages": [str(exc)],
            "foreign_key_ok": False,
            "foreign_key_violations": [],
            "journal_mode": "unknown",
        }


def get_runtime_metrics(db: Session, *, settings: Settings) -> dict[str, Any]:
    bind = db.get_bind()
    url_str = str(bind.url) if bind is not None else settings.DATABASE_URL
    if sqlite_support.is_sqlite_url(url_str):
        return sqlite_support.sqlite_runtime_metrics(db, url_str=url_str, settings=settings)
    stats = sqlite_support.get_sqlite_stats()
    return {
        "journal_mode": "external",
        "synchronous": "N/A",
        "synchronous_raw": None,
        "busy_timeout_ms": 0,
        "secure_delete": None,
        "foreign_keys": None,
        "pragmas": {},
        "size_bytes": 0,
        "wal_bytes": 0,
        "page_count": 0,
        "freelist_count": 0,
        "busy_errors_total": stats["busy_errors_total"],
        "write_retries_total": stats["write_retries_total"],
    }


def read_snapshot_schema_version(db_path: Path) -> str | None:
    return sqlite_support.sqlite_alembic_revision(db_path)


def read_snapshot_canaries(db_path: Path) -> dict[str, Any]:
    return sqlite_support.sqlite_read_canary_records(db_path)


def count_active_sessions(
    db_path: Path,
    active_proc_statuses: tuple[str, ...],
    active_stream_statuses: tuple[str, ...],
) -> dict[str, int]:
    if not sqlite_support.is_sqlite_url(f"sqlite:///{db_path.as_posix()}"):
        return {"active_processing": 0, "active_streams": 0}
    return sqlite_support.sqlite_count_active_sessions(
        db_path,
        active_proc_statuses,
        active_stream_statuses,
    )


def check_upgrade_preconditions(
    db_path: Path,
    *,
    allow_active: bool,
    active_proc_statuses: tuple[str, ...],
    active_stream_statuses: tuple[str, ...],
) -> None:
    if not allow_active:
        counts = sqlite_support.sqlite_count_active_sessions(
            db_path,
            active_proc_statuses,
            active_stream_statuses,
        )
        if counts["active_processing"] > 0 or counts["active_streams"] > 0:
            raise sqlite_support.SqliteMaintenanceBlockedError(
                f"Active sessions detected (processing={counts['active_processing']}, "
                f"streams={counts['active_streams']}); stop active work before db-upgrade."
            )
    sqlite_support.sqlite_check_exclusive_lock_available(db_path)


def check_maintenance_preconditions(
    db_path: Path,
    *,
    compact: bool,
    allow_active: bool,
    active_proc_statuses: tuple[str, ...],
    active_stream_statuses: tuple[str, ...],
) -> None:
    if compact and not allow_active:
        counts = sqlite_support.sqlite_count_active_sessions(
            db_path,
            active_proc_statuses,
            active_stream_statuses,
        )
        if counts["active_processing"] > 0 or counts["active_streams"] > 0:
            raise sqlite_support.SqliteMaintenanceBlockedError(
                f"Active sessions detected (processing={counts['active_processing']}, "
                f"streams={counts['active_streams']}); stop active sessions before compaction."
            )


def remove_wal_sidecars(target_path: Path) -> None:
    sqlite_support.sqlite_remove_sidecar_files(target_path)


def enforce_secure_delete(session: Session) -> None:
    sqlite_support.sqlite_enforce_secure_delete(session)


def verify_erasure_raw_bytes(
    db: Session,
    *,
    settings: Settings,
    needles: list[bytes],
) -> bool:
    bind = db.get_bind()
    url_str = str(bind.url) if bind is not None else settings.DATABASE_URL
    return sqlite_support.sqlite_erasure_checkpoint_and_verify(
        db,
        url_str=url_str,
        needles=needles,
    )


def get_code_alembic_head() -> tuple[str, list[str]]:
    """Return (head_revision, all_ancestors_newest_first) from local Alembic scripts."""
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "app" / "database" / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    head = script.get_current_head()
    revs = [r.revision for r in script.walk_revisions(base="base", head=head)] if head else []
    return str(head or ""), revs


def check_database_revision_up_to_date(engine: Engine) -> tuple[bool, str | None, str]:
    """Check whether database Alembic revision matches code head."""
    head, ancestors = get_code_alembic_head()
    insp = sa_inspect(engine)
    if not insp.has_table("alembic_version"):
        return True, None, head
    with engine.connect() as conn:
        row = conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).fetchone()
    db_rev = str(row[0]) if row and row[0] else None
    if not db_rev or (head and db_rev != head and db_rev in ancestors) or (head and db_rev != head):
        return False, db_rev, head
    return True, db_rev, head


def inspect_schema_indexes(db: Session) -> dict[str, dict[str, Any]]:
    if sqlite_support.is_sqlite_session(db):
        return sqlite_support.sqlite_inspect_schema_indexes(db)
    bind = db.get_bind()
    insp = sa_inspect(bind)
    out: dict[str, dict[str, Any]] = {}
    for tbl in sorted(insp.get_table_names()):
        named_idx = {}
        uniq_sigs: set[str] = set()
        for ix in insp.get_indexes(tbl):
            nm = ix.get("name")
            cols = list(ix.get("column_names") or [])
            if nm:
                named_idx[nm] = {
                    "name": nm,
                    "unique": bool(ix.get("unique")),
                    "columns": cols,
                }
            if ix.get("unique") and cols:
                uniq_sigs.add(f"cols:{','.join(str(c) for c in cols)}")
        for uq in insp.get_unique_constraints(tbl):
            cols = list(uq.get("column_names") or [])
            if cols:
                uniq_sigs.add(f"cols:{','.join(str(c) for c in cols)}")
        out[tbl] = {"named_indexes": named_idx, "unique_signatures": uniq_sigs, "all_indexes": list(named_idx.values())}
    return out


def check_required_indexes(
    db: Session,
    expected_indexes_by_table: dict[str, set[str]],
    expected_uniques_by_table: dict[str, set[str]],
) -> list[str]:
    if sqlite_support.is_sqlite_session(db):
        return sqlite_support.sqlite_check_required_indexes(
            db,
            expected_indexes_by_table,
            expected_uniques_by_table,
        )
    info = inspect_schema_indexes(db)
    missing: list[str] = []
    for tbl, reqs in sorted(expected_indexes_by_table.items()):
        if tbl in info:
            present = set(info[tbl]["named_indexes"].keys())
            for nm in sorted(reqs - present):
                missing.append(f"{tbl}.{nm}")
    return missing
