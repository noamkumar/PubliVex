# PubliVex — U5 Performance Baseline (Unmodified U4)

> Recorded **prior to any U5 production code changes** using an isolated temporary SQLite database, isolated temporary media storage, `backend/models/buffalo_l`, MediaMTX RTSP (`ffmpeg`), `aiortc` loopback WebRTC, and headless Chromium (Playwright) against unmodified U4 code. Production `backend/publivex.db` was **not** modified or queried (SHA-256 unchanged: `75f691216f398d6231aff591ea88bee5a06e6657a0683117b9bc3e9a565cd019`).

---

## 1. Test Machine & Environment State

| Parameter | Measured Value |
|---|---|
| OS | `Windows-10-10.0.26300-SP0` |
| CPU | `Intel64 Family 6 Model 186 Stepping 2, GenuineIntel`, 12 logical processors |
| Python Runtime | `3.11.9` (`backend/.venv`) |
| ONNX Runtime | `1.32.0`, available providers `['AzureExecutionProvider', 'CPUExecutionProvider']` (active: `CPUExecutionProvider`, CPU-only; no CUDA or DirectML GPU available in environment) |
| Face Models | `buffalo_l/det_10g` (`sha256:5838f7fe0536...`), `buffalo_l/w600k_r50` (`sha256:4c06341c33c2...`), 512-D L2-normalized cosine similarity |
| Active `.env` / Settings Defaults | `DEPLOYMENT_MODE='demo'`, `FACE_WORKERS=2`, `DETECTOR_PROFILE='balanced'`, `FACE_DET_SIZE=640`, `DEFAULT_SAMPLE_FPS=2.0`, `MAX_FRAME_SIDE=960`, `FRAME_GATE_ENABLED=True`, `REID_CACHE_ENABLED=True`, `REID_INTERVAL_SECONDS=2.0`, `TRACKING_ENABLED=True`, `MATCH_THRESHOLD=0.55`, `MOBILE_VIDEO_MAX_WIDTH=640`, `MOBILE_VIDEO_MAX_HEIGHT=480`, `MOBILE_VIDEO_MAX_FPS=15` |
| Concurrency Discipline | All benchmarks executed sequentially (`WaitMsBeforeAsync` isolated runs, zero concurrent load) |

---

## 2. Stage-by-Stage CPU Microbenchmark (Unmodified U4 AI Pipeline)

Measured on `person_a_front.jpg` (`1792x2388`, normalized to `max_side=960` -> `720x960`) with `GallerySnapshot(size=100)`:

### 2.1 Detection + Single-Face Embedding + Post-Processing Latency

| Config (`FACE_WORKERS` / ORT threads) | `det_size` | Normalize (ms) | `det_10g` detect p50 / p95 (ms) | `w600k_r50` embed p50 / p95 (ms) | AI total p50 / p95 (ms) | Gallery Match (100) | ByteTrack Update | JPEG Encode (q80) | Context Crop JPEG |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `workers=2` (`intra=3, inter=1`) | 320 | 4.96 | 30.73 / 37.66 | 127.01 / 136.02 | **158.17 / 173.69** | 0.13 ms | 0.26 ms | 1.91 ms | 8.65 ms |
| `workers=2` (`intra=3, inter=1`) | 480 | 6.10 | 66.58 / 85.86 | 119.90 / 130.09 | **186.49 / 215.96** | 0.10 ms | 0.14 ms | 1.92 ms | 7.89 ms |
| `workers=2` (`intra=3, inter=1`) | 640 | 4.97 | 113.92 / 132.67 | 114.49 / 139.18 | **230.25 / 255.83** | 0.12 ms | 0.14 ms | 1.94 ms | 8.57 ms |
| `workers=2` (`intra=3, inter=1`) | 960 | 4.75 | 259.82 / 281.71 | 134.48 / 138.01 | **393.62 / 394.32** | 0.12 ms | 0.12 ms | 2.24 ms | 8.74 ms |
| `workers=1` (`intra=0, inter=0`) | 320 | 16.80 | 66.63 / 127.11 | 294.42 / 378.50 | **353.95 / 505.62** | 0.15 ms | 0.16 ms | 2.57 ms | 11.63 ms |
| `workers=1` (`intra=0, inter=0`) | 480 | 16.02 | 134.40 / 164.24 | 276.78 / 310.27 | **417.26 / 455.89** | 0.14 ms | 0.14 ms | 2.43 ms | 10.34 ms |
| `workers=1` (`intra=0, inter=0`) | 640 | 21.25 | 284.47 / 330.42 | 295.59 / 348.00 | **560.71 / 660.20** | 0.12 ms | 0.12 ms | 2.35 ms | 9.98 ms |
| `workers=1` (`intra=0, inter=0`) | 960 | 29.94 | 435.63 / 497.47 | 290.42 / 358.20 | **730.21 / 751.81** | 0.15 ms | 0.14 ms | 2.30 ms | 9.94 ms |

### 2.2 ORT `intra_op_num_threads` Sensitivity (`det_size=480`, 1-worker process)

| `ort_intra_op_threads` (`inter=1`) | `det_10g` p50 (ms) | `w600k_r50` p50 (ms) | AI Total p50 (ms) |
|---:|---:|---:|---:|
| 1 | 186.6 | 356.8 | 548.2 |
| 2 | 105.4 | 170.4 | 273.4 |
| 3 | 86.5 | 127.1 | 206.8 |
| **4** | **66.0** | **114.0** | **184.7** |
| 6 | 58.4 | 157.8 | 216.2 |
| 8 | 150.7 | 304.5 | 451.9 |
| 0 (ORT default = 12 threads) | 183.4 | 284.6 | 463.2 |

> **Finding (ORT Hybrid-Core Contention)**: On this 12-thread Intel hybrid CPU, setting `intra=0` causes ORT to spin 12 threads across Performance + Efficient cores, making `workers=1` (`intra=0`) **2.51x slower** (`463.2 ms` vs `184.7 ms` at `intra=4`) than capped P-core threading. U4's `worker.py` only applies thread capping when `worker_count >= 2` (and defaults `inter=1`).

### 2.3 OCR (`rapidocr-onnxruntime`) Cost

- Cold startup OCR call: **7,000.0 ms** (first call spawns and loads RapidOCR ONNX models in dedicated worker slot)
- Warm `ocr_region` call: **1,510.07 ms** p50 (`1,468.77 ms` min, `1,555.04 ms` p95/max)

---

## 3. Multi-Face Scaling Baseline (Unmodified U4 Sequential Pipeline)

Measured on `960x540` frames containing `1, 2, 4, 8, 12` real human portraits (`workers=2`, `intra=3, inter=1`, sequential loop in `run_frame_analysis`):

| `det_size` | Target Faces | Detected | `det_10g` p50 (ms) | `w600k_r50` p50 (ms) | AI Total p50 (ms) | AI Total p95 (ms) | Embed ms / Face |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 480 | 1 | 1 | 68.3 | 121.4 | **192.8** | 209.1 | 121.4 |
| 480 | 2 | 2 | 70.5 | 230.4 | **301.8** | 342.4 | 115.2 |
| 480 | 4 | 4 | 68.7 | 501.9 | **571.5** | 644.0 | 125.5 |
| 480 | 8 | 8 | 79.1 | 1,043.7 | **1,122.8** | 1,160.7 | 130.5 |
| 480 | 12 | 12 | 72.2 | 1,565.2 | **1,637.5** | 1,678.0 | 130.4 |
| 640 | 1 | 1 | 127.9 | 129.2 | **251.7** | 263.4 | 129.2 |
| 640 | 2 | 2 | 127.8 | 221.8 | **351.2** | 381.9 | 110.9 |
| 640 | 4 | 4 | 110.0 | 475.7 | **572.5** | 712.2 | 118.9 |
| 640 | 8 | 8 | 123.2 | 995.1 | **1,118.3** | 1,151.7 | 124.4 |
| 640 | 12 | 12 | 121.2 | 1,506.2 | **1,624.8** | 1,659.3 | 125.5 |

> **Finding (Linear O(N) Multi-Face Bottleneck)**: Even though InsightFace's `ArcFaceONNX.get_feat(imgs)` supports a batch list via `cv2.dnn.blobFromImages`, U4's `run_frame_analysis` calls `align_and_extract` one face at a time, adding `~125–130 ms` **per face** serially (`1,637.5 ms` for 12 faces = `0.61 FPS`).

---

## 4. Side-Angle & Probe Recognition Baseline

Enrolled **Person A** (`person_a_front_enroll.jpg`, `det=0.8668`, `yaw=0.004`, `648.7 px`) and **Person B** (`person_b_front.JPG`, `det=0.8468`, `yaw=0.020`, `175.0 px`) under `q_enroll(min_det_score=0.6, min_face_px=50, max_yaw_ratio=0.35)`:

| Fixture (`det_size=640`, `det_thresh=0.30`) | Face Size (px) | `det_score` | `yaw_ratio` | Blur Var | Sim vs `A_front_enroll` | Sim vs `B_front` | Notes |
|---|---:|---:|---:|---:|---:|---:|---|
| `person_a_front.jpg` | 260.8 | 0.867 | 0.006 | 383.0 | **0.9626** | 0.4165 | Frontal match |
| `person_a_front_2.jpg` | 260.8 | 0.867 | 0.006 | 383.2 | **0.9621** | 0.4183 | Frontal match #2 |
| `person_a_side.jpg` | 237.8 | 0.808 | **0.708** | 720.6 | **0.6770** | 0.4127 | Drops `-0.2856` vs frontal; flags `HIGH_YAW_HEURISTIC` warn (> 0.35) on enroll |
| `person_a_side.jpg` (vs `A_side` enrolled) | 237.8 | 0.808 | 0.708 | 720.6 | (`0.9566` vs `A_side`) | 0.4127 | Direct same-angle match |
| `person_a_side` mirrored horizontally | — | — | — | — | `0.6936` vs `A_front`, `0.8968` vs `A_side` | 0.4007 | Opposite side-angle benefits strongly from flip/multi-angle gallery |
| `person_b_front.JPG` (unknown to A) | 175.0 | 0.847 | 0.020 | 204.2 | 0.4224 | **1.0000** | Clean unknown rejection vs A (< 0.45) |
| `two_people.jpg` (face 1 / face 2) | 161.2 / 154.0 | 0.814 / 0.858 | 0.014 / 0.024 | 385.3 / 279.7 | **0.7829** / 0.3737 | 0.4313 / **0.8336** | Both detected & separated cleanly |
| `no_face.jpg` | — | — | — | — | 0 faces | 0 faces | Zero false detections |
| `phone_portrait.mp4` (`det_thresh=0.20`, 31 samples) | 67.75 p50 | 0.90 p50 | 0.02 p50 | — | 0.16 p50 (max 0.28) | 0.10 p50 (max 0.20) | 2 real adults (not A/B) detected across 31/31 frames |
| `cctv_like_1080p.mp4` (20 samples) | — | — | — | — | 0 faces | 0 faces | Synthetic fixture contains 0 human faces (`frames_with_faces=0`) |

### Distance / Resolution Sweep (`person_a_side.jpg` vs `person_a_front.jpg`)
Downscaling `person_a_side.jpg` down to `max_side=240` (`180x240`, `59.1 px` face) still yielded `det=0.798`, `yaw=0.673`, `sA=0.6910` vs `sB=0.4335` on clean high-contrast side crops. Further synthetic yaw/blur/low-light probing is needed in optimization testing since `person_a_side.jpg` is a single ~45° high-res portrait.

---

## 5. Real End-to-End Streaming & Processing Baselines (Unmodified U4)

Executed sequentially against `uvicorn` + `FACE_WORKERS=2` + demo defaults (`match_profile='cctv_relaxed'` / `DETECTOR_PROFILE='balanced'`):

| Pipeline Scenario | Duration | Requested Rate | Decoded | Sampled | Analyzed | Skipped Busy | End-to-End `lag_ms` p50 / p95 / max | Effective AI FPS | Notes & Observed Failure Modes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **Recorded Batch** (`u5_multi_face.mp4`, 12s, 1->1->2->5 faces) | 24.77 s wall | 2.0 fps | 300 | 24 | 24 | 0 | **5,517.1 / 18,351.4 / 19,670.0** | 0.97 fps (`batch`) | Sequential 5-face embeds + `cctv_relaxed` (`det_size=960`) backlogs queue up to 19.7 s |
| **Recorded Batch + OCR** (`u5_multi_face.mp4`, 12s) | **47.91 s** wall | 1.0 fps | — | 12 | 10 (`17` faces) | 0 | — | **0.21 fps** | **`scheduler.py` runs 1,510 ms RapidOCR inside per-face loop (`N` calls/frame for `N` faces!)** |
| **Recorded `live_paced`** (`phone_portrait.mp4`, 2 faces) | 9.0 s | 3.0 fps | 254 | 26 (`2.89 fps`) | 20 | **6 (23%)** | **549.7 / 1,215.0 / 1,220.4** | 2.22 fps | 2 sequential embeds + detect exceeds 333 ms budget; triggers mailbox drops & 1.22 s lag |
| **CCTV Live RTSP** (`MediaMTX` + `ffmpeg` `1280x720@25fps`) | 10.09 s | 2.0 fps | 194 | 16 | 11 | **3 (19%)** | **252.2 / 1,196.0 / 1,196.0** | **1.09 fps** | 5-face segment spikes end-to-end latency to **1,196 ms** |
| **Mobile WebRTC** (`aiortc` loopback, config `640x480@15`) | 9.0 s | 15 cap / 2.0 AI | 221 | 19 | 16 | **2 (11%)** | **386.1 / 1,169.5 / 1,169.5** | 1.89 fps | **19 wasted WS JPEGs (`620 KB`)** streamed over `/ws/frames` despite WebRTC `<video>`; `slot_seq=222` |
| **Browser Mobile WebRTC** (Playwright Chromium `y4m` 1280x720@30 input) | 6.0 s | 15 cap / 2.0 AI | 147 | 20 | 19 | 0 | 259.6 / 365.0 (1 face) | 2.01 fps | Chromium forced `crop-and-scale` to `640x480@15`; ICE gather hang **`8,751 ms`**; **`MobileCamera.jsx` UI `Server FPS` stuck at `0.0`** |

### Memory Snapshot (Unmodified U4)
- **Playwright Mobile WebRTC session**: `parent=255.0 MB`, AI worker #0 = `593.9 MB`, AI worker #1 = `510.1 MB` (**1,359.0 MB** total).
- **Full multi-session run (parent + 2 AI workers + OCR slot + ingest subprocess)**: `parent=257.4 MB`, `children=1,997.6 MB` (**2,255.0 MB** total).

---

## 6. Diagnosed Root Causes Blocking U5 Goals

1. **Sequential Per-Face Embedding & Serial Per-Session Execution**:
   - `ai_engine/feature_extraction/pipeline.py` calls `align_and_extract` one face at a time (`~125 ms/face`, turning 5–12 faces into `625–1,637 ms`).
   - `AnalysisScheduler._process_packet` awaits `crop_face_context_jpeg` and (on `RECORDED`) `ocr_region` **per face BEFORE publishing `analysis_result` over WebSocket**.
   - `ocr_region` runs **N times per frame** in `for idx, face in enumerate(detected_faces):` even though timestamp OCR belongs once per sampled frame (`~1,510 ms` per unnecessary call!).
   - On Re-ID miss in `scheduler.py:887-918`, U4 invokes `analyze_frame` a **second time** on the same frame!
   - `ai_engine/worker.py:330` leaves `ort_intra_op_threads=0` when `workers=1`, triggering hybrid-core contention (`463.2 ms` vs `184.7 ms` at `intra=4`).
2. **Side-Angle Gap**:
   - Single-photo frontal enrollment drops from cosine `0.9626` -> `0.6770` at ~45° yaw (`yaw_ratio=0.708`), with opposite profiles unprotected against frontal-only galleries and no symmetric/multi-angle query or guided multi-angle enrollment support.
3. **Mobile Video Quality, Connect Latency & Telemetry Bugs**:
   - `frontend/src/services/mobileStream.js` & `backend/app/config.py` hard-cap WebRTC capture & sender at `640x480 @ 15fps` / `500 kbps` (`crop-and-scale`), and `MobileCamera.jsx` ignores `/api/mobile/config` constraints entirely.
   - `MobileGateway` (`ice_gather_timeout_seconds=5.0`) + browser (`4.0s`) caused **8,751 ms** WebRTC connect delay due to unresolvable mDNS/link-local candidates.
   - `runtime.py` never forwards `stream_stats` to `/ws/mobile/{session_id}`, leaving the publisher UI `Server FPS` stuck at `0.0` while receiving `15.0 fps`.
   - `runtime.py` never stops `MobileSlotSampler` when a mobile gateway stream ends (`POST /mobile/stop` or timeout), and `MobileCamera.jsx` uses uncoordinated teardown on facing toggle instead of `replaceTrack()`.
4. **Frontend Sync, Flicker & Multi-Face Overlay Bugs**:
   - `LivePanel.jsx` subscribes to `/ws/frames` raw JPEGs in Mobile & Offline Video modes, wasting `PreviewConsumer` CPU & WS bandwidth (`620 KB / 9s` measured).
   - `useFramePreview.js` retains revoked `blob:` URLs when `FRAME_FIFO_CAP=8` overflows, and keys caches by `seq` instead of `(session_id, seq)`.
   - `syncPlayback.js:61` causes `220 ms` ghost boxes when faces disappear; `LivePanel.jsx` ignores `<video>` `resize` events (misaligning overlays on phone rotation); `FaceOverlayFrame.jsx` mixes percentage & pixel units inside `avoidLabelOverlaps`.
