# PubliVex Administrator Guide

This guide covers administrative configuration, access governance, security checks, backup/recovery, and incident procedures.

## 1. Initial Login & Forced Password Change

1. A new database seeds bootstrap accounts `admin` and `operator` with `must_change_password=true`.
2. On first sign-in (`POST /api/auth/login`), only `/api/auth/me`, `/api/auth/change-password`, and `/api/auth/logout` are permitted until a personal password is saved (`12–72` UTF-8 bytes, mixed uppercase, lowercase, and digit).
3. CLI password tools (never echo passwords):
   - Create account: `python -m app.cli create-user --username <name> --role operator|admin`
   - Reset password: `python -m app.cli reset-password --username <name>`
   - Deactivate account (revokes sessions immediately): `python -m app.cli deactivate-user --username <name>`

## 2. Managing Users, Permissions & Camera Scope

In **Settings → Users & Permissions** (admin-only):
- **Roles:** `admin` or `operator`. Admins hold all permissions and full camera access.
- **Granular Operator Permissions:**
  - `biometric_view` — view enrolled reference photos, thumbnails, evidence crops, and photo PDF exports.
  - `enroll` — analyze photos, create/edit enrolled person profiles, re-enroll faces.
  - `review` — confirm or reject candidate detections.
  - `processing_control` — start/stop camera video processing.
- **Camera Scope:** Assign `all` cameras or restrict an operator to explicit cameras grouped by facility. Restricted operators receive `404` on out-of-scope cameras/detections/alerts, cannot access `/api/demo/*` Quick Start controls, and see `"Some results may be hidden by your camera access."` on timeline/report views.

## 2a. Review Policy & Live Video Overlay Controls (Phase 10B)

Under **Settings → Matching, Engine & Storage**:
- **Review Policy (`required` | `optional`):**
  - In `demo` mode, defaults to `optional` so authorized viewers see machine-matched names live in video boxes while human review remains optional (`review_status` in SQLite is never auto-verified).
  - In `operational` mode, **Review Policy** is locked to `required`, and the server refuses to start if database `system_settings['review_policy']` was left set to `optional`.
- **Live Video Face Overlay Settings (`show_names`, `show_score`, `show_no_match_label`, `show_landmarks`):**
  - Defaults in `demo`: names ON, scores ON, "No match" labels ON, landmarks OFF.
  - Defaults in `operational`: names OFF (displaying a privacy/PII warning when enabled by an admin), scores ON, "No match" labels OFF, landmarks OFF.
  - Names (`label`, `person_ref`) are stripped server-side inside `/ws/frames/{camera_id}` and `/api/cameras/{id}/recorded-overlays` for any session lacking `biometric_view`.
- **Instant Session Revocation & Lockout Recovery:**
  - Editing role, permissions, camera scope, active state, resetting password, or clicking **Revoke Sessions** immediately invalidates all DB `auth_sessions` rows (including any active `VIDEO_PLAYBACK_TICKET_MINUTES` media playback tickets) and closes active WebSockets.
  - Brute-force lockouts (HTTP `429` with `Retry-After`) trigger per-username SHA-256 hash (`LOGIN_MAX_FAILURES`) and per-IP (`LOGIN_MAX_FAILURES_PER_IP`); admins clear lockouts via **Unlock**.

## 2b. LAN Origin, QR Links & Media Playback Settings (Update Pass U1)

- **`PUBLIC_FRONTEND_URL`:** Optional canonical frontend URL (e.g. `https://10.250.27.51:5173` in Vite dev or `https://10.250.27.51:8443` under TLS `app.serve`) used by `/api/mobile/config` and Quick Start phone QR links and automatically accepted by WebSocket `Origin` checks.
- **Serving & Vite-Dev Boundary:** Always start the backend via **`python -m app.serve`** (`--reload` is refused; never run `uvicorn --reload` for streaming or video processing). When developing with Vite (`npm run dev`), keep the backend on `HOST=127.0.0.1` and `PORT=8000` without TLS (`--allow-missing-static`) and expose only the Vite frontend port (`5173`). A single `Ctrl+C` / `CTRL_BREAK` drains streams cleanly within `SHUTDOWN_GRACE_SECONDS` (default `5`) with a hard child-cleanup watchdog at `SHUTDOWN_HARD_TIMEOUT_SECONDS` (default `12`).
- **Dev Vite LAN Proxy (`vite.config.js`):** Accepts Vite `Origin` headers during proxied API/WS forwarding so LAN phone browsers connecting to `https://<LAN-IP>:5173` reach `/ws/status`, `/ws/frames`, `/ws/mobile`, and `/ws/notifications` without `403`.
- **`VIDEO_PLAYBACK_TICKET_MINUTES` (default `15`):** Lifetime of single-session media playback tickets (`POST /api/videos/{media_id}/playback-ticket`) used for `<video>` HTTP `Range` (`206 Partial Content`) streaming. Tickets bind to both the authenticated user and `AuthSession.id`.

## 3. Switching from `demo` to `operational` Mode

Before changing `DEPLOYMENT_MODE=operational` in `backend/.env`:
1. Rotate all seeded/default passwords (`security-check` fails otherwise).
2. Configure distinct strong `JWT_SECRET`, `SECRETS_ENCRYPTION_KEY`, and `BIOMETRIC_ENCRYPTION_KEY`.
3. Enable TLS (`TLS_CERT_FILE` / `TLS_KEY_FILE`) if `HOST` is not loopback (`ALLOW_INSECURE_LAN` is ignored/forbidden in operational mode).
4. Set `DEBUG=false`, `DEBUG_DOCS=false`, and explicit `CORS_ORIGINS`.
5. Record a matching calibration benchmark (`python -m app.cli face-eval --eval-dir <dir> --record-calibration`).
6. Register an active facility **Authorization Record** in **Settings → Authorization Records** (`purpose`, `legal_basis_ref`, `authorizing_organization`, UTC `valid_from`..`valid_until`, max 365 days).
7. Verify `python -m app.cli security-check` exits `0` cleanly.

Running sessions are automatically stopped within 60 seconds (or immediately upon revocation) with `end_reason=authorization_ended` if facility authorization expires or is revoked.

## 4. Reviewing Audit Logs & Integrity

- View searchable, timezone-localized audit events in **Settings → Audit Log** (`GET /api/admin/audit`).
- Audit entries and log files (`LOG_DIR/publivex.log`) redact URL credentials, Bearer headers, JWTs, WebSocket tickets, Fernet tokens, and passwords automatically.
- Run storage & SQLite verification via **Settings → Data & Storage** or `python -m app.cli check-integrity --deep`.
- See [Audit Actions Reference](audit-actions.md) and [Authorization Matrix](authorization-matrix.md).

## 5. Backup, Restore & Key Rotation Notes

- Offline encrypted backup: `.\deploy\backup.ps1` (uses `scrypt` + authenticated archive + SHA-256 verification).
- Keep a written offline copy of `SECRETS_ENCRYPTION_KEY` and `BIOMETRIC_ENCRYPTION_KEY` alongside your backup passphrase; lost Fernet keys make encrypted reference photos, evidence crops, embeddings, and RTSP passwords unrecoverable.
- Restores require stopping active processing/server processes first (`python -m app.cli restore ...`).

## 6. Suspected Compromise / Incident Checklist

1. Stop server immediately: `.\deploy\stop.ps1`.
2. Revoke affected user sessions or deactivate accounts (`Settings → Users & Permissions` or `python -m app.cli deactivate-user`).
3. Rotate `JWT_SECRET` (invalidates all existing JWTs immediately on restart) and inspect **Audit Log** + `backend/logs/publivex.log`.
4. Verify NTFS ACLs (`.\deploy\harden-permissions.ps1`) and integrity (`python -m app.cli check-integrity --deep`).
5. Rotate TLS certificate/key (`.\deploy\make-certs.ps1`) if private key exposure is suspected.
