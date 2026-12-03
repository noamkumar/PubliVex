# PubliVex Responsible Use & Deployment Governance

PubliVex is an investigative aid tool designed to assist authorized staff in reviewing enrolled-person candidate detections across registered cameras. It is **not** an automated surveillance, access-control, or law-enforcement dispatch system.

## Mandatory Human Verification

- **Candidates are never automated identity decisions.** Similarity scores are continuous mathematical comparisons, not calibrated probabilities.
- **No automated actions.** PubliVex never triggers police dispatch, physical door locks, external webhooks, SMS, email, or automated sanctions. Every candidate requires explicit human review (`verify` or `reject`) by an authorized reviewer following organizational procedure.
- **Incomplete footage & non-presence.** Absence of a detection does not establish absence of a person. Within-camera track IDs do not track identity across cameras or time gaps; unobserved intervals are reported strictly as **Unknown**.

## Deployment Modes

### Demonstration Mode (`DEPLOYMENT_MODE=demo`)
Intended solely for training, local evaluation, and testing with consenting participants in controlled environments.
- Displays a persistent UI banner: `DEMONSTRATION MODE - use only with consenting participants. Review is optional here; names shown are machine matches.`
- Defaults `review_policy` to `optional` so authorized viewers (`biometric_view`) can preview live enrolled names in video boxes alongside the panel notice `Names are machine matches from enrolled faces, not human-verified. Matching has not been validated (demo).`
- Enables **Quick Start Demo** (`DEMO-VIDEO` and `DEMO-PHONE`) and CLI helpers (`demo-prepare`, `sample-floorplans --create-locations`), while `review_status` in SQLite always stays `pending` unless a human explicitly verifies or rejects an event.
- Must **not** be used on live public footage or real investigative case data without formal operational governance.

### Operational Mode (`DEPLOYMENT_MODE=operational`)
Required when deploying PubliVex for authorized institutional operations.
- **Review Policy & Overlay Defaults Locked:** Operational mode permanently forces `review_policy=required` (startup fails if stored `review_policy='optional'`), refuses all `/api/demo/*` endpoints (`403 DEMO_ONLY`), and defaults `live_overlay.show_names=false` with an explicit PII warning whenever enabled.
- **Startup preflight gates:** The server refuses to start in `operational` mode if:
  - Non-loopback hosting is configured without TLS (`TLS_CERT_FILE` / `TLS_KEY_FILE`), regardless of `ALLOW_INSECURE_LAN`.
  - Any user account still uses a default/seed password (`SEED_ADMIN_PASSWORD`, `SEED_OPERATOR_PASSWORD`, `admin123`, `operator123`).
  - `JWT_SECRET`, `SECRETS_ENCRYPTION_KEY`, or `BIOMETRIC_ENCRYPTION_KEY` are missing, placeholders, or identical.
  - Matching calibration (`matching_calibration`) has not been recorded.
  - The configuration security checker (`python -m app.cli security-check`) reports any `FAIL`.
- **Facility Authorization Records:** No camera processing session may start in `operational` mode unless the camera's facility has an **active** authorization record (`purpose`, `legal_basis_ref`, `authorizing_organization`, explicit UTC `valid_from` and `valid_until`, max duration 365 days).
- **Automatic Enforcement:** If a facility's authorization record expires or is revoked, running camera processing sessions for that facility are stopped within 60 seconds (or immediately on revocation) with reason `authorization_ended`, and this event is recorded in the audit log.
- **Demo Seeding Disabled:** `python -m app.cli demo-prepare` and `sample-floorplans create --create-locations` are refused and audited when `DEPLOYMENT_MODE=operational`.

## Data Protection & Erasure

- Reference photos, evidence snapshots, biometric embeddings, and RTSP camera credentials are encrypted at rest with separate Fernet keys.
- Biometric viewing (`biometric_view`), enrollment (`enroll`), candidate review (`review`), processing control (`processing_control`), and camera access scope are enforced server-side per operator.
- Administrators can execute targeted biometric erasure (`erase`) and automated retention purges without storing personal details in audit logs or erasure tombstones.
