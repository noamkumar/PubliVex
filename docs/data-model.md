# PubliVex — Data Model & SQLite Schema Reference

PubliVex persists operational, enrollment, processing, candidate detection, human review, tracking, retention, erasure, and integrity metadata in **SQLite (WAL mode)** on a single API worker (`--workers 1`). Binary assets (reference face JPEGs, detection evidence crops, and uploaded video clips) live in `MediaStore` (`LocalMediaStore`) referenced by UUID-based `media_objects.storage_key`.

---

## Timestamp & Collation Conventions

- **`UTCTimestamp` (`app/database/base.py`)**: All timestamp columns store fixed-width 27-character UTC ISO-8601 strings in SQLite (`YYYY-MM-DDTHH:MM:SS.ffffffZ`) and return timezone-aware `datetime(..., tzinfo=timezone.utc)` objects in Python. Lexicographical SQL sorting and range filters match chronological UTC order exactly.
- **`casefold(text)` SQLite UDF**: Registered deterministically on every connection for Unicode-correct case-insensitive search (`unicode_casefold_contains`), combined with `escape_like` to treat `%`, `_`, and `\` literally.

---

## Entity Relationship Overview

```mermaid
erDiagram
    users ||--o{ persons : creates
    users ||--o{ processing_sessions : starts
    users ||--o{ detection_reviews : reviews
    users ||--o{ erasure_records : authorizes
    facilities ||--o{ locations : contains
    locations ||--o{ locations : parent_of
    locations ||--o{ cameras : hosts
    cameras ||--o| video_sources : configures
    cameras ||--o{ camera_assignments : assigns
    cameras ||--o{ stream_sessions : streams
    cameras ||--o{ processing_sessions : processes
    media_objects ||--o| video_sources : backs_upload
    media_objects ||--o{ face_embeddings : source_for
    media_objects ||--o{ detections : evidences
    persons ||--o{ face_embeddings : owns
    persons ||--o{ detections : candidate_for
    processing_sessions ||--o{ detections : emits
    processing_sessions ||--o{ tracks : tracks_locally
    tracks ||--o{ track_events : groups
    detections ||--o{ track_events : links
    detections ||--o{ detection_reviews : audited_by
```

---

## Tables, Foreign Keys, CHECK Constraints & Indexes

| Table | Purpose & Key Columns | Foreign Keys (`ondelete`) & Constraints | Key Indexes |
| --- | --- | --- | --- |
| `users` | Auth accounts (`id`, `username`, `display_name`, `password_hash`, `role`, `is_active`, `must_change_password`, `password_changed_at`, `last_login_at`, `camera_scope`, `created_at`) | `ck_users_role` (`admin`/`operator`), `ck_users_camera_scope` (`all`/`restricted`) | `ix_users_username` (unique) |
| `user_permissions` | Operator capability grants (`user_id`, `permission`) | `user_id -> users.id (CASCADE)`; `ck_user_permissions_permission` (`biometric_view`, `enroll`, `review`, `processing_control`) | PK `(user_id, permission)`, `ix_user_permissions_user_id` |
| `user_camera_access` | Explicit camera allow-list for `restricted` operators (`user_id`, `camera_id`) | `user_id -> users.id (CASCADE)`, `camera_id -> cameras.id (CASCADE)` | PK `(user_id, camera_id)`, `ix_user_camera_access_user_id`, `ix_user_camera_access_camera_id` |
| `auth_sessions` | Revocable server-side sessions (`id`, `user_id`, `created_at`, `expires_at`, `last_seen_at`, `revoked_at`, `revoke_reason`, `user_agent`) | `user_id -> users.id (CASCADE)`; `ck_auth_sessions_revoke_reason` | `ix_auth_sessions_user_id`, `ix_auth_sessions_expires_at`, `ix_auth_sessions_user_revoked` |
| `auth_failures` | Brute-force lockout sliding-window counters (`id`, `username_sha256`, `ip_address`, `failed_at`, `unlocked_at`) | Timed/manual unlock window | `ix_auth_failures_user_time`, `ix_auth_failures_ip_time`, `ix_auth_failures_failed_at` |
| `authorization_records` | Operational legal authorization records (`id`, `facility_id`, `purpose`, `legal_basis_ref`, `authorizing_organization`, `valid_from`, `valid_until`, `status`, `created_by`, `created_at`, `revoked_by`, `revoked_at`, `note`) | `facility_id -> facilities.id (RESTRICT)`, `created_by/revoked_by -> users.id (SET NULL)`; `ck_authorization_records_status` | `ix_authorization_records_facility_id`, `ix_authorization_records_fac_status_until` |
| `facilities` | Top-level sites (`id`, `name`, `facility_type`, `address_label`, `created_at`) | `name` unique | `ix_facilities_name` |
| `locations` | Hierarchical buildings/floors/zones (`id`, `facility_id`, `parent_id`, `name`, `location_type`, `map_x`, `map_y`, `is_active`) | `facility_id -> facilities.id (RESTRICT)`, `parent_id -> locations.id (RESTRICT)` | `ix_locations_facility_id`, `ix_locations_parent_id` |
| `protected_configs` | Fernet-encrypted camera credentials (`id`, `ciphertext`, `created_at`) | Referenced by `video_sources` | PK `id` |
| `media_objects` | Tracked media inventory (`id`, `storage_key`, `media_type`, `mime_type`, `size_bytes`, `checksum`, `is_encrypted`, `is_active`, `delete_state`, `deleted_at`, `purge_reason`, `title`, `recording_started_at`, `recording_time_unknown`, `metadata_json`, `created_at`) | `ck_media_objects_media_type`, `ck_media_objects_delete_state` (`active`/`pending`/`purged`/`failed`), `ck_media_objects_size_nonneg` (`size_bytes >= 0`) | `ix_media_objects_storage_key` (unique), `ix_media_objects_delete_state (delete_state, deleted_at)`, `ix_media_objects_type_state_created (media_type, delete_state, created_at)` |
| `cameras` | Registered CCTV/MOBILE cameras (`id`, `camera_code`, `original_code`, `name`, `source_type`, `source_mode`, `location_id`, `is_enabled`, `is_system`, `status`, `clock_offset_seconds`, `clock_note`, `deleted_at`, `deleted_by`) | `location_id -> locations.id (RESTRICT)`, `deleted_by -> users.id (SET NULL)`; `ck_cameras_source_type`, `ck_cameras_source_mode`, `ck_cameras_status`, `ck_cameras_clock_offset` (`[-86400, 86400]`) | `ix_cameras_camera_code` (unique), `ix_cameras_location_id`, `ix_cameras_is_system`, `ix_cameras_deleted_at` |
| `video_sources` | Ingestion config (`id`, `camera_id`, `protocol`, `masked_url`, `has_credentials`, `protected_config_ref`, `upload_media_id`, `sample_fps`, `max_frame_side`, `enabled`) | `camera_id -> cameras.id (CASCADE)`, `protected_config_ref -> protected_configs.id (SET NULL)`, `upload_media_id -> media_objects.id (SET NULL)`; `ck_video_sources_protocol` | `camera_id` (unique) |
| `camera_assignments` | Operator access for `MOBILE` cameras (`id`, `camera_id`, `user_id`, `assigned_by`, `assigned_at`) | `camera_id -> cameras.id (CASCADE)`, `user_id -> users.id (CASCADE)`, `assigned_by -> users.id (SET NULL)`; `uq_camera_assignments_camera_user` | `ix_camera_assignments_camera_id`, `ix_camera_assignments_user_id` |
| `stream_sessions` | Mobile WebRTC stream sessions (`id`, `camera_id`, `user_id`, `status`, `started_at`, `ended_at`, `frames_received`, `reconnect_count`) | `camera_id -> cameras.id (CASCADE)`, `user_id -> users.id (RESTRICT)`; `ck_stream_sessions_status` | `ix_stream_sessions_camera_status`, `ix_stream_sessions_started_at` |
| `persons` | Enrolled/archived case profiles (`id`, `case_ref`, `display_name`, `case_type`, `notes`, `status`, `created_by`, `created_at`, `updated_at`) | `created_by -> users.id (RESTRICT)`; `ck_persons_case_type`, `ck_persons_status` (`active`, `inactive`, `archived`, `resolved`) | `uq_persons_case_ref_lower` (`lower(case_ref)` unique), `ix_persons_status` |
| `face_embeddings` | Encrypted CNN reference vectors (`id`, `person_id`, `vector_data`, `dimension`, `model_name`, `source_media_id`, `enrolled_by`, `authorization_confirmed`, `is_active`, `created_at`, `deactivated_at`) | `person_id -> persons.id (CASCADE)`, `source_media_id -> media_objects.id (RESTRICT)`, `enrolled_by -> users.id (RESTRICT)`; `ck_face_embeddings_auth_confirmed`, `ck_face_embeddings_dimension_pos` | `ix_face_embeddings_person_active`, partial unique `uq_face_embeddings_one_active_per_person` (`WHERE is_active = 1`) |
| `processing_sessions` | Video ingestion & matching worker telemetry (`id`, `camera_id`, `upload_media_id`, `source_type`, `source_mode`, `status`, `sample_fps`, `max_frame_side`, `recording_started_at`, `started_by`, analysis & tracker counters) | `camera_id -> cameras.id (CASCADE)`, `upload_media_id -> media_objects.id (SET NULL)`, `started_by -> users.id (RESTRICT)`; `ck_processing_sessions_*` | `ix_processing_sessions_camera_status`, `ix_processing_sessions_started_at`, `ix_processing_sessions_upload_media_id`, partial unique `uq_processing_sessions_one_active_per_camera` |
| `detection_samples` | Persisted per-frame replay bounding-box & classification samples (`id`, `processing_session_id`, `camera_id`, `person_id`, `detection_id`, `video_time_ms`, `frame_index`, `kind`, `score`, `ambiguous`, `uncertain`, `bbox_x1..bbox_y2`, `created_at`). Exists **only** to replay boxes over the source video: deleted (a) with its `detections` row, (b) when its source video is purged/removed, or (c) when orphaned; kept across evidence-crop-only purges | `processing_session_id -> processing_sessions.id (CASCADE)`, `camera_id -> cameras.id (CASCADE)`, `person_id -> persons.id (SET NULL)`, `detection_id -> detections.id (SET NULL)`; `ck_detection_samples_kind` (`candidate`/`uncertain`/`no_match`/`low_quality`), non-negative time/frame checks | `ix_detection_samples_session_time`, `ix_detection_samples_camera_id`, `ix_detection_samples_person_id`, `ix_detection_samples_detection_id` |
| `detections` | Candidate match events (`id`, `person_id`, `case_ref_snapshot`, `camera_id`, `location_id`, `processing_session_id`, `media_id`, `evidence_state`, timestamps, scores, `review_status`, `reviewed_by`) | `person_id -> persons.id (SET NULL)`, `camera_id -> cameras.id (CASCADE)`, `location_id -> locations.id (SET NULL)`, `processing_session_id -> processing_sessions.id (CASCADE)`, `media_id -> media_objects.id (SET NULL)`; `ck_detections_*` | `ix_detections_sort_time_id` (`coalesce(event_time, ingested_at), id`), `ix_detections_person_time_id`, `ix_detections_review_created`, `ix_detections_cam_status_score`, `ix_detections_score_status`, `ix_detections_dedup`, `ix_detections_person_id`, `ix_detections_camera_id` |
| `tracks` | Within-camera session visual tracks (`id`, `processing_session_id`, `camera_id`, `local_track_id`, `frame_count`, `started_at`, `ended_at`); **never stores `person_id`** | `processing_session_id -> processing_sessions.id (CASCADE)`, `camera_id -> cameras.id (CASCADE)`; `uq_tracks_session_local_id`, `ck_tracks_frame_count_pos` | `ix_tracks_camera_time` |
| `track_events` | Links `Track` and `Detection` (`id`, `track_id`, `detection_id`, `created_at`) | `track_id -> tracks.id (CASCADE)`, `detection_id -> detections.id (CASCADE)`; `uq_track_events_track_detection` | `ix_track_events_track_id`, `ix_track_events_detection_id` |
| `detection_reviews` | Append-only human review log (`id`, `detection_id`, `reviewer_id`, `decision`, `reason`, `previous_status`, `created_at`) | `detection_id -> detections.id (CASCADE)`, `reviewer_id -> users.id (RESTRICT)`; `ck_detection_reviews_decision`, `ck_detection_reviews_prev_status` | `ix_detection_reviews_detection_id`, `ix_detection_reviews_reviewer_id` |
| `system_settings` | JSON key/value settings (`key`, `value_json`, `updated_by`, `updated_at`), e.g. matching, retention, calibration, last integrity run | `updated_by -> users.id (SET NULL)` | PK `key` |
| `audit_logs` | Non-PII operational audit records (`id`, `user_id`, `action`, `entity_type`, `entity_id`, `event_time`, `details`) | `user_id -> users.id (SET NULL)` | `ix_audit_logs_event_time`, `ix_audit_logs_action`, `ix_audit_logs_user_id` |
| `erasure_records` | Non-PII proof tombstones (`id`, `erasure_ref`, `entity_type`, `erased_person_id`, `erased_camera_id`, `erased_by`, `reason_category`, `reason` always `'redacted'`, entity counts including `samples_deleted`, `sessions_deleted`, `videos_marked`, `db_verified_clean`, `raw_bytes_verified_clean`, `created_at`) | `erased_by -> users.id (RESTRICT)`; `ck_erasure_records_entity_type`, `ck_erasure_records_reason_category`, `ck_erasure_records_reason_redacted` | `ix_erasure_records_erasure_ref` (unique), `ix_erasure_records_erased_by`, `ix_erasure_records_created_at` |
| `retention_runs` | History of retention evaluations/executions (`id`, `run_type`, `triggered_by`, `started_at`, `ended_at`, `status`, `candidates_json`, `purged_counts_json`, `error_message`, `dry_run`, `created_at`) | `triggered_by -> users.id (SET NULL)`; `ck_retention_runs_run_type`, `ck_retention_runs_status` | `ix_retention_runs_started_at` |
| `alerts` | Potential-match & camera-offline alerts (`id`, `alert_type`, `priority`, `severity`, `status`, `resolution`, `dedup_key`, `occurrence_count`, `last_occurrence_at`, `payload_json`, `detection_id` nullable, `camera_id`, `person_id`, `acknowledged_by`, `acknowledged_at`, `resolved_by`, `resolved_at`, `notes`) | `detection_id -> detections.id (CASCADE)`, `camera_id -> cameras.id (CASCADE)`, `person_id -> persons.id (SET NULL)`, `acknowledged_by -> users.id (SET NULL)`, `resolved_by -> users.id (SET NULL)`; `ck_alerts_alert_type`, `ck_alerts_priority`, `ck_alerts_status`, `ck_alerts_occurrence_pos`, `ck_alerts_resolution` | `ix_alerts_status_created`, `ix_alerts_dedup_status`, `ix_alerts_cam_type_status`, partial unique `uq_alerts_one_potential_match_per_detection` |
| `report_exports` | Non-PII export audit metadata (`id`, `user_id`, `report_type`, `format`, `filter_keys`, `row_count`, `include_photos`, `include_names`, `reason_category`, `note` always `'redacted'` or `NULL`, `file_sha256`, `created_at`) — **never stores the file** | `user_id -> users.id (RESTRICT)`; `ck_report_exports_report_type`, `ck_report_exports_format`, `ck_report_exports_row_count_nonneg`, `ck_report_exports_reason_category`, `ck_report_exports_note_redacted` | `ix_report_exports_created_at`, `ix_report_exports_user_id` |

---

## Migration `0007_phase8_storage_retention`

- Enabled `render_as_batch=True` in `app/database/alembic/env.py` for full SQLite constraint/column alteration support.
- `upgrade()` normalizes legacy data first (`'error' -> 'failed'` on `processing_sessions.status`, legacy `media_type` aliases, clock offset clamping to `[-86400, 86400]`, and normalizing all datetime strings via `format_utc_iso_micros`), recreates partial/expression unique indexes across SQLite batch table rebuilds, makes `detections.media_id` nullable (`ondelete="SET NULL"`), adds `evidence_state`, `media_objects.{delete_state,deleted_at,purge_reason}`, performance indexes, CHECK constraints, and Phase 8 tables (`alerts`, `erasure_records`, `retention_runs`).
- `downgrade()` drops Phase 8 tables/indexes, removes purged `media_id IS NULL` rows incompatible with the pre-Phase-8 `NOT NULL` FK, and restores revision `0006_phase7_tracking_timeline`.

---

## Migration `0008_phase9_ops_maps_reports`

- `upgrade()` expands `ck_media_objects_media_type` to permit `'floor_plan'`, creates `floor_plans`, `camera_placements`, and `report_exports`, makes `alerts.detection_id` nullable (`ON DELETE CASCADE`) for `camera_offline` alerts, maps any legacy `'dismissed'` statuses to `'resolved'`, adds `alert_type`, `priority`, `dedup_key`, `occurrence_count`, `last_occurrence_at`, `payload_json`, `resolved_by`, `resolved_at`, `resolution`, and creates deduplication indexes (`uq_alerts_one_potential_match_per_detection`, `ix_alerts_dedup_status`, `ix_alerts_cam_type_status`).
- `downgrade()` deletes `camera_offline` / null-`detection_id` alerts, restores non-null `alerts.detection_id`, drops Phase 9 indexes/tables, and restores `ck_media_objects_media_type` cleanly back to `0007_phase8_storage_retention`.

---

## Migration `0009_phase9_tombstone_redaction`

- `upgrade()` rewrites any existing `erasure_records.reason` to `'redacted'`, replaces `ck_erasure_records_reason_min_len` with `ck_erasure_records_reason_redacted` (`reason = 'redacted'`), rewrites any non-null `report_exports.note` to `'redacted'`, replaces `ck_report_exports_note_len` with `ck_report_exports_note_redacted` (`note IS NULL OR note = 'redacted'`), and explicitly ensures all indexes on both tables (`ix_erasure_records_*`, `ix_report_exports_*`) survive SQLite batch table rebuilds. Requests still validate typed erasure `reason >= 10` characters in memory without writing it to SQLite/WAL.
- `downgrade()` restores `ck_report_exports_note_len` and `ck_erasure_records_reason_min_len` cleanly back to `0008_phase9_ops_maps_reports`.

---

## Migration `0010_phase10a_security_hardening`

- `upgrade()` adds `display_name`, `must_change_password`, `password_changed_at`, `last_login_at`, and `camera_scope` (`all`/`restricted`) to `users`, recreates `ix_users_username` after batch rebuild, creates `user_permissions`, `user_camera_access`, `auth_sessions`, `auth_failures`, and `authorization_records`, and grants existing operator accounts default `camera_scope='all'` plus all four operator permissions.
- `downgrade()` removes the Phase 10A tables/indexes and user security columns cleanly back to `0009_phase9_tombstone_redaction`.

---

## Migration `0011_phase10u1_video_processing`

- `upgrade()` adds `title`, `recording_started_at`, `recording_time_unknown` (`server_default=1`), and `metadata_json` to `media_objects`, adds nullable `processing_sessions.upload_media_id` (`FK -> media_objects.id ON DELETE SET NULL`, `ix_processing_sessions_upload_media_id`), ensures `ix_media_objects_storage_key` and partial unique `uq_processing_sessions_one_active_per_camera` survive SQLite batch table rebuilds, and creates `detection_samples` with indexes `ix_detection_samples_session_time`, `ix_detection_samples_camera_id`, `ix_detection_samples_person_id`, and `ix_detection_samples_detection_id`.
- `downgrade()` drops `detection_samples` and its indexes, drops `processing_sessions.upload_media_id` and its FK/index, drops the U1 `media_objects` metadata columns, and restores `ix_media_objects_storage_key` and `uq_processing_sessions_one_active_per_camera` cleanly back to `0010_phase10a_security_hardening`.

---

## Migration `0012_detection_samples_erasure` & `detection_samples` Lifecycle

- `upgrade()` adds `erasure_records.samples_deleted` (`INTEGER NOT NULL DEFAULT 0`) using `batch_alter_table` and explicitly ensures `erasure_records`, `media_objects`, `persons`, `detections`, and `processing_sessions` indexes survive rebuilds.
- `downgrade()` drops `erasure_records.samples_deleted` and restores `0011_phase10u1_video_processing`.
- **`detection_samples` Lifecycle Rule**: Rows exist solely for overlay replay over their source video (`GET /api/videos/{media_id}/overlay`) and are deleted only: **(a)** with their linked `Detection` row (via person erasure or `RETENTION_DETECTIONS_DAYS`), **(b)** in the same DB transaction when their source video is marked/purged (`retention_service` or `video_service.delete_video`), or **(c)** when orphaned (missing detection/session). Evidence-crop-only purges (`evidence_state='purged'`) do **not** delete `detection_samples` while both the `Detection` row and source video remain.

---

## Migration `0013_phase10u2_overlays_ocr_profiles`

- **`cameras.is_system`** (`BOOLEAN NOT NULL DEFAULT 0`): Marks lazily allocated virtual system cameras (`OFFLINE-VIDEO-1..8` under the `"Offline videos"` facility) so normal `/api/cameras` listings omit them while direct edits/uploads/camera-starts reject with `403 SYSTEM_CAMERA_READONLY`.
- **`face_embeddings` Multi-Photo Index Update**: Drops single-active-embedding partial unique index (`uq_face_embeddings_one_active_per_person`) so up to `MAX_REFERENCE_PHOTOS = 5` active embeddings per person can coexist across angles/lighting, indexed via non-unique `ix_face_embeddings_person_active`.
- **`processing_sessions` Dual-Class & OCR Columns**:
  - Replaces `uq_processing_sessions_one_active_per_camera` with split indexes `uq_processing_sessions_one_active_live_per_camera` (`upload_media_id IS NULL`) and `uq_processing_sessions_one_active_video_per_pair` (`(camera_id, upload_media_id)` where `upload_media_id IS NOT NULL`), allowing concurrent `live_paced` + `batch` sessions.
  - Adds `session_mode` (`'batch' | 'live_paced'`), `match_profile` (`'strict' | 'balanced' | 'cctv_relaxed' | NULL`), `ocr_enabled`, `ocr_roi_json`, `ocr_date_format`, `ocr_timezone`, `ocr_verdict`, and `ocr_fit_json`.
- **`detections` OCR & Context Crop Metadata**:
  - Adds nullable `time_meta_json` recording OCR provenance (`source='direct' | 'interpolated' | 'ocr_unverified_fallback' | 'unreadable_fallback'`, raw text/confidence, timezone, `clock_offset_seconds`).
  - Expands `timestamp_source` / check handling to include `'video_overlay_ocr'`.
  - Context crops (`EVIDENCE_CONTEXT_MARGIN = 1.0`, max `640px`) store crop-relative normalized face bounds inside `detections.bbox_json.crop_bbox_norm`.
- **`downgrade()`** cleanly restores unique single-active constraints/indexes (deactivating redundant active embeddings if downgraded) back to `0012_detection_samples_erasure`.

---

## Migration `0014_phase10u3_camera_delete_drop_floorplans`

- **`cameras` Archive Delete Columns**: Adds nullable `original_code`, `deleted_at`, and `deleted_by` (`FK -> users.id ON DELETE SET NULL`), plus `ix_cameras_deleted_at`. Archiving a camera stops active sessions (`end_reason = 'camera_deleted'`), clears assignments & access scope, stores the original code in `original_code`, renames `camera_code` to `__DEL_<id>_<hex>` so the ID is free for reuse, and keeps historical detections tagged `"(deleted camera)"`.
- **`erasure_records` Camera Erasure Support**: Adds `entity_type` (`'person' | 'camera'`), nullable `erased_person_id` / `erased_camera_id`, `sessions_deleted`, and `videos_marked` so permanent admin camera erasure writes non-PII tombstones (counts & refs only) and purges all detections, snapshots, samples, tracks, alerts, sessions, and camera-scoped videos.
- **Complete Legacy Asset Removal**: Queues any pre-existing legacy layout media rows as `delete_state = 'pending'` (`media_type = 'legacy_asset'`, `metadata_json.legacy_subdir`) for file purge, drops the two legacy spatial tables (`camera_placements` and `floor_plans` in FK-safe order), and updates `ck_media_objects_media_type` & canonical schema expectations.
- **`downgrade()`** recreates the empty legacy tables and removes the `0014` camera archive and erasure extensions cleanly back to `0013_phase10u2_overlays_ocr_profiles`.

---

## Migration `0015_phase10u4_u4_updates`

- **High-Scale Indexing (100k+ SQLite Query Optimization)**:
  - Creates `ix_detections_created_id` (`detections(created_at, id)`), `ix_detections_event_created_id` (`detections(event_time, created_at, id)`), and `ix_alerts_created_id` (`alerts(created_at, id)`), eliminating `USE TEMP B-TREE` full scans on `newest`/`oldest` unknown-last queries and alert feeds while ensuring existing expression/partial indexes survive SQLite operations.
- **One-Time Demo `review_policy` Normalization**:
  - When `DEPLOYMENT_MODE != 'operational'`, updates any legacy `system_settings` row with `key = 'review_policy'` and value `'optional'` -> `'off'`, and writes a non-PII counts-only `AuditLog` entry (`action = 'review_policy_migrated'`, `details = {"old": "optional", "new": "off", "converted_count": 1}`).
- **`downgrade()`** drops `ix_alerts_created_id`, `ix_detections_event_created_id`, and `ix_detections_created_id`, restoring `0014_phase10u3_camera_delete_drop_floorplans`.
