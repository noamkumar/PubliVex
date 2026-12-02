# PubliVex Phase 8 — Data Model & SQLite Schema Reference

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
| `users` | Auth accounts (`id`, `username`, `password_hash`, `role`, `is_active`, `created_at`) | `ck_users_role`: `role IN ('admin', 'operator')` | `username` (unique) |
| `facilities` | Top-level sites (`id`, `name`, `facility_type`, `address_label`, `created_at`) | `name` unique | `ix_facilities_name` |
| `locations` | Hierarchical buildings/floors/zones (`id`, `facility_id`, `parent_id`, `name`, `location_type`, `map_x`, `map_y`, `is_active`) | `facility_id -> facilities.id (RESTRICT)`, `parent_id -> locations.id (RESTRICT)` | `ix_locations_facility_id`, `ix_locations_parent_id` |
| `protected_configs` | Fernet-encrypted camera credentials (`id`, `ciphertext`, `created_at`) | Referenced by `video_sources` | PK `id` |
| `media_objects` | Tracked media inventory (`id`, `storage_key`, `media_type`, `mime_type`, `size_bytes`, `checksum`, `is_encrypted`, `is_active`, `delete_state`, `deleted_at`, `purge_reason`, `created_at`) | `ck_media_objects_media_type`, `ck_media_objects_delete_state` (`active`/`pending`/`purged`/`failed`), `ck_media_objects_size_nonneg` (`size_bytes >= 0`) | `storage_key` (unique), `ix_media_objects_delete_state (delete_state, deleted_at)`, `ix_media_objects_type_state_created (media_type, delete_state, created_at)` |
| `cameras` | Registered CCTV/MOBILE cameras (`id`, `camera_code`, `name`, `source_type`, `source_mode`, `location_id`, `is_enabled`, `status`, `clock_offset_seconds`, `clock_note`) | `location_id -> locations.id (RESTRICT)`; `ck_cameras_source_type`, `ck_cameras_source_mode`, `ck_cameras_status`, `ck_cameras_clock_offset` (`[-86400, 86400]`) | `camera_code` (unique), `ix_cameras_location_id` |
| `video_sources` | Ingestion config (`id`, `camera_id`, `protocol`, `masked_url`, `has_credentials`, `protected_config_ref`, `upload_media_id`, `sample_fps`, `max_frame_side`, `enabled`) | `camera_id -> cameras.id (CASCADE)`, `protected_config_ref -> protected_configs.id (SET NULL)`, `upload_media_id -> media_objects.id (SET NULL)`; `ck_video_sources_protocol` | `camera_id` (unique) |
| `camera_assignments` | Operator access for `MOBILE` cameras (`id`, `camera_id`, `user_id`, `assigned_by`, `assigned_at`) | `camera_id -> cameras.id (CASCADE)`, `user_id -> users.id (CASCADE)`, `assigned_by -> users.id (SET NULL)`; `uq_camera_assignments_camera_user` | `ix_camera_assignments_camera_id`, `ix_camera_assignments_user_id` |
| `stream_sessions` | Mobile WebRTC stream sessions (`id`, `camera_id`, `user_id`, `status`, `started_at`, `ended_at`, `frames_received`, `reconnect_count`) | `camera_id -> cameras.id (CASCADE)`, `user_id -> users.id (RESTRICT)`; `ck_stream_sessions_status` | `ix_stream_sessions_camera_status`, `ix_stream_sessions_started_at` |
| `persons` | Enrolled/archived case profiles (`id`, `case_ref`, `display_name`, `case_type`, `notes`, `status`, `created_by`, `created_at`, `updated_at`) | `created_by -> users.id (RESTRICT)`; `ck_persons_case_type`, `ck_persons_status` (`active`, `inactive`, `archived`, `resolved`) | `uq_persons_case_ref_lower` (`lower(case_ref)` unique), `ix_persons_status` |
| `face_embeddings` | Encrypted CNN reference vectors (`id`, `person_id`, `vector_data`, `dimension`, `model_name`, `source_media_id`, `enrolled_by`, `authorization_confirmed`, `is_active`, `created_at`, `deactivated_at`) | `person_id -> persons.id (CASCADE)`, `source_media_id -> media_objects.id (RESTRICT)`, `enrolled_by -> users.id (RESTRICT)`; `ck_face_embeddings_auth_confirmed`, `ck_face_embeddings_dimension_pos` | `ix_face_embeddings_person_active`, partial unique `uq_face_embeddings_one_active_per_person` (`WHERE is_active = 1`) |
| `processing_sessions` | Video ingestion & matching worker telemetry (`id`, `camera_id`, `source_type`, `source_mode`, `status`, `sample_fps`, `max_frame_side`, `recording_started_at`, `started_by`, analysis & tracker counters) | `camera_id -> cameras.id (CASCADE)`, `started_by -> users.id (RESTRICT)`; `ck_processing_sessions_*` | `ix_processing_sessions_camera_status`, `ix_processing_sessions_started_at`, partial unique `uq_processing_sessions_one_active_per_camera` |
| `detections` | Candidate match events (`id`, `person_id`, `case_ref_snapshot`, `camera_id`, `location_id`, `processing_session_id`, `media_id`, `evidence_state`, timestamps, scores, `review_status`, `reviewed_by`) | `person_id -> persons.id (SET NULL)`, `camera_id -> cameras.id (CASCADE)`, `location_id -> locations.id (SET NULL)`, `processing_session_id -> processing_sessions.id (CASCADE)`, `media_id -> media_objects.id (SET NULL)`; `ck_detections_*` | `ix_detections_sort_time_id` (`coalesce(event_time, ingested_at), id`), `ix_detections_person_time_id`, `ix_detections_review_created`, `ix_detections_cam_status_score`, `ix_detections_score_status`, `ix_detections_dedup`, `ix_detections_person_id`, `ix_detections_camera_id` |
| `tracks` | Within-camera session visual tracks (`id`, `processing_session_id`, `camera_id`, `local_track_id`, `frame_count`, `started_at`, `ended_at`); **never stores `person_id`** | `processing_session_id -> processing_sessions.id (CASCADE)`, `camera_id -> cameras.id (CASCADE)`; `uq_tracks_session_local_id`, `ck_tracks_frame_count_pos` | `ix_tracks_camera_time` |
| `track_events` | Links `Track` and `Detection` (`id`, `track_id`, `detection_id`, `created_at`) | `track_id -> tracks.id (CASCADE)`, `detection_id -> detections.id (CASCADE)`; `uq_track_events_track_detection` | `ix_track_events_track_id`, `ix_track_events_detection_id` |
| `detection_reviews` | Append-only human review log (`id`, `detection_id`, `reviewer_id`, `decision`, `reason`, `previous_status`, `created_at`) | `detection_id -> detections.id (CASCADE)`, `reviewer_id -> users.id (RESTRICT)`; `ck_detection_reviews_decision`, `ck_detection_reviews_prev_status` | `ix_detection_reviews_detection_id`, `ix_detection_reviews_reviewer_id` |
| `system_settings` | JSON key/value settings (`key`, `value_json`, `updated_by`, `updated_at`), e.g. matching, retention, calibration, last integrity run | `updated_by -> users.id (SET NULL)` | PK `key` |
| `audit_logs` | Non-PII operational audit records (`id`, `user_id`, `action`, `entity_type`, `entity_id`, `event_time`, `details`) | `user_id -> users.id (SET NULL)` | `ix_audit_logs_event_time`, `ix_audit_logs_action`, `ix_audit_logs_user_id` |
| `erasure_records` | Non-PII proof tombstones (`id`, `erasure_ref`, `erased_person_id`, `erased_by`, `reason_category`, `reason`, entity counts, `db_verified_clean`, `raw_bytes_verified_clean`, `created_at`) | `erased_by -> users.id (RESTRICT)`; `ck_erasure_records_reason_category`, `ck_erasure_records_reason_min_len` | `erasure_ref` (unique), `ix_erasure_records_erased_by`, `ix_erasure_records_created_at` |
| `retention_runs` | History of retention evaluations/executions (`id`, `run_type`, `triggered_by`, `started_at`, `ended_at`, `status`, `candidates_json`, `purged_counts_json`, `error_message`, `dry_run`, `created_at`) | `triggered_by -> users.id (SET NULL)`; `ck_retention_runs_run_type`, `ck_retention_runs_status` | `ix_retention_runs_started_at` |
| `alerts` | Phase 9 schema placeholder (`id`, `detection_id`, `camera_id`, `person_id`, `severity`, `status`, `acknowledged_by`, `notes`) — **unused in Phase 8** | `detection_id -> detections.id (CASCADE)`, `camera_id -> cameras.id (CASCADE)`, `person_id -> persons.id (SET NULL)`, `acknowledged_by -> users.id (SET NULL)` | `ix_alerts_status_created` |

---

## Migration `0007_phase8_storage_retention`

- Enabled `render_as_batch=True` in `app/database/alembic/env.py` for full SQLite constraint/column alteration support.
- `upgrade()` normalizes legacy data first (`'error' -> 'failed'` on `processing_sessions.status`, legacy `media_type` aliases, clock offset clamping to `[-86400, 86400]`, and normalizing all datetime strings via `format_utc_iso_micros`), recreates partial/expression unique indexes across SQLite batch table rebuilds, makes `detections.media_id` nullable (`ondelete="SET NULL"`), adds `evidence_state`, `media_objects.{delete_state,deleted_at,purge_reason}`, performance indexes, CHECK constraints, and Phase 8 tables (`alerts`, `erasure_records`, `retention_runs`).
- `downgrade()` drops Phase 8 tables/indexes, removes purged `media_id IS NULL` rows incompatible with the pre-Phase-8 `NOT NULL` FK, and restores revision `0006_phase7_tracking_timeline`.
