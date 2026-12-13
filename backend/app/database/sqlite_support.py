from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import random
import re
import sqlite3
import threading
import time
from typing import Any, Callable, TypeVar

from sqlalchemy import Engine, event, func, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import BACKEND_DIR, Settings, get_settings
from app.errors import AppError

_T = TypeVar("_T")
logger = logging.getLogger(__name__)
_SLOW_SQL_THRESHOLD_MS = 300.0

_begin_mode_tls = threading.local()
_stats_lock = threading.Lock()
_sqlite_stats: dict[str, int] = {
    "busy_errors_total": 0,
    "write_retries_total": 0,
}


class SqliteMaintenanceBlockedError(RuntimeError):
    """Raised when an exclusive SQLite operation cannot safely run."""


@contextmanager
def short_sqlite_busy_timeout(
    db: Session,
    timeout_ms: int = 500,
    *,
    restore_ms: int | None = None,
) -> Iterator[None]:
    """Temporarily lower SQLite busy_timeout on the raw DBAPI connection without starting an ORM transaction."""
    bind = getattr(db, "bind", None)
    if bind is None or bind.dialect.name != "sqlite":
        yield
        return

    restore_val = int(get_settings().SQLITE_BUSY_TIMEOUT_MS if restore_ms is None else restore_ms)
    was_in_tx = db.in_transaction()
    sa_conn = db.connection()
    raw_conn = getattr(sa_conn.connection, "dbapi_connection", sa_conn.connection)
    raw_conn.execute(f"PRAGMA busy_timeout = {max(50, int(timeout_ms))}")
    if not was_in_tx and db.in_transaction():
        db.commit()
    try:
        yield
    finally:
        try:
            raw_conn.execute(f"PRAGMA busy_timeout = {max(100, restore_val)}")
        except Exception:
            pass


def is_sqlite_url(database_url: str | None) -> bool:
    raw = (database_url or "").strip().lower()
    if not raw:
        return False
    return raw.startswith("sqlite")


def is_sqlite_memory_url(database_url: str | None) -> bool:
    return is_sqlite_url(database_url) and ":memory:" in (database_url or "").lower()


def is_sqlite_dialect(dialect: Any) -> bool:
    return dialect is not None and getattr(dialect, "name", None) == "sqlite"


def is_sqlite_session(session: Session) -> bool:
    bind = session.get_bind()
    return bind is not None and getattr(bind.dialect, "name", None) == "sqlite"


def resolve_sqlite_db_path(database_url: str) -> Path:
    url = make_url(database_url)
    if not url.drivername.startswith("sqlite"):
        raise ValueError(f"Only sqlite URLs are supported, got {database_url!r}")
    if not url.database or url.database == ":memory:":
        raise ValueError("In-memory SQLite database cannot be backed up or upgraded on disk.")
    raw = Path(url.database)
    if not raw.is_absolute():
        return (BACKEND_DIR / raw).resolve()
    return raw.resolve()


def _sqlite_casefold(val: Any) -> str | None:
    if val is None:
        return None
    return str(val).casefold()


def _escape_like(needle: str) -> str:
    return needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def sqlite_casefold_contains(column: Any, raw_query: str) -> Any:
    escaped = _escape_like(raw_query.strip().casefold())
    return func.casefold(column).like(f"%{escaped}%", escape="\\")


def get_sqlite_stats() -> dict[str, int]:
    with _stats_lock:
        return dict(_sqlite_stats)


def reset_sqlite_stats() -> None:
    with _stats_lock:
        _sqlite_stats["busy_errors_total"] = 0
        _sqlite_stats["write_retries_total"] = 0


def is_sqlite_busy_error(exc: BaseException) -> bool:
    msg = str(getattr(exc, "orig", exc)).lower()
    return "database is locked" in msg or "database table is locked" in msg or "busy" in msg


def sqlite_connect_args(settings: Settings) -> dict[str, Any]:
    timeout_sec = max(1.0, float(settings.SQLITE_BUSY_TIMEOUT_MS) / 1000.0)
    return {"check_same_thread": False, "timeout": timeout_sec}


def register_sqlite_listeners(engine: Engine, settings: Settings) -> None:
    """Attach SQLite PRAGMA initialization, casefold UDF, and transaction begin hooks."""
    sync_mode = (settings.SQLITE_SYNCHRONOUS or "FULL").strip().upper()
    if sync_mode not in {"NORMAL", "FULL", "EXTRA", "OFF"}:
        sync_mode = "FULL"
    busy_ms = max(500, int(settings.SQLITE_BUSY_TIMEOUT_MS))
    wal_ckpt = max(100, int(settings.SQLITE_WAL_AUTOCHECKPOINT))

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
        # Explicit transaction boundaries handled by SQLAlchemy's 'begin' hook below
        dbapi_connection.isolation_level = None
        dbapi_connection.create_function("casefold", 1, _sqlite_casefold, deterministic=True)
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute(f"PRAGMA synchronous={sync_mode}")
            cursor.execute(f"PRAGMA busy_timeout={busy_ms}")
            cursor.execute(f"PRAGMA wal_autocheckpoint={wal_ckpt}")
            cursor.execute("PRAGMA temp_store=MEMORY")
            cursor.execute("PRAGMA secure_delete=ON")
        finally:
            cursor.close()

    @event.listens_for(engine, "begin")
    def _emit_sqlite_begin(conn: Any) -> None:
        mode = getattr(_begin_mode_tls, "mode", "DEFERRED")
        if mode not in {"DEFERRED", "IMMEDIATE", "EXCLUSIVE"}:
            mode = "DEFERRED"
        conn.exec_driver_sql(f"BEGIN {mode}")

    @event.listens_for(engine, "before_cursor_execute")
    def _before_cursor_execute(
        conn: Any,
        _cursor: Any,
        _statement: str,
        _parameters: Any,
        _context: Any,
        _executemany: bool,
    ) -> None:
        conn.info.setdefault("_sql_start_times", []).append(time.perf_counter())

    @event.listens_for(engine, "after_cursor_execute")
    def _after_cursor_execute(
        conn: Any,
        _cursor: Any,
        statement: str,
        _parameters: Any,
        _context: Any,
        _executemany: bool,
    ) -> None:
        stack = conn.info.get("_sql_start_times")
        if not stack:
            return
        t_start = stack.pop()
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        if elapsed_ms > _SLOW_SQL_THRESHOLD_MS:
            sql_preview = " ".join((statement or "").split())[:140]
            logger.warning("slow_sql_query_ms=%.1f stmt=%s", elapsed_ms, sql_preview)


@contextmanager
def sqlite_begin_immediate(db: Session, *, auto_commit: bool = True) -> Iterator[Session]:
    """Ensure the session executes inside an explicit SQLite BEGIN IMMEDIATE transaction."""
    if db.in_transaction():
        if db.new or db.dirty or db.deleted:
            try:
                yield db
                if auto_commit:
                    db.commit()
            except Exception:
                db.rollback()
                raise
            return
        # Close any prior read-only snapshot (e.g. auth dependency lookup) before BEGIN IMMEDIATE
        db.commit()

    prev_mode = getattr(_begin_mode_tls, "mode", "DEFERRED")
    _begin_mode_tls.mode = "IMMEDIATE"
    try:
        db.connection()
    finally:
        _begin_mode_tls.mode = prev_mode

    try:
        yield db
        if auto_commit:
            db.commit()
    except Exception:
        db.rollback()
        raise


def sqlite_write_with_retry(
    db: Session,
    fn: Callable[[Session], _T],
    *,
    max_retries: int | None = None,
    immediate: bool = True,
    stop_event: threading.Event | None = None,
) -> _T:
    """Execute a short SQLite write unit under BEGIN IMMEDIATE with jittered retry on SQLITE_BUSY."""
    from app.services.background_worker import WorkerStoppedError

    retries = int(get_settings().SQLITE_WRITE_RETRIES if max_retries is None else max_retries)
    attempts = max(1, retries + 1)

    for attempt in range(attempts):
        if stop_event is not None and stop_event.is_set():
            raise WorkerStoppedError("SQLite write interrupted by worker stop_event.")
        try:
            if immediate:
                with sqlite_begin_immediate(db, auto_commit=True):
                    return fn(db)
            result = fn(db)
            db.commit()
            return result
        except OperationalError as exc:
            db.rollback()
            if not is_sqlite_busy_error(exc):
                raise
            with _stats_lock:
                _sqlite_stats["busy_errors_total"] += 1
            if attempt >= attempts - 1:
                raise AppError(
                    503,
                    "DB_BUSY",
                    "Database is temporarily busy processing concurrent writes; retry shortly.",
                ) from exc
            with _stats_lock:
                _sqlite_stats["write_retries_total"] += 1
            backoff = min(0.25, 0.015 * (2**attempt)) + random.uniform(0.0, 0.015)
            if stop_event is not None:
                if stop_event.wait(timeout=backoff):
                    raise WorkerStoppedError("SQLite write retry interrupted by worker stop_event.") from exc
            else:
                time.sleep(backoff)

    raise AppError(503, "DB_BUSY", "Database is temporarily busy.")


def _fsync_file(path: Path) -> None:
    with path.open("r+b") as fh:
        os.fsync(fh.fileno())


def sqlite_online_backup(src_db_path: Path, dst_db_path: Path, *, timeout: float = 5.0) -> None:
    """Create a consistent SQLite snapshot using sqlite3.Connection.backup."""
    dst_db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dst_db_path.parent / f".tmp-{dst_db_path.name}"
    src_conn = sqlite3.connect(str(src_db_path), timeout=timeout)
    dst_conn = sqlite3.connect(str(tmp_dest))
    try:
        src_conn.backup(dst_conn)
        dst_conn.commit()
    finally:
        dst_conn.close()
        src_conn.close()

    _fsync_file(tmp_dest)
    os.replace(tmp_dest, dst_db_path)


def sqlite_pre_migration_backup(db_path: Path, backup_dir: Path) -> Path:
    premig_dir = (backup_dir / "premigration").resolve()
    premig_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest_path = premig_dir / f"premigration_{stamp}.db"
    if dest_path.exists():
        stamp_us = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        dest_path = premig_dir / f"premigration_{stamp_us}.db"
    sqlite_online_backup(db_path, dest_path, timeout=5.0)
    return dest_path


def sqlite_alembic_revision(db_path: Path) -> str | None:
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "alembic_version" in tables:
            row = conn.execute("SELECT version_num FROM alembic_version LIMIT 1").fetchone()
            return str(row[0]) if row else None
        return None
    finally:
        conn.close()


def sqlite_read_canary_records(db_path: Path) -> dict[str, Any]:
    """Read one active encrypted biometric row and one protected_configs row from snapshot."""
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        media_canary = None
        if "media_objects" in tables:
            row = conn.execute(
                "SELECT media_type, storage_key FROM media_objects "
                "WHERE is_encrypted = 1 AND is_active = 1 AND media_type IN ('reference_face', 'detection_evidence') "
                "LIMIT 1"
            ).fetchone()
            if row is not None:
                media_canary = (str(row[0]), str(row[1]))

        secret_canary = None
        if "protected_configs" in tables:
            pc = conn.execute("SELECT ciphertext FROM protected_configs LIMIT 1").fetchone()
            if pc is not None and pc[0]:
                secret_canary = str(pc[0])

        return {"media": media_canary, "secret": secret_canary}
    finally:
        conn.close()


def sqlite_count_active_sessions(
    db_path: Path,
    active_proc_statuses: tuple[str, ...],
    active_stream_statuses: tuple[str, ...],
) -> dict[str, int]:
    if not db_path.is_file():
        return {"active_processing": 0, "active_streams": 0}
    conn = sqlite3.connect(str(db_path), timeout=2.0)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        proc_cnt = 0
        if "processing_sessions" in tables:
            placeholders = ",".join("?" for _ in active_proc_statuses)
            proc_cnt = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM processing_sessions WHERE status IN ({placeholders})",
                    active_proc_statuses,
                ).fetchone()[0]
            )
        stream_cnt = 0
        if "stream_sessions" in tables:
            placeholders = ",".join("?" for _ in active_stream_statuses)
            stream_cnt = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM stream_sessions WHERE status IN ({placeholders})",
                    active_stream_statuses,
                ).fetchone()[0]
            )
        return {"active_processing": proc_cnt, "active_streams": stream_cnt}
    finally:
        conn.close()


def sqlite_check_exclusive_lock_available(db_path: Path) -> None:
    if not db_path.is_file():
        return
    conn = sqlite3.connect(str(db_path), isolation_level=None, timeout=1.0)
    try:
        conn.execute("PRAGMA busy_timeout=1000")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
    except sqlite3.OperationalError as exc:
        raise SqliteMaintenanceBlockedError(
            "Database lock is currently held by a running writer; stop the API server before proceeding."
        ) from exc
    finally:
        conn.close()


def sqlite_integrity_checks(db_path: Path) -> dict[str, Any]:
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        ic_rows = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
        fk_rows = [list(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]
        page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
        freelist_count = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
        journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0])
        return {
            "integrity_ok": ic_rows == ["ok"],
            "integrity_messages": ic_rows,
            "foreign_key_ok": len(fk_rows) == 0,
            "foreign_key_violations": fk_rows,
            "page_count": page_count,
            "freelist_count": freelist_count,
            "page_size": page_size,
            "journal_mode": journal_mode,
        }
    finally:
        conn.close()


_SYNC_CODE_TO_NAME = {0: "OFF", 1: "NORMAL", 2: "FULL", 3: "EXTRA"}


def sqlite_runtime_metrics(db: Session, *, url_str: str, settings: Settings) -> dict[str, Any]:
    db_size_bytes = 0
    wal_size_bytes = 0
    journal_mode = "memory"
    busy_timeout_ms = int(settings.SQLITE_BUSY_TIMEOUT_MS)
    synchronous_mode = str(settings.SQLITE_SYNCHRONOUS).upper()
    synchronous_raw: int | None = None
    secure_delete_raw: int | None = None
    foreign_keys_raw: int | None = None
    page_count = 0
    freelist_count = 0

    try:
        if is_sqlite_session(db):
            journal_mode = str(db.execute(text("PRAGMA journal_mode")).scalar() or "").lower()
            sync_scalar = db.execute(text("PRAGMA synchronous")).scalar()
            if sync_scalar is not None:
                synchronous_raw = int(sync_scalar)
                synchronous_mode = _SYNC_CODE_TO_NAME.get(synchronous_raw, str(synchronous_raw))
            busy_scalar = db.execute(text("PRAGMA busy_timeout")).scalar()
            if busy_scalar is not None:
                busy_timeout_ms = int(busy_scalar)
            sec_scalar = db.execute(text("PRAGMA secure_delete")).scalar()
            if sec_scalar is not None:
                secure_delete_raw = int(sec_scalar)
            fk_scalar = db.execute(text("PRAGMA foreign_keys")).scalar()
            if fk_scalar is not None:
                foreign_keys_raw = int(fk_scalar)
            page_count = int(db.execute(text("PRAGMA page_count")).scalar() or 0)
            freelist_count = int(db.execute(text("PRAGMA freelist_count")).scalar() or 0)
        if not is_sqlite_memory_url(url_str) and is_sqlite_url(url_str):
            db_path = resolve_sqlite_db_path(url_str)
            if db_path.is_file():
                db_size_bytes = int(db_path.stat().st_size)
            wal_path = Path(f"{db_path}-wal")
            if wal_path.is_file():
                wal_size_bytes = int(wal_path.stat().st_size)
    except Exception:
        pass

    stats = get_sqlite_stats()
    return {
        "journal_mode": journal_mode,
        "synchronous": synchronous_mode,
        "synchronous_raw": synchronous_raw,
        "busy_timeout_ms": busy_timeout_ms,
        "secure_delete": bool(secure_delete_raw) if secure_delete_raw is not None else None,
        "foreign_keys": bool(foreign_keys_raw) if foreign_keys_raw is not None else None,
        "pragmas": {
            "synchronous": synchronous_raw,
            "synchronous_name": synchronous_mode,
            "busy_timeout": busy_timeout_ms,
            "journal_mode": journal_mode,
            "secure_delete": secure_delete_raw,
            "foreign_keys": foreign_keys_raw,
        },
        "size_bytes": db_size_bytes,
        "wal_bytes": wal_size_bytes,
        "page_count": page_count,
        "freelist_count": freelist_count,
        "busy_errors_total": stats["busy_errors_total"],
        "write_retries_total": stats["write_retries_total"],
    }


def sqlite_maintenance(
    db_path: Path,
    *,
    busy_timeout_ms: int = 10000,
    do_vacuum: bool = True,
    analyze: bool = True,
) -> dict[str, Any]:
    wal_path = Path(f"{db_path}-wal")
    size_before = db_path.stat().st_size
    wal_before = wal_path.stat().st_size if wal_path.is_file() else 0

    conn = sqlite3.connect(str(db_path), isolation_level=None, timeout=5.0)
    try:
        conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        ckpt = list(conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
        if do_vacuum:
            conn.execute("VACUUM")
            ckpt = list(conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
        if analyze:
            conn.execute("ANALYZE")
        pages = int(conn.execute("PRAGMA page_count").fetchone()[0])
        free_pages = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
    finally:
        conn.close()

    size_after = db_path.stat().st_size
    wal_after = wal_path.stat().st_size if wal_path.is_file() else 0
    return {
        "database_path": str(db_path),
        "wal_checkpoint_result": {"busy": ckpt[0], "log_frames": ckpt[1], "checkpointed_frames": ckpt[2]},
        "vacuumed": do_vacuum,
        "analyzed": analyze,
        "size_before_bytes": size_before,
        "size_after_bytes": size_after,
        "wal_before_bytes": wal_before,
        "wal_after_bytes": wal_after,
        "page_count": pages,
        "freelist_count": free_pages,
        "reclaimed_bytes": max(0, (size_before + wal_before) - (size_after + wal_after)),
    }


def sqlite_remove_sidecar_files(target_db_path: Path) -> None:
    for sidecar in (Path(f"{target_db_path}-wal"), Path(f"{target_db_path}-shm")):
        sidecar.unlink(missing_ok=True)


def sqlite_enforce_secure_delete(session: Session) -> None:
    if is_sqlite_session(session):
        session.connection().exec_driver_sql("PRAGMA secure_delete=ON")


def sqlite_erasure_checkpoint_and_verify(
    db: Session,
    *,
    url_str: str,
    needles: list[bytes],
) -> bool:
    if not is_sqlite_url(url_str) or is_sqlite_memory_url(url_str):
        return True

    try:
        db_path = resolve_sqlite_db_path(url_str)
    except ValueError:
        return True

    if db.in_transaction():
        db.commit()

    conn = sqlite3.connect(str(db_path), isolation_level=None, timeout=5.0)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()

    if not needles:
        return True

    def _has_byte_hit() -> bool:
        wal_p = Path(f"{db_path}-wal")
        chunk_size = 250
        patterns = [
            re.compile(b"|".join(re.escape(n) for n in needles[i : i + chunk_size]))
            for i in range(0, len(needles), chunk_size)
            if needles[i : i + chunk_size]
        ]
        for scan_path in (db_path, wal_p):
            if not scan_path.is_file():
                continue
            raw = scan_path.read_bytes()
            for pat in patterns:
                if pat.search(raw) is not None:
                    return True
        return False

    if _has_byte_hit():
        vac_conn = sqlite3.connect(str(db_path), isolation_level=None, timeout=5.0)
        try:
            vac_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            vac_conn.execute("VACUUM")
            vac_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.OperationalError:
            pass
        finally:
            vac_conn.close()
        if _has_byte_hit():
            return False

    return True


def sqlite_inspect_schema_indexes(db: Session) -> dict[str, dict[str, Any]]:
    """Inspect all SQLite indexes and unique constraints per table from PRAGMA/sqlite_master."""
    conn = db.connection()
    rows = conn.execute(
        text("SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index' ORDER BY tbl_name, name")
    ).fetchall()
    table_names = sorted(
        r[0]
        for r in conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        ).fetchall()
    )
    out: dict[str, dict[str, Any]] = {
        tbl: {"named_indexes": {}, "unique_signatures": set(), "all_indexes": []}
        for tbl in table_names
    }
    sql_by_idx = {(str(r[1]), str(r[0])): r[2] for r in rows}

    for tbl in table_names:
        idx_list = conn.execute(text(f'PRAGMA index_list("{tbl}")')).fetchall()
        for seq_no, idx_name, is_unique, origin, is_partial in idx_list:
            idx_name_s = str(idx_name)
            cols_info = conn.execute(text(f'PRAGMA index_info("{idx_name_s}")')).fetchall()
            col_names = [str(c[2]) if c[2] is not None else "<expr>" for c in sorted(cols_info, key=lambda x: int(x[0]))]
            sql_def = sql_by_idx.get((tbl, idx_name_s))
            entry = {
                "name": idx_name_s,
                "unique": bool(is_unique),
                "origin": str(origin),
                "partial": bool(is_partial),
                "columns": col_names,
                "sql": sql_def,
            }
            out[tbl]["all_indexes"].append(entry)
            if not idx_name_s.startswith("sqlite_autoindex_"):
                out[tbl]["named_indexes"][idx_name_s] = entry
            if bool(is_unique):
                if "<expr>" in col_names or bool(is_partial):
                    out[tbl]["unique_signatures"].add(f"idx:{idx_name_s}")
                else:
                    out[tbl]["unique_signatures"].add(f"cols:{','.join(col_names)}")
    return out


def sqlite_check_required_indexes(
    db: Session,
    expected_indexes_by_table: dict[str, set[str]],
    expected_uniques_by_table: dict[str, set[str]],
) -> list[str]:
    """Return missing required indexes or unique constraints across existing schema tables."""
    schema_info = sqlite_inspect_schema_indexes(db)
    missing: list[str] = []
    for tbl, req_indexes in sorted(expected_indexes_by_table.items()):
        if tbl not in schema_info:
            continue
        present = set(schema_info[tbl]["named_indexes"].keys())
        for idx_name in sorted(req_indexes - present):
            missing.append(f"{tbl}.{idx_name}")
    for tbl, req_uniques in sorted(expected_uniques_by_table.items()):
        if tbl not in schema_info:
            continue
        present_u = set(schema_info[tbl]["unique_signatures"])
        for sig in sorted(req_uniques - present_u):
            missing.append(f"{tbl}.{sig}")
    return missing
