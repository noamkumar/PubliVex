from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, TypeVar

from sqlalchemy import Engine, func
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import sqlite_support

_T = TypeVar("_T")

SqliteMaintenanceBlockedError = sqlite_support.SqliteMaintenanceBlockedError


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
) -> _T:
    """Execute a short write unit with retry handling on SQLite."""
    if sqlite_support.is_sqlite_session(db):
        return sqlite_support.sqlite_write_with_retry(
            db,
            fn,
            max_retries=max_retries,
            immediate=immediate,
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


def checkpoint(db_path: Path, *, busy_timeout_ms: int = 5000, analyze: bool = False) -> dict[str, Any]:
    return sqlite_support.sqlite_maintenance(
        db_path,
        busy_timeout_ms=busy_timeout_ms,
        do_vacuum=False,
        analyze=analyze,
    )


def vacuum(db_path: Path, *, busy_timeout_ms: int = 5000, analyze: bool = True) -> dict[str, Any]:
    return sqlite_support.sqlite_maintenance(
        db_path,
        busy_timeout_ms=busy_timeout_ms,
        do_vacuum=True,
        analyze=analyze,
    )


def run_compaction_maintenance(
    db_path: Path,
    *,
    busy_timeout_ms: int = 5000,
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
        "busy_timeout_ms": 0,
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
