# PubliVex Phase 9 — End-to-End Operational & Demo Walkthrough

This walkthrough uses the CLI tools and real database/storage pipeline cleanly without separate "demo mode" branches or hardcoded credentials.

---

## 1. Prerequisites & Account Setup (`PubliVex/backend`)

1. Ensure `.env` has valid unique `JWT_SECRET`, `SECRETS_ENCRYPTION_KEY`, and `BIOMETRIC_ENCRYPTION_KEY`, and verify offline model + storage health:
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli db-upgrade
   .\.venv\Scripts\python.exe -m app.cli face-engine-check
   .\.venv\Scripts\python.exe -m app.cli check-biometric-storage
   ```
2. Create or verify staff accounts cleanly via CLI (never expose passwords in frontend docs):
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli list-users
   .\.venv\Scripts\python.exe -m app.cli create-user --username lead_admin --role admin
   .\.venv\Scripts\python.exe -m app.cli create-user --username shift_op --role operator
   ```

---

## 2. Prepare Sample Floor Plans & Synthetic Multi-Camera Clips

1. **Generate standalone floor-plan schematic PNGs**:
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli sample-floorplans create --out .\assets\sample_floorplans --create-locations
   ```
   Generates crisp labelled PNG schematics (`station_entrance.png`, `station_ticket_counter.png`, `station_waiting_hall.png`, `station_platform_1.png`, and/or mall variants) and registers matching facility/location records when `--create-locations` is supplied.
2. **Idempotently stage a complete 4-camera walkthrough environment (`demo-prepare`)**:
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli demo-prepare --facility station --clips-from tests\fixtures\faces\person_a_front.jpg
   ```
   Supported `--facility` presets: `station` or `mall`. This idempotently ensures:
   - Facility & floor/zone locations exist,
   - Active `FloorPlan` records and images are registered,
   - 4 sample `UPLOAD` cameras (`DEMO-CAM-1..4`) are registered (within `MAX_ENABLED_CAMERAS=4` if clean DB) and placed on the floor plans,
   - Optional deterministic 4-camera MP4 clips (generated via `tools/make_synthetic_multicam.py`) are uploaded and linked when `--clips-from` is provided.
   *(Sample outputs live in gitignored directories `backend/assets/sample_floorplans/` and `backend/demo_media/`.)*
3. **Verify PDF Noto font rendering locally**:
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli pdf-font-test --out .\pdf_font_test.pdf
   ```
   Produces a single-page watermarked PDF exercising ASCII, Hindi (Devanagari), Telugu, and `?` fallback counter.

---

## 3. UI Verification Flow

1. Start backend (`uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1`) and frontend (`npm run dev`).
2. **Sign in as `admin`**:
   - **Face Registration** (`/register`): Enroll a volunteer/fixture profile with authorization checked.
   - **Floor Plans** (`/floor-plans`): Review placed cameras on the station/mall plans, drag/keyboard-nudge a marker (`Shift + Arrow`), and save.
   - **Video Processing** (`/processing`): Set known staggered `recording_started_at` values on each uploaded camera and start analysis sessions.
3. **Inspect Live Alerts, Timeline Sighting Map & Dashboard**:
   - **Navbar Bell**: Observe real-time WebSocket `alert_created` count update without PII; toggle sound/desktop alerts (default OFF).
   - **Alerts** (`/alerts`): Acknowledge alerts, inspect a `potential_match` candidate crop side-by-side against reference image, verify or reject with a reason `>= 3` chars, and test manual resolution with note on an offline camera alert.
   - **Dashboard** (`/`): Inspect real KPIs, switch local timezone, switch `24h / 7d / 30d` series & camera groupings, verify coverage ratios and compact status map.
   - **Tracking** (`/tracking`): Switch to the **Sighting Map** tab, inspect numbered order pins and the `"Numbers show the order of sightings, not a route. Gaps are unknown."` legend, click pins to inspect thumbnails.
4. **Controlled Report Export (Admin vs Operator)**:
   - Sign in as `operator`: confirm **Person-wise**, **Camera-wise**, **Date-wise** (`time unknown` row visible), and **First & Last Detection** render while **Export Report** is disabled (`Export requires an administrator`).
   - Sign in as `admin`: export filtered CSV and confidential PDF (including `reason_category`), and confirm audit row appears in **Export Audit History**.
