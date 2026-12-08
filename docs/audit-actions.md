# PubliVex Audit Action Constants

Generated directly from `AUDIT_ACTION_CATALOG` in `backend/app/services/audit_service.py`.

| Action Constant | Category | Meaning & PII Policy |
| --- | --- | --- |
| `AUTHORIZATION_RECORD_CREATED` | Authorization | Admin created facility legal authorization record (record id & facility id only). |
| `AUTHORIZATION_RECORD_REVOKED` | Authorization | Admin revoked active facility authorization record. |
| `CAMERA_CREATED` | Facilities & Cameras | Camera source registered (credentials encrypted, redacted from logs). |
| `CAMERA_DISABLED` | Facilities & Cameras | Camera disabled by admin. |
| `CAMERA_ENABLED` | Facilities & Cameras | Camera enabled by admin. |
| `CAMERA_OPERATORS_UPDATED` | Facilities & Cameras | Mobile operator assignments updated on camera. |
| `CAMERA_PROCESSING_SETTINGS_UPDATED` | Facilities & Cameras | Per-camera ingestion sampling/resolution settings updated. |
| `CAMERA_SOURCE_UPLOADED` | Facilities & Cameras | Recorded video file uploaded and attached to camera. |
| `CAMERA_STREAM_RELEASED` | Facilities & Cameras | Active mobile stream forcefully released by admin. |
| `CAMERA_TESTED` | Facilities & Cameras | Camera connectivity probe executed. |
| `CAMERA_UPDATED` | Facilities & Cameras | Camera configuration updated (secrets never logged). |
| `FACILITY_CREATED` | Facilities & Cameras | Facility created. |
| `FACILITY_UPDATED` | Facilities & Cameras | Facility updated. |
| `LOCATION_CREATED` | Facilities & Cameras | Facility location hierarchy node created. |
| `LOCATION_DELETED` | Facilities & Cameras | Facility location node removed. |
| `LOCATION_UPDATED` | Facilities & Cameras | Facility location node updated or deactivated. |
| `LOGIN_FAILED` | Authentication | Failed login attempt with sha256 username reference or IP count; never logs secrets. |
| `LOGIN_LOCKED_OUT` | Authentication | Login rejected with 429 due to username-hash or IP failure threshold (counts only). |
| `LOGIN_SUCCEEDED` | Authentication | Successful login issuing an auth session (actor id & role only). |
| `LOGOUT` | Authentication | Explicit user logout revoking current auth_session and closing open WebSockets. |
| `MOBILE_STREAMS_RECONCILED` | Ingestion & Streams | Stale mobile streams reconciled on startup/shutdown. |
| `MOBILE_STREAM_CONNECTED` | Ingestion & Streams | Mobile WebRTC publisher connected. |
| `MOBILE_STREAM_ENDED` | Ingestion & Streams | Mobile WebRTC publisher stream ended. |
| `MOBILE_STREAM_RECONNECTING` | Ingestion & Streams | Mobile WebRTC publisher entered reconnect grace window. |
| `MOBILE_STREAM_RESUMED` | Ingestion & Streams | Mobile WebRTC publisher resumed existing stream session. |
| `MOBILE_STREAM_STARTED` | Ingestion & Streams | Mobile WebRTC publisher stream initialized. |
| `OPERATIONAL_MODE_GATE_REFUSED` | Authorization | Operational mode blocked un-authorized processing or demo helper command. |
| `PASSWORD_CHANGED` | Authentication | Password changed via /api/auth/change-password; other active sessions revoked. |
| `PERMISSION_DENIED_BIOMETRIC_VIEW` | Access Control | Denied biometric image/thumbnail access (throttled per user+endpoint/5m; ids only). |
| `PROCESSING_COMPLETED` | Ingestion & Streams | Recorded processing session finished. |
| `PROCESSING_COMPLETED_WITH_ERRORS` | Ingestion & Streams | Recorded processing session finished with frame errors. |
| `PROCESSING_FAILED` | Ingestion & Streams | Processing session failed cleanly. |
| `PROCESSING_SESSIONS_RECONCILED` | Ingestion & Streams | Stale processing sessions reconciled on startup/shutdown. |
| `PROCESSING_STARTED` | Ingestion & Streams | Video ingestion/processing session started. |
| `PROCESSING_STOPPED` | Ingestion & Streams | Video ingestion/processing session stopped. |
| `SECURITY_CHECK_RUN` | Security & Configuration | Admin ran configuration & host security verification check. |
| `SESSION_STOPPED_AUTHORIZATION_ENDED` | Authorization | Active processing session stopped because facility authorization expired or was revoked. |
| `SIGNALING_REJECTED` | Ingestion & Streams | Invalid or unauthorized mobile WebRTC signaling rejected. |
| `USER_CREATED` | User Management | Admin created a user account (role, permissions, camera_scope field names only). |
| `USER_DEACTIVATED` | User Management | Admin deactivated user account and revoked all active sessions. |
| `USER_PASSWORD_RESET` | User Management | Admin reset user password to a one-time temporary hash with must_change_password=True. |
| `USER_SESSIONS_REVOKED` | User Management | Admin revoked all active sessions for target user and disconnected WebSockets. |
| `USER_UNLOCKED` | User Management | Admin cleared active login lockout window for target user. |
| `USER_UPDATED` | User Management | Admin updated user profile/role/permissions/scope (changed_fields list only). |
| `WS_TICKET_ISSUED` | WebSockets | Short-lived single-use WebSocket ticket minted for authenticated user. |
| `alert_acknowledged` | Alerts & Notifications | Alert acknowledged by operator/admin. |
| `alert_created` | Alerts & Notifications | Alert created inside detection SAVEPOINT or health monitor (PII-free). |
| `alert_grouped` | Alerts & Notifications | Repeated alert grouped within cooldown window. |
| `alert_recovered` | Alerts & Notifications | Camera offline alert auto-resolved on stream recovery. |
| `alert_reopened` | Alerts & Notifications | Alert reopened upon review overturn. |
| `alert_resolved` | Alerts & Notifications | Alert resolved manually or via human detection review. |
| `alert_review_overturned` | Alerts & Notifications | Previously verified detection overturned inside alert linkage. |
| `alerts_acknowledged_all` | Alerts & Notifications | Bulk alert acknowledgement recorded (count and filter type only). |
| `analysis_started` | Face Analysis | Live/recorded analysis scheduler session attached. |
| `analysis_stopped` | Face Analysis | Analysis scheduler session detached. |
| `backup_created` | Backup & Integrity | Encrypted offline backup bundle created. |
| `backup_restored` | Backup & Integrity | Encrypted backup restored to target DB and storage. |
| `camera_clock_updated` | Facilities & Cameras | Camera clock calibration offset/note updated. |
| `camera_deleted` | Facilities & Cameras | Admin archived/deleted a camera while keeping historical detections (IDs and counts only). |
| `camera_erased` | Storage & Retention | Admin permanently erased a camera and all linked detections, samples, tracks, alerts, and videos. |
| `db_maintenance_executed` | Backup & Integrity | SQLite WAL checkpoint/VACUUM/ANALYZE maintenance executed. |
| `demo_quick_phone_started` | Demo Experience | Staff prepared DEMO-PHONE stream in waiting_for_source state. |
| `demo_quick_video_cleared` | Demo Experience | Staff stopped and cleared Quick Start demo video media. |
| `demo_quick_video_started` | Demo Experience | Staff uploaded and started Quick Start local video demo (IDs/sizes only). |
| `detection_evidence_viewed` | Biometrics | Authorized user viewed detection evidence crop. |
| `detection_review` | Human Review | Authorized user verified/rejected candidate detection or overturned prior decision. |
| `engine_warmup` | Face Analysis | InsightFace ONNX engine warmed up and calibrated metadata loaded. |
| `enroll_rejected` | Biometrics | Enrollment photo rejected by quality gates or duplicate guard. |
| `face_analysis_run` | Biometrics | Stateless single-photo enrollment quality analysis run. |
| `integrity_checked` | Backup & Integrity | SQLite + MediaStore integrity check completed. |
| `integrity_mark_missing` | Backup & Integrity | Detections with missing media files flagged as evidence_state='missing'. |
| `live_overlay_settings_changed` | Administration | Admin updated live video overlay display settings. |
| `matching_settings_changed` | Administration | Admin updated provisional matching/calibration settings. |
| `models_reextracted` | Administration | Admin re-extracted reference face embeddings for active model. |
| `person_created` | Biometrics | Person profile created and initial face embedding enrolled (vectors never logged). |
| `person_deactivated` | Biometrics | Person profile deactivated (preserved for read-only audit/history). |
| `person_enrolled` | Biometrics | Primary face embedding enrolled on existing profile. |
| `person_erased` | Storage & Retention | Admin irreversibly erased all biometric data, detections, and files for a person. |
| `person_list` | Biometrics | Enrolled persons list queried (counts only). |
| `person_photo_added` | Biometrics | Additional active reference face photo added to existing profile. |
| `person_photo_removed` | Biometrics | Active reference face photo removed from profile (preserving remaining/audit state). |
| `person_reactivated` | Biometrics | Person profile reactivated. |
| `person_reenrolled` | Biometrics | Person re-enrolled replacing active embedding. |
| `person_removed_recognition` | Storage & Retention | Authorized user removed enrolled face embeddings while keeping detection history. |
| `person_timeline_viewed` | Biometrics | Cross-camera person timeline viewed (throttled 60s; IDs only). |
| `person_updated` | Biometrics | Person metadata updated (counts/ids only). |
| `reference_image_viewed` | Biometrics | Authorized user viewed reference face photo or thumbnail. |
| `report_exported` | Reports | Admin exported controlled CSV/PDF report (row count & sha256 only; notes redacted). |
| `retention_dry_run` | Storage & Retention | Admin executed retention dry-run scan. |
| `retention_executed` | Storage & Retention | Admin executed retention purge removing expired rows/files. |
| `retention_policy_updated` | Storage & Retention | Admin updated retention window configuration. |
| `review_policy_changed` | Administration | Admin switched demo review policy between optional, off, and required. |
| `review_policy_migrated` | Administration | Migration converted stored demo review policy from optional to off. |
| `video_deleted` | Video Processing | Uploaded video deleted from library and storage. |
| `video_playback_ticket_issued` | Video Processing | Short-lived media-bound playback ticket issued (throttled; never logs token). |
| `video_reprocess_confirmed` | Video Processing | Confirmed reprocessing of previously analysed uploaded video. |
| `video_selected_active` | Video Processing | Uploaded library video attached to enabled RECORDED camera. |
| `video_stream_viewed` | Video Processing | Recorded video file streamed for authenticated playback (throttled 60s). |
| `video_time_overlay_detected` | Video Processing | On-screen video clock OCR probe executed on uploaded clip. |
| `video_updated` | Video Processing | Video title or recording start timestamp updated (no personal content). |
| `video_uploaded` | Video Processing | Recorded video uploaded to library and probed with ffprobe (media_id & duration only). |
