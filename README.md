# PubliVex

Public-safety monitoring console.
**Current status:** Phase 5 (Camera Registry, Mobile WebRTC Streaming, Face Enrollment, and Normalized Video Ingestion across all 4 source types).
Detections, matching/alerts, tracking timelines, and reports remain **DEMO DATA** until later phases.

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
1. Ensure `buffalo_l` ONNX files exist under `backend/models/models/buffalo_l/` (offline manual placement or `insightface.utils.storage.download('models', 'buffalo_l', root='./models')`).
2. Verify offline readiness and encrypted storage integrity:
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli face-engine-check
   .\.venv\Scripts\python.exe -m app.cli check-biometric-storage
   ```
   *(Note: InsightFace states its pretrained model weights are for non-commercial research use only — see [docs/face-model-license.md](docs/face-model-license.md), [docs/face-enrollment.md](docs/face-enrollment.md), and [docs/face-quality-thresholds.md](docs/face-quality-thresholds.md).)*

### Run Database Migrations & Start FastAPI (Single Worker Only)

```powershell
alembic upgrade head
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

> **Important:** Phase 3 keeps active WebRTC sessions, latest-frame slots, and WebSocket tickets in memory. Always run a **single worker** (`--workers 1`).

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

### Run Backend Tests & Load Benchmark

```powershell
pytest -v
pytest -v -m model
pytest -v -m webrtc
pytest -v -m rtsp
python tools\mobile_load_test.py
python tools\ingest_load_test.py
```

*(Phase 5 live RTSP server integration tests require `mediamtx` via `MEDIAMTX_PATH` or `PATH`; see [docs/video-ingestion.md](docs/video-ingestion.md) and [docs/phase5-test-coverage.md](docs/phase5-test-coverage.md).)*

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

1. Ensure local TLS certificates exist at `frontend/certs/cert.pem` and `frontend/certs/key.pem` (including your desktop PC's LAN IP as a Subject Alternative Name), and add `https://<PC_LAN_IP>:5173` to `CORS_ORIGINS` in `backend/.env`.
2. Start Backend (`uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1`) and Frontend (`npm run dev`).
3. On your desktop browser (`https://localhost:5173`), sign in as `admin`, register a **`MOBILE` + `Live stream`** camera under **Camera Management**, then click **Operators** on that camera and assign `operator` (or your CLI-created patrol account).
4. On your phone (connected to the same Wi-Fi/LAN), open `https://<PC_LAN_IP>:5173/mobile-camera`, accept the development TLS cert prompt, sign in as the assigned operator, select the camera, and tap **Start Streaming** (video-only camera prompt).
5. Open **Live Monitoring** (`/monitoring`) on your desktop to view the real-time WebRTC feed (green **LIVE** indicator illuminates once decoded frames advance) and click **Release** on **Camera Management** to test remote stream termination.

See [docs/mobile-streaming.md](docs/mobile-streaming.md) and [docs/mobile-test-matrix.md](docs/mobile-test-matrix.md) for architecture details, troubleshooting, and manual physical-device checks.
