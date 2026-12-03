# PubliVex Phase 8 — SQLite WAL Operations, Integrity Checks & Benchmarks

PubliVex runs SQLite as its single-machine database backend on **one API process (`--workers 1`)**.

---

## 1. Engine & Transaction Configuration (`backend/app/database/session.py`)

Every SQLite connection applies the following PRAGMAs on connect:

| PRAGMA / Setting | Configured Value | Purpose |
| --- | --- | --- |
| `isolation_level` | `None` (driver-managed) | Enables deterministic SQLAlchemy `"begin"` hook control (`BEGIN DEFERRED` vs `BEGIN IMMEDIATE`) |
| `PRAGMA foreign_keys` | `ON` | Enforces all cascade, restrict, and set-null referential integrity rules |
| `PRAGMA journal_mode` | `WAL` | Allows concurrent reads during writes without reader/writer blocking |
| `PRAGMA synchronous` | `FULL` (`2`, configurable `SQLITE_SYNCHRONOUS`) | Enforces fsync on WAL checkpoints & commits for single-machine power-loss durability of evidence, erasure & export records |
| `PRAGMA busy_timeout` | `10000` ms (configurable `SQLITE_BUSY_TIMEOUT_MS`) | Internal SQLite wait before retry backoff (`SQLITE_WRITE_RETRIES=5`) & surfacing `503 DB_BUSY` |
| `PRAGMA wal_autocheckpoint` | `1000` pages (`SQLITE_WAL_AUTOCHECKPOINT`) | Keeps WAL growth bounded under write load |
| `PRAGMA temp_store` | `MEMORY` | Keeps sort/temp B-Trees in RAM |
| `PRAGMA secure_delete` | `ON` | Overwrites freed database page space with zeros on delete/erasure |
| UDF `casefold(x)` | Deterministic `str(x).casefold()` | Enables Unicode-aware search in SQLite |

### Write Locking & Compare-And-Set Review Updates

- `immediate_transaction(db)` cleanly commits any prior read-only snapshot (for instance opened by `get_current_user`) before starting `BEGIN IMMEDIATE`, eliminating read-to-write lock upgrade deadlocks.
- `run_with_sqlite_retry(db, fn, immediate=True)` retries transient `database is locked` / `busy` errors with jittered exponential backoff and increments metrics (`busy_errors_total`, `write_retries_total`) surfaced on `/api/system/health` and `/api/admin/storage/summary`, returning `503 DB_BUSY` if retries are exhausted.
- Human review transitions (`POST /api/detections/{id}/review`) use an atomic `UPDATE detections SET ... WHERE id = :id AND review_status = :expected` guard, raising `409 REVIEW_CONFLICT` if a concurrent reviewer updated the row first.

---

## 2. Database Upgrade, Maintenance & Integrity CLI

Run inside `PubliVex\backend`:

| Command | Behavior |
| --- | --- |
| `.\.venv\Scripts\python.exe -m app.cli db-upgrade` | Blocks if active processing/stream sessions or external write locks exist (`--allow-active` to override), creates pre-migration SQLite backup under `BACKUP_DIR`, runs `alembic upgrade`, checks `PRAGMA integrity_check` & `foreign_key_check`, and runs `VACUUM` + `ANALYZE` (unless `--no-vacuum`). |
| `.\.venv\Scripts\python.exe -m app.cli db-maintenance` | Runs `PRAGMA wal_checkpoint(TRUNCATE)`, `VACUUM` (omit with `--checkpoint-only`), and `ANALYZE`. Also triggerable by Admin via `POST /api/admin/db/maintenance` (`409 MAINTENANCE_BLOCKED` while sessions are active). |
| `.\.venv\Scripts\python.exe -m app.cli check-integrity` | Read-only check verifying `PRAGMA integrity_check`, `PRAGMA foreign_key_check`, active `MediaObject` existence & size on disk, orphan/temp files, broken `face_embeddings`, stale active sessions (`>12h`), and dedup window anomalies. |
| `.\.venv\Scripts\python.exe -m app.cli check-integrity --deep --mark-missing --record` | Adds Fernet decryption + SHA-256 verification on encrypted media & videos, optionally marks missing detection crops as `evidence_state='missing'`, and persists summary in `system_settings["last_integrity_run"]`. |

---

## 3. Observed Performance & Multi-Writer Contention Benchmarks (`tools/phase8_benchmarks.py`)

Measured on Windows Python 3.11.9 against **100,000 synthetic `detections` rows** (`db_size_mb = 86.96` MB post-indexing; `ANALYZE` executed; temporary SQLite WAL database under `$env:TEMP`):

### Query Latencies (25 warm iterations; 12 iterations for full-table stats/retention scans)

Adding composite/expression indexes `ix_detections_sort_time_id` (`coalesce(event_time, ingested_at), id`), `ix_detections_cam_status_score` (`camera_id, review_status, similarity_score`), and `ix_detections_score_status` (`similarity_score, review_status`) eliminated a full-table scan + temporary B-Tree sort on paginated Detection History loads:

| Benchmark Query | Before New Indexes (`p50` / `p95` ms) | After New Indexes (`p50` / `p95` ms, `FULL`) | Observed `EXPLAIN QUERY PLAN` (After) |
| --- | --- | --- | --- |
| `paginated_newest_page_1` (`page_size=20`) | `198.666` / `205.620` | **`7.514` / `9.586`** | `SCAN detections USING INDEX ix_detections_sort_time_id` |
| `paginated_newest_page_50` (`page_size=20`) | `288.300` / `312.836` | **`7.976` / `11.386`** | `SCAN detections USING INDEX ix_detections_sort_time_id` |
| `filtered_cam_status_min_score` | `67.332` / `73.265` | **`23.375` / `27.633`** | `ix_detections_cam_status_score` |
| `lookup_det_ref_exact` (`DET-050000`) | `1.662` / `2.217` | **`2.417` / `3.152`** | `SEARCH detections USING INTEGER PRIMARY KEY (rowid=?)` |
| `retention_candidate_scan` (100k rows) | `38.554` / `40.248` | **`55.217` / `58.434`** | `SEARCH detections USING COVERING INDEX ix_detections_review_created (review_status=? AND created_at<?)` |
| `review_stats_100k_sync` (100k score bands) | `250.631` / `260.570` | **`275.120` / `286.284`** | Full score-band aggregation over 100k rows |
| `person_timeline_sync` (`TIMELINE_MAX_EVENTS=1000` across 10 cameras) | `314.713` / `355.387` | **`517.968` / `566.555`** | `SEARCH detections USING COVERING INDEX ix_detections_person_event_time (person_id=?)` |

### 30-Second 4-Writer + 1-Reader WAL Contention Run

- **Duration**: `30.093 s` (on the `86.96 MB` 100,000-row WAL DB with `SQLITE_BUSY_TIMEOUT_MS=10000` and `SQLITE_SYNCHRONOUS="FULL"`)
- **Writers**: 4 concurrent writer threads inserting `Detection` rows via `run_with_sqlite_retry(..., immediate=True)` -> **`10,263` total writes** (`341.04 writes/s`; worker `p50` = `2.647–2.720 ms`, `p95` = `6.793–15.726 ms`, **`max_write_stall_ms = 2405.283 ms`**)
- **Reader**: 1 concurrent reader running `list_detections_sync(page=1, page_size=20)` -> **`2,132` reads** (`70.85 reads/s` vs `4.57 reads/s` before index, `reader_p50` = **`13.747 ms`**, `reader_p95` = **`17.793 ms`**)
- **Reliability**: `busy_errors_total = 0` (handled cleanly inside SQLite `busy_timeout`), `write_retries_total = 0`, **`uncaught_errors = 0`**, post-run **`PRAGMA integrity_check = "ok"`**.

---

## 4. Future Migration Path to PostgreSQL (Not Implemented in Phase 8)

PostgreSQL is intentionally out of scope for Phase 8. When moving to multi-worker/shared DB hosting later:
1. Replace SQLite-specific `PRAGMA`s and `sqlite3.Connection.backup()` snapshot logic in `session.py` / `maintenance_service.py` / `backup.py` with PostgreSQL connection pooling and `pg_dump`.
2. Switch `UTCTimestamp` to native `TIMESTAMP WITH TIME ZONE` while keeping existing Alembic revision history clean via `alembic` batch migrations.
3. Replace SQLite `casefold(1)` UDF usage in `unicode_casefold_contains` with `ILIKE` / ICU collation / `pg_trgm` GIN indexes.
4. Keep `MediaStore` interface intact and add an object-storage implementation alongside `LocalMediaStore`.
