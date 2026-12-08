# PubliVex Update Pass U1 — Pre-Fix Investigation Findings (Parts 1 & 4)

Generated strictly prior to implementing fixes for Parts 1 and 4. All line citations and outputs were directly observed from workspace source files, read-only database inspection (`backend/publivex.db` at revision `0010_phase10a_security_hardening`), and isolated FastAPI `TestClient` reproduction.

---

## PART 1 — Mobile QR Link, Disabled Start Button & Actual WebRTC Pipeline

### 1.1 Where the Phone URL Is Built & Root Cause
- **Backend (`backend/app/services/demo_service.py:162-256`, `enumerate_phone_urls`)**:
  - Parses `request_base_url` (from FastAPI `request.base_url`) via `urlsplit`:
    - `scheme = parsed_req.scheme.lower()` (`"http"` or `"https"` fallback)
    - `port = parsed_req.port or int(settings.PORT or 8443)`
  - Combines that backend `scheme` and `port` with enumerated LAN IPv4 addresses (`psutil.net_if_addrs()`) or `PUBLIC_BASE_URL`.
- **Frontend (`frontend/src/components/QuickStartPanel.jsx:52-73`)**:
  - Reads `phoneResult?.qr_url || demoStatus?.phone_qr_url` verbatim from backend responses and passes it directly into `QRCode.toDataURL(effectiveQrUrl, ...)`.
- **Observed Cause Behind Vite Dev Server (`https://10.250.27.51:5173`)**:
  - `frontend/vite.config.js:34-44` proxies `/api` to `http://127.0.0.1:8000` with `changeOrigin: true` and `/ws` to `ws://127.0.0.1:8000` with `changeOrigin: true` (`ws: true`).
  - Therefore FastAPI receives `request.base_url == "http://127.0.0.1:8000/"` (`scheme="http"`, `port=8000`).
  - **Repro Trace (`POST /api/demo/quick-phone` with `base_url="http://127.0.0.1:8000"`)**:
    - Returned `"qr_url": "http://10.250.27.51:8000/mobile-camera?camera=DEMO-PHONE"` — wrong scheme (`http://`) and wrong port (`8000`, where the backend HTTP listener is bound to loopback/no-TLS in Vite dev) instead of the browser's `https://10.250.27.51:5173/mobile-camera?camera=DEMO-PHONE`.

### 1.2 How the Frontend Reaches `/api` and `/ws` & Mixed Content Analysis
- **REST (`frontend/src/services/api.js:1,68`)**: `API_BASE = (import.meta.env?.VITE_API_BASE_URL || '').replace(/\/+$/, '')` (empty by default; no hardcoded `http://10.250.27.51:8000`). Requests go to relative `/api/...`.
- **WebSocket (`frontend/src/services/ws.js:3-7`)**: `buildWsUrl` builds `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}${path}?ticket=...`.
- **Dev Proxy (`frontend/vite.config.js:29-45`)**: Vite serves HTTPS (`frontend/certs/cert.pem`, mkcert cert with SANs `['localhost']` and `['127.0.0.1', '10.250.27.51']`) on `https://10.250.27.51:5173` and proxies `/api` -> `http://127.0.0.1:8000` and `/ws` -> `ws://127.0.0.1:8000` server-side.
- **Mixed Content**: Staying on same-origin `/api` and `wss://<origin>/ws` from `https://10.250.27.51:5173` avoids mixed content completely. Mixed content / insecure context only occurs because the old QR sent phones to `http://10.250.27.51:8000` (non-TLS HTTP over LAN).

### 1.3 QR Contents & Credential Safety
- Current QR value (`http://10.250.27.51:8000/mobile-camera?camera=DEMO-PHONE`) preserves `?camera=DEMO-PHONE`.
- No JWT token, password, cookie, or session ID is ever placed in the URL (`requires_login: true`).

### 1.4 Login Redirect Bug Dropping `?camera=<code>`
- **`frontend/src/components/ProtectedRoute.jsx:10`**:
  ```jsx
  return <Navigate to="/login" state={skipReturnRedirect ? null : { from: location.pathname }} replace />
  ```
  `state.from` only captures `location.pathname` (`"/mobile-camera"`), discarding `location.search` (`"?camera=DEMO-PHONE"`). After login, `LoginPage.jsx:79` navigates to `/mobile-camera` without `?camera=`.
- **`frontend/src/pages/ChangePasswordPage.jsx:56`**:
  Hardcodes `navigate('/', { replace: true })` after forced password change, discarding both pathname and query string.

### 1.5 Camera Preselection, `camera_assignments` & `GET /api/mobile/cameras` Filtering
- **`frontend/src/pages/MobileCamera.jsx:50-62`**: Extracts `preselectCode = new URLSearchParams(location.search || '').get('camera') || ''` and matches against `assignedCameras` (`c.camera_id.toUpperCase()`), falling back silently to `assignedCameras[0]` with no explanation if missing/ineligible.
- **`backend/app/api/mobile.py:29-62`**: `GET /api/mobile/cameras` requires `get_current_user` (blocks `must_change_password=True` with `403 PASSWORD_CHANGE_REQUIRED`), joins `CameraAssignment.user_id == current_user.id`, filters `Camera.source_type == "MOBILE"`, `Camera.source_mode == "LIVE"`, `Camera.is_enabled == True`, and intersects with `CameraScope.filter(...)` (`user_camera_access` for restricted operators).
- **`backend/app/services/demo_service.py:710-736`**: Quick Phone assigns `DEMO-PHONE` in `camera_assignments` only for active `admin` or `camera_scope == 'all'` operators (plus the caller).
- **Dev DB inspection (`backend/publivex.db`)**: `users` contains `admin` (id=1, `camera_scope='all'`) and `operator` (id=2, `camera_scope='all'`), both assigned to `CAM-001` (id=1), `DEMO-PHONE` (id=7), and `CAM-006` (id=9).

### 1.6 Full List of Conditions Enabling "Start Live Stream" & Real Values Found
In `frontend/src/pages/MobileCamera.jsx:396`:
```jsx
disabled={!selectedCamera || !secureMediaAvailable || webrtcUnavailable || Boolean(inUseByAnother)}
```
Real evaluation on this setup:

| Condition | Code Location | Observed Real Value / Bug |
| --- | --- | --- |
| 1. Secure Context & `navigator.mediaDevices` | `MobileCamera.jsx:43-46` | **`False` on QR URL `http://10.250.27.51:8000`** (blocks `getUserMedia` -> disables Start button); **`True` on `https://10.250.27.51:5173`** once certificate is trusted. |
| 2. `GET /api/mobile/config` | Not implemented in `api/mobile.py` | **Observed `HTTP 404`** (`Not Found`). Page used `GET /api/system/health` instead (`mobile_gateway.aiortc_importable`). |
| 3. Assigned Camera List Non-Empty | `GET /api/mobile/cameras` (`api/mobile.py:29-62`) | **`200 ['CAM-MOB-REPRO', 'DEMO-PHONE']`** (assigned unrestricted user); **`[]`** if user is unassigned or `camera_scope='restricted'` without `user_camera_access`. |
| 4. Camera Selected (`?camera=<code>`) | `MobileCamera.jsx:50-62` | Dropped to `""` during `/login` redirect (`ProtectedRoute.jsx:10` loses `?camera=`). |
| 5. Enable Camera / `getUserMedia` Track Ready | Missing in `MobileCamera.jsx` | Camera permission/track is not preview-verified prior to clicking Start (no explicit readiness state or `Enable Camera` step). |
| 6. Server WebRTC (`aiortc` importable) | `gateway.py:29-49` | **`(True, None)`** (`aiortc` & `av` import cleanly in `.venv`). |
| 7. Live WebSocket (`Origin` vs `CORS_ORIGINS`) | `backend/app/api/ws.py:30-41`, `backend/.env:11` | **REJECTED (`WebSocketDisconnect 1008`)** when browser on `https://10.250.27.51:5173` connects through Vite proxy (`changeOrigin: true` sets `Host: 127.0.0.1:8000` and `ws://` scheme). `backend/.env:11` only lists `localhost:5173` and `127.0.0.1:5173`, NOT `https://10.250.27.51:5173`. |
| 8. Camera Free (`!inUseByAnother`) | `MobileCamera.jsx:192-195` | `False` (`inUseByAnother=False`) when `stream.state` is `idle`; blocks cleanly if another operator holds an active stream. |

### 1.7 Actual WebRTC Signaling & Media Path End to End (No MediaMTX)
MediaMTX is used **only** as an external RTSP test server in `backend/tests/test_processing_rtsp.py`; **MediaMTX does NOT carry any mobile stream**. Actual path:
1. **Browser Publisher (`frontend/src/services/mobileStream.js:244-316`)**: `acquireMobileVideoStream` (`audio: false`) -> `RTCPeerConnection.createOffer()` -> `POST /api/cameras/{camera_id}/mobile/offer` -> sets remote SDP answer -> opens `WS /ws/mobile/{session_id}?ticket=<single-use>` for state updates and heartbeats.
2. **Backend WebRTC Termination (`backend/app/api/mobile.py:65-138` -> `camera_engine/mobile/gateway.py:306-660`)**: `MobileStreamManager.accept_publisher_offer` instantiates `aiortc.RTCPeerConnection` inside the single FastAPI worker, receives decoded PyAV video frames via `_consume_publisher_track` -> `_process_incoming_frame`, pushes RGB frames to `LatestFrameSlot` (`camera_engine/mobile/frame_slot.py`), and relays the track via `aiortc.contrib.media.MediaRelay`.
3. **Desktop Viewer & Processing Sampler**:
   - **Desktop WebRTC Viewer**: `CameraPlayer.jsx` -> `POST /api/cameras/{camera_id}/viewer/offer` -> `MobileStreamManager.accept_viewer_offer` (`gateway.py:680-803`) subscribes to `MediaRelay`.
   - **Face Processing / Analysis**: `StreamManager` (`camera_engine/stream_manager.py`) samples frames from `LatestFrameSlot` -> `FrameBus` -> `FaceMatchConsumer` / `AnalysisScheduler` -> `ai_engine.worker` (`SCRFD` + `ArcFace`) -> `EventWriter` / `FrameHub` (`/ws/frames/{camera_id}`).

---

## PART 4 — Floor Plan Upload: "Success Message" but No Image Shown

### Hypothesis-by-Hypothesis Investigation Evidence

- **(a) Backend intake & file storage**: Verified clean. Dev DB `backend/publivex.db` contains 8 `floor_plans` rows joined to `media_objects` with matching files in `C:\Users\mahal\Desktop\PubliVex\storage\floor_plans\` (`0802e55bd87e47a69fac3360b02b8785.png` `1,937,488` bytes; `20fc7802b6be43f9a6637aa672b4d430.png` `1,574,990` bytes; `3bebd21da1b947e9b06f92b75db9fd98.png` `1,574,990` bytes). Isolated upload trace returned `HTTP 201` and stored `2,335` bytes cleanly.
- **(b) `floor_plans` table row**: Verified `is_active=True`, exact `width_px=800`, `height_px=500`, `replace_active` deactivates previous active plan cleanly (`floorplan_service.py:501-546`).
- **(c) `GET /api/floor-plans/{id}/image`**: **Repro `HTTP 200`** (`image/png`, `2,335` bytes, `Cache-Control: no-store, private`, valid PIL `800x500 RGBA` image).
- **(d) ROOT CAUSE (Frontend double-URL construction + missing cache-bust version key)**:
  - `floorplan_service.py:316` serializes each plan with `"image_url": f"/api/floor-plans/{plan.id}/image"`.
  - Three frontend callers pass `plan.image_url` as the first argument (`planId`) to `useAuthedFloorPlanImage(planId)`:
    - `frontend/src/pages/FloorPlansPage.jsx:210-211`: `useAuthedFloorPlanImage(selectedPlan ? selectedPlan.image_url : null)`
    - `frontend/src/pages/DashboardPage.jsx:62`: `useAuthedFloorPlanImage(plan?.image_url)`
    - `frontend/src/pages/TrackingPage.jsx:53`: `useAuthedFloorPlanImage(imageUrl)` (called with `activePlanEntry.plan.image_url`)
  - Meanwhile `useAuthedImage.js:139` calls `fetchFloorPlanImageBlob(planId)`, and `frontend/src/services/api.js:910` executes:
    ```js
    const response = await fetch(`${API_BASE}/api/floor-plans/${planId}/image`, { headers })
    ```
  - Interpolating `plan.image_url` (`"/api/floor-plans/1/image"`) produces **`GET /api/floor-plans//api/floor-plans/1/image/image`** -> **Repro `HTTP 404` (`{"error":{"code":"HTTP_404","message":"Not Found","fields":{}}}`)**!
  - Existing unit tests (`phase9Ui.test.jsx`) missed this because `api.fetchFloorPlanImageBlob` was mocked with `vi.fn()`, never hitting the URL interpolation or FastAPI router.
  - Secondary bug: `useAuthedFloorPlanImage(planId)` defaults `versionKey = ''`; callers omitted `plan.updated_at`, so replacing an image (`PUT /api/floor-plans/{id}/image`) kept showing the old blob URL.
  - Blob cleanup timing (`useAuthedImage.js:153-156`) and CSP (`img-src 'self' blob: data:`, `main.py:238`) are valid.
- **(e) Facility / location mismatch**: Upload calls `setSelectedPlanId(String(created.id))` and reloads; no mismatch unless `facilityFilter` excludes it, and the user-uploaded plans `'kec collehe'` (id=7) and `'city'` (id=8) are both `is_active=True` in DB.
- **(f) 10A camera scope & permission filtering**: Admins see all plans; restricted operators see facilities containing permitted cameras (`floorplan_service.py:360-367`). Not the bug for admins.
- **(g) SPA fallback / proxy shadowing**: `main.py:404` explicitly excludes `api` from SPA fallback; Vite proxies `/api` cleanly.
- **(h) Image normalization / alpha / EXIF**: `normalize_and_reencode_floorplan_bytes` (`image_intake.py:223-260`) keeps PNG RGBA/RGB and strips EXIF cleanly without blanking images.

### Dependency Analysis & Decision (`Floor Plans`)
Grep across `backend/app`, `camera_engine`, `frontend/src` matched floor-plan code/tests in **37 files** (top counts: `floorplan_service.py` 81, `api/floor_plans.py` 34, `FloorPlansPage.jsx` 32, `phase9Ui.test.jsx` 32, `cli.py` 28, `0008` migration 22, `analytics_service.py` 16, `models/floor_plan.py` 14, `integrity_service.py` 13, `api.js` 12, `config.py` 11, `image_intake.py` 9, `camera_service.py` 9, `auth/matrix.py` 8, `schema_expectations.py` 7, `CameraManagementPage.jsx` 6, `TrackingPage.jsx` 4, `useAuthedImage.js` 4, `DashboardPage.jsx` 4, `App.jsx` 3, `admin_storage.py` 3, `audit_service.py` 3, `models/__init__.py` 3, `phase10bUi.test.jsx` 3, `storage/__init__.py` 2, `schemas/camera.py` 2, `main.py` 2, plus 1 each in `Sidebar.jsx`, `MainLayout.jsx`, `validators.js`, `report_service.py`, `retention_service.py`, `models/camera.py`, `storage/base.py`, `phase6Ui.test.jsx`, `phase10aUi.test.jsx`, `historyTrackingReports.test.jsx`).

**Decision: FIX (`DEFAULT = FIX`)**. Floor plans are deeply integrated across 37 files including storage/integrity/backup/retention/maps/placement, backend storage & image serving already succeed (`201`/`200`), and the failure is caused cleanly by passing `plan.image_url` instead of numeric `plan.id` into `useAuthedFloorPlanImage(...)` / `fetchFloorPlanImageBlob(...)`.
