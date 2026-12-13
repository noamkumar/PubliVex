# PubliVex — Real-Time Face Recognition Performance Audit

**Audit Type:** Read-Only Architectural & Empirical Performance Audit (Zero Code / DB / Migration Edits)  
**Target Environment Audited:** Windows host with `12` logical CPUs and `NVIDIA GeForce RTX 3050 6GB Laptop GPU` (`driver 556.29`, `6144 MiB` VRAM), isolated benchmarks run sequentially across `backend\.venv` (`onnxruntime 1.32.0`) and `backend\.venv-gpu` (`onnxruntime-directml 1.24.4`) without touching `backend/publivex.db`.

---

## Executive Summary

Empirical profiling against PubliVex's real AI models, video fixtures (`cctv_like_1080p.mp4`, `phone_portrait.mp4`), `aiortc` WebRTC loopback, and `AnalysisScheduler` multi-camera queue shows that **none of the seven user-reported failures require replacing `buffalo_l` (`det_10g` + `w600k_r50`) or lowering the `0.55` cosine match threshold**. Instead, the poor real-time experience stems from **five interacting system bottlenecks**:

1. **Default Runtime Falls Back to CPU Instead of Available RTX 3050 GPU**: Standard startup ([`deploy/start.ps1`](file:///c:/Users/mahal/Desktop/PubliVex/deploy/start.ps1), [`deploy/demo.ps1`](file:///c:/Users/mahal/Desktop/PubliVex/deploy/demo.ps1)) uses `backend\.venv`, which only installs CPU `onnxruntime 1.32.0`. Under 4 simultaneous cameras at `4.0 FPS`, CPU drops **`67.2%`** (`43/64`) of frames before analysis, throttling per-camera AI output to `0.75–1.32 FPS` with WebSocket update gaps up to `2,344 ms` — whereas `backend\.venv-gpu` (`DmlExecutionProvider`) processes **`64/64` (`0` drops)** at `4.02–4.03 AI FPS` and `96.8 ms` p50 lag.
2. **Obsolete DirectML `det_size=640` Lock + `MAX_FRAME_SIDE=960` + Square Letterbox Crush**: [`backend/.env`](file:///c:/Users/mahal/Desktop/PubliVex/backend/.env) caps ingested frames at `MAX_FRAME_SIDE=960`, [`ProcessingPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/ProcessingPage.jsx#L158-L159) falls back to `960 px` at `2.0 FPS`, and [`ai_engine/worker.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py#L484-L486) forcibly locks DirectML `det_size=640`. Meanwhile, square `(640, 640)` padding shrinks a `16:9` frame to `640×360` active pixels (`44%` empty letterbox padding). Empirical testing proves `onnxruntime-directml 1.24.4` now supports rectangular tensors such as `(960, 544)` (`25.59 ms`) and `(1280, 736)` (`41.59 ms`) cleanly with **zero `Reshape_223` failures**, restoring `~0.88–0.91` similarity on small `28–36 px` 1080p faces that were previously dropped as `low_quality` (`14.5–18.4 px`).
3. **Cold Startup Penalty (`8.65–10.65 s`) & Sequential `w600k_r50` DirectML Execution**: `FACE_PRELOAD=false` in `backend/.env` stalls first analysis for `~8.65 s` (CPU) or `~10.65 s` (DirectML `workers=2` sequential warmup), and DirectML's `BatchNormalization_129` batch>1 bug (`80070057`) forces multi-face embeddings onto a 1-by-1 serial loop (`12` faces -> `145.76 ms` embed on DirectML, `1,390.47 ms` on CPU).
4. **Hard `500 ms` Overlay Fade / `1,500 ms` Erase + Zero Identity Hysteresis**: [`LivePanel.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx#L480-L505) and [`syncPlayback.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/utils/syncPlayback.js#L10-L11) begin fading live boxes at `500 ms` and erase all overlays at `1,500 ms` — guarantee-flickering when default `DEFAULT_SAMPLE_FPS=2.0` already has a `500 ms` nominal cadence. Worse, [`scheduler.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py#L920-L955) immediately overwrites confirmed tracks with `kind="no_match"` or `kind="low_quality"` on a single motion-blurred or oblique frame, and because `show_unregistered_boxes=false`, [`FaceOverlay.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlay.jsx) and [`FaceOverlayFrame.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlayFrame.jsx#L52-L58) immediately hide the person's box completely.
5. **Source-Specific Overhead**: Recorded video (`reader.py`) runs full `cap.read()` decode (`4.17 ms`/frame at 1080p) on **every skipped frame** (`93%` wasted work at `2 FPS`) with zero motion adaptation; CCTV Live synchronously JPEG-encodes preview frames (`4.34 ms` @ 1080p) and pickles raw BGR buffers over OS pipes; Mobile WebRTC (`mobileStream.js`) enforces `degradationPreference: 'maintain-resolution'` (forcing FPS collapse before bitrate/resolution scaling under congestion) while `aiortc` software decode/relay executes on the FastAPI event loop.

---

## 1. Existing Architecture

PubliVex uses a unified bounded-queue ingestion and analysis pipeline across three camera source types feeding one shared `FrameBus` -> `AnalysisScheduler` -> `EventWriter` / `FramePreviewHub` backbone:

```
┌─────────────────────────── INGESTION SOURCES ───────────────────────────┐
│                                                                         │
│ [1] CCTV LIVE (child process: camera_engine.ingest_worker)              │
│   RTSP (_capture_worker thread -> _LatestDecodedSlot)                   │
│     ├─► 25 FPS sync cv2.imencode(.jpg, q=78) ──► preview_jpeg IPC pipe  │
│     └─► 2 FPS + MotionOnsetDetector ──► normalize_bgr(max_side)         │
│                                      └──► pickle raw BGR over stdio pipe│
│                                                                         │
│ [2] RECORDED / OFFLINE (child process: camera_engine.ingest_worker)     │
│   OpenCV cap.read() every frame ──► skip until pts_ms >= next_sample_ms │
│     └─► batch (8 credits) or live_paced (1x) ──► pickle raw BGR pipe    │
│                                                                         │
│ [3] MOBILE LIVE (in-process WebRTC: camera_engine.mobile)               │
│   Phone (MobileCamera.jsx) ──► aiortc PC (gateway.py, asyncio loop)     │
│     ├─► MediaRelay(buffered=False) ──► Desktop Viewer PC                │
│     └─► LatestFrameSlot(1) ──► MobileSlotSampler (2 FPS + MotionOnset)  │
│                                 └─► 1-thread executor av_frame_to_bgr   │
└───────────────────────────────────────┬─────────────────────────────────┘
                                        ▼
                         StreamManager (parent process)
                                        │
                    ┌───────────────────┴───────────────────┐
                    ▼                                       ▼
         preview_queue (cap=1)                      FrameBus (router)
                    │                         ├──► PreviewConsumer (cap=2, drop_oldest)
                    │                         ├──► StatsConsumer
                    │                         └──► FaceMatchConsumer (cap=4, block)
                    ▼                                       │
           FramePreviewHub (/ws/frames/{id})                ▼
                    ▲                     AnalysisScheduler (2 async loops, mailbox cap=1)
                    │                       │  Priority: _adaptive_score + FRAME_GATE
                    │                       ▼
                    │                     FaceEngineClient (2 child processes, buff_l)
                    │                       │  detect (det_10g) -> align -> embed (w600k_r50)
                    │                       ▼
                    │                     WithinCameraTracker (ByteTrack + 8-frame agg + Re-ID)
                    │                       │
                    ├───────────────────────┴─► analysis_result WS JSON ──► React Overlays
                    │
                    └─► EventWriter (async queue=100, Encrypted JPEG crops + SQLite WAL)
                          └─► StatusHub (/ws/notifications) -> Live History/Tracking/Alerts
```

---

## 2. Exact Files and Functions Responsible for Detection & Recognition

| Layer | File | Key Classes / Functions / Constants | Role |
|---|---|---|---|
| **AI Worker Pool & ORT Setup** | [`ai_engine/worker.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py#L330-L530) | `_load_real_models()`, `_worker_main()`, `FaceEngineClient.warmup()`, `FaceEngineClient.analyze_frame()`, `FaceEngineClient._finish_pending_embeds_parallel()`, `ocr_region()` | Manages `FACE_WORKERS=2` child processes + separate `_ocr_slot`, enforces `FACE_MAX_PENDING_JOBS=4`, clamps `det_size=640` on DirectML, splits `>=4` align crops when `len(_slots)>=2`. |
| **Face Detector Wrapper** | [`ai_engine/face_detection/detector.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/face_detection/detector.py#L32-L88) | `SCRFDDetectorWrapper.detect()` | Calls InsightFace `det_10g` with `max_num=0`, `input_size=(W,H)`, `det_thresh`. Sorts detections descending by area. |
| **Recognizer & Alignment** | [`ai_engine/cnn_model/recognizer.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/cnn_model/recognizer.py#L16-L118) | `ArcFaceRecognizerWrapper.align_face()`, `extract_aligned_batch()`, `align_and_extract()` | 5-point similarity affine warp (`112×112` `arcface`) + L2-normalized `512`-D float32 vector via `w600k_r50`. Bypasses batched inference if `_is_directml`. |
| **Frame Analysis Pipeline** | [`ai_engine/feature_extraction/pipeline.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py#L44-L814) | `compute_pose_metrics()`, `_maybe_enhance_low_light_bgr()`, `run_frame_analysis()`, `QualityThresholds` | Low-light gamma LUT (`mean_g < 55`), detection, Re-ID IoU skip check (`>=0.45`), alignment, Laplacian blur metric, conditional mirrored flip (`yaw_ratio >= 0.22`). |
| **Matcher & Probe Quality** | [`backend/app/services/analysis/matcher.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/matcher.py#L27-L160) | `classify_probe_quality()`, `classify_live_probe_quality()`, `match_probe_against_gallery()` | Quality gating (`>=24 px` & `det>=0.76` & `blur>=36` for small sharp probes) and vectorized `gallery.matrix @ probe` cosine matching with mirror fusion (`max(raw, flip, avg)`). |
| **Tracking & Re-ID Cache** | [`backend/app/services/analysis/tracker.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py#L350-L888) | `WithinCameraTracker`, `_hungarian_match()`, `collect_reid_skip_candidates()`, `get_session_priority_state()`, `record_track_embedding()` | ByteTrack high/low score association, `dt`-scaled displacement fallback, `8`-frame quality-weighted embedding buffer, Re-ID skip candidates (`REID_INTERVAL_SECONDS=2.0`). |
| **Scheduling & Gating** | [`backend/app/services/analysis/scheduler.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py#L182-L1260) | `FaceMatchConsumer`, `AnalysisScheduler._worker_loop()`, `_adaptive_score()`, `_process_packet()` | Bounded mailbox (`1` frame), frame motion gate (`FRAME_GATE_ENABLED=True`), adaptive priority score, Re-ID lookup, `analysis_result` WS emission, EventWriter/OCR dispatch. |
| **Gallery & Events** | [`gallery_cache.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/gallery_cache.py#L80-L220), [`event_writer.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/event_writer.py#L309-L750) | `GalleryCache.get_snapshot()`, `EventWriter._write_one_sync()` | In-memory Fernet-decrypted float32 gallery matrix (`30s` reconcile); async encrypted crop writing & `30s` dedup DB persistence. |
| **CCTV Live Ingest** | [`camera_engine/cctv/live.py`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/cctv/live.py#L140-L485), [`ingest_worker.py`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/ingest_worker.py#L213-L275) | `run_cctv_live_ingestion()`, `_capture_worker()`, `_StdioPipeConnection` | RTSP FFmpeg low-delay capture (`CAP_PROP_BUFFERSIZE=1`), `MotionOnsetDetector` bursts, sync `25 FPS` JPEG encode, raw BGR pickle IPC. |
| **Recorded Ingest** | [`camera_engine/recorded/reader.py`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/recorded/reader.py#L34-L260) | `run_recorded_ingestion()` | Sequential `cap.read()` loop, credit flow control (`8`), software wall-clock pacing in `live_paced`. |
| **Mobile WebRTC & Sampler** | [`camera_engine/mobile/gateway.py`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/mobile/gateway.py#L118-L840), [`sampler.py`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/mobile/sampler.py#L23-L210) | `MobileStreamManager`, `_LatestFrameRelaySourceTrack`, `MobileSlotSampler`, `_decode_and_normalize_av_frame()` | `aiortc` publisher/viewer peer connections, `LatestFrameSlot` (size 1), `MediaRelay(buffered=False)`, `av.VideoFrame` -> BGR resize (`1`-thread executor). |
| **Routing & Preview WS** | [`camera_engine/stream_manager.py`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/stream_manager.py#L250-L875), [`frame_bus.py`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/frame_bus.py#L48-L250), [`ws.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/ws.py#L348-L420) | `_enqueue_live_from_thread()`, `FrameBus.publish()`, `websocket_frames()` | Bridges stdio pipes to `FramePreviewHub` & `FrameBus` (`LIVE` -> `drop_oldest`, `RECORDED` batch -> `block`). |
| **Frontend Display & WebRTC** | [`LivePanel.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx#L457-L1765), [`FaceOverlay.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlay.jsx), [`FaceOverlayFrame.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlayFrame.jsx), [`syncPlayback.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/utils/syncPlayback.js), [`mobileStream.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/services/mobileStream.js), [`monitorStream.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/services/monitorStream.js), [`MobileCamera.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/MobileCamera.jsx) | `useFramePreview`, `MobilePublisherController`, `MonitorViewerSession`, `createSyncPlaybackController`, `computeLiveOverlayOpacity` | WebRTC TX/RX controllers, `requestAnimationFrame` interpolation/fade (`500 ms`/`1500 ms`), SVG/HTML face boxes + [`PersonRefThumb`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/PersonRefThumb.jsx). |

---

## 3. Identified Performance Bottlenecks (with Measured Evidence)

All measurements below were captured sequentially on idle hardware using real project models (`buffalo_l`) and real fixtures (`person_a_front*.jpg`, `person_a_side.jpg`, `person_b_front.JPG`, `two_people.jpg`, `cctv_like_1080p.mp4`, `phone_portrait.mp4`).

### B1. Production Startup Runs CPU-Only `onnxruntime 1.32.0`, Leaving RTX 3050 6GB GPU Idle
- **Verified Code Cause:** Default `deploy/demo.ps1` and `deploy/start.ps1` launch `backend\.venv` unless `-Gpu` is passed. `backend\.venv` only has `onnxruntime==1.32.0` (`['AzureExecutionProvider', 'CPUExecutionProvider']`), so `FACE_DEVICE=auto` in `backend/.env` silently selects CPU even on a CUDA/DirectML-capable workstation. Only isolated `backend\.venv-gpu` contains `onnxruntime-directml 1.24.4` (`['DmlExecutionProvider', 'CPUExecutionProvider']`).
- **Impact (Measured Multi-Face & Multi-Camera Scaling):**

| Scenario (`1280×720`, `det_size=640`, `FACE_WORKERS=2`) | CPU (`backend\.venv`) | DirectML (`backend\.venv-gpu`) | Speedup / Loss |
|---|---|---|---|
| **1 face** (`detect` / `embed` / **`total p50`**) | `123.73` / `124.30` / **`243.62 ms`** | `17.72` / `10.81` / **`29.75 ms`** | **8.19x faster** |
| **4 faces** (`detect` / `embed` / **`total p50`**) | `137.71` / `479.58` / **`622.98 ms`** | `16.17` / `41.62` / **`57.63 ms`** | **10.81x faster** |
| **8 faces** (`detect` / `embed` / **`total p50`**) | `119.96` / `920.21` / **`1,043.44 ms`** | `18.74` / `92.53` / **`109.74 ms`** | **9.51x faster** |
| **12 faces** (`detect` / `embed` / **`total p50`**) | `126.88` / `1,390.47` / **`1,516.36 ms`** | `18.43` / `145.76` / **`164.24 ms`** | **9.23x faster** |
| **1 Cam @ `2.0 FPS`** (`960×540`, `4s` run) | `8/8` analyzed, `0` skips, lag p50 **`327.61 ms`** (max `473.4 ms`) | `8/8` analyzed, `0` skips, lag p50 **`109.12 ms`** (max `137.6 ms`) | **3.00x lower lag** |
| **4 Cams @ `2.0 FPS`** (`32` sampled, `4s` run) | **`18/32`** analyzed (**`12` busy-skipped = 37.5%!**), AI `1.09–1.12 FPS`, lag p50 **`736.62 ms`**, p95 **`1,041.64 ms`** (`16` fade gaps `>500 ms`) | **`32/32`** analyzed (**`0` skips**), AI `2.09–2.13 FPS`, lag p50 **`116.35 ms`**, p95 **`230.22 ms`** | **0% drops on GPU vs 37.5% lost on CPU** |
| **4 Cams @ `4.0 FPS`** (`64` sampled, `4s` run) | **`19/64`** analyzed (**`43` busy-skipped = 67.2%!**), AI **`0.75–1.32 FPS`**, WS gap max **`2,344.0 ms`** (`>1500 ms` box erase!) | **`64/64`** analyzed (**`0` skips**), AI **`4.02–4.03 FPS`**, lag p50 **`96.80 ms`**, max **`153.18 ms`**, WS gap max **`281.0 ms`** | **Sustains 4×4 FPS effortlessly on GPU** |

### B2. DirectML `det_size=640` Hard Lock + Square `1:1` Letterbox Padding Waste
- **Verified Code Cause:** [`ai_engine/worker.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py#L484-L486) forcibly overrides `eff_det_sz = 640` on DirectML due to an older `# SCRFD ONNX Reshape_223 fails on non-640 shapes under DirectML` safeguard. Simultaneously, `detector.detect()` always requests a square `(det_size, det_size)` input tensor.
- **Empirical Discovery:** Under `onnxruntime-directml 1.24.4`, `det_10g.onnx` **no longer fails** on `320`, `480`, `800`, `960`, `1280`, or rectangular `16:9` shapes! Moreover, squaring a `1920×1080` (`16:9`) frame into `(640, 640)` yields only `640×360` of image pixels and **`44%` black padding**:

| Detector Input Tensor (`1920×1080` source) | CPU `p50` (ms) | DirectML `p50` (ms) | Tensor Pixel Area Wasted by Padding |
|---|---:|---:|---|
| `(640, 640)` square (current lock) | `126.00` | `20.65` | `43.75%` black padding (`640×360` active) |
| **`(640, 384)` tight `16:9`** | **`82.81` (`-34.3%`)** | **`13.23` (`-35.9%`)** | `6.25%` (`640×360` in `640×384`) |
| `(960, 960)` square | `307.23` | `40.38` | `43.75%` black padding |
| **`(960, 544)` tight `16:9`** | **`165.62` (`-46.1%`)** | **`25.59` (`-36.6%`)** | `0.7%` padding — **2x resolution in ~25 ms on DirectML!** |
| `(1280, 1280)` square | `529.35` | `66.01` | `43.75%` black padding |
| **`(1280, 736)` tight `16:9`** | **`302.88` (`-42.8%`)** | **`41.59` (`-37.0%`)** | `2.2%` padding — **4x pixel area of 640×360 in ~41.6 ms on DirectML!** |

### B3. DirectML `w600k_r50` Batching Failure (`BatchNormalization_129`)
- **Verified Empirical Observation:** Directly calling `rec._rec_model.get_feat(crops)` on DirectML succeeds for batch size `1` (`13.82 ms`) and raises `RuntimeException: [ONNXRuntimeError] : 6 : RUNTIME_EXCEPTION : Non-zero status code returned while running BatchNormalization node. Name:'BatchNormalization_129' ... 80070057 The parameter is incorrect` for `batch=4` and `batch=8`.
- **Consequence:** [`ArcFaceRecognizerWrapper.extract_aligned_batch`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/cnn_model/recognizer.py#L87-L108) falls back to a sequential Python loop when `_is_directml` is True. Recognition latency scales strictly linearly with face count (`10.8 ms` for 1 face -> `145.8 ms` for 12 faces), making Re-ID embedding skipping critical for busy crowded scenes.

### B4. `FACE_PRELOAD=false` & Sequential Multi-Worker Warmup Spike
- `backend/.env` overrides `FACE_PRELOAD=false`, leaving `FaceEngineClient._slots` cold on server start.
- Even when warmed, [`FaceEngineClient.warmup()`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py#L870-L871) iterates `for slot in self._slots:` sequentially instead of warming both workers concurrently, costing **`8,646.98 ms` (CPU)** and **`10,647.23 ms` (DirectML)** for `workers=2` (`load_ms=9,636.82 ms` + `warmup_ms=1,405.32 ms` D3D12 shader compile on DirectML).

### B5. CCTV Ingestion Serialization & Synchronous Preview JPEG Encoding
- Inside [`run_cctv_live_ingestion`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/cctv/live.py#L401-L479), the single polling thread performs both AI frame normalization + raw BGR `tobytes()` pickling AND synchronous `25 FPS` preview `cv2.imencode(".jpg", quality=78)` (`4.34 ms` per `1080p` frame = `~108 ms/s` per camera, ~`434 ms/s` across 4 streams) + `pickle.dumps()` (`~1.55 MB` per `960×540` raw BGR AI frame + `~80–150 KB` per JPEG preview frame) over anonymous OS pipes ([`_StdioPipeConnection`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/ingest_worker.py#L213-L266)).

### B6. Recorded Video Full-Frame Decode Overhead (`cap.read()` on Skipped Frames)
- [`run_recorded_ingestion`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/recorded/reader.py#L187-L243) calls full `cap.read()` (H.264 decode + YUV->BGR colorspace conversion) **and** queries `CAP_PROP_POS_FRAMES` & `CAP_PROP_POS_MSEC` on **every single frame** even when `pts_ms < next_sample_ms` discards it!
- **Measured on `cctv_like_1080p.mp4` (`1920×1080`, `30.0 FPS`, `300` frames):**
  - `cap.read()` p50/p95 = **`4.17 ms` / `4.76 ms`** per decoded frame (`normalize_bgr(960)` = `0.71 ms`).
  - Extracting only **`20`** sampled frames (`sample_fps=2.0`, `batch` mode) took **`1,392.01 ms`** (`69.60 ms` of wasted full-frame decode per sampled frame!), meaning **`93.3%` (`280/300`) of decoded BGR arrays were thrown away**.
  - `reader.py` also lacks `MotionOnsetDetector`, so rapid entries between fixed `500 ms` steps in recorded files are never dynamically sampled.

### B7. OCR Slot Contention with `FACE_MAX_PENDING_JOBS`
- While OCR runs in a separate `_ocr_slot` subprocess ([`worker.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py#L708-L785)) and is invoked by [`scheduler.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py#L1256-L1260) **after** broadcasting `analysis_result`, [`FaceEngineClient._run_with_limits()`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py#L760-L776) counts **all** active IPC jobs (`analyze_frame` + `ocr_region`) against a single shared `FACE_MAX_PENDING_JOBS=4` cap ([`config.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/config.py#L67)). Slow CPU RapidOCR calls (`FACE_WORKERS=2` + concurrent `/videos/detect-overlay` or recorded-session OCR) can consume `1–2` permits of the global `4`-job budget, raising `ENGINE_BUSY` risk under 4-camera load.

---

## 4. Current Model & Execution Provider Inventory

All model binaries reside in `backend/models/models/buffalo_l/` ([`face-model-license.md`](file:///c:/Users/mahal/Desktop/PubliVex/docs/face-model-license.md)):

| Artifact | Size (Bytes) | Status in Runtime (`allowed_modules=["detection","recognition"]`) | Notes |
|---|---:|---|---|
| `det_10g.onnx` | `16,923,827` | **Active Detector** (SCRFD-10G) | Works up to `(1280,1280)` and rectangular `(640,384)`, `(960,544)`, `(1280,736)` on both CPU (`onnxruntime 1.32.0`) and DirectML (`1.24.4`). Still artificially clamped to `640` in `worker.py:485`. |
| `w600k_r50.onnx` | `174,383,860` | **Active Recognizer** (ArcFace ResNet-50, 512-D L2) | Batching works on CPU (`1->121 ms, 4->510 ms, 8->995 ms`), fails at `BatchNormalization_129` on DirectML for batch > 1 (`13.82 ms` @ `batch=1`), triggering sequential fallback in `recognizer.py:87`. |
| `1k3d68.onnx`, `2d106det.onnx`, `genderage.onnx` | `143.6M / 5.0M / 1.3M` | **Not loaded** (`allowed_modules` excludes them) | Zero runtime overhead; occupy disk pack only. |

**Real-Model Fixture Baseline (`det_size=640`, `det_thresh=0.18`):**
- `person_a_front.jpg` -> Subject A (`yaw=0.0026`, `det=0.8671`): **`0.9841` similarity**.
- `person_a_side.jpg` -> Subject A left profile (`yaw=0.6692`, `det=0.8087`): **`0.6547` raw / `0.6709` flip** (clears `0.55` threshold easily when sharp/large).
- `person_b_front.JPG` -> Impostor B (`yaw=0.0210`, `det=0.8468`): **`0.4224`** (< `0.55`, cleanly rejected).
- `two_people.jpg` -> Face 1 (`det=0.8180`): **`0.7789`** (Subject A); Face 2 (`det=0.8528`): **`0.3661`** (Unknown, cleanly rejected).

---

## 5. Actual Frame Processing & Inference Configuration (Code vs `.env` vs UI Drift)

| Parameter | `config.py` Default | `backend/.env` Override | `settings_store.py` Profiles | Actual UI Runtime Behavior |
|---|---|---|---|---|
| **`FACE_DEVICE`** | `"auto"` | `"auto"` | — | Resolves to **`"cpu"`** in default `.venv` (`onnxruntime` has no DML/CUDA). Must run `.venv-gpu` for DirectML. |
| **`FACE_PRELOAD`** | `False` | `false` | — | **Cold start** (`8.6–10.6 s` stall on first `start_processing`). |
| **`FACE_DET_SIZE` / `det_size`** | `640` | `640` | `strict: 640`, `balanced: 800`, `cctv_relaxed: 960` | Demo default `balanced` asks for `800`, **silently clamped to `640`** whenever DirectML is active (`worker.py:485`). |
| **`DEFAULT_SAMPLE_FPS`** | `2.0` | `2.0` | — | **Dashboard (`LivePanel.jsx:887`) & Mobile auto-start (`mobile.py:195`) & `ProcessingPage` fallback (`158`) all run `2.0 FPS` (`500 ms` gap)!** Only `VideoProcessingPage` (`3.0 FPS`) and Dashboard offline panel (`3.0 FPS`) request `3.0 FPS`. |
| **`MAX_FRAME_SIDE`** | `960` | `960` | `strict/balanced: 1280`, `cctv_relaxed: 1920` | `processing_service.py:286` takes `max(960, cfg.max_frame_side)` = `1280` unless `ProcessingPage.jsx:159` sends explicit **`max_frame_side: 960`** or per-camera `VideoSource` overrides it. |
| **`probe_min_face_px` / `det_score`** | `50 px / 0.60` | `—` | `balanced: 40px / 0.50`, `cctv_relaxed: 32px / 0.40` | [`classify_live_probe_quality`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/matcher.py#L38-L63) relaxes pixel floor to `max(24.0, 0.58 * min_face_px)` (`24 px`) only when `det>=0.76` and `blur>=36`. **Bug**: faces `>=40 px` short-circuit at `classify_probe_quality()` and skip blur check completely (`blur=21.6` still gets embedded!). |
| **`FRAME_GATE_ENABLED` / `REID`** | `True` / `2.0s` | Inherited (`True`) | — | Live scheduler yields frames `<0.85s` if `reid_cache_hits >= 1` (`scheduler.py:830`), or `<1.0s` if no active tracks and motion `<0.015`. |
| **Mobile Constraints** | `1280×720 @ 30fps`, `2 Mbps` | `1280×720 @ 30fps` | `hd_max: 1920×1080 @ 4 Mbps` (`mobile.py:53-56`) | [`MobileCamera.jsx:394-399`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/MobileCamera.jsx#L394-L399) uses fallback `640×480@15` before config loads; `mobileStream.js:125` enforces `degradationPreference: 'maintain-resolution'`. |
| **Overlay Hold / Fade** | `—` | `—` | `—` | [`syncPlayback.js:10-11`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/utils/syncPlayback.js#L10-L11): **`fadeStart = 500 ms`, `maxAge = 1500 ms`** on BOTH Mobile Live and Smooth CCTV (`LivePanel.jsx:481`). |

---

## 6. Reasons for Missed Moving & Distant Faces

### 6.1 Why Moving & Passing Faces Are Missed
1. **`500 ms` Default Sampling Cadence + `MotionOnsetDetector` Token Depletion**:
   - At `DEFAULT_SAMPLE_FPS=2.0`, frames are analyzed once every `500 ms`. [`MotionOnsetDetector`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/frame_processor.py#L128-L200) starts with `1.0` token and refills at only `0.35 tokens/s` (`~1` extra sample every `2.85 s`).
   - **Measured on a `5.0 s` sustained walk (`30 Hz` synthetic pass):** after an initial burst at `0.10 s` and one refill burst at `2.90 s`, effective sample rate collapsed to **`2.4 FPS`** with **`8` gaps of `500 ms`**, insufficient to reliably catch a brisk walker whose clear face angle lasts `<400 ms`.
2. **CPU Multi-Camera Mailbox Overwrites (`37.5–67.2%` Dropped Samples)**:
   - On CPU (`backend\.venv`), `AnalysisScheduler.mailbox` (`maxsize=1`) and `FrameBus` overwrite unread frames whenever `detect + embed` (`244–1,516 ms`) exceeds `1 / sample_fps`. At `4 cams @ 4 FPS`, `43/64` sampled frames were dropped (`busy_skipped`) before ever reaching the detector.
3. **Motion Blur Degrades ArcFace Embeddings Before Detector Scores Drop**:
   - **Measured (`front_80px` at `960/640`, scaled to `40.5 px`):**
     - Sharp (`blur=114.5`): `det=0.9027`, cosine similarity **`0.9170`**.
     - Moderate horizontal motion blur (`blur_k=7`, `blur=37.5`): `det=0.8997`, similarity drops to **`0.7398`**.
     - Heavy motion blur (`blur_k=15`, `blur=21.6`): `det=0.8897` (still high!), yet `w600k_r50` cosine similarity crashes to **`0.2458`** (**missed/unrecognized** despite `det_score=0.89`).

### 6.2 Why Small & Distant Faces Are Missed
- **`MAX_FRAME_SIDE=960` + `det_size=640` Double Downscaling (`audit_bench_cpu.json` & `audit_extra_cpu.json`):**

| Native Face Height in `1920×1080` Source | Config `(max_side / det_size)` | `det_10g` Score | Effective `face_px` After Downscale | `blur_laplacian` | `classify_live_probe_quality` | `w600k_r50` Similarity |
|---|---|---:|---:|---:|---|---|
| **`28 px`** | `960 / 640` | `0.7922` | `14.51 px` | `19.15` | **REJECTED (`low_quality`)** | **`0.4555` (< `0.55`)** |
| **`28 px`** | `1280 / 800` | `0.8144` | `19.06 px` | `23.49` | **REJECTED (`low_quality`)** | `0.6855` |
| **`28 px`** | **`1920 / 960`** | **`0.8346`** | **`28.31 px`** | **`65.29`** | **PASS** | **`0.8832`** |
| **`36 px`** | `960 / 640` | `0.8246` | `18.42 px` | `29.72` | **REJECTED (`low_quality`)** | `0.7050` |
| **`36 px`** | **`1280 / 800`** | **`0.8842`** | **`24.61 px`** | **`41.71`** | **PASS** | **`0.8334`** |
| **`36 px`** | **`1920 / 960`** | **`0.8707`** | **`36.74 px`** | **`98.57`** | **PASS** | **`0.9099`** |
| **`48 px`** | `960 / 640` | `0.8493` | `24.83 px` | `47.83` | PASS | `0.8307` |
| **`20 px`** *(tiny probe)* | `1920 / 640` vs `1920 / 960` | `0.738` vs `0.823` | `20.0 px` | `—` | **REJECTED (`<24 px` hard floor)** | `—` |

**Key Proof:** `det_10g` STILL detects faces down to `16–20 px` (`0.74–0.84` score at `960×960`!), **but** PubliVex's default `960 px` ingest clamp + `640` DirectML lock cuts face dimensions in half before alignment (`14.5–18.4 px`), failing both `classify_live_probe_quality`'s `24.0 px` hard floor and `w600k_r50` discriminative detail (`0.4555`). Meanwhile, DirectML `det_size=(1280, 736)` takes only `41.59 ms` and preserves `100%` of native `720p`/`1080p` distant detail.

---

## 7. Reasons for Identity Loss During Continuous Movement

When a registered person stays clearly visible in view, their name/box disappears or flickers for **four verified code reasons**:

1. **`500 ms` Fade / `1,500 ms` Wipe Timer (`LivePanel.jsx:480-505` + `syncPlayback.js:10-11`):**
   - `computeLiveOverlayOpacity()` starts fading at **`500 ms`** and hits **`0` opacity at `1,500 ms`**, at which point `LivePanel.jsx:482` sets `faces: []`.
   - Even when working properly at `DEFAULT_SAMPLE_FPS=2.0`, every single analysis cycle reaches `~500–750 ms` age just before the next frame completes, causing constant visibility pulsing; on CPU (`4 cams`: p95 lag `1,042–1,056 ms`, max WS gap `2,344 ms`), overlays repeatedly expire completely.
2. **Zero Track Identity Hysteresis Across Single-Frame Degradation (`scheduler.py:920-955, 1099-1132`):**
   - `WithinCameraTracker` successfully keeps a single `local_track_id=1` across slow, moderate, and `75 px` brisk walking steps (`walk_tracker_fragmentation` verified `1` track across all `8` frames), and stores `tr.last_outcome_confirmed` + 8-frame embeddings ([`tracker.py:454-484`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py#L454-L484)).
   - **However**, `scheduler.py` never consults the track's prior confirmed state when emitting `ws_faces`! If **one frame** catches mid-blink, motion blur (`sim` dips to `0.246`), or partial edge clip (`border_touch=True`), `scheduler.py` emits `kind="no_match"` or `kind="low_quality"` with `label=None, person_id=None`. Since `show_unregistered_boxes` defaults to `false`, [`FaceOverlay.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlay.jsx) and [`FaceOverlayFrame.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlayFrame.jsx#L52-L58) immediately drop the box and reference photo to zero.
3. **`FRAME_GATE_ENABLED` Suppresses `analysis_result` Emissions While UI Fade Timer Counts Up (`scheduler.py:829-838`):**
   - When an enrolled track is confirmed and relatively still (`diff_val < 0.008`), `scheduler.py` skips publishing under multi-cam contention up to `0.85 s`, pushing client `ageMs` past `500 ms` fade without refreshing `latestAnalysisAtMs` — causing the box to fade while the person stands still!
4. **Strict Re-ID Cache Conditions Disable Skipping on Side Walkers (`scheduler.py:1056-1063` & `pipeline.py:710`):**
   - `strong_enough_for_reid` requires `yaw_val < 0.35`, `blur >= 45.0`, and `similarity >= match_threshold + 0.08`, AND `collect_reid_skip_candidates()` requires `IoU >= 0.45` against raw Kalman prediction (`pipeline.py:710`). Any fast lateral step or `3/4` side-angle (`yaw >= 0.35`) receives **zero** Re-ID skip hits (verified `0` hits across all moving benchmark runs), forcing continuous redundant `w600k_r50` extractions. Also in [`MobileLive / SmoothCCTV` (`LivePanel.jsx:489-490`)](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx#L489-L499), React interpolates linearly for `220 ms` and extrapolates out to `1,200 ms`, causing visual box lag/overshoot when people stop or change direction between `500 ms` samples.

---

## 8. Camera-Specific Performance Analysis

### 8.1 CCTV Live (`RTSP -> ingest_worker -> StreamManager -> FramePreviewHub`)
- **Verified Strength:** `_capture_worker` + `FFMPEG nobuffer|low_delay` reads cleanly without decoder buildup; DirectML `25 FPS` preview + `4 FPS` AI works well when GPU is used.
- **Verified Weaknesses:** (1) Synchronous `cv2.imencode(".jpg")` (`4.34 ms`/frame @ `1080p`) inside the same thread emitting AI frames; (2) unconditional JPEG encode/IPC even when `FramePreviewHub` has **0** `/ws/frames` subscribers ([`stream_manager.py`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/stream_manager.py#L503-L524) enables `preview` for the session lifecycle); (3) default `2.0 FPS` + `960 px` ingest + `500 ms` UI fade creates strobing boxes.

### 8.2 Mobile Live (`MobileCamera.jsx -> aiortc -> MobileSlotSampler -> MonitorViewerSession`)
- **Measured `aiortc` Loopback (`1280×720 @ 30.0 FPS`):** Clean local loopback achieved **`30.16 FPS` server RX**, **`29.18 FPS` viewer relay**, and **`4.97 ms` p50 (`6.67 ms` p95)** in `_decode_and_normalize_av_frame(960)` — proving `aiortc` + `LatestFrameSlot` + `MediaRelay(buffered=False)` are **not** inherently slow on an uncongested link.
- **Root Causes of Real-Device Low FPS & Frame Drops:**
  1. **`degradationPreference: 'maintain-resolution'` (`mobileStream.js:125`):** Explicitly instructs mobile Chrome/Safari WebRTC congestion control to **sacrifice frame rate first** while locking `1280×720`/`1080p`, amplified by [`mobileStream.js:423-432`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/services/mobileStream.js#L423-L432) stepping down `maxFramerate` whenever `RTT > 280 ms` or `fractionLost >= 0.04`.
  2. **Shared FastAPI Asyncio Event Loop (`gateway.py:614-674`):** Publisher RTP packet reception, `aiortc` software VP8/H.264 decoding, `MediaRelay` encoding to desktop viewers, FastAPI API handlers, and `/ws/frames` binary streaming all share ONE asyncio event loop thread. Any synchronous hiccup stalls RTP jitter pacing.
  3. **Portrait Scaling & Square Padding Waste (`phone_portrait.mp4`: `478×850`):** Portrait frames (`9:16`) letterboxed into `(640, 640)` waste `44%` horizontal tensor width (`360×640`), AND `MobileCamera.jsx:394-396` defaults to `640×480@15` before config fetch completes.
  4. **No Hardware Codec SDP Preference / Localhost-only ICE Defaults:** `ICE_STUN_URLS=` (empty in `.env`) leaves NAT/hairpin phones relying on host candidates only (which often stall or trigger IPv6/firewall retries).

### 8.3 Offline / Recorded Video (`VideoProcessingPage` & Dashboard Offline Panel)
- **Measured Overhead:** `run_recorded_ingestion` decodes **100%** of frames (`cap.read()` `4.17 ms` each -> `1,392 ms` total for 10 s `1080p @ 30fps` yielding only `20` frames = **`69.6 ms` per sampled frame**) and lacks `MotionOnsetDetector`.
- **Playback Sync:** `syncPlayback.js` (`createSyncPlaybackController`) pauses recorded `<video>` with `"Analysing..."` whenever `video_time > maxAnalyzedSeconds` (`live_paced` mode). On CPU (`backend\.venv`) or when OCR runs, playback stalls repeatedly because `ProcessingPage` defaults to `960 px` and batch/live share the `2`-worker CPU pool.

### 8.4 Multiple Simultaneous Cameras (`4` Streams)
- With `FACE_WORKERS=2`: CPU drops `37.5%–67.2%` of frames; DirectML sustains **`4 × 4.0 FPS` (`16 AI FPS` aggregate) at `96.8 ms` p50 E2E lag** and **`0` dropped frames**, **provided** `det_size` and multi-face `w600k_r50` load don't exceed VRAM (`~430–905 MB` out of `6,144 MB`). However, if `4` streams all display `8–12` simultaneous faces (`~145 ms` sequential DirectML embed each = `580 ms` total work / cycle), DirectML workers saturate unless Re-ID skipping works reliably and `FRAME_GATE` avoids burning GPU cycles on static background frames.

---

## 9. Recommended Optimized Architecture

Preserve the existing FastAPI + React + `buffalo_l` (`det_10g` + `w600k_r50`) + `0.55` threshold + `EventWriter` + RBAC architecture, applying these targeted engineering upgrades:

```
1. RUNTIME & GPU DEFAULTING
   └─ Auto-select DirectML (.venv-gpu) in launcher scripts when RTX/GPU present;
      FACE_PRELOAD=true; parallel asyncio/thread warmup across all worker slots.

2. ASPECT-AWARE & DISTANT-FACE DETECTION
   ├─ Remove obsolete DirectML det_size=640 lock (worker.py:485).
   ├─ Compute orientation-matched tensor sizes multiple of 32:
   │    16:9 landscape -> (960, 544) [25.6 ms DML] or (1280, 736) [41.6 ms DML]
   │     9:16 portrait  -> (544, 960) on mobile portrait streams
   └─ Raise default max_frame_side >= 1280 (1920 on DML) & enforce blur check on ALL
      probe sizes (prevent blur=21 / sim=0.24 frames from corrupting confirmed tracks).

3. CONTINUOUS RECOGNITION & TRACK HYSTERESIS
   ├─ WithinCameraTracker: add track-level identity hysteresis (confirmed_person_id,
   │    hold_ttl <= 1.2s / 3 frames) so a single blurry/angled frame emits the track's
   │    held identity (marked stale/carried) instead of flashing no_match/disappearing.
   ├─ Scheduler: emit lightweight track_keepalive / bbox heartbeat when FRAME_GATE yields;
   │    widen Re-ID skip IoU check against velocity-extrapolated box & allow short Re-ID
   │    caching on stable 3/4 tracks.
   └─ Frontend (LivePanel / syncPlayback): replace 500ms-fade / 1500ms-erase with smooth
      track-ID Kalman/lerp hold up to 1.8s (only expiring when track truly leaves/times out).

4. SOURCE-SPECIFIC THROUGHPUT FIXES
   ├─ Recorded (reader.py): use cap.grab() across skipped frames and cap.retrieve() ONLY
   │    on sampled/motion frames (expected ~4-6x faster skipping of unanalyzed frames).
   ├─ CCTV Live (live.py): gate 25 FPS cv2.imencode preview_jpeg on active WS viewer count
   │    and move encoding off the sampling critical path; use SharedMemory/memmap ring for
   │    raw BGR frames instead of >1.5 MB pickle IPC copies.
   └─ Mobile WebRTC: switch degradationPreference -> 'balanced' (preserve FPS >= 24),
      prefer hardware H.264/VP8 cleanly, load config defaults cleanly before capture.
```

---

## 10. Proposed Implementation Phases

1. **Phase 1 — Quick Wins & GPU Unlock (Lowest Risk, Immediate `4–8x` Speedup)**
   - Remove the obsolete `det_size=640` DirectML clamp in `ai_engine/worker.py:485`.
   - Default `FACE_PRELOAD=true`, parallelize worker warmup across `self._slots`, and auto-detect `.venv-gpu` / `DmlExecutionProvider` cleanly in `deploy/demo.ps1` and `deploy/start.ps1` (keeping CPU fallback intact).
   - Separate OCR job limits from `FACE_MAX_PENDING_JOBS` (`_ocr_pending_jobs`) so slow OCR never steals face-worker permits.
   - Update `ProcessingPage.jsx:158-159` and `.env` guidance (`DEFAULT_SAMPLE_FPS=4.0` when on GPU / `3.0` baseline, `MAX_FRAME_SIDE=1280`/`1920`) so distant `28–36 px` faces aren't pre-crushed.
2. **Phase 2 — Recognition Continuity & Overlay Anti-Flicker (Solves Disappearing Identity)**
   - Add per-track identity hysteresis (`hold_frames` / TTL bounded strictly within a verified contiguous `local_track_id` and immediately cleared on track loss, proximity swap risk, or `evict_person`) in `WithinCameraTracker` + `AnalysisScheduler`.
   - Fix `classify_live_probe_quality()` so `>=40 px` frames also respect extreme blur (`blur_laplacian < 24`) instead of letting `sim=0.24` smear track state or trigger false `no_match`.
   - Fix `LivePanel.jsx` & `syncPlayback.js` `500 ms` fade / `1500 ms` hard wipe on Live CCTV & Mobile (raise smooth hold threshold, refresh timestamp on `FRAME_GATE` keepalive events).
3. **Phase 3 — Aspect-Aware Rectangular Inference & Recorded `grab()` Speedup**
   - Dynamically compute rectangular `input_size` multiple-of-`32` matching aspect ratio (`(960, 544)` / `(1280, 736)` landscape, `(544, 960)` portrait) inside `worker.py` / `detector.py` (`~36–46%` faster detection & sharper small faces).
   - Switch `camera_engine/recorded/reader.py` frame skipping from `cap.read()` to `cap.grab()` + `cap.retrieve()` only at sample points + add `MotionOnsetDetector` budget on recorded streams.
   - Increase `MotionOnsetDetector` steady-walk agility (higher token cap/refill for brisk multi-second crossings, gated safely on GPU availability).
4. **Phase 4 — Mobile WebRTC FPS Stability & CCTV Preview Offload**
   - Change `mobileStream.js` `degradationPreference` from `'maintain-resolution'` to `'balanced'`, refine adaptive bitrate/FPS recovery hysteresis (`MobileCamera.jsx` default `720p@30` fallback), and allow configurable H.264/VP8 SDP preference + LAN ICE guidance.
   - Gate `cctv/live.py` `25 FPS` JPEG encode on active `/ws/frames` viewer demand (`has_subscribers`) and optimize frame transport (shared memory / lower-overhead serialization for raw BGR frames).
5. **Phase 5 — Validation & Regression Benchmarking**
   - Run full unfiltered `pytest`, Vitest, `oxlint`, Vite build, and 1/2/4-camera real-fixture E2E latency + recall + anti-swap + threshold (`0.55`) calibration benchmarks across CPU and DirectML.

---

## 11. Risks & Compatibility Issues

1. **DirectML `BatchNormalization_129` Constraint on `w600k_r50.onnx`:** Do **not** remove `if not self._is_directml:` in `recognizer.py:87`; batch sizes > 1 remain broken on `onnxruntime-directml 1.24.4` for `w600k_r50`. Keep sequential batch=1 GPU extraction + expand safe Re-ID skip caching to offset multi-face scaling.
2. **CPU-Only Hardware Compatibility:** Systems without discrete GPU or `.venv-gpu` must remain fast and responsive; setting rectangular `input_size` (`640×384` / `960×544`) cuts CPU detection by `34–46%`, and lower `sample_fps` / adaptive throttling must still prevent CPU mailbox saturation.
3. **Strict Biometric & Security Invariants:** Track-level identity hysteresis MUST remain strictly ephemeral per `local_track_id`, aborting immediately on `IoU`/proximity crossing (`collect_reid_skip_candidates` guards) or `evict_person()` so identity transfers or deleted-person leaks can never occur. Matching threshold (`0.55`), `biometric_view` gating on `PersonRefThumb`, unknown-person rejection, and non-commercial InsightFace license constraints remain unchanged.
4. **Zero Database Migration Needed:** None of Phases 1–4 require altering SQLite/PostgreSQL schemas or `FaceEmbedding` vector format (`buffalo_l` `w600k_r50` remains untouched, preserving all existing enrollments).
5. **Physical Camera & Phone Validation Gap:** Loopback `aiortc` benchmarks verified local decode/relay (`30.16 FPS`) cleanly, whereas real Wi-Fi packet loss, smartphone thermal throttling, and RTSP camera H.264 keyframe jitter require post-implementation testing on live hardware LAN.
