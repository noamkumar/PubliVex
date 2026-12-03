# PubliVex Manual Browser Verification Checklist (Phase 10A TLS / HTTPS)

This checklist supplements the automated headless browser check against the built single-origin SPA served by `python -m app.serve` and documents HTTPS certificate trust verification steps on Windows.

## 1. Local Self-Signed Certificate & TLS Start
1. Ensure `frontend/dist` is built (`cd frontend && npm run build`).
2. Generate local HTTPS certs (`./deploy/make-certs.ps1 -SelfSigned` or internal CA).
3. Start the TLS single-origin server (`./deploy/start.ps1` or `python -m app.serve` inside `backend/`).
4. If using a self-signed certificate without enterprise CA trust installed in `Cert:\CurrentUser\Root`, note that browsers display `NET::ERR_CERT_AUTHORITY_INVALID` until the deployment CA/leaf certificate is explicitly imported by an administrator into the trusted store.

## 2. TLS & Security Headers Verification
1. Open `https://127.0.0.1:8443` in Edge or Chrome and confirm the TLS padlock uses TLS 1.2 or TLS 1.3 (`DevTools -> Security`).
2. Verify HTTP response headers (`DevTools -> Network`):
   - `Content-Security-Policy` includes `default-src 'self'`, `script-src 'self'`, `object-src 'none'`, `frame-ancestors 'none'`.
   - `X-Content-Type-Options: nosniff`
   - `X-Frame-Options: DENY`
   - `Referrer-Policy: no-referrer`
   - `/` and SPA routes return `Cache-Control: no-cache`, while `/assets/*` return `Cache-Control: public, max-age=31536000, immutable`.
3. In `DEPLOYMENT_MODE=operational` (or `DEBUG_DOCS=false`), verify `GET /docs`, `GET /redoc`, and `GET /openapi.json` return HTTP `404`.

## 3. Authentication, Password Change & Session Lifecycle
1. Log in with the seeded `admin` account (`admin123` on first launch) and verify immediate redirect to `/change-password`.
2. Attempt submitting a weak password (under 12 characters, all lowercase, or containing username) and verify inline rejection.
3. Submit a strong password (>= 12 chars, <= 72 UTF-8 bytes, mixed classes, distinct from username) and verify navigation into Dashboard.
4. Open `/settings` -> **Users & Scope** and create a restricted operator (`camera_scope="restricted"`, 1 assigned camera, `biometric_view` unchecked).
5. Trigger 5 failed logins for a test account and confirm HTTP `429 ACCOUNT_LOCKED` banner with countdown timer appears; unlock cleanly as Admin in **Settings -> Users & Scope**.
6. Wait past `SESSION_IDLE_MINUTES - 1` minutes of inactivity to confirm the 1-minute idle warning banner, or click **Stay signed in** to extend; let timer expire to confirm clean logout and WebSocket closure (`Close All` / `/ws/*`).

## 4. Camera Scope & Granular Biometric Permissions
1. Sign in as the restricted operator without `biometric_view`:
   - Confirm sidebar navigation still respects non-biometric access while out-of-scope cameras are hidden and `/tracking` displays `"Some results may be hidden by your camera access."`.
   - Confirm `/persons` and `/detections` render restricted placeholders in place of encrypted reference portraits and detection crops.
   - Confirm Enrollment/Edit, Review Approve/Reject, and Start/Stop Processing controls reflect permission checks (`403 PERMISSION_DENIED` enforced server-side).
2. Confirm DevTools **Console** shows zero uncaught JavaScript errors or CSP violation errors across all pages.

## 5. Operational Mode & Legal Authorization Gate
1. Set `DEPLOYMENT_MODE=operational` with valid keys and changed passwords.
2. Open **Settings -> Authorization**: upload/record a facility authorization record, verify `365`-day max validity and `7`-day expiry warning badge, and confirm processing refuses to start for unauthorized facilities until active authorization is present.
3. Check **Settings -> Audit Log** and **Settings -> Security Check** (`Run Security Check`, copy remediation commands, confirm `Security Overview` statuses match `python -m app.cli security-check`).
