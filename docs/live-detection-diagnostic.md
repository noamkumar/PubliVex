# PubliVex — Live & Recorded Face-Detection Overlay Diagnostic

**Status:** Read-only diagnostic completed against an unmodified codebase and untouched dev database (`backend/publivex.db` at revision `0015_phase10u4_u4_updates`).  
**Scope:** Root-cause analysis for why CCTV live, Mobile live, and Recorded video play normally while showing zero face boxes or recognition indicators. **No code, configuration, or database edits were performed.**

---

## Executive Summary

All three video sources display moving video while failing to show face overlays because **each path fails at a different stage between frame ingestion, database persistence, and frontend state wiring** — compounded by hidden demo-mode defaults and CPU worker saturation during OCR:

| Source Path | Observed Symptom | Earliest Failure Point | Primary Root Cause |
| --- | --- | --- | --- |
| **CCTV Live** (`DashboardPage` -> `LivePanel`) | Video `<img>` plays cleanly in `LivePanel`; badge shows `LIVE INGEST (NO OVERLAYS)` / `STARTING INGEST`; `0` SVG boxes/labels | **Frontend state normalization & overlay gating** ([DashboardPage.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/DashboardPage.jsx#L314), [ProcessingSummaryOut](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/schemas/processing.py#L9-L30), [LivePanel.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx#L157)) | `/ws/frames/{id}` sends all `analysis_result` faces (`Consenting Person A`, `score=0.91-0.93`), and `ProcessingPage` Preview renders `<svg>` boxes cleanly. On Dashboard, however, `ProcessingSummaryOut` strips the `analysis` sub-object from `cameras[]` in `/api/dashboard/bootstrap`, `DashboardPage` overwrites `summary.camera_strip[].processing` (which had `analysis`) with `rich?.processing` (without `analysis`), `DashboardPage` does not subscribe to `/ws/status`, and `LivePanel` checks only `serverProc?.analysis?.enabled` (ignoring `preview.processing?.analysis`), hardcoding `displayAnalysis = null` (`<svg>` never mounted). |
| **Mobile Live** (`/mobile-camera` -> `DashboardPage`) | Live WebRTC `<video>` plays smoothly (`640x480`), but `0` sessions, `0` sampled frames, `0` WS connections, `0` boxes | **Stream startup / missing auto-processing & UI control** ([LivePanel.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx#L1275-L1278), [publivex.log](file:///c:/Users/mahal/Desktop/PubliVex/backend/logs/publivex.log#L9965-L10013)) | Streaming from `/mobile-camera` (`/api/cameras/{id}/mobile/offer`) only negotiates the `MobileStreamManager` WebRTC peer connection; it does **not** start a `ProcessingSession` / `MobileSlotSampler`. Only `Quick Start Phone` (`/api/demo/quick-phone`) auto-starts analysis. Regular mobile cameras have `Start Processing` hidden in `LivePanel` (`!isMobileLive`), operators/admins unassigned to the camera receive `403 NOT_ASSIGNED` on `/mobile/offer`, and LAN peers can also hit IPv6 `aioice.ice` candidate pair failures (`State.IN_PROGRESS -> State.FAILED`). |
| **Recorded / Offline Video** (`VideoProcessingPage` & Dashboard Replay) | Uploaded/recorded video plays smoothly, but face boxes disappear, collapse to a `2x2 px` dot at `(0,0)`, or cover only tiny end-of-clip fragments | **Coordinate-key mismatch on DB write + OCR worker starvation + unregistered hiding** ([event_writer.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/event_writer.py#L94-L100), [pipeline.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py#L492-L497), [LivePanel.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx#L672-L675)) | (1) Detector emits `bbox_norm = {"x", "y", "w", "h"}`, but `_extract_bbox_coords()` only reads `x1, y1, x2, y2`, defaulting every DB `DetectionSample` row to `(0.0, 0.0, 0.0, 0.0)` (`342/342` rows in `publivex.db`; `20/20` in isolated repro). `FaceOverlay` then draws a `2x2 px` box pinned to top-left `(0, 0)` instead of on the face. (2) Dashboard `Offline video` abandons `POST /api/videos/{id}/time-overlay/detect` client-side after `5 s` while backend `RapidOCR` runs `17.4–98.0 s` locking `FACE_WORKERS=2` and saturating `QueuePool` (`5+10` connections -> `500` timeouts), causing `44/47` `frames_skipped_busy` in `publivex.db` and `10/18`–`14/24` skipped busy in isolated runs. (3) `live_overlay.show_unregistered_boxes = false` hides all `no_match` / `low_quality` boxes in demo mode. |

---

## 1. Backend Investigation

### 1.1 Actual Frame-Processing Entry Points

1. **CCTV Live**:
   - Triggered by `POST /api/cameras/{camera_id}/processing/start` -> `StreamManager` spawns `camera_engine/ingest_worker.py` (`RtspIngestWorker`) in a child process (`worker_pid` populated), pushing sampled BGR frames over multiprocessing queues into `FrameBus.publish(pkt)` ([stream_manager.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/stream_manager.py#L888-L935)).
2. **Mobile Live**:
   - WebRTC ingest enters via `POST /api/cameras/{camera_id}/mobile/offer` (`MobileStreamManager` using `aiortc`). **Important:** `/mobile/offer` alone does **not** invoke `StreamManager` or `AnalysisScheduler`.
   - Frame analysis only begins if either:
     - `Quick Start Phone` (`POST /api/demo/quick-phone`) auto-starts processing on `DEMO-PHONE`, or
     - an authorized user explicitly calls `POST /api/cameras/{camera_id}/processing/start` from Video Processing -> Live Pipelines (`ProcessingPage`), attaching `MobileSlotSampler` to poll the WebRTC buffer and publish `FramePacket`s into `FrameBus`.
3. **Recorded / Offline Video**:
   - Triggered either via `POST /api/videos/{media_id}/process` (`session_mode="batch"` from `VideoProcessingPage` or `"live_paced"` from Dashboard `LivePanel` `__OFFLINE_VIDEO__`) or via `POST /api/cameras/{id}/processing/start` for a `RECORDED` camera.
   - `RecordedReader` reads encoded frames into `FrameBus.publish(pkt)` (`ProcessStreamSession`).

### 1.2 Sampler, Frame Gate, Resolution Caps & InsightFace Initialization

- **Sampler & Motion Gate**:
  - `AnalysisScheduler` (`scheduler.py`) pulls frames per source mailbox in weighted round-robin (`live_paced` priority over `batch`).
  - `FRAME_GATE_ENABLED=True` skips redundant static frames unless a session has active tracks, periodic `1.0 s` idle heartbeats, or `RECORDED` batch mode.
  - When `FACE_WORKERS=2` are occupied, excess incoming `live_paced` frames are discarded with `frames_skipped_busy` incremented.
- **Profile Resolution Caps**:
  - With `.env` `DETECTOR_PROFILE='balanced'`, both [processing_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/processing_service.py#L283-L286) and [scheduler.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py#L722-L723) cap `live_paced` streams (CCTV Live, Mobile Live, Dashboard Offline video) to `max_frame_side <= 640` and `det_size <= 480`.
- **InsightFace Detector Runtime**:
  - Environment in `backend/.venv`: `onnxruntime 1.32.0` reports `['AzureExecutionProvider', 'CPUExecutionProvider']`, so `FACE_DEVICE='auto'` resolves to **`cpu`** (`CPUExecutionProvider`).
  - Isolated engine probe ([diag_probe.py](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/scratch/diag_probe.py), logged in [task-19161.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19161.log#L5-L32)):
    - Model pack `buffalo_l` (`det_10g` + `w600k_r50`) initializes cleanly (`warmup_s = 6.373s`, enrollment `0.287s`).
    - On `phone_portrait.mp4` (`454` frames, `850x478`), `analyze_frame()` detects `2` faces per frame (`det_score=0.81–0.91`, `face_px=65–73`) in `258.8–381.6 ms` (`det_size=480`/`640`).
    - On `cctv_like_1080p.mp4` (`300` frames, `1920x1080`), **0 faces** exist in the synthetic video (`faces=[]` on every sampled frame).

### 1.3 Detector Output vs Database Coordinate Persistence (`DetectionSample` Corruption)

- `ai_engine/feature_extraction/pipeline.py` ([pipeline.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py#L492-L497)) outputs normalized bounding boxes in **`{x, y, w, h}`** format:
  ```python
  bbox_norm = {"x": round(nb[0], 6), "y": round(nb[1], 6), "w": round(...), "h": round(...)}
  ```
- However, `EventWriter._extract_bbox_coords()` ([event_writer.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/event_writer.py#L94-L100)) ONLY looks up keys `x1`, `y1`, `x2`, `y2`:
  ```python
  def _extract_bbox_coords(raw_bbox: dict[str, Any] | list[float] | tuple[float, ...] | None) -> tuple[float, float, float, float]:
      if isinstance(raw_bbox, dict):
          return (
              float(raw_bbox.get("x1") or 0.0),
              float(raw_bbox.get("y1") or 0.0),
              float(raw_bbox.get("x2") or 0.0),
              float(raw_bbox.get("y2") or 0.0),
          )
  ```
- Because neither `x1`, `y1`, `x2`, nor `y2` exists in `pipeline.py`'s dict, **every single `DetectionSample` persisted to SQLite stores `bbox_x1=0.0, bbox_y1=0.0, bbox_x2=0.0, bbox_y2=0.0`**.
- **Verified in both DBs**:
  - Untouched `backend/publivex.db`: **`0` of `342` `detection_samples` rows** have non-zero bounding boxes.
  - Isolated verification run ([task-19433.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19433.log#L55-L61)): **`0` of `20` `detection_samples` rows** had non-zero bounding boxes, and `GET /api/videos/{id}/overlay` (`source='database'`) returned `bbox_norm: {'x1': 0.0, 'y1': 0.0, 'x2': 0.0, 'y2': 0.0}`.

### 1.4 OCR Worker Starvation, QueuePool Exhaustion & Silent Pipeline Bottlenecks

- `POST /api/videos/{id}/time-overlay/detect` ([video_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/video_service.py#L999-L1009)) acquires a FastAPI `Depends(get_db)` session, commits/idles it without closing while awaiting `asyncio.to_thread(_run_detect)`, and executes `RapidOCR` across up to 10 crops inside `runtime.face_engine.ocr_region()`.
- Isolated `detect_video_time_overlay(phone_portrait.mp4)` took **`25.60 s`** (standalone probe) and **`17,390.0 ms`** (in-server probe); in `backend/logs/publivex.log` it took **`81,587.3 ms`** (`07:10:18`, HTTP 500) and **`98,002.7 ms`** (`07:21:56`, HTTP 500) ([publivex.log](file:///c:/Users/mahal/Desktop/PubliVex/backend/logs/publivex.log#L9305-L9362), [line 10066](file:///c:/Users/mahal/Desktop/PubliVex/backend/logs/publivex.log#L10066)).
- SQLAlchemy uses default `QueuePool(pool_size=5, max_overflow=10, timeout=30.0)` ([session.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/database/session.py#L24)). Concurrent long OCR requests + `/api/detections/*/evidence` (`async def` holding `Depends(get_db)` + opening a second `runtime.session_factory()` inside `asyncio.to_thread` at [detections.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/detections.py#L102-L126)) + `CameraHealthMonitor` + `EventWriter` exhausted all 15 pooled connections at `07:10:34` (`sqlalchemy.exc.TimeoutError: QueuePool limit of size 5 overflow 10 reached`) and `07:22:25–07:22:26` (`29` `/evidence` HTTP `500` responses at `30.6–31.4 s` each, [publivex.log](file:///c:/Users/mahal/Desktop/PubliVex/backend/logs/publivex.log#L10067-L10100)).
- Consequently, on `publivex.db` session `5292c1f6...` (`media 78`, `phone_portrait.mp4`, `15.37 s`), **`44` of `47` sampled frames were dropped with `frames_skipped_busy`** (only `3` frames analyzed, at `0.0 ms` and `12,675 / 15,341 ms`).

### 1.5 Status API Schema Stripping (`ProcessingSummaryOut`)

- `ProcessingSummaryOut` ([processing.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/schemas/processing.py#L9-L30)) does **not** define an `analysis` field.
- When `camera_service.serialize_camera()` ([camera_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/camera_service.py#L188-L191)) constructs `ProcessingSummaryOut(**processing_dict)`, Pydantic silently discards `processing_dict["analysis"]`.
- By contrast, `/api/dashboard/summary` (`analytics_service.py:374-378`) leaves `camera_strip[i].processing` as a raw `dict` **including** `processing["analysis"]`.
- Captured verbatim from live `GET /api/dashboard/bootstrap` ([task-19433.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19433.log#L42-L43)):
  - `summary.camera_strip[DIAG-CCTV-1].processing`: includes `"analysis": {"enabled": true, "state": "running", ...}`
  - `cameras[DIAG-CCTV-1].processing`: **omits `"analysis"` completely**.

---

## 2. Frontend Investigation

### 2.1 `DashboardPage.jsx` + `LivePanel.jsx` + `useFramePreview.js` (CCTV Live & Mobile Live Drop)

1. **Bootstrap merge destroys `analysis` metadata** ([DashboardPage.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/DashboardPage.jsx#L308-L316)):
   ```js
   processing: rich?.processing || c.processing || null,
   ```
   Because `rich?.processing` (from `cameras[]` via `ProcessingSummaryOut`) is truthy (`{state: "running", ...}` without `.analysis`), it always shadows `c.processing` (from `summary.camera_strip[]`, which had `.analysis`).
2. **`DashboardPage` never subscribes to `useStreamStatus()` (`/ws/status`)**:
   - `ProcessingPage` subscribes via `useStreamStatus(true)` ([ProcessingPage.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/ProcessingPage.jsx#L48)), receiving real-time `processing` + `analysis` objects over `/ws/status` (`ws.py:322-326`, `runtime.py:213-231`). That is why `ProcessingPage` -> `Preview Frames` renders `<svg data-testid="face-overlay-svg">` and boxes normally.
   - `DashboardPage` only refreshes `selectedCamera.processing` via notification-triggered bootstrap refetches, which still run `rich?.processing || c.processing` and strip `analysis`.
3. **`LivePanel.jsx` ignores live WS `analysis` and blanks `displayAnalysis`** ([LivePanel.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx#L157), [lines 909-910](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx#L909-L910)):
   - Line 157: `const isAnalysisEnabled = Boolean(serverProc?.analysis?.enabled)` reads only `selectedCamera.processing`, never `liveAnalysis` (`preview.processing?.analysis` delivered on `/ws/frames/{id}`!).
   - Line 228 passes `analysisEnabled: isOfflineMode ? true : isAnalysisEnabled` (`false`!) to `useFramePreview`.
   - In [useFramePreview.js](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/hooks/useFramePreview.js#L132-L145), when `!analysisEnabledRef.current`, incoming binary JPEG frames go only into `latestFrame` while `matchedFrame` stays `null` — even though `analysis_result` WebSocket JSON messages are arriving and populating `analysisCacheRef`.
   - Lines 909–910 then force:
     ```jsx
     const displayFrame = isAnalysisEnabled ? preview.matchedFrame?.frame || null : preview.latestFrame
     const displayAnalysis = isAnalysisEnabled ? preview.matchedFrame?.analysis || null : null
     ```
     So `LivePanel` renders live video `<img src="blob:...">` with badge **`LIVE INGEST (NO OVERLAYS)`** (or `STARTING INGEST`) and `displayAnalysis = null`, causing `FaceOverlayFrame` ([FaceOverlayFrame.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlayFrame.jsx#L26-L80)) to omit `<svg data-testid="face-overlay-svg">` completely.
4. **Mobile Live UI gaps**:
   - [LivePanel.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx#L1275-L1278) suppresses `Start Processing` whenever `!isMobileLive` is false, giving operators no way to start mobile analysis from the Dashboard when `MobileCamera` starts streaming.
   - Phone overlays also decay quickly via `PHONE_OVERLAY_FADE_START_SECONDS = 0.5` and `PHONE_OVERLAY_MAX_AGE_SECONDS = 1.5` ([syncPlayback.js](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/utils/syncPlayback.js#L10-L11)).

### 2.2 `FaceOverlay.jsx`, `SyncedVideoPlayer.jsx`, `faceOverlayGeometry.js` & `syncPlayback.js` (Recorded / Offline Replay)

- `faceOverlayGeometry.js` `normalizeBboxNorm()` ([faceOverlayGeometry.js](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/utils/faceOverlayGeometry.js#L47-L53)) accepts `{x1: 0, y1: 0, x2: 0, y2: 0}` and returns `[0, 0, 0, 0]`.
- `mapNormalizedBoxToContainer()` ([faceOverlayGeometry.js](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/utils/faceOverlayGeometry.js#L81-L86)) clamps minimum width/height to `2 px`:
  ```js
  return {
    left: rect.offsetX + minX * rect.renderedWidth,
    top: rect.offsetY + minY * rect.renderedHeight,
    width: Math.max(2, (maxX - minX) * rect.renderedWidth),
    height: Math.max(2, (maxY - minY) * rect.renderedHeight),
  }
  ```
- Consequently, whenever recorded playback loads `GET /api/videos/{id}/overlay` (`source='database'`) into `SyncedVideoPlayer` ([VideoProcessingPage.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/VideoProcessingPage.jsx#L251), [SyncedVideoPlayer.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/SyncedVideoPlayer.jsx#L56)), or whenever `LivePanel` calls `offlineSyncRef.current.loadHistory(res.frames)` on completion ([LivePanel.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx#L571-L576)), **the valid WebSocket `{x, y, w, h}` frames are overwritten by `(0, 0, 0, 0)` DB frames** (`syncPlayback.js:193-195` replaces entries within `1 ms`), collapsing every face box to an invisible **`2x2 px` dot pinned to top-left `(0, 0)`**.
- Meanwhile, during Dashboard Offline playback (`LivePanel.jsx:672-675`), a `Promise.race` times out `detectVideoTimeOverlay()` client-side after `5 s` while the server keeps running OCR for `17.4–98.0 s` concurrently with `process()`.
- Finally, when `live_overlay.show_unregistered_boxes` is `false` (demo default: not set in `system_settings` -> `False` in `settings_store.py`), [FaceOverlay.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlay.jsx#L69-L75) and [FaceOverlayFrame.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlayFrame.jsx#L40-L46) strip all `low_quality` and `no_match` faces — leaving frames with unrecognized or low-score faces completely blank.

---

## 3. Separate Real Isolated Tests (All 3 Video Sources)

All isolated tests were executed against a real temporary SQLite DB + storage (`backend/publivex.db` untouched) using the built UI (`frontend/dist`), HTTPS `app.serve` (`buffalo_l` / `CPUExecutionProvider`), MediaMTX + `ffmpeg` H.264 RTSP, real `aiortc` WebRTC, Playwright Chromium, and enrolled consenting Person A (`person_a_front_enroll.jpg`, `"Consenting Person A"` / `DIAG-A`, threshold `0.45` `cctv_relaxed` / `0.55` `strict`).  
Note on metrics: "Detector calls" equals `frames_analyzed` (`1` call per analyzed sampled frame in `AnalysisScheduler`); "Detection events published" reports candidate detection records / WS `analysis_result` events emitted on `/ws/frames/{id}`.

| Test Case | Frames Received / Decoded | Frames Sampled | Detector Calls (`frames_analyzed`) | Faces Detected | Detection Events Published | WS Events Received (Frontend) | Boxes Rendered on UI |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **1A. CCTV Live — Dashboard `LivePanel`** ([task-19216.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19216.log#L67-L71), [task-19433.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19433.log#L42-L45)) | `137` (`diag_three_sources`) / `56->166` (`diag_ui_verify`) | `13` / `5->16` | `13` / `5->16` (`0` skipped) | `13` / `5->16` | `1` DB det (`13` cand msgs) / `5` (`16`) | `13` JPEG + `13` `analysis_result` (`score=0.9144–0.9308`); `5` + `5` in verify | **`0` boxes, `0` labels (`hasSvg=False`)** — `<img src="blob:...">` plays under `LIVE INGEST (NO OVERLAYS)` |
| **1B. CCTV Live — `ProcessingPage` Preview Control** ([task-19433.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19433.log#L46)) | Same live session (`166` decoded) | Same (`16`) | Same (`16`) | Same (`16`) | Same (`16` `analysis_result`) | Subscribed to `/ws/status` + `/ws/frames/1` | **`1` SVG `<rect>` + `1` label** (`Consenting Person A`) across `5/5` samples |
| **2A. Mobile Live — Assigned `/mobile-camera` -> Dashboard (Realistic Flow)** ([task-19433.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19433.log#L48-L51)) | `122` sent / **`85` WebRTC `frames_received` (`0` ingested by worker)** | **`0`** | **`0`** | **`0`** | **`0`** (`0` sessions created) | **`0`** (`ws_urls=[]`) | **`0` boxes, `0` labels** — WebRTC `<video>` plays `640x480` smoothly; `Start Processing` button hidden (`403 NOT_ASSIGNED` if unassigned) |
| **2B. Mobile Live — `Quick Start Phone` (`DEMO-PHONE`) Control** ([task-19216.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19216.log#L77-L82)) | `152` sent / `150` decoded | `20` | `19` (`1` Re-ID hit) | `19` | `1` DB det (`19` cand msgs) | `15` JPEG + `15` `analysis_result` (`score=0.7444–0.8777`) | **`1` box + `1` label** (`Consenting Person A`) over live `640x480` WebRTC `<video>` |
| **3A. Recorded Video — `VideoProcessingPage` (`batch`, `SyncedVideoPlayer`)** ([task-19433.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19433.log#L54-L56)) | `120` decoded | `12` | `12` (`0` skipped) | `12` | `1` DB det (`12` `DetectionSample` rows, **all `bbox=(0,0,0,0)`**) | `/api/videos/{id}/overlay` returns `12` DB frames with `x1:0,y1:0,x2:0,y2:0` | **Broken: `1` `2x2 px` dot at `(0,0)`** top-left corner (`0/20` non-zero DB boxes in full temp DB) |
| **3B. Offline Video — Dashboard Panel (`live_paced`, + Post-Completion Replay)** ([task-19216.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19216.log#L85-L93), [task-19433.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19433.log#L59-L61)) | `160` (`8s` clip) / `120` (`6s` clip) | `24` / `18` | `10` (`14` skipped busy) / `8` (`10` skipped busy) | `10` / `8` | `10` (`16` batch) / `8` cands | `24` JPEG + `10` `analysis_result` (live); `/overlay` DB = `16` `(0,0,0,0)` frames | **`1` real box during initial live play** (from WS `{x,y,w,h}`), overwritten by `loadHistory()` `(0,0,0,0)` on completion/Replay -> **`2x2 px` dot at `(0,0)`** (`0/20` non-zero DB boxes) |

---

## 4. Exact Root Causes & Next Steps (Awaiting Approval Before Any Fix)

1. **`EventWriter._extract_bbox_coords` key mismatch (`event_writer.py:94-100`)**:
   - `_extract_bbox_coords()` reads `x1/y1/x2/y2` while `ai_engine/feature_extraction/pipeline.py:492-497` emits `{x, y, w, h}`, writing `(0.0, 0.0, 0.0, 0.0)` to all `detection_samples` rows and breaking recorded/replay overlays in `SyncedVideoPlayer` and Dashboard Replay.
2. **Dashboard `LivePanel` drops live `analysis_result` overlays (`ProcessingSummaryOut` + `DashboardPage.jsx:314` + `LivePanel.jsx:157, 909-910`)**:
   - `ProcessingSummaryOut` drops `analysis`, `DashboardPage` shadows `camera_strip.processing` with `rich.processing` without subscribing to `/ws/status`, and `LivePanel` does not read `preview.processing?.analysis?.enabled`, holding `displayAnalysis = null`.
3. **Mobile Live `/mobile-camera` lacks processing auto-start / Dashboard `Start Processing` control (`mobile.py`, `LivePanel.jsx:1275-1278`)**:
   - Streaming WebRTC on a configured Mobile camera does not start `ProcessingSession`, and `LivePanel` hides `Start Processing` on Mobile Live cameras; operators also cannot stream unless assigned, and LAN IPv6 ICE pairs can fail.
4. **Dashboard Offline OCR `5s` timeout race & `QueuePool` starvation (`LivePanel.jsx:672-675`, `video_service.py:980-1009`, `session.py:24`)**:
   - Abandoning `/time-overlay/detect` client-side at `5s` while `RapidOCR` locks `FACE_WORKERS=2` for `17–98s` causes heavy `frames_skipped_busy` and SQLAlchemy `QueuePool` exhaustion during concurrent requests.
5. **Hidden unregistered/low-quality boxes (`show_unregistered_boxes=false`)**:
   - In demo runs on unfamiliar faces or low-resolution streams, `FaceOverlay` / `FaceOverlayFrame` hide `no_match` and `low_quality` boxes unless `show_unregistered_boxes` is enabled or faces match an enrolled profile above threshold.

**STOPPING HERE AS REQUESTED.** No source files, tests, settings, or databases have been modified. Please confirm whether you want us to proceed with implementing fixes for root causes (1)–(4).
