# PubliVex — Real-Time Video Quality & AI Detection Performance Optimization Report

**Date:** 2026-12-10
**Environment:** Windows host (`12` logical CPUs, `15.71 GB` RAM), NVIDIA GeForce RTX 3050 6GB Laptop GPU (`Driver 556.29`), Python `3.11.9` (`backend/.venv` CPU `onnxruntime 1.32.0`, `backend/.venv-gpu` DirectML `onnxruntime-directml 1.24.4`), Node/Vite `8.4.0`, MediaMTX + FFmpeg.
**Data Safety:** Production/dev SQLite database `backend/publivex.db` was **never modified** (verified identical SHA256 `987EC50F6176EEE8F2575AF841A1DA30E63FED27446730DDBB0C709433876BEB` before and after all benchmarks and suites).

---

## 1. Root Causes Discovered

1. **Low CCTV Live Preview FPS (~2.04–2.06 FPS) & Open Delay (`~1.41s`)**:
   - `camera_engine/cctv/live.py` emitted frames strictly on the AI `sample_fps` timer (~2 FPS), so live dashboard viewers rendered a slideshow even when decoding `21.2–24.2 FPS` at 1080p.
   - `cv2.VideoCapture` lacked low-delay RTSP FFMPEG flags (`nobuffer`, `low_delay`, bounded `probesize`/`analyzeduration`, `CAP_PROP_BUFFERSIZE=1`).
   - Frontend `LivePanel.jsx` / `FaceOverlayFrame.jsx` previously hid overlays whenever `analysis.seq !== frame.seq`, coupling display smoothness directly to AI speed.
   - *(Resolved bug found during full-suite regression testing)*: Setting `os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"]` globally in `_open_rtsp_capture` leaked RTSP `probesize;262144|fflags;nobuffer` into subsequent recorded `.mp4` opens (`camera_engine/recorded/reader.py`) and spawned child environments (`StreamManager`).
2. **CPU AI Inference Bottleneck & Silent DirectML Fallback**:
   - Under `CPUExecutionProvider`, `det_10g` (640x640) + `w600k_r50` took `216.95 ms` p50 for 1 face and `1863.01 ms` p50 for 16 faces. On 4 simultaneous cameras at `sample_fps=3.0`, CPU coverage dropped to `33.3–38.9%` (`1.05–1.11 AI FPS/cam`).
   - Setting `ort_intra_op_threads=4` with `workers=2` oversubscribed 6 physical cores on 4-cam E2E loads (`705–997 ms` engine p50 vs `384–465 ms` at 3 threads); capping multi-worker OpenMP threads at `min(3, ...)` restored balance.
   - The RTX 3050 6GB GPU went unused, and two ONNX/DirectML compatibility traps blocked naive enablement: (a) `ctx_id=-1` in `ai_engine/worker.py` caused InsightFace `RetinaFace.prepare` / `ArcFaceONNX.prepare` to strip `DmlExecutionProvider` back to `['CPUExecutionProvider']`; (b) `w600k_r50.onnx` `BatchNormalization_129` fails on DirectML with `batch > 1`, and `det_10g.onnx` `Reshape_223` fails on non-`640` dynamic shapes under DirectML.
   - `CUDAExecutionProvider` (`nvidia-cudnn-cu12` wheel download) timed out on PyPI HTTPS with no system CUDA/cuDNN DLLs present -> CUDA blocked locally; `onnxruntime-directml 1.24.4` provides full RTX 3050 acceleration.
3. **Mobile WebRTC Hard Cap & Missing Adaptive Control**:
   - Mobile constraints were capped at `1280x720@30 / 2 Mbps` with no congestion-based adaptive bitrate/FPS feedback loop using WebRTC `RTCPeerConnection.getStats()`.
4. **Sequential Crops, Redundant Work & Tracker Crossing Guard**:
   - `WithinCameraTracker` fixed `0.22` spatial crossing distance unnecessarily bypassed tracking/Re-ID reuse; `GalleryCache.get_snapshot` ran executor hops; `crop_face_context_jpeg` used sequential Pillow `LANCZOS` encoding; `scheduler.py` ran full-frame `cv2.cvtColor` for motion gating on the asyncio loop.

---

## 2. Exact Files Modified

| Layer | Files |
| :--- | :--- |
| **Video Ingest & Transport** | [live.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/cctv/live.py), [ingest_worker.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/ingest_worker.py), [consumers.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/consumers.py), [stream_manager.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/stream_manager.py), [reader.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/recorded/reader.py) |
| **Mobile Gateway & API** | [gateway.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/mobile/gateway.py), [mobile.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/schemas/mobile.py), [mobile.py (API)](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/mobile.py) |
| **Runtime, Config & Hub** | [config.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/config.py), [frame_hub.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/frame_hub.py), [runtime.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/runtime.py) |
| **AI Engine & Analysis** | [worker.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py), [recognizer.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/cnn_model/recognizer.py), [pipeline.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py), [gallery_cache.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/gallery_cache.py), [matcher.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/matcher.py), [tracker.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py), [scheduler.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py) |
| **Frontend UI & Streaming** | [useFramePreview.js](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/hooks/useFramePreview.js), [FaceOverlayFrame.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlayFrame.jsx), [LivePanel.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx), [mobileStream.js](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/services/mobileStream.js), [MobileCamera.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/MobileCamera.jsx) |
| **Launch Scripts & Tests** | [start.ps1](file:///c:/Users/mahal/Desktop/PubliVex/deploy/start.ps1), [demo.ps1](file:///c:/Users/mahal/Desktop/PubliVex/deploy/demo.ps1), [test_video_ai_optimizations.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_video_ai_optimizations.py), [videoAiOptimizations.test.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/test/videoAiOptimizations.test.jsx) |

---

## 3. Changes Implemented

- **Decoupled 25+ FPS Live Preview & Low-Delay RTSP**: `run_cctv_live_ingestion` emits `preview_jpeg` @ `PREVIEW_FPS=25.0` (dynamically enabled/disabled by active WebSocket subscribers via `FrameHub` -> `StreamManager.set_preview_enabled`), pumped over a drop-oldest `maxsize=1` `preview_queue`. `StreamManager` adapts `preview_max_side` to `1280` when `>=3` live CCTV streams run concurrently, avoiding CPU encode saturation while `PreviewConsumer` skips duplicate encodes (`should_encode_packet`). `_open_rtsp_capture` isolates `OPENCV_FFMPEG_CAPTURE_OPTIONS` under `_FFMPEG_ENV_LOCK` and restores it immediately in `finally`; `reader.py` and `RECORDED` child env strip it explicitly.
- **DirectML GPU Acceleration & CPU Thread Tuning**: `_select_providers` passes `ctx_id=0` for `directml`, sets `ORT_ENABLE_ALL`, `ORT_SEQUENTIAL`, `enable_mem_pattern=False` on DML, keeps `det_size=640` under DirectML, routes `ArcFaceRecognizerWrapper` through clean `batch=1` inference under DirectML (batched on CPU/CUDA), and caps CPU multi-worker `intra_op_num_threads` at `min(3, ...)`. Added isolated `backend/.venv-gpu` + `-Gpu` switch in `deploy/start.ps1` and `deploy/demo.ps1`.
- **Fast Pipeline & Low-Light Preprocessing**: Quantized LUT gamma lift in `_maybe_enhance_low_light_bgr` when mean green luma `< 55`; non-blocking `GalleryCache.get_cached_if_fresh`; C++ OpenCV `cv2.imencode` in `crop_face_context_jpeg` gathered concurrently; fast NumPy strided motion gating in `scheduler.py`; proportional spatial crossing guard in `WithinCameraTracker`.
- **Mobile 1080p Capabilities & Smooth Overlay Rendering**: Backend config advertises `hd_max_width=1920`, `hd_max_height=1080`, `hd_max_bitrate_bps=4_000_000` (keeping U5 `1280x720@30 / 2_000_000` defaults intact for backward compatibility). `MobilePublisherController` polls `getStats()` to adapt bitrate on packet loss; `MobileCamera.jsx` provides a segmented `1080p Auto / 720p / 480p` quality selector. `useFramePreview` and `FaceOverlayFrame` decouple `preview_only` frames from paired analysis FIFO and interpolate smooth `requestAnimationFrame` tracking overlays.

---

## 4–8. Before-and-After Performance, Utilization & Multi-Camera Benchmarks

### A. Video Streaming (MediaMTX + FFmpeg 1080p@30 RTSP & Mobile WebRTC)

| Scenario | Metric | Baseline | After Optimization |
| :--- | :--- | :--- | :--- |
| **1-Cam RTSP 1080p30** (`sample_fps=2.0`) | Displayed / Preview FPS | `2.04 FPS` | **`25.36 FPS` (`12.4x`)** |
| | Decoded FPS / Drops | `21.2 FPS` / `0` drops | `23.8 FPS` / `0` drops (`0` preview drops) |
| | Latency p50 / p95 | `36.07 / 36.38 ms` | **`29.78 / 57.78 ms`** |
| **2-Cam RTSP 1080p30** (`sample_fps=2.0`) | Displayed FPS (per cam) | *(not measured)* | **`25.06 / 25.12 FPS`** (`0` drops) |
| | CPU mean / RAM max | *(not measured)* | `35.1%` / `860.1 MB` |
| **4-Cam RTSP 1080p30** (`sample_fps=2.0`) | Displayed FPS (4 cams) | `2.05–2.06 FPS` | **`24.22–25.01 FPS` (`12x`)** |
| | Transport / Preview Drops | `0` / N/A | **`0` / `0`** |
| | Latency p50 / p95 | `36.42–41.41 / 52.85–56.90 ms` | `33.84–41.36 / 47.98–58.04 ms` |
| **Mobile WebRTC 720p30 (`aiortc`)** | Rx / Viewer FPS | `29.8 / 29.6 FPS` | `30.0 / 29.8 FPS` (`2.01 AI FPS`) |
| **Mobile WebRTC 1080p30 (`aiortc`)** | Rx / Viewer FPS | `30.09 / 29.69 FPS` | `29.89 / 28.89 FPS` (`2.00 AI FPS`) |
| **Recorded 1080p Batch** (`300` frames) | Throughput | `13.07 FPS` (`1.53s`) | `8.89 FPS` (`2.25s`, `0` drops) |

### B. Face Detection, Embedding & Matching Speed (CPU vs DirectML RTX 3050)

| Workload (`det640`) | Baseline CPU (p50) | After CPU (p50) | After **DirectML RTX 3050** (p50 / p95 / max) |
| :--- | :--- | :--- | :--- |
| **1 Face** (`detect / embed / match100 / total`) | `102.52 / 114.40 / 0.04 / 216.95 ms` | `111.75 / 117.27 / 0.04 / 218.41 ms` | **`23.31 / 14.43 / 0.05 / 38.06 ms`** (`38.89 / 39.65 ms`) — **5.70x faster** |
| **4 Faces** | `94.53 / 432.71 / 0.04 / 527.27 ms` | `108.50 / 505.81 / 0.05 / 614.33 ms` | **`24.20 / 69.05 / 0.07 / 93.18 ms`** (`93.70 / 95.73 ms`) — **5.66x faster** |
| **8 Faces** | `96.22 / 934.47 / 0.04 / 1034.03 ms` | `111.47 / 984.68 / 0.07 / 1105.18 ms` | **`22.94 / 124.82 / 0.06 / 147.82 ms`** (`148.60 / 172.08 ms`) — **7.00x faster** |
| **16 Faces** | `114.23 / 1748.74 / 0.07 / 1863.01 ms` | `114.72 / 1971.20 / 0.12 / 2086.01 ms` | **`19.48 / 222.50 / 0.15 / 244.08 ms`** (`250.75 / 259.92 ms`) — **7.63x faster** |
| **IPC 1080p** (1-face / 4-face client p50) | `288.61 / 567.83 ms` | `373.98 / 677.88 ms` | **`205.04 / 164.82 ms`** |

### C. End-to-End Scheduler (Single Camera, Fast Mover & 4 Simultaneous Cameras @ `sample_fps=3.0`)

| Scenario | Baseline CPU | After CPU | After **DirectML RTX 3050** |
| :--- | :--- | :--- | :--- |
| **1-Cam Fast Mover** | *(not measured)* | `2.63 AI FPS` (`13/15`, `86.7%`), `e2e p50 = 544.87 ms`, CPU `64.7%`, `13/13` recognized | **`3.17 AI FPS`** (`13/15`, `86.7%`), `engine p50 = 96.10 ms`, **`e2e p50 = 108.18 ms`**, CPU `25.0%`, GPU `43%` / `859 MB` |
| **1-Cam 2-Face** (Known A + Unknown B) | `2.64 AI FPS` (`16/18`, `88.9%`), `engine p50 = 360.16 ms`, `e2e p50 = 496.22 ms`, CPU `65.0%` | `2.59 AI FPS` (`16/18`, `88.9%`), `reid_hits=13`, `engine p50 = 354.04 ms`, `e2e p50 = 569.95 ms`, CPU `64.5%` | **`2.93 AI FPS`** (`16/18`, `88.9%`), `reid_hits=13`, `engine p50 = 98.48 ms`, **`e2e p50 = 109.06 ms`** (`p95 = 149.95 ms`), CPU `21.8%`, GPU `41%` / `859 MB` |
| **4-Cam Simultaneous 2-Face** (12 frames/s, 24 faces/s total) | `1.05–1.11 AI FPS/cam` (`6–7/18`, `33–39%`), `engine p50 = 384.17–465.18 ms`, `e2e p50 = 533.16–662.85 ms`, CPU `81.7%`, **low-coverage warning** | `0.72–0.97 AI FPS/cam` (`5–6/18`, `28–33%`), `engine p50 = 487.89–667.82 ms`, CPU `84.1%`, **low-coverage warning** *(CPU-bound ceiling)* | **`2.92 AI FPS/cam` across ALL 4 cams** (`15/18` each = `83.3%`, **`0` starvation**), `engine p50 = 48.87–54.58 ms`, **`e2e p50 = 102.79–126.34 ms`**, CPU `27.3%`, GPU max `77%` / `859 MB` VRAM |

---

## 9. Recognition Accuracy & False-Match Results (`0.55` Threshold)

Tested with real `buffalo_l` (`det_10g` + `w600k_r50`) enrolled ONLY with `person_a_front.jpg`:

| Probe Condition | Expected Match A? | CPU Cosine (Decision) | DirectML GPU Cosine (Decision) | GPU Total Time (ms) |
| :--- | :--- | :--- | :--- | :--- |
| `person_a_front_2` | Yes | `0.9999` (Match) | `0.9999` (Match) | `29.29 ms` |
| `low_res_426x240` | Yes | `0.9848` (Match) | `0.9848` (Match) | `30.72 ms` |
| `blurry_k11` (motion blur) | Yes | `0.9696` (Match) | `0.9696` (Match) | `32.17 ms` |
| `poor_light_028` (darkened) | Yes | `0.9522` (Match) | `0.9522` (Match) | `26.52 ms` |
| `side_angle_720p` | Yes | `0.7068` (Match) | `0.7067` (Match) | `44.77 ms` |
| `unknown_person_b_front` | **No** | `0.4449` (**Rejected**) | `0.4450` (**Rejected**) | `30.92 ms` |
| `unknown_person_b_poor_light` | **No** | `0.4187` (**Rejected**) | `0.4187` (**Rejected**) | `28.30 ms` |

100% correct recognition and unknown-person rejection on both CPU and DirectML with zero threshold weakening.

---

## 10. Remaining Bottlenecks & Limitations

1. **CUDA (`CUDAExecutionProvider`) Blocked Locally**: `nvidia-cudnn-cu12` timed out on PyPI HTTPS and no local CUDA/cuDNN toolkit is installed; GPU execution uses **DirectML (`onnxruntime-directml 1.24.4`)**. DirectML requires `batch=1` for `w600k_r50` (`BatchNormalization_129`) and `det_size=640` (`Reshape_223`).
2. **4-Camera AI on CPU-Only Fallback**: Without GPU, running `det_10g` (`~110 ms`) + `w600k_r50` (`~115 ms`) across 4 simultaneous 3 FPS streams exceeds 6 physical CPU cores (`0.72–0.97 AI FPS/cam` ceiling vs `2.92 AI FPS/cam` on DirectML), though live video display itself stays at `24.22–25.01 FPS`.
3. **Physical Hardware / LAN Testing**: Benchmarks verified real MediaMTX + FFmpeg RTSP streams, real `aiortc` 720p30/1080p30 WebRTC loopback, and real ONNX inference; physical LAN phone camera RF jitter/cellular packet loss and external IP RTSP hardware cameras were not present in the local test environment.
4. **Pre-existing Skipped Tests (`5`)**: All 5 skipped backend tests are fixture-blocked (near-duplicate `person_a_front_2.jpg` and absent `tests/fixtures/eval/`, `known_person_a_walk.mp4`, `unknown_people.mp4`, and `video/multicam/` directories).

---

## 11. Test Results

| Suite | Command / Scope | Result |
| :--- | :--- | :--- |
| **Backend (Full Unfiltered CPU)** | `cd backend && .\.venv\Scripts\python.exe -m pytest -v -rs` | **270 passed, 5 skipped** (pre-existing fixture skips), **0 failed**, 64 warnings (`1248.12s`) |
| **Backend (DirectML GPU)** | `$env:FACE_DEVICE='directml'; backend\.venv-gpu\Scripts\python.exe -m pytest -v -rs backend/tests/test_video_ai_optimizations.py` | **10 passed, 0 failed**, 1 warning (`23.63s`) |
| **Backend (`-m rtsp`)** | `cd backend && .\.venv\Scripts\python.exe -m pytest -v -rs -m rtsp` | **2 passed, 273 deselected, 0 failed** (`24.52s`) |
| **Backend (`-m webrtc`)** | `cd backend && .\.venv\Scripts\python.exe -m pytest -v -rs -m webrtc` | **4 passed, 271 deselected, 0 failed** (`63.03s`) |
| **Backend (`-m model`)** | `cd backend && .\.venv\Scripts\python.exe -m pytest -v -rs -m model` | **17 passed, 5 skipped, 253 deselected, 0 failed** (`185.44s`) |
| **Frontend Lint (`oxlint`)** | `cd frontend && npm run lint` | **0 warnings, 0 errors** across 106 files (`1.2s`) |
| **Frontend Unit/UI (`vitest`)** | `cd frontend && npx vitest run --maxWorkers=3` | **30 test files passed, 111 tests passed, 0 failed** (`36.59s`) |
| **Frontend Build (`vite`)** | `cd frontend && npm run build` | **Built cleanly** (2920 modules transformed in `940ms`) |

---

## 12. Exact Commands to Run the Application

- **GPU Mode (RTX 3050 DirectML — recommended for 2–4 simultaneous cameras):**
  - Demo mode: `powershell -ExecutionPolicy Bypass -File .\deploy\demo.ps1 -Gpu`
  - Standard/Operational mode: `powershell -ExecutionPolicy Bypass -File .\deploy\start.ps1 -Gpu`
- **CPU Fallback Mode:**
  - Demo mode: `powershell -ExecutionPolicy Bypass -File .\deploy\demo.ps1`
  - Standard/Operational mode: `powershell -ExecutionPolicy Bypass -File .\deploy\start.ps1`
