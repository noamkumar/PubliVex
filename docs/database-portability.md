# PubliVex — Database Portability & SQLite Isolation Guide

> **Support Status:** **SQLite (single machine, single `--workers 1` API process)** is the only tested and supported database backend. **PostgreSQL and all other databases are untested and unsupported.**

---

## 1. Where SQLite-Specific Logic Lives

All SQLite-specific engine configuration, connection pragmas, locking/retry helpers, inspection queries, online snapshots, compaction, and raw-file erasure verification are isolated into two files under `backend/app/database/`:

- **[sqlite_support.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/database/sqlite_support.py)**: Contains all direct `sqlite3` imports, `PRAGMA` execution, `connect`/`begin` SQLAlchemy event listeners, `BEGIN IMMEDIATE` thread-local control, SQLite busy-retry metrics, `sqlite_master` queries, `sqlite3.Connection.backup()` online snapshot helper, `wal_checkpoint(TRUNCATE)` / `VACUUM` / `ANALYZE`, `-wal`/`-shm` sidecar cleanup, and post-erasure `.db`/`.db-wal` raw-byte scanning. Applied **only** when `DATABASE_URL` begins with `sqlite`.
- **[backend.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/database/backend.py)**: Narrow dialect-neutral interface (`is_sqlite`, `is_sqlite_url`, `is_file_sqlite`, `is_sqlite_dialect`, `connect_args_for_url`, `configure_engine`, `begin_write`, `write_with_retry`, `casefold_search`, `online_backup`, `pre_migration_backup`, `checkpoint`, `vacuum`, `run_compaction_maintenance`, `check_snapshot_integrity`, `check_database_integrity`, `get_runtime_metrics`, `read_snapshot_schema_version`, `read_snapshot_canaries`, `check_upgrade_preconditions`, `check_maintenance_preconditions`, `remove_wal_sidecars`, `enforce_secure_delete`, `verify_erasure_raw_bytes`).

Outside `sqlite_support.py`, `backend.py`, and Alembic migrations (`backend/app/database/alembic/`), application modules use SQLAlchemy constructs and call `backend.py` (with thin compatibility aliases retained in `session.py` and `base.py` for existing imports).

---

## 2. Summary of SQLite-Specific Mechanisms

| Concern | Current SQLite Implementation (`sqlite_support.py`) |
| --- | --- |
| Connection lifecycle & PRAGMAs | `connect` listener sets `isolation_level = None`, registers `casefold(1)` deterministic UDF, and runs `PRAGMA foreign_keys=ON`, `journal_mode=WAL`, `synchronous=NORMAL`, `busy_timeout=5000`, `wal_autocheckpoint=1000`, `temp_store=MEMORY`, `secure_delete=ON`. |
| Write serialization | `begin` listener honors thread-local `BEGIN DEFERRED` / `BEGIN IMMEDIATE`; `sqlite_begin_immediate()` closes any prior read-only snapshot cleanly before `BEGIN IMMEDIATE`; `sqlite_write_with_retry()` retries transient `SQLITE_BUSY` with exponential backoff (`503 DB_BUSY`). |
| Unicode search | `sqlite_casefold_contains()` invokes registered SQLite `casefold(col)` UDF with `LIKE ... ESCAPE '\'`. |
| Timestamps (`UTCTimestamp`) | Stores canonical 27-char UTC ISO strings (`YYYY-MM-DDTHH:MM:SS.ffffffZ`) in SQLite; returns aware UTC `datetime` on read. |
| Hot backup & restore | `sqlite3.Connection.backup()` copies consistent snapshot while running; restore removes target `-wal`/`-shm` sidecars after atomic swap. |
| Compaction, integrity & erasure | `PRAGMA integrity_check`, `foreign_key_check`, `wal_checkpoint(TRUNCATE)`, `VACUUM`, `PRAGMA secure_delete=ON`, and direct byte scans of `.db` and `.db-wal`. |
| Migrations | `alembic/env.py` enables `render_as_batch=True`; models and migrations define SQLite partial indexes (`sqlite_where=...`) and SQLite batch rebuild workarounds (`0007_phase8_storage_retention.py`). |

---

## 3. Work Required Before Supporting Another Database (e.g., PostgreSQL)

PostgreSQL is **untested and unsupported**. Before supporting another database engine cleanly, the following work is required:

1. **Timezone & Timestamp Storage (`UTCTimestamp`)**:
   - `UTCTimestamp` (`backend/app/database/base.py`) already branches on `is_sqlite_dialect(dialect)` to bind native `DateTime(timezone=True)` (`TIMESTAMP WITH TIME ZONE`) on non-SQLite dialects, but naive/string normalization, SQL expressions relying on SQLite string ordering (`func.coalesce(Detection.event_time, Detection.ingested_at)`), and migration column types (`String(32)` in Alembic revisions) would need end-to-end validation and migration updates.
2. **Case-Insensitive / Unicode Search (`casefold_search`)**:
   - SQLite relies on the registered Python `casefold(1)` UDF (`unicode_casefold_contains`), supporting full Unicode casefolding (e.g., `ß` <-> `ss`).
   - Generic SQL `LOWER()` used by the non-SQLite fallback in `backend.casefold_search()` does **not** perform full Unicode casefolding (e.g., German `ß` vs `ss` or locale-dependent casing) without explicit ICU collations (`CREATE COLLATION` / `ILIKE` / `pg_trgm`).
3. **Locking for the 4-Enabled-Camera & 4-Concurrent-Session Limits**:
   - `camera_service.py` enforces the `MAX_ENABLED_CAMERAS` (4 enabled sources) limit and `processing_service.py` enforces `MAX_CONCURRENT_PROCESSING` (4 active processing sessions) inside a process-local `threading.Lock` + SQLite `BEGIN IMMEDIATE` exclusive writer lock.
   - Under multi-worker/client-server `READ COMMITTED` databases, `BEGIN IMMEDIATE` does not exist and process-local locks do not coordinate across workers: two transactions reading `COUNT(*) == 3` concurrently could race past the cap unless serialized via engine-specific advisory transaction locks (e.g., `pg_advisory_xact_lock`), `SERIALIZABLE` isolation with retry, or database-level serialization.
   - Compare-and-set review updates (`UPDATE ... WHERE id = :id AND review_status = :expected`) remain standard SQLAlchemy `rowcount` checks, though `IntegrityError` / serialization failure retry handling would need engine-specific error detection.
4. **Backup, Maintenance & Raw-Data Erasure Tooling**:
   - `sqlite3.Connection.backup()`, `wal_checkpoint(TRUNCATE)`, `VACUUM`, `PRAGMA integrity_check`, and raw `.db`/`.db-wal` byte scanning only apply to file-based SQLite. Another engine would need native physical/logical backup integration (`pg_dump` / `pg_basebackup`), engine-appropriate vacuum/analyze maintenance, and adjusted erasure verification semantics (since client-server MVCC engines do not expose local DB/WAL files directly to API workers).
5. **Schema Migrations & Expression/Partial Indexes Verification**:
   - All existing Alembic revisions (`0001`–`0007`) were developed and tested strictly on SQLite (`batch_alter_table`, `sqlite_where` partial indexes, `coalesce(...)` expression indexes, `length(trim(reason)) >= 10` CHECKs). Before any non-SQLite deployment, every migration from `base` to `head` and rollback path would require full integration testing on the target database engine.
