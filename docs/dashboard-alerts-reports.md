# PubliVex Phase 9 — Live Dashboard, Alerts & Notifications, and Controlled Reports

All Phase 9 views render exclusively from persisted SQLite records, real runtime processing/gateway states, and encrypted `MediaStore` assets.

---

## 1. Live Dashboard (`backend/app/api/dashboard.py`, `backend/app/services/analytics_service.py`, `DashboardPage.jsx`)

- **Endpoints**:
  - `GET /api/dashboard/summary?tz=<IANA>` (authenticated `admin` / `operator`): cached up to `DASHBOARD_CACHE_SECONDS` (default `3.0s`) with automatic invalidation via SQLAlchemy `after_commit`, then overlaid with live in-memory `StreamManager` / `MobileGateway` / `FaceEngine` / `GalleryCache` state.
  - `GET /api/dashboard/series?bucket=hour|day&from=<iso|date>&to=<iso|date>&tz=<IANA>&group=review_status|camera`: returns continuous zero-filled local-timezone buckets plus a separate `time_unknown_count` total (`Detection.event_time IS NULL` is never fabricated onto a bucket).
- **Dashboard Constraints**:
  - Zero fake accuracy/detection-rate/`%` widgets or static demo series.
  - Reuses `CameraPlayer.jsx` for the 4-panel wall (`publivex_dashboard_wall_cams` persisted in `localStorage`); never auto-starts processing or camera streams.
  - Displays calibration status pill linking to `/settings`, processing coverage ratios as decimals (with `low_coverage_warning` flags), latest candidates (`EvidenceThumbnail` + `DetectionDetailModal`), recent alerts, and a compact operational-status floor plan (zero route lines or sighting markers).

---

## 2. Alerts & WebSocket Notifications (`backend/app/services/alert_service.py`, `backend/app/api/alerts.py`, `AlertsPage.jsx`, `useNotifications.js`)

- **Alert Lifecycle**: `open -> acknowledged -> resolved`, with `priority IN ('normal', 'elevated')` and resolutions `('reviewed_verified', 'reviewed_rejected', 'recovered', 'dismissed')`.
- **Potential Match Alerts (`potential_match`)**:
  - Created atomically inside `EventWriter` (`BEGIN IMMEDIATE`), deduplicated via `(alert_type='potential_match', dedup_key)` across cooldown `ALERT_COOLDOWN_SECONDS` (default `300.0s`).
  - Reviewing a linked candidate via `POST /api/detections/{id}/review` (verified or rejected) updates the alert status to `resolved` cleanly; a rejected alert remains `resolved` (`reviewed_rejected`) during cooldown (bumping `occurrence_count`) and opens a fresh alert after cooldown expiry.
  - Startup reconciliation (`reconcile_potential_match_alerts_sync`) closes any unlinked open/acknowledged match alerts whose underlying detection is already reviewed or erased.
- **Camera Offline Alerts (`camera_offline`)**:
  - Evaluated periodically by `CameraHealthMonitor` in `app.main` lifespan after `OFFLINE_ALERT_GRACE_SECONDS` (default `30.0s`) for active LIVE cameras/sessions (`RECORDED` idle uploads never fire offline alerts).
  - Automatic recovery records `payload_json.recovered_at` and transitions to `resolved` (`recovered`), while flapping within `ALERT_COOLDOWN_SECONDS` reopens the same alert and increments `occurrence_count`.
  - Operators/admins can manually resolve via `POST /api/alerts/{id}/resolve` with a required note (`1–500` chars).
- **Live Push & Privacy**:
  - `POST /api/ws-ticket` (`purpose="notifications"`) issues single-use tickets enforced by Origin/ticket/cap (`NOTIFY_MAX_CLIENTS`, default `20`) for `/ws/notifications`.
  - WebSocket frames (`snapshot`, `alert_created`, `alert_updated`, `detection_created`, `camera_status`) and opt-in browser desktop notifications contain **no** `display_name`, `case_ref`, similarity score, crop, path, or embedding vector.
  - Sound and browser desktop notifications default OFF (`localStorage` keys `publivex_notify_sound`, `publivex_notify_desktop`), with explicit warning UI when browser permission is `denied`.

---

## 3. Reports & Controlled Export (`backend/app/services/report_service.py`, `backend/app/api/reports.py`, `ReportsPage.jsx`)

- **JSON Reports (Admin & Operator)**:
  - `GET /api/reports/person` (chronological visits, `Unknown` gaps, unplaced time-unknown events, first sighting, last confirmed sighting).
  - `GET /api/reports/camera` (event breakdown plus coverage caveats: `processed_seconds`, `frames_sampled`, `frames_analyzed`, `ratio`, `low_coverage_sessions`, `offline_alerts_count`).
  - `GET /api/reports/date` (timezone-aware daily breakdown with separate `time unknown: N events` count).
  - `GET /api/reports/first-last` (first sighting, strict `last_confirmed_sighting` = newest `verified`, plus `newer_unreviewed_candidate` callout).
  - Person names (`include_names`) remain omitted by default (`Admin Only`).
- **Controlled Export (`POST /api/reports/export`, Admin Only; `GET /api/reports/exports`)**:
  - Restricted strictly by `REPORT_EXPORT_ROLES` (`admin` default; `operator` receives `403 FORBIDDEN`).
  - Requires `reason_category IN ('case_investigation', 'supervisor_request', 'audit', 'other')` and warns `"Do not enter names or case details in the export note."`
  - **CSV**: Streams UTF-8 BOM (`\ufeff`), formula-neutralized cells (`csv_safe_cell`), `#` metadata/disclaimer header lines, bounded memory across large tables up to `REPORT_MAX_CSV_ROWS` (`50000`), and records SHA-256 + metadata in `report_exports` and `audit_logs` (never storing the exported file on disk).
  - **PDF**: Built server-side in a dedicated thread-pool worker (max 1 active export at a time across CSV and PDF; concurrent second requests return `429 EXPORT_BUSY`) with ReportLab + static Noto TTFs (`assets/fonts/NotoSans*`, `NotoSansDevanagari*`, `NotoSansTelugu*` covering Latin, Devanagari, and Telugu codepoints via `charToGlyph` font switching, all licensed under SIL Open Font License 1.1 (`https://scripts.sil.org/OFL`, copyright 2022 The Noto Project Authors across `latin-greek-cyrillic`, `devanagari`, and `telugu`, verified via `fontTools` `name` IDs 0, 13, 14 against `OFL-NotoSans.txt`, `OFL-NotoSansDevanagari.txt`, `OFL-NotoSansTelugu.txt`, and `SHA256SUMS.json`)), watermark `"CONFIDENTIAL - generated by <user> <utc>"`, `Page X of Y` footer, row cap `REPORT_MAX_PDF_ROWS`, and optional decrypted evidence grid up to `REPORT_MAX_PDF_PHOTOS`. Export requests validate `reason_category` and persist `note` as `'redacted'` (or `NULL`), never storing free-text notes or personal data in `report_exports` or `audit_logs`. Unrenderable characters outside bundled fonts are replaced with `?` and tallied visibly (`unrenderable_counter`).
- **Alert Isolation & Startup Guard**: `EventWriter` creates or cooldown-groups `potential_match` alerts inside the detection `BEGIN IMMEDIATE` transaction wrapped in a SQLite `SAVEPOINT` (`create_or_group_potential_match_alert_in_savepoint`); if alert insertion fails, only the `SAVEPOINT` rolls back so candidate detections still commit cleanly and periodic/startup reconciliation creates any missing alert idempotently. At startup, the FastAPI lifespan refuses to boot if the DB Alembic revision is behind head (`"Database needs an upgrade. Run: python -m app.cli db-upgrade"`).
  - **Known PDF Typography Limitation**: ReportLab `TTFont` embeds TTF glyphs per codepoint (`pypdf` text extraction preserves exact Indic codepoints), but ReportLab does not perform full OpenType GSUB/GPOS conjunct shaping visually; every operational row retains ASCII `case_ref`.

## 6. Observed Phase 9 Benchmarks (`backend/tools/phase9_benchmarks.py`)

- **100k Analytics & Exports**:
  - `dashboard_summary`: `689.47 ms` cold -> `0.13 ms` cached (`TTL`); `dashboard_series`: `4.74 ms`
  - `csv_50k_rows`: `27.281 s`, `2,250,820 bytes`, `13.06 MB` peak delta
  - `pdf_2k_rows`: `8.174 s`, `246,523 bytes`; `pdf_200_photos`: `36.645 s`, `338,514 bytes`
- **4 Active Recorded `buffalo_l` Sessions + 3 Concurrent Dashboard Readers**:
  - Baseline 4 sessions (`45.43 s`): `81` frames analyzed (`1.78 fps` aggregate)
  - Loaded (+558 dashboard polls, `p50=17.32 ms`, `p95=46.72 ms`): `80` frames analyzed (`1.75 fps`, `-1.69%`)
- **200-Photo PDF Export Concurrent with 4 Active Sessions + `/ws/notifications`**:
  - Baseline (`5.105 s`): `10` frames analyzed (`1.96 fps`), 33 WS pings (`p50=2.35 ms`, `p95=9.79 ms`, `max=12.53 ms`), dashboard `p95=100.66 ms`
  - During concurrent 200-photo PDF (`3.659 s`, `137,418 bytes` in `3.514 s`): `12` frames analyzed (`3.28 fps`), 13 WS pings (`p50=2.88 ms`, `p95=205.70 ms`), dashboard `p95=195.06 ms`, simultaneous 2nd export rejected immediately with `429 EXPORT_BUSY`
