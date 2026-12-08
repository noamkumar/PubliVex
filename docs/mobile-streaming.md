# Mobile Camera WebRTC Live Streaming (Phase 3–Update Pass U1)

## Overview

Phase 3 enables authorized operators to stream live **video-only** feeds from a smartphone browser (`/mobile-camera`) to registered `MOBILE + LIVE` cameras in PubliVex, terminate and track those feeds inside the FastAPI backend via `aiortc` (`PyAV`), and relay decoded video to desktop operators on the **Dashboard Live Panels** (`/`, where `/monitoring` now redirects cleanly). MediaMTX is used only as an optional test RTSP server for CCTV streams and does **not** carry mobile WebRTC streams. In Phase 5–10+, active `MOBILE + LIVE` streams also feed normalized `FramePacket` frames through `MobileSlotSampler` into `FrameBus` / `AnalysisScheduler` for live face matching.

---

## Guarded WebRTC Imports & Degraded Mode

All imports of `av` and `aiortc` inside `camera_engine/mobile/gateway.py` (as well as signaling routes and WebRTC integration tests/tools) are **lazily imported and guarded** via `check_webrtc_available()`.

If native PyAV (`av`) or `aiortc` libraries fail to load (for example blocked DLLs or missing native runtime dependencies):
1. FastAPI startup, authentication, camera registry, **CCTV (`LIVE` / `RECORDED`)**, **`MOBILE + RECORDED` uploads**, face enrollment, and **Phase 6 face matching** continue to start and operate normally.
2. `GET /api/system/health` reports `mobile_gateway.aiortc_importable: false` and a concise, single-line sanitized `mobile_gateway.error` string.
3. WebRTC/mobile-live signaling and start endpoints (`POST /api/cameras/{id}/mobile/offer`, `POST /api/cameras/{id}/viewer/offer`, and `POST /api/cameras/{id}/processing/start` for `MOBILE + LIVE`) fail closed with **HTTP 503** (`code: "WEBRTC_UNAVAILABLE"`).
4. Both `/mobile-camera` and `MOBILE + LIVE` panels on the **Dashboard** (`/`) check `/api/system/health` (and handle HTTP 503) to display **"Mobile streaming is unavailable on this server"** cleanly.

To verify whether `av` and `aiortc` load cleanly in `PubliVex\backend`:

```powershell
.\.venv\Scripts\python.exe -c "import av, aiortc; print(av.__version__, aiortc.__version__)"
.\.venv\Scripts\python.exe -m pytest -v -m webrtc
```

---

## Architecture & Media Pipeline

```text
Phone Browser (/mobile-camera)
  ├─ navigator.mediaDevices.getUserMedia({ audio: false, video: 640x480@15fps })
  ├─ Non-trickle RTCPeerConnection (sendonly video)
  │    └─ POST /api/cameras/{id}/mobile/offer  (JWT Bearer)
  └─ Control WS /ws/mobile/{session_id}?ticket=<single-use>

Backend (Single Uvicorn Worker, in-memory WebRTC gateway)
  ├─ MobileStreamManager (camera_engine/mobile/gateway.py)
  │    ├─ SDP validator (rejects audio -> AUDIO_NOT_ALLOWED, data channels -> INVALID_SDP)
  │    ├─ Always-on publisher track consumer (drains RemoteStreamTrack immediately)
  │    ├─ LatestFrameSlot (size 1 latest frame + UTC/monotonic timestamp for Phase 5)
  │    └─ MediaRelay.subscribe(..., buffered=False) viewer fan-out (max 8 viewers)
  ├─ SessionGuard (re-verifies DB active user + camera assignment + enabled state every 10s)
  └─ StatusHub (/ws/status with single-use tickets, 2s coalesced FPS stats, bounded queues)

Desktop Browser (Dashboard `/`, 4 LivePanels)
  ├─ Subscribes to /ws/status (WebSocket Origin check honours request origin, PUBLIC_FRONTEND_URL, and CORS_ORIGINS)
  ├─ Attaches recvonly RTCPeerConnection via POST /api/cameras/{id}/viewer/offer
  └─ Verifies actual decoded frame advancement (requestVideoFrameCallback + getStats)
       before showing the green LIVE badge and real-time /ws/frames/{camera_id} boxes
```

### Key State Machine (`idle -> connecting -> connected -> reconnecting -> ended`)

1. **`idle`**: No active publisher. Camera DB status is `configured` (never streamed) or `offline`.
2. **`connecting`**: Publisher SDP offer negotiated, `RTCPeerConnection` opened. Camera is **not** marked `online` until actual video frames arrive. Ends with `connect_timeout` after `CONNECT_TIMEOUT_SECONDS` (default `20s`) if zero frames arrive.
3. **`connected`**: Entered only when decoded `VideoFrame` objects actually arrive on the publisher track. Camera status becomes `online` and real FPS/resolution updates begin flowing to desktop viewers.
4. **`reconnecting`**: Entered if no frame arrives for `FRAME_STALL_SECONDS` (default `5s`) or WebRTC transport disconnects. Desktop viewers immediately lose the `LIVE` indicator. Same operator may resume with their existing `session_id` within `RECONNECT_GRACE_SECONDS` (default `30s`, incrementing `reconnect_count`).
5. **`ended`**: Entered on explicit `/mobile/stop`, admin `/release-stream`, camera disable, assignment removal, `SessionGuard` revocation, reconnect grace expiry, or shutdown/restart reconciliation. All publisher tracks, viewer `RTCPeerConnection`s, sockets, and `LatestFrameSlot` references are torn down immediately.

---

## Single-Worker Constraint & `app.serve`

Active WebRTC peer connections, `LatestFrameSlot` objects, WebSocket tickets, child ingest workers, and viewer relays live inside a single server process.

Always launch the backend via **`python -m app.serve`** with a single worker (`--workers 1`). **`python -m app.serve --reload` is explicitly refused**, and **never use `uvicorn --reload`** for streaming, WebRTC, or video processing work:

```powershell
# Production / built SPA (TLS on PORT=8443 by default):
.\.venv\Scripts\python.exe -m app.serve

# Vite-dev mode (backend loopback-only without TLS; expose only Vite port 5173):
.\.venv\Scripts\python.exe -m app.serve --host 127.0.0.1 --port 8000 --allow-missing-static
```

If `WEB_CONCURRENCY`, `UVICORN_WORKERS`, or `--workers` exceeds `1`, `app.serve` refuses to start (and `app.main` logs a warning) because peer connections and WebSocket tickets cannot be shared across OS worker processes. For Vite dev, configure backend `HOST=127.0.0.1` and `PORT=8000` without TLS and expose **only** the Vite HTTPS port (`5173`).

---

## HTTPS Requirement on LAN

Browsers block `navigator.mediaDevices.getUserMedia` on non-localhost plain HTTP URLs (`http://<LAN-IP>:5173`).

1. Place your local development TLS key and certificate at:
   - `frontend/certs/key.pem`
   - `frontend/certs/cert.pem`
   *(or run `.\deploy\demo.ps1 -Https` / pass `HTTPS_KEY_FILE` / `HTTPS_CERT_FILE` in environment variables; Vite falls back to HTTP with a warning if missing).*
2. Certificate files are gitignored (`frontend/certs/`, `*.pem`, `*.key`). Never commit private keys.
3. Include the HTTPS LAN origin (for example `https://10.250.27.51:5173` or `https://10.250.27.51:8443`) in `CORS_ORIGINS` (and optionally set `PUBLIC_FRONTEND_URL`) inside `backend/.env` so QR links open the reachable HTTPS LAN address and WebSocket Origin validation accepts connections from your phone.
4. QR links (`GET /api/mobile/config`, `POST /api/demo/quick-phone`) point directly to `/mobile-camera?camera=<CODE>` using `PUBLIC_FRONTEND_URL` when set or the browser/request LAN host automatically (never localhost unless requested locally). Unauthenticated scans redirect through `/login?next=%2Fmobile-camera%3Fcamera%3D...` and return to `/mobile-camera?camera=<CODE>` immediately after sign-in.
5. On `/mobile-camera`, follow the two-step readiness checklist: tap **Enable Camera** first to inspect your preview cleanly, then tap **Start Streaming**.

---

## Operator & User CLI (`backend/app/cli.py`)

Run inside `PubliVex\backend`:

```powershell
.\.venv\Scripts\python.exe -m app.cli list-users
.\.venv\Scripts\python.exe -m app.cli create-user --username patrol_op1 --role operator
.\.venv\Scripts\python.exe -m app.cli reset-password --username patrol_op1
.\.venv\Scripts\python.exe -m app.cli deactivate-user --username patrol_op1
```

- Passwords are always prompted securely via `getpass` (minimum 10 characters) and hashed with `bcrypt`.
- Deactivating a user triggers `SessionGuard` to terminate any active stream owned by that user within `SESSION_GUARD_INTERVAL_SECONDS`.

---

## Troubleshooting

| Symptom | Likely Cause | Resolution |
| --- | --- | --- |
| Phone shows **"HTTPS required for phone camera capture"** | Opened `http://` instead of `https://` on phone | Open `https://<PC_LAN_IP>:5173/mobile-camera` and accept the local TLS dev certificate. |
| Camera permission denied (`NotAllowedError`) | User tapped Block on browser camera prompt or iOS/Android Safari site settings locked | Allow camera permission in browser site settings and reload `/mobile-camera`. |
| HTTP 403 `NOT_ASSIGNED` on Start Streaming | Current user is not assigned to that `MOBILE + LIVE` camera | Sign in as `admin`, open **Camera Management**, click **Operators**, and assign the user. |
| HTTP 409 `CAMERA_IN_USE` | Another operator or tab is already publishing to the camera | Stop streaming on the active device or ask admin to click **Release** on the camera row. |
| HTTP 400 `AUDIO_NOT_ALLOWED` | Client SDP offer contained an `m=audio` section | Ensure publisher requests `getUserMedia({ audio: false, video: ... })`. |
| Stuck on **Connecting** then times out (`connect_timeout`) | Host firewall blocking UDP ephemeral WebRTC ports or client isolation enabled on Wi-Fi | Allow Python/Uvicorn on Private LAN firewall, disable AP isolation, or configure `ICE_STUN_URLS` if routing across subnets. |
| HTTP 429 `TOO_MANY_VIEWERS` | Reached `MAX_VIEWER_CONNECTIONS` (default `8`) | Close unused `/monitoring` tabs or increase `MAX_VIEWER_CONNECTIONS` cautiously. |
| Desktop shows **Waiting for frames...** instead of **LIVE** | Decoded video frames are not yet advancing in `<video>` | Wait 1–2s for keyframe/decoder warmup or verify phone isn't backgrounded. |
