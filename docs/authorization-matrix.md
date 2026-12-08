# Authorization Matrix

Generated automatically by `python -m app.cli authz-matrix --write` from the registered FastAPI routes.

- **Auth levels**: `public` (no JWT / mobile token), `allow_pw_change` (JWT allowed even when `must_change_password=True`), `any_auth` (active JWT with `must_change_password=False`), `admin_only` (active `admin` JWT), `ws_ticket` (single-use WebSocket ticket bound to `auth_session_id` + camera scope).
- **Biometric / sensitive permissions (operators)**: `biometric_view`, `enroll`, `review`, `processing_control` (`admin` always has all permissions).
- **Camera scope**: Restricted operators only see/access explicitly assigned `camera_id`s; out-of-scope cameras, detections, alerts, or facilities return `404`.

| Method | Endpoint | Access / Auth | Required Permission | Camera Scope | Notes |
| --- | --- | --- | --- | --- | --- |
| `GET` | `/api/admin/audit` | `admin_only` | `—` | `no` | Paginated filtered admin audit log viewer |
| `GET` | `/api/admin/backups` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/admin/db/maintenance` | `admin_only` | `—` | `no` | — |
| `GET` | `/api/admin/integrity` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/admin/integrity/check` | `admin_only` | `—` | `no` | — |
| `GET` | `/api/admin/retention` | `admin_only` | `—` | `no` | — |
| `PUT` | `/api/admin/retention` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/admin/retention/dry-run` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/admin/retention/execute` | `admin_only` | `—` | `no` | — |
| `GET` | `/api/admin/security-check` | `admin_only` | `—` | `no` | Run configuration security checker |
| `POST` | `/api/admin/security-check` | `admin_only` | `—` | `no` | Run configuration security checker |
| `GET` | `/api/admin/sessions` | `admin_only` | `—` | `no` | List recent revocable auth sessions |
| `GET` | `/api/admin/storage/summary` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/admin/users/{user_id}/revoke-sessions` | `admin_only` | `—` | `no` | Revoke all active DB & WebSocket sessions for user |
| `POST` | `/api/admin/users/{user_id}/unlock` | `admin_only` | `—` | `no` | Clear auth failure lockout counters for user |
| `GET` | `/api/alerts` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/alerts/acknowledge-all` | `any_auth` | `—` | `yes` | Bulk acknowledge open alerts within caller camera scope (admin/operator) |
| `GET` | `/api/alerts/summary` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/alerts/{alert_id}` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/alerts/{alert_id}/acknowledge` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/alerts/{alert_id}/resolve` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/auth/change-password` | `allow_pw_change` | `—` | `no` | Changes own password, clears must_change_password, revokes other sessions |
| `POST` | `/api/auth/login` | `public` | `—` | `no` | Credential verification & revocable DB session creation |
| `POST` | `/api/auth/logout` | `allow_pw_change` | `—` | `no` | Revokes active auth_session row idempotently |
| `GET` | `/api/auth/me` | `allow_pw_change` | `—` | `no` | Returns current user identity, permissions, camera scope summary, must_change_password, and mode summary |
| `POST` | `/api/auth/ws-ticket` | `any_auth` | `—` | `no` | Issues single-use 30s WebSocket ticket bound to auth_session_id and camera scope |
| `GET` | `/api/authorization-records` | `admin_only` | `—` | `no` | List operational authorization records |
| `POST` | `/api/authorization-records` | `admin_only` | `—` | `no` | Create operational authorization record |
| `POST` | `/api/authorization-records/{record_id}/revoke` | `admin_only` | `—` | `no` | Revoke operational authorization record (may stop active sessions) |
| `GET` | `/api/cameras` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/cameras` | `admin_only` | `—` | `no` | — |
| `DELETE` | `/api/cameras/{camera_id}` | `admin_only` | `—` | `no` | — |
| `GET` | `/api/cameras/{camera_id}` | `any_auth` | `—` | `yes` | — |
| `PATCH` | `/api/cameras/{camera_id}` | `admin_only` | `—` | `no` | — |
| `PATCH` | `/api/cameras/{camera_id}/clock` | `admin_only` | `—` | `no` | — |
| `GET` | `/api/cameras/{camera_id}/delete-preview` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/cameras/{camera_id}/disable` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/cameras/{camera_id}/enable` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/cameras/{camera_id}/erase` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/cameras/{camera_id}/mobile/offer` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/cameras/{camera_id}/mobile/stop` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/cameras/{camera_id}/operators` | `admin_only` | `—` | `no` | — |
| `PUT` | `/api/cameras/{camera_id}/operators` | `admin_only` | `—` | `no` | — |
| `PATCH` | `/api/cameras/{camera_id}/processing-settings` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/cameras/{camera_id}/processing/start` | `any_auth` | `processing_control` | `yes` | Operational mode also requires active legal authorization_record |
| `GET` | `/api/cameras/{camera_id}/processing/status` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/cameras/{camera_id}/processing/stop` | `any_auth` | `processing_control` | `yes` | — |
| `GET` | `/api/cameras/{camera_id}/recorded-overlays` | `any_auth` | `—` | `yes` | Cached session overlays for recorded replay (biometric-filtered per user) |
| `POST` | `/api/cameras/{camera_id}/release-stream` | `admin_only` | `—` | `no` | — |
| `GET` | `/api/cameras/{camera_id}/sessions` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/cameras/{camera_id}/source-upload` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/cameras/{camera_id}/test` | `admin_only` | `—` | `no` | — |
| `GET` | `/api/cameras/{camera_id}/video` | `any_auth` | `—` | `yes` | Stream uploaded recorded video with HTTP Range support |
| `POST` | `/api/cameras/{camera_id}/viewer/offer` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/cameras/{camera_id}/viewer/stop` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/dashboard/bootstrap` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/dashboard/latest-detections` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/dashboard/series` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/dashboard/summary` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/demo/quick-phone` | `any_auth` | `processing_control` | `yes` | Prepare DEMO-PHONE in waiting_for_source with LAN URLs (requires scope=all; demo only) |
| `GET` | `/api/demo/status` | `any_auth` | `—` | `yes` | Demo Quick Start status, enrolled counts, and LAN phone URLs (403 DEMO_ONLY in operational) |
| `GET` | `/api/detections` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/detections/review-stats` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/detections/summary` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/detections/{detection_id}` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/detections/{detection_id}/evidence` | `any_auth` | `biometric_view` | `yes` | — |
| `POST` | `/api/detections/{detection_id}/review` | `any_auth` | `review` | `yes` | — |
| `POST` | `/api/face-analysis` | `any_auth` | `enroll` | `no` | — |
| `POST` | `/api/face-engine/warmup` | `admin_only` | `—` | `no` | — |
| `GET` | `/api/facilities` | `any_auth` | `—` | `facility_cameras` | Restricted operators see only facilities/locations containing permitted cameras |
| `POST` | `/api/facilities` | `admin_only` | `—` | `no` | — |
| `PATCH` | `/api/facilities/{facility_id}` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/facilities/{facility_id}/locations` | `admin_only` | `—` | `no` | — |
| `DELETE` | `/api/locations/{location_id}` | `admin_only` | `—` | `no` | — |
| `PATCH` | `/api/locations/{location_id}` | `admin_only` | `—` | `no` | — |
| `GET` | `/api/mobile/cameras` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/mobile/config` | `any_auth` | `—` | `no` | Returns mobile WebRTC availability, ICE server config, and video constraints |
| `GET` | `/api/persons` | `any_auth` | `—` | `no` | Returns non-biometric profile metadata only (no image bytes, vectors, or camera events) |
| `POST` | `/api/persons` | `any_auth` | `enroll` | `no` | — |
| `POST` | `/api/persons/register` | `any_auth` | `enroll` | `no` | — |
| `DELETE` | `/api/persons/{person_id}` | `any_auth` | `enroll` | `no` | Remove enrolled person or recognition data in demo mode only (403 in operational mode) |
| `GET` | `/api/persons/{person_id}` | `any_auth` | `—` | `no` | Returns person profile metadata without image bytes or embedding vectors |
| `PATCH` | `/api/persons/{person_id}` | `any_auth` | `enroll` | `no` | — |
| `POST` | `/api/persons/{person_id}/deactivate` | `any_auth` | `enroll` | `no` | — |
| `GET` | `/api/persons/{person_id}/delete-preview` | `any_auth` | `enroll` | `no` | Preview person deletion impact (demo allows enroll permission; operational requires admin) |
| `GET` | `/api/persons/{person_id}/embeddings` | `any_auth` | `biometric_view` | `no` | — |
| `POST` | `/api/persons/{person_id}/embeddings` | `any_auth` | `enroll` | `no` | — |
| `DELETE` | `/api/persons/{person_id}/embeddings/{embedding_id}` | `any_auth` | `enroll` | `no` | — |
| `GET` | `/api/persons/{person_id}/embeddings/{embedding_id}/image` | `any_auth` | `biometric_view` | `no` | — |
| `POST` | `/api/persons/{person_id}/enroll` | `any_auth` | `enroll` | `no` | — |
| `POST` | `/api/persons/{person_id}/erase` | `admin_only` | `—` | `no` | — |
| `GET` | `/api/persons/{person_id}/erase/preview` | `admin_only` | `—` | `no` | — |
| `POST` | `/api/persons/{person_id}/reactivate` | `any_auth` | `enroll` | `no` | — |
| `GET` | `/api/persons/{person_id}/reference-image` | `any_auth` | `biometric_view` | `no` | — |
| `GET` | `/api/persons/{person_id}/thumbnail` | `any_auth` | `biometric_view` | `no` | — |
| `GET` | `/api/persons/{person_id}/timeline` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/processing/sessions` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/processing/sessions/{session_id}` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/processing/sessions/{session_id}/stop` | `any_auth` | `processing_control` | `yes` | — |
| `GET` | `/api/processing/status` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/reports/camera` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/reports/date` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/reports/export` | `admin_only` | `—` | `yes` | Role-gated via REPORT_EXPORT_ROLES (admin by default); photo PDFs also require biometric_view |
| `GET` | `/api/reports/exports` | `admin_only` | `—` | `no` | — |
| `GET` | `/api/reports/first-last` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/reports/person` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/settings/live-overlay` | `admin_only` | `—` | `no` | View live frame overlay display settings (names/score/no_match/landmarks) |
| `PATCH` | `/api/settings/live-overlay` | `admin_only` | `—` | `no` | Update live frame overlay display settings |
| `GET` | `/api/settings/matching` | `admin_only` | `—` | `no` | View matching calibration thresholds |
| `PATCH` | `/api/settings/matching` | `admin_only` | `—` | `no` | Update matching calibration thresholds |
| `POST` | `/api/settings/reextract-embeddings` | `admin_only` | `—` | `no` | Re-extract active reference face embeddings with currently configured recognition model |
| `GET` | `/api/settings/review-policy` | `admin_only` | `—` | `no` | View effective review policy ('required' or 'optional') |
| `PATCH` | `/api/settings/review-policy` | `admin_only` | `—` | `no` | Switch review policy in demo mode (locked to 'required' in operational mode) |
| `GET` | `/api/system/health` | `public` | `—` | `no` | System health, SQLite runtime PRAGMA/storage metrics, and engine readiness (no secrets or PII) |
| `GET` | `/api/timeline/cameras` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/timeline/persons` | `any_auth` | `—` | `yes` | — |
| `GET` | `/api/users` | `admin_only` | `—` | `no` | List staff users, permissions, scope, and session counts |
| `POST` | `/api/users` | `admin_only` | `—` | `no` | Create operator/admin account with explicit password/temp password |
| `PATCH` | `/api/users/{user_id}` | `admin_only` | `—` | `no` | Update display name, role, active state, camera_scope/camera_ids, or 4 permissions (revokes sessions on change) |
| `POST` | `/api/users/{user_id}/reset-password` | `admin_only` | `—` | `no` | Generate temporary password, set must_change_password, revoke sessions |
| `GET` | `/api/videos` | `any_auth` | `—` | `yes` | — |
| `POST` | `/api/videos/upload` | `any_auth` | `processing_control` | `yes` | Upload and probe recorded video file into Video Processing library |
| `DELETE` | `/api/videos/{media_id}` | `any_auth` | `processing_control` | `yes` | — |
| `PATCH` | `/api/videos/{media_id}` | `any_auth` | `processing_control` | `yes` | — |
| `GET` | `/api/videos/{media_id}/overlay` | `any_auth` | `—` | `yes` | Persisted DetectionSample replay boxes gated by biometric_view and live_overlay settings |
| `POST` | `/api/videos/{media_id}/playback-ticket` | `any_auth` | `—` | `yes` | Mints short-lived JWT playback ticket bound to user + auth_session + media_id |
| `POST` | `/api/videos/{media_id}/process` | `any_auth` | `processing_control` | `yes` | — |
| `POST` | `/api/videos/{media_id}/select-active` | `any_auth` | `processing_control` | `yes` | — |
| `GET` | `/api/videos/{media_id}/stream` | `media_ticket` | `—` | `yes` | HTTP Range video streaming authenticated via short-lived ?ticket= or Bearer JWT |
| `POST` | `/api/videos/{media_id}/time-overlay/detect` | `any_auth` | `processing_control` | `yes` | Detect and verify on-screen CCTV clock overlay using RapidOCR |
| `POST` | `/api/ws-ticket` | `any_auth` | `—` | `no` | Issues single-use 30s WebSocket ticket bound to auth_session_id and camera scope |
| `WS` | `/ws/frames/{camera_id}` | `ws_ticket` | `—` | `yes` | Ticket enforces camera scope at ticket issuance and WS handshake; closes on revocation |
| `WS` | `/ws/mobile/{session_id}` | `ws_ticket` | `—` | `yes` | Ticket binds session ownership + camera scope; closes on revocation |
| `WS` | `/ws/notifications` | `ws_ticket` | `—` | `ws_filtered` | Ticket bound to auth_session_id; alert notifications filtered by allowed_camera_ids; closes on revocation |
| `WS` | `/ws/status` | `ws_ticket` | `—` | `ws_filtered` | Ticket bound to auth_session_id; broadcasts filtered by allowed_camera_ids; closes on revocation |
| `GET` | `/{full_path:path}` | `public` | `—` | `no` | Serves built frontend static assets and SPA index fallback (never intercepts /api, /ws, /storage) |
