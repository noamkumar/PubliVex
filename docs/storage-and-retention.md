# PubliVex Phase 8 — Media Storage, Retention & Personal Data Erasure

---

## 1. `MediaStore` Abstraction (`backend/app/storage/`)

All production file I/O (reference images, detection evidence crops, uploaded video clips) flows through `MediaStore` (`backend/app/storage/base.py`), implemented by `LocalMediaStore` (`backend/app/storage/local_store.py`) and built from config via `build_media_store(settings)`.

- **Logical Media Kinds & Directories**:
  - `reference_face` -> `<STORAGE_ROOT>/reference_faces` (**Fernet-encrypted via `BIOMETRIC_ENCRYPTION_KEY`**)
  - `detection_evidence` (legacy alias `detected_face_crop` mapped transparently) -> `<STORAGE_ROOT>/detected_faces` (**Fernet-encrypted via `BIOMETRIC_ENCRYPTION_KEY`**)
  - `video` -> `<STORAGE_ROOT>/videos` (raw uploaded MP4/video files; too large/stream-seekable via OpenCV)
  - `report` -> `<STORAGE_ROOT>/reports`
- **Strict Key Safety & Atomic Writes**:
  - Every key must match `^[0-9a-f]{32}\.[a-z0-9]{1,8}$` (no `/`, `\`, `..`, NUL bytes, or unvalidated filenames).
  - Resolved paths are double-checked via `Path.resolve().is_relative_to(kind_dir)`.
  - Writes stream/write into `.tmp-<uuid>`, call `flush()` + `os.fsync()`, and commit with atomic `os.replace()`.
- **Checksums & Integrity**:
  - `reference_face` stores the normalized plaintext JPEG SHA-256 in `media_objects.checksum` (enabling `SAME_IMAGE_OTHER_PERSON` duplicate checks without storing plaintext images); `--deep` integrity checks verify decryption and compare both ciphertext and decrypted plaintext SHA-256 digests.
  - `detection_evidence` and `video` store the on-disk file SHA-256 in `media_objects.checksum`.

---

## 2. Automated Retention & Two-Phase File Purge (`backend/app/services/retention_service.py`)

Configurable defaults (`.env` / persisted in `system_settings["retention_policy"]` via Admin UI/API):

| Class | Default Setting | Default Value | Expiration Behavior |
| --- | --- | --- | --- |
| Unverified detection crops (`pending`) | `RETENTION_EVIDENCE_UNVERIFIED_DAYS` | `30` days | Evidence crop deleted; `Detection` record retained (`media_id=NULL`, `evidence_state='purged'`) |
| Verified detection crops (`verified`) | `RETENTION_EVIDENCE_VERIFIED_DAYS` | `90` days | Evidence crop deleted; `Detection` record retained (`media_id=NULL`, `evidence_state='purged'`) |
| Rejected detection crops (`rejected`) | `RETENTION_EVIDENCE_REJECTED_DAYS` | `7` days | Evidence crop deleted; `Detection` record retained (`media_id=NULL`, `evidence_state='purged'`) |
| Uploaded videos (`media_type='video'`) | `RETENTION_UPLOADED_VIDEO_DAYS` | `7` days | Video deleted & unlinked from `VideoSource` **only when no active `ProcessingSession` uses that camera**; active sessions are skipped safely |
| Operational audit logs | `RETENTION_AUDIT_LOG_DAYS` | `365` days | Old `audit_logs` deleted (`erasure_records` and `retention_runs` preserved) |
| Background worker | `RETENTION_AUTORUN`, `RETENTION_INTERVAL_HOURS` | `false`, `24h` | Runs `RetentionWorker` cleanly in `app.main` lifespan when `autorun=True` |

### Two-Phase Purge Lifecycle

1. **Phase 1 (SQLite `BEGIN IMMEDIATE`)**: Expired `media_objects` rows are set to `delete_state='pending'`, `is_active=False`, `deleted_at=<utc>`, `purge_reason=<reason>`, while dependent links (`detections.media_id=NULL`, `detections.evidence_state='purged'`, `video_sources.upload_media_id=NULL`) update atomically in the same transaction.
2. **Phase 2 (`purge_pending_media_sync`)**: Physical files on `MediaStore` are deleted (`unlink_if_exists`).
   - On success: the `media_objects` row is deleted from SQLite.
   - On failure (e.g., locked file / OS permission error): `media_objects.delete_state` is set to `'failed'` and queued for retry on the next run; if failures persist past 24h (`overdue_pending_count > 0` or `failed_purge_count > 0`), `/api/system/health` and `/api/admin/storage/summary` raise warnings.
3. **API Safeguards**: `POST /api/admin/retention/execute` requires `{"confirm_phrase": "RUN RETENTION"}`; `POST /api/admin/retention/dry-run` evaluates counts & `reclaimable_bytes` without modifying records or deleting files.

Purged detection crops remain inspectable across **Detection History**, **Stored Record** modal, and **Tracking Timeline** with `"Evidence purged per retention policy"` (or `"Evidence missing on storage"` when marked missing), without broken `<img>` elements.

---

## 3. Admin Permanent Person Erasure (`backend/app/services/erasure_service.py`)

Only users with `role == 'admin'` can access `GET /api/persons/{id}/erase/preview`, `POST /api/persons/{id}/erase`, or the UI **Erase all data** action (hidden from Operators; API returns `403`).

### Requirements & Flow

1. **Preview**: Shows impact counts (`embeddings_count`, `media_count`, `detections_count`, `reviews_count`, `track_links_count`).
2. **Confirmation**: Requires `confirm_case_ref == person.case_ref`, `reason_category` in `{request, error_entry, court_order, test_data, retention_policy, other}`, and `len(reason.strip()) >= 10`.
3. **Atomic DB Erasure (`BEGIN IMMEDIATE`)**:
   - Captures related `face_embeddings`, `detections`, `track_events`, orphan `tracks` (only unreferenced tracks), linked `alerts` (`potential_match` alerts referencing deleted detections or `person_id`), and referenced `media_objects`.
   - Marks affected `media_objects` `delete_state='pending'`, deletes `alerts`, `track_events`, orphan `tracks`, `detection_reviews`, `detections`, `face_embeddings`, and `persons`.
   - Scrubs prior `audit_logs` rows whose `entity_id` or JSON `details` referenced `person_id`, `case_ref`, or `display_name`.
4. **Gallery & Media Cleanup**: Calls `gallery_cache.invalidate()` so subsequent frames never match the erased identity, then purges physical files via `purge_pending_media_sync`.
5. **WAL Checkpoint + Raw SQLite Byte Verification**:
   - Runs `PRAGMA wal_checkpoint(TRUNCATE)`. Because `PRAGMA secure_delete=ON` overwrites freed B-Tree space with zeros, freed pages are scrubbed automatically; if UTF-8 bytes of `case_ref` or `display_name` (when >= 4 chars) still appear in `.db` or `.db-wal`, a full `VACUUM` + checkpoint runs as fallback.
   - Records `db_verified_clean` and `raw_bytes_verified_clean` booleans on a **non-PII `ErasureRecord` tombstone** (`ERASE-000001`, `reason_category`, `reason="redacted"`—validated free-text justification is never written to SQLite/WAL—counts including `alerts_deleted`, admin ID) and an `audit_logs` entry containing zero personal data or storage keys. Similarly, `report_exports` stores `reason_category` and `note="redacted"` (or `NULL` when omitted) with zero export note text, person identifiers, or stored report files.

---

## 4. `detection_samples` Lifecycle, Retention, Integrity & Erasure Rules

**Lifecycle Rule:** `detection_samples` rows exist **only** to replay detection boxes and classifications over their source video (`GET /api/videos/{media_id}/overlay`). They are deleted **only**:

1. **(a) With their `Detection` row:** Deleted in the same write transaction when a detection row is purged by `retention_service` (`RETENTION_DETECTIONS_DAYS` / policy `detections_days > 0`, default `0` = keep) or permanently removed during person erasure (`erasure_service`).
2. **(b) When their source video is purged or removed:** Deleted in the same transaction (before detaching `processing_sessions.upload_media_id`) when retention purges expired/pending/failed/purged videos (`media_type='video'`) or when an admin removes a video via `DELETE /api/videos/{media_id}` (`video_service.delete_video`). Even a crash between commit and physical file unlink leaves zero remaining samples for that video.
3. **(c) When orphaned:** Deleted idempotently during retention execution (`detection_id` missing from `detections`, `kind IN ('candidate','uncertain')` with `detection_id IS NULL`, or missing/detached source session/video).
4. **Evidence-crop-only purge preservation:** Expiring only the encrypted detection crop (`detections.evidence_state = 'purged'`, `detections.media_id = NULL`) does **not** delete `detection_samples` while the `Detection` row and active source video still exist.

### Retention Dry-Run, Execute, Backup, Integrity & Erasure Coverage
- **Retention Dry-Run & Execute (`retention_service.py`):** Reports `candidates.samples_to_delete` with per-reason counts (`with_detections`, `with_video`, `orphaned`, `total`) without mutating DB or files on dry-run; executes parent and sample deletes atomically in the same transaction; records non-PII counts only in `retention_runs` and `audit_logs`; enforces `403` for operators.
- **Backup & Restore (`ops/backup.py`):** Encrypted backup archives include `detection_samples` and source video media; restored databases preserve exact rows, `PRAGMA foreign_key_check` clean, and serve `GET /api/videos/{media_id}/overlay`.
- **Integrity Verification (`integrity_service.py`):** Performs 7 read-only `detection_samples` checks (missing detection, `person_id`/`camera_id` mismatch with detection, missing `processing_session`, invalid `kind`, invalid normalized bbox outside `0..1` or non-positive width/height, negative/non-finite `video_time_ms`, missing/purged source video), setting `healthy = False` and returning counts plus sample IDs (zero PII) without modifying the database.
- **Person Erasure (`erasure_service.py`):** Counts linked samples in `/api/persons/{id}/erase/preview` (`samples_count`), deletes samples linked by `person_id` or `detection_id`, records `samples_deleted` in `erasure_records` (migration `0012`) and `audit_logs`, checkpoints WAL (`PRAGMA secure_delete = ON` + `wal_checkpoint(TRUNCATE)`), and verifies zero marker residue across `.db` and `-wal`.
