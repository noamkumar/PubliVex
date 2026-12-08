# PubliVex

Public-safety monitoring console.
**Current status:** Phase 10B + Update Passes U1–U4 (`0015_phase10u4_u4_updates`: reference-style live highlight bars & smooth track interpolation, plain box-free `0.4`-margin snapshots + Lightbox, `review_policy = 'off'` across demo UI/backend, simplified demo face delete + disk/cache/WS eviction, live WS updates across History/Tracking/Reports, `FACE_WORKERS=2` + motion gating + Re-ID cache + `100k` SQLite index plans + Vite code splitting + `@tanstack/react-query`, Dark default + Light theme + `2x2`/`1+3` & shortcuts UX, Model status SHA-256 checksums + re-extraction CLI/UI). All demo fixtures and mock APIs remain removed.

---

## Quick Start Demo (One Command on Windows)

To run PubliVex in demonstration mode with live synced video/phone overlays:

```powershell
.\deploy\demo.ps1
# Or with local HTTPS/TLS for mobile phone cameras on LAN:
.\deploy\demo.ps1 -Https
# Dry-run preview without changes:
.\deploy\demo.ps1 -WhatIf
```

See [docs/demo-walkthrough.md](docs/demo-walkthrough.md), [docs/demo-tips.md](docs/demo-tips.md), and [docs/responsible-use.md](docs/responsible-use.md).

---

## Prerequisites (Windows)

- **Python 3.11 or 3.12** (`py -3.11 --version`)
- **Node.js 20+** and `npm`
- **FFmpeg (`ffmpeg` + `ffprobe`)**:
  Install via WinGet:
  ```powershell
  winget install Gyan.FFmpeg
  ```
  Restart PowerShell after installing (or confirm `ffprobe -version` works).
  Note: Phase 3 mobile WebRTC streaming decodes/relays frames in-process via `aiortc` and `PyAV`; `ffprobe` is used only for Phase 2 RTSP/recorded video verification.

---

## Backend Setup (PowerShell)

```powershell
cd PubliVex\backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1        # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -r requirements.txt
```

### Generate Secrets & Configure `.env`

1. Generate a Fernet encryption key:
   ```powershell
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
2. Generate a JWT secret (at least 16 random characters):
   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
3. Copy `.env.example` to `.env` and fill in `JWT_SECRET`, `SECRETS_ENCRYPTION_KEY`, `BIOMETRIC_ENCRYPTION_KEY` (must be generated separately from `SECRETS_ENCRYPTION_KEY`), and LAN `CORS_ORIGINS`:
   ```powershell
   copy .env.example .env
   ```
   *(The backend refuses to start if `JWT_SECRET`, `SECRETS_ENCRYPTION_KEY`, or `BIOMETRIC_ENCRYPTION_KEY` is missing, a placeholder, or if `BIOMETRIC_ENCRYPTION_KEY == SECRETS_ENCRYPTION_KEY`.)*

### Face Detection & Embedding Model Setup (`buffalo_l`)

PubliVex uses InsightFace (`buffalo_l`: `det_10g` + `w600k_r50`) by default inside an isolated spawned worker process. The web server never downloads model weights at runtime.
1. Ensure `buffalo_l` ONNX files exist under `backend/models/models/buffalo_l/` (offline copy or `insightface.utils.storage.download('models', 'buffalo_l', root='./models')`).
2. Verify offline readiness, biometric storage integrity, and guarded WebRTC import status:
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli face-engine-check
   .\.venv\Scripts\python.exe -m app.cli check-biometric-storage
   .\.venv\Scripts\python.exe -c "import av, aiortc; print(av.__version__, aiortc.__version__)"
   ```
   *(If `av`/`aiortc` cannot load on a host, FastAPI startup, CCTV/recorded video ingestion, enrollment, and Phase 6 face matching still run; `GET /api/system/health` reports `mobile_gateway.aiortc_importable: false` and mobile live signaling returns `503 WEBRTC_UNAVAILABLE`. See [docs/face-matching.md](docs/face-matching.md), [docs/matching-thresholds.md](docs/matching-thresholds.md), [docs/face-model-license.md](docs/face-model-license.md), [docs/face-enrollment.md](docs/face-enrollment.md), and [docs/face-quality-thresholds.md](docs/face-quality-thresholds.md).)*

### Run Database Migrations & Start Server (`python -m app.serve` Only)

```powershell
.\.venv\Scripts\python.exe -m app.cli db-upgrade
.\.venv\Scripts\python.exe -m app.serve
```

> **Important:** Phase 3–10B keeps active WebRTC sessions, latest-frame slots, background workers, and WebSocket tickets in memory. Always run single-process **`python -m app.serve`** (`--workers 1`). **`python -m app.serve --reload` is explicitly refused**, and **never run `uvicorn --reload`** for streaming, WebRTC, or video processing work because multi-process reloaders orphan child ingestion/face workers and break clean shutdown. Graceful/hard shutdown timeouts default to `SHUTDOWN_GRACE_SECONDS=5` and `SHUTDOWN_HARD_TIMEOUT_SECONDS=12`.

On first startup with an empty database, the backend seeds:
- Users `admin` and `operator` (passwords from `SEED_ADMIN_PASSWORD` / `SEED_OPERATOR_PASSWORD`, bcrypt-hashed)
- Example facility hierarchies `"Station A"` and `"Mall B"` (when `SEED_EXAMPLE_FACILITIES=true`)
- Zero cameras are seeded.

### User Management CLI

Run inside `PubliVex\backend`:

```powershell
python -m app.cli list-users
python -m app.cli create-user --username patrol1 --role operator
python -m app.cli reset-password --username patrol1
python -m app.cli deactivate-user --username patrol1
```

### Calibration, Benchmarks & Storage Operations CLI

Run inside `PubliVex\backend`:

### Security & Deployment Operations (Phase 10A)

See [docs/deployment.md](docs/deployment.md), [docs/administrator-guide.md](docs/administrator-guide.md), [docs/responsible-use.md](docs/responsible-use.md), [docs/authorization-matrix.md](docs/authorization-matrix.md), [docs/audit-actions.md](docs/audit-actions.md), [docs/security-scan-results.md](docs/security-scan-results.md), and [docs/phase10a-test-coverage.md](docs/phase10a-test-coverage.md).

```powershell
# Automated first-time Windows setup (or .\deploy\setup.ps1 -WhatIf)
.\deploy\setup.ps1

# Host/TLS/permission security check & live authorization matrix generation
cd PubliVex\backend
.\.venv\Scripts\python.exe -m app.cli security-check
.\.venv\Scripts\python.exe -m app.cli authz-matrix --write

# Dependency & secret scans (requires pip install -r requirements-dev.txt)
.\.venv\Scripts\python.exe tools\security_scans.py
.\.venv\Scripts\python.exe tools\scan_secrets.py

# Production-mode single-worker HTTPS/HTTP + static SPA server
.\.venv\Scripts\python.exe -m app.serve
```

#### SQLite Upgrades, Maintenance, Backups & Integrity (Phase 8)

```powershell
# Re-extract reference embeddings after changing FACE_MODEL_NAME (admin CLI)
.\.venv\Scripts\python.exe -m app.cli reextract-embeddings --dry-run
.\.venv\Scripts\python.exe -m app.cli reextract-embeddings

# Safe schema migration (creates pre-migration backup, verifies PRAGMA integrity, VACUUM)
.\.venv\Scripts\python.exe -m app.cli db-upgrade

# Online encrypted backup & verification (stop app.serve before running restore!)
.\.venv\Scripts\python.exe -m app.cli backup create
.\.venv\Scripts\python.exe -m app.cli backup list
.\.venv\Scripts\python.exe -m app.cli backup verify --backup backups\<BACKUP_ID>
.\.venv\Scripts\python.exe -m app.cli backup prune --keep 7
.\.venv\Scripts\python.exe -m app.cli restore --backup backups\<BACKUP_ID> --database-url sqlite:///./publivex.db --storage-root ./storage --force --allow-dev-overwrite

# Integrity verification & WAL maintenance
.\.venv\Scripts\python.exe -m app.cli check-integrity --deep --record
.\.venv\Scripts\python.exe -m app.cli db-maintenance

# PDF Noto font smoke sheet & walkthrough staging (demo mode)
.\.venv\Scripts\python.exe -m app.cli pdf-font-test --out .\pdf_font_test.pdf
.\.venv\Scripts\python.exe -m app.cli demo-prepare --facility station --clips-from tests\fixtures\faces\person_a_front.jpg
```

See [docs/live-dashboard.md](docs/live-dashboard.md), [docs/performance.md](docs/performance.md), [docs/dashboard-alerts-reports.md](docs/dashboard-alerts-reports.md), [docs/video-processing.md](docs/video-processing.md), [docs/demo-walkthrough.md](docs/demo-walkthrough.md), [docs/data-model.md](docs/data-model.md), [docs/storage-and-retention.md](docs/storage-and-retention.md), [docs/backup-restore.md](docs/backup-restore.md), [docs/sqlite-operations.md](docs/sqlite-operations.md), [docs/update-u4-findings.md](docs/update-u4-findings.md), [docs/update-u4-test-coverage.md](docs/update-u4-test-coverage.md), [docs/update-u1-test-coverage.md](docs/update-u1-test-coverage.md), [docs/update-u2-test-coverage.md](docs/update-u2-test-coverage.md), and [docs/update-u3-test-coverage.md](docs/update-u3-test-coverage.md).

### Verified UI Previews (Update Pass U4 Synthetic Tour)

- **Dashboard (Dark Default / Light Toggle):** [dashboard-dark.png](docs/screenshots/dashboard-dark.png) | [dashboard-light.png](docs/screenshots/dashboard-light.png)
- **Live Display & Model Status:** [settings-live-display.png](docs/screenshots/settings-live-display.png) | [settings-models.png](docs/screenshots/settings-models.png)
- **Plain Context Snapshot Lightbox & Live Tracking:** [history-lightbox.png](docs/screenshots/history-lightbox.png) | [tracking-live.png](docs/screenshots/tracking-live.png) | [mobile-viewport.png](docs/screenshots/mobile-viewport.png)

#### Calibration & Test / Load Suites

Evaluate genuine/impostor similarity distributions (`<eval-dir>/<person_id>/{enroll,probe}` and `<eval-dir>/unknown`):

```powershell
.\.venv\Scripts\python.exe -m app.cli face-eval --eval-dir path\to\eval --csv scores.csv --record-calibration
```

Run backend tests and load/DB benchmarks inside `PubliVex\backend`:

```powershell
pytest -v -rs
pytest -v -m model -rs
pytest -v -m webrtc
pytest -v -m rtsp
python tools\mobile_load_test.py
python tools\ingest_load_test.py
python tools\analysis_load_test.py --cctv-only --ort-intra-threads 4 --ort-inter-threads 1
python tools\make_synthetic_multicam.py
python tools\phase8_benchmarks.py --rows 100000 --iterations 25 --contention-seconds 30
python tools\phase9_benchmarks.py
```

*(Live RTSP server tests and CCTV load benchmarks use `mediamtx` via `MEDIAMTX_PATH` or `PATH`; see [docs/video-ingestion.md](docs/video-ingestion.md), [docs/face-matching.md](docs/face-matching.md), [docs/tracking-and-timeline.md](docs/tracking-and-timeline.md), [docs/matching-thresholds.md](docs/matching-thresholds.md), [docs/phase6-test-coverage.md](docs/phase6-test-coverage.md), and [docs/phase7-test-coverage.md](docs/phase7-test-coverage.md). For CPU deployments on 8–12+ logical CPUs, setting `FACE_ORT_INTRA_OP_THREADS=4` and `FACE_ORT_INTER_OP_THREADS=1` in `.env` is recommended; default `0` uses ONNX Runtime defaults.)*

---

## Frontend Setup & Local HTTPS (PowerShell)

```powershell
cd PubliVex\frontend
npm install
npm run dev
```

Vite serves on `0.0.0.0:5173`, proxies `/api` (`http://127.0.0.1:8000`) and `/ws` (`ws://127.0.0.1:8000`), and loads TLS certs from `frontend/certs/key.pem` and `frontend/certs/cert.pem` (or `HTTPS_KEY_FILE` / `HTTPS_CERT_FILE`) when present (falling back to HTTP with a warning if absent). Certificate files are gitignored (`frontend/certs/`, `*.pem`, `*.key`).

### Run Frontend Tests, Lint & Build

```powershell
npm run test -- --run
npm run lint
npm run build
```

---

## Try It With Your Phone (LAN Quickstart)

1. Ensure local TLS certificates exist at `frontend/certs/cert.pem` and `frontend/certs/key.pem` (including your desktop PC's LAN IP as a Subject Alternative Name), and add `https://<PC_LAN_IP>:5173` to `CORS_ORIGINS` (and optionally `PUBLIC_FRONTEND_URL`) in `backend/.env`.
2. **Vite-dev setup** (keep only the Vite frontend port exposed; keep backend loopback-only without TLS):
   - Backend (`backend/.env` or flags): `HOST=127.0.0.1`, `PORT=8000`, `TLS_CERT_FILE=` / `TLS_KEY_FILE=` unset, then start **`.\.venv\Scripts\python.exe -m app.serve --host 127.0.0.1 --port 8000 --allow-missing-static`** *(never `uvicorn --reload`; `--reload` is refused)*.
   - Frontend (`frontend/`): **`npm run dev`** serves HTTPS on port `5173` and proxies `/api` (`http://127.0.0.1:8000`) and `/ws` (`ws://127.0.0.1:8000`) — expose **only port `5173`**, never port `8000`.
3. On your desktop browser (`https://localhost:5173`), sign in as `admin`, register a **`MOBILE` + `Live stream`** camera under **Camera Management**, then click **Operators** on that camera and assign `operator` (or your CLI-created patrol account).
4. On your phone (connected to the same Wi-Fi/LAN), scan the QR code or open `https://<PC_LAN_IP>:5173/mobile-camera?camera=<CODE>`, accept the development TLS cert prompt, sign in as the assigned operator (login redirects automatically preserve `?camera=`), tap **Enable Camera**, and tap **Start Streaming** (video-only camera prompt).
5. Open the **Dashboard** (`/`) on your desktop to view the 4-panel live monitoring wall with real-time WebRTC video + face overlays (green **LIVE** indicator illuminates once decoded frames advance) and click **Release** on **Camera Management** to test remote stream termination. *(Use `/video-processing` for recorded CCTV/mobile clips with persisted replay boxes.)*

See [docs/mobile-streaming.md](docs/mobile-streaming.md) and [docs/mobile-test-matrix.md](docs/mobile-test-matrix.md) for architecture details, troubleshooting, and manual physical-device checks.
