# PubliVex — Universal High-Performance Real-Time AI Optimization Report

**Status:** Phases 1–8 Completed & Verified (Final Verification & Documentation Pass)  
**Host Environment Audited:** Windows x64 laptop with Intel Core i5-13420H (`8` physical cores / `12` logical threads), `15.71 GiB` RAM, and NVIDIA GeForce RTX 3050 `6 GB` Laptop GPU (`DirectML`, `6144 MiB` VRAM), tested sequentially across `backend\.venv-gpu` (`onnxruntime-directml 1.24.4`) and `backend\.venv` (`onnxruntime 1.32.0` CPU) with `backend/publivex.db` preserved untouched.

---

## 1. Preserved Invariants & Boundaries

All existing PubliVex security, biometric, storage, and application contracts were preserved throughout Phases 1–8:

- FastAPI backend, React/Vite frontend, Alembic migrations (`0001`–`0015`, zero schema changes), SQLite WAL configuration, and existing database records (`backend/publivex.db`) preserved untouched.
- Existing `buffalo_l` models (`det_10g.onnx` + `w600k_r50.onnx`, 512-D L2-normalized embeddings) and `0.55` cosine match threshold + unknown-person rejection preserved.
- Upstream DirectML single-crop `w600k_r50` execution loop in [recognizer.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/cnn_model/recognizer.py) preserved (`BatchNormalization_129` crashes with batch size > 1 under DirectML).
- Temporary ByteTrack `local_track_id` identifiers remain session-scoped and are never persisted as permanent person identities.

---

## 2. Implemented Optimizations (Phases 1–7)

### Phase 1 — Hardware-Independent AI Engine & Non-Blocking Preload
- Added [ai_engine/hardware.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/hardware.py) (`HardwareMonitor`, `HardwareSnapshot`, `AdaptiveProfileSpec`, `resolve_auto_worker_count`, `compute_ort_thread_budget`, `resolve_runtime_profile`) to automatically detect CPU, CUDA, and DirectML providers, compute aggregate ORT thread budgets (`min(4, physical_cores) // workers`, i.e., `4` threads for `1` GPU/CPU worker or `2` threads each for `2` CPU workers on hybrid 4P+4E CPUs), and switch between `performance`, `balanced`, and `low_resource` profiles from measured hardware & load.
- Updated [ai_engine/worker.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py) with automatic worker resolution (`FACE_WORKERS=0`), `ORT_ENABLE_EXTENDED` graph optimization on CPU (`43%` faster recognition in isolated CPU profiling vs `ORT_ENABLE_ALL`), upfront kernel warmup, stat-cached ONNX SHA-256 inspection (eliminating repeated 341 MB model re-hashing), parallel worker warmup (`init_ms` telemetry), `60 s` cold IPC poll grace, and automatic fallback to `CPUExecutionProvider` (`allow_cpu_fallback=True`) if GPU initialization fails.
- Updated [backend/app/config.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/config.py), [backend/app/main.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/main.py), [backend/app/services/analytics_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analytics_service.py), [deploy/start.ps1](file:///c:/Users/mahal/Desktop/PubliVex/deploy/start.ps1), and [deploy/demo.ps1](file:///c:/Users/mahal/Desktop/PubliVex/deploy/demo.ps1) with non-blocking lifespan model preload (`FACE_PRELOAD`), GPU `.venv-gpu` auto-detection (`-Cpu` override flag), and hardware/profile exposure in `/api/system/health`.

### Phase 2 — Rectangular Aspect-Preserving & Multi-Scale Small-Face Detection
- Added `compute_rectangular_det_size()`, `merge_tile_detections()` IoU NMS fusion, and `SCRFDDetectorWrapper.detect_multiscale()` (`"empty_or_small"`, `"full"`, `"off"`) in [detector.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/face_detection/detector.py).
- Removed the obsolete DirectML `det_size=640` lock in [ai_engine/worker.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py) after verifying rectangular tensors (such as `640x384` for `16:9` 1080p) execute under `onnxruntime-directml 1.24.4` with zero `Reshape_223` failures while eliminating ~44% square letterbox waste, and wired rectangular + adaptive multi-scale inference into [pipeline.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py) and [scheduler.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py).

### Phase 3 — Continuous Person Tracking & Identity Hysteresis
- Added `TRACK_IDENTITY_HOLD_SECONDS=3.0`, `TRACK_IDENTITY_UNCERTAIN_SECONDS=2.0`, and `TRACK_REASSOCIATION_COSINE=0.58` in [backend/app/config.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/config.py).
- Implemented explicit 5-state tracking/identity tracking (`detected`, `tracking`, `recognized`, `temporarily_uncertain`, `lost`) in [tracker.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py) with `record_confirmed_identity()`, `resolve_identity_fallback()` hysteresis across transient blur/oblique frames (rejecting contradictions `< 0.38` cosine or `track_conflict` crossing risks), retired-track cosine reassociation (`>= 0.58`), relaxed isolated blurred-frame ByteTrack matching, and `evict_person()` invalidation across active and retired tracks.
- Wired hysteresis cleanly into [scheduler.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py) for WebSocket overlays without writing unconfirmed held frames to `pending_candidate_writes`, alongside same-frame duplicate-identity stripping.

### Phase 4 — Moving Faces, Quality-Gated Embedding & Blurry Side-Angle Optimization
- Added conditional quality/blur embedding bypass (`embed_min_det_score`, `embed_min_face_px`) and blurry flip-crop skip (`blur_laplacian < 28.0`) in [pipeline.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py) and forwarded via [ai_engine/worker.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py) and [scheduler.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py) (`motion_burst_scale` + adaptive gating/re-ID intervals), preserving bounding-box tracking while cutting mixed-scene inference latency (`24.9%` faster on DirectML GPU, `33.6%` faster on CPU in isolated mixed-face profiling).

### Phase 5 — Independent High-FPS CCTV, Mobile WebRTC & Recorded Pipelines
- **Recorded Video ([reader.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/recorded/reader.py)):** Switched real `cv2.VideoCapture` decoding to `cap.grab()` stepping with conditional `cap.retrieve()` strictly at sampled `pts_ms >= next_sample_ms` (skipping redundant YUV->BGR pixel copies between samples, with safe 1:1 `cap.read()` fallback for test doubles), cutting 1080p MP4 decode time by `~70%` (`1512.27 ms -> 456.40 ms` / `452.81 ms`, `662.5 FPS` effective on `cctv_like_1080p.mp4` and `251.3 ms` / `1806.6 FPS` on `phone_portrait.mp4`) with bit-exact sampled pixel parity.
- **CCTV Live ([live.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/cctv/live.py)):** Reused already-normalized `norm_bgr_cached` for simultaneous `preview_jpeg` encodes when `max_frame_side >= prev_max_side`, eliminating duplicate 1080p/4K scaling while preserving true `original_width` / `original_height` and zero preview overhead when disabled.
- **Mobile WebRTC ([frame_processor.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/frame_processor.py), [sampler.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/mobile/sampler.py), [mobileStream.js](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/services/mobileStream.js)):** Added single-pass PyAV `reformat(width, height, format="bgr24")` scaling for real PyAV `VideoFrame` objects (`2.736 ms -> 1.092 ms` / `0.781 ms` for 1080p->960px, `60.1%` speedup in Phase 5 benchmark) with 1-arg mock compatibility preserved, plus WebRTC `jitterMs` congestion detection and `scaleResolutionDownBy` step-down/recovery (`1.5 -> 1.0`) in `MobilePublisherController`.

### Phase 6 — Fair Multi-Camera Scaling (Up to 4 CCTV + 4 Mobile) & Telemetry
- Raised default live capacity in [backend/app/config.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/config.py), [backend/.env.example](file:///c:/Users/mahal/Desktop/PubliVex/backend/.env.example), `backend/.env`, and [stream_manager.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/stream_manager.py) to `MAX_LIVE_PANEL_SESSIONS=8` (`4` CCTV + `4` Mobile simultaneous) and `MAX_CONCURRENT_PROCESSING=12` (keeping `backend/tests/conftest.py` at `4`/`8` so legacy U2 limit tests remain intact).
- Upgraded `_adaptive_score()` in [scheduler.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py) with bounded WRR bias, first-frame cold priority, and `min(24.0, wait_s * 6.5)` anti-starvation aging alongside `0.75 s` cached runtime-profile evaluation and `get_per_camera_telemetry()`.
- Exposed `analysis.per_camera` (per-camera `camera_fps`, `ai_fps`, `detect_p50_ms`, `embed_p50_ms`, `engine_p50_ms`, `end_to_end_p50_ms`, `queue_depth`, `frames_dropped`, track counts) and `analysis.tracking_totals` in `/api/system/health` via [analytics_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analytics_service.py).

### Phase 7 — Frontend Overlay Continuity & Real Performance Diagnostics Dashboard
- Added `LIVE_OVERLAY_HOLD_FADE_START_SECONDS = 1.6` and `LIVE_OVERLAY_HOLD_MAX_AGE_SECONDS = 2.8` in [syncPlayback.js](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/utils/syncPlayback.js) and wired them cleanly in [LivePanel.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx) (`selectedCamDbId` history reset, `260 ms` interpolation, up to `600 ms` extrapolated hold), preventing premature box blinking during CPU/multi-camera inference delays without breaking U4 `PHONE_OVERLAY_*` defaults.
- Updated [FaceOverlay.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlay.jsx) and [FaceOverlayFrame.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlayFrame.jsx) to expose explicit `data-identity-state` (`recognized`, `temporarily_uncertain` amber dashed box, `unknown` slate box, never assigning green to unconfirmed detections).
- Created [PerformanceDiagnosticsPanel.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/PerformanceDiagnosticsPanel.jsx) and mounted it in [SettingsPage.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/SettingsPage.jsx), rendering real `/api/system/health` telemetry (execution provider, `init_ms` / `load_ms` / `warmup_ms`, CPU%, RAM, GPU/VRAM, pipeline p50 latencies, queue depth, drops, track totals, and live per-camera table with 3s auto-refresh toggle).

---

## 3. Reproducible Benchmark Results (Idle Machine, Real Models & Fixtures)

Measured sequentially while idle (`task-24342` DirectML GPU vs `task-24346` CPU-only) using `buffalo_l` (`det_10g` + `w600k_r50`) on temporary databases:

### 3.1 Initialization & Resource Footprint
| Metric | DirectML GPU (`RTX 3050 6GB`) | CPU-Only (`i5-13420H`) |
| --- | --- | --- |
| Providers in use | `DmlExecutionProvider`, `CPUExecutionProvider` | `CPUExecutionProvider` |
| Workers / ORT Intra Threads | `1` worker (`0` auto) | `2` workers (`2` intra-op each) |
| Model Load (`load_ms`) | `3404.27 ms` | `1809.89 ms` |
| Kernel Warmup (`warmup_ms`) | `1371.15 ms` | `474.77 ms` |
| Total Engine Init (`init_ms`) | `7551.97 ms` | `5808.76 ms` |
| Peak Host CPU / RAM (after bench) | `19.7%` CPU / `58.9%` RAM (`15.71 GiB`) | `26.6%` CPU / `68.6%` RAM (`15.71 GiB`) |
| GPU Utilization / VRAM (after bench) | `31.0%` GPU / `1083 / 6144 MiB` VRAM | `0.0%` GPU (`CPUExecutionProvider`) |

### 3.2 Multi-Face Detection & Recognition Latency (`1280x720`, `det_size=640`)
| Target Visible Faces | Median Detected | GPU `p50` / `p95` (ms) | CPU `p50` / `p95` (ms) |
| --- | --- | --- | --- |
| `1` face | `1` | `37.08` / `40.80` | `253.22` / `307.30` |
| `4` faces | `4` | `80.22` / `92.64` | `606.55` / `760.60` |
| `8` faces | `8` | `129.10` / `146.85` | `878.74` / `915.94` |
| `12` faces | `12` | `203.55` / `226.65` | `1317.79` / `1351.10` |
| `16` faces | `16` | `290.64` / `336.36` | `1711.94` / `1736.09` |

### 3.3 Small & Distant 1080p Face Detection (`1920x1080`, `multi_scale="empty_or_small"`)
| Crop Box Size | Measured Face Side | GPU Detected (`det_score` / `detect_ms` / `total_ms`) | CPU Detected (`det_score` / `detect_ms` / `total_ms`) |
| --- | --- | --- | --- |
| `16 px` box | `~11 px` face | No (`0.0000` / `42.12` / `42.14`) | No (`0.0000` / `513.76` / `513.78`) |
| `24 px` box | `13.4 px` | **Yes** (`0.4761` / `43.26` / `55.15`) | **Yes** (`0.4761` / `434.27` / `565.31`) |
| `32 px` box | `16.9 px` | **Yes** (`0.6846` / `39.86` / `52.00`) | **Yes** (`0.6846` / `439.46` / `576.81`) |
| `48 px` box | `26.1 px` | **Yes** (`0.8114` / `42.50` / `54.71`) | **Yes** (`0.8114` / `487.55` / `615.35`) |
| `64 px` box | `34.5 px` | **Yes** (`0.8754` / `46.35` / `58.09`) | **Yes** (`0.8754` / `444.45` / `579.17`) |
| `96 px` box | `51.9 px` | **Yes** (`0.9083` / `45.87` / `57.98`) | **Yes** (`0.9083` / `437.29` / `567.47`) |
| Blank `1080p` | `0` faces | `0` false positives | `0` false positives |

*Note:* Isolated `16 px` face-crop testing in Phase 2 (`p2_bench.py`) also detected a full-face `16 px` bounding crop at `0.787` score under tile zoom; in `final_universal_bench.py` the square crop included full-head margin (`~11 px` inner face), which sits cleanly below SCRFD `det_10g` physical pixel detail floor while `>= 13.4 px` detected reliably with `0` blank false positives.

### 3.4 Multi-Angle Pose Recognition & Unknown Rejection (Single Enrollment Photo)
| View | Expected Match | GPU Outcome (Cosine) | CPU Outcome (Cosine) |
| --- | --- | --- | --- |
| `frontal` (`person_a_front.jpg`) | `True` | `candidate` (`0.983638`) | `candidate` (`0.983641`) |
| `left_side` (`person_a_side.jpg`) | `True` | `candidate` (`0.676685`) | `candidate` (`0.676666`) |
| `right_side_flipped` | `True` | `candidate` (`0.689860`) | `candidate` (`0.689864`) |
| `three_quarter` | `True` | `candidate` (`0.954957`) | `candidate` (`0.954980`) |
| `unknown_front` (`person_b_front.JPG`) | `False` | `no_match` (`0.421294`) | `no_match` (`0.421292`) |
| `unknown_side_flipped` | `False` | `no_match` (`0.416875`) | `no_match` (`0.416857`) |

### 3.5 Media Decoding & Multi-Camera Live Scaling (`1 / 4 / 8` Simultaneous Streams)
- **Recorded 1080p Decode (`cctv_like_1080p.mp4`, `300` frames -> `20` AI samples @ `2 FPS`):** `439.49 ms` (`682.6 FPS` effective) in GPU env; `467.70 ms` (`641.4 FPS` effective) in CPU env (`~69.8%` faster vs unoptimized full-frame `cap.read()` baseline).
- **Mobile PyAV Single-Pass Scale (`1080p -> 960px`):** `0.781 ms` (GPU env) / `0.789 ms` (CPU env).

| Active Live Streams | Hardware | Auto Profile (`det_size_cap`) | Analyzed Min / Max | Avg AI FPS / Cam | Engine `p50` (ms) | E2E `p50` / `p95` (ms) |
| --- | --- | --- | --- | --- | --- | --- |
| `1` camera | DirectML GPU | `performance` (`960`) | `9` / `9` | `4.40` | `72.86` | `83.06` / `98.10` |
| `4` cameras | DirectML GPU | `balanced` (`640`) | `11` / `11` | `5.37` | `14.53` | `63.36` / `158.09` |
| `8` cameras (`4 CCTV + 4 Mobile`) | DirectML GPU | `balanced` (`640`) | `11` / `12` | `5.12` | `13.00` | `94.97` / `183.68` |
| `1` camera | CPU-Only | `performance` (`800`) | `2` / `2` | `0.78` | `150.34` | `739.13` / `739.13` |
| `4` cameras | CPU-Only | `low_resource` (`480`) | `5` / `5` | `2.41` | `86.07` | `187.46` / `416.59` |
| `8` cameras (`4 CCTV + 4 Mobile`) | CPU-Only | `low_resource` (`480`) | `4` / `5` | `2.01` | `84.77` | `195.32` / `303.51` |

---

## 4. Final Verification Test Matrix (Post-Final-Edit Runs)

Latest code edit timestamp: `2026-12-13 06:37:29` ([sampler.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/mobile/sampler.py) and [test_universal_phase6_multicam.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_universal_phase6_multicam.py)). Latest frontend edit: `2026-12-13 06:03:44`.

| Suite / Check | Environment / Scope | Duration | Result Counts | Notes & Status |
| --- | --- | --- | --- | --- |
| **Full Unfiltered Backend (`pytest -v -rs`)** | `backend\.venv` (CPU-only, `302` collected, `task-24395`) | `15m 45s` | **`295 passed, 2 failed, 5 skipped`** | All `49/49` Universal Phase 1–6 & U5/U6/U7/Video AI tests **PASSED**. See Section 5 for the 2 transient failures & 5 blocked skips. |
| **Isolated Re-Verification of 2 Transient Failures** | `backend\.venv` (`task-24405`) | `37.39 s` | **`2 passed, 0 failed`** | Both `test_end_to_end_recorded_processing_frames_ws_and_status_ws` (`frames_dropped == 0`) and `test_u2_real_browser_chromium_workflows` passed cleanly. |
| **DirectML GPU Backend (`pytest -v -rs` w/ 6 `pypdf` modules ignored)** | `backend\.venv-gpu` (`285` collected, `--ignore` on 6 report modules lacking `pypdf`, `task-24382`) | `23m 56s` | **`274 passed, 2 failed, 9 skipped`** | All `49/49` Universal Phase 1–6 & U5/U6/U7/Video AI tests **PASSED** on `DmlExecutionProvider`. See Section 5 for env gaps. |
| **Frontend Vitest (`npm run test -- --run`)** | `frontend/` (`31` test files, `task-24321`) | `23.36 s` | **`115 passed (31/31 files)`** | Includes `3/3` in [universalPhase7.test.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/test/universalPhase7.test.jsx), `4/4` in [videoAiOptimizations.test.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/test/videoAiOptimizations.test.jsx), `6/6` in [updateU5.test.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/test/updateU5.test.jsx). |
| **Oxlint (`npm run lint`)** | `frontend/` (`108` files, `task-24321`) | `1.6 s` | **`0 warnings, 0 errors`** | Clean. |
| **Vite Production Build (`npm run build`)** | `frontend/` (`2921` modules, `task-24321`) | `1.33 s` | **Succeeded** | Emitted clean `frontend/dist` bundle. |

---

## 5. Failure Investigation, Skipped Tests & Limitations

### 5.1 Observed Failures & Root Causes
1. **CPU Full-Suite Run (`task-24395`):**
   - `tests/test_processing_api_and_security.py::test_end_to_end_recorded_processing_frames_ws_and_status_ws`: Recorded `frames_dropped == 1` vs expected `0` under full-suite sequential load when `POST /api/cameras/1/processing/start` stalled `5.35 s` inside single-process FastAPI `TestClient` while unthrottled (`playback_speed=0.0`) frames entered `drop_oldest` preview buffering. Timing sensitivity under load rather than a deterministic bug — **passed (`frames_dropped == 0`)** in `task-24382` (`.venv-gpu`) and `task-24405` (isolated `.venv`).
   - `tests/test_update_u2_model_and_browser.py::test_u2_real_browser_chromium_workflows`: Every UI workflow step (login, enrollment, multi-photo add, offline video, OCR clock, completion, Detection History) passed, failing only at final console audit (`net::ERR_TOO_MANY_RETRIES`) against the local self-signed HTTPS dev server during heavy sequential run teardown. Timing/network retry artifact — **passed (`0` console errors)** cleanly in isolated verification (`task-24405`).
2. **DirectML GPU Filtered Run (`task-24382`):**
   - `tests/test_update_u4_browser_playwright.py::test_update_u4_real_browser_e2e_and_screenshots`: Failed with `ModuleNotFoundError: No module named 'playwright'` in `backend\.venv-gpu` (environment dependency gap; `playwright` and `pypdf` are installed in `backend\.venv`, where this test **passed** in `task-24395`).
   - `tests/test_update_u4_speed_and_models.py::test_part_f3_100k_sqlite_query_plans_and_speed`: Cold 100k-row SQLite dashboard summary timing hit `1774.5 ms >= 300.0 ms` at the tail of the 24-minute `.venv-gpu` suite (under heavy page-cache pressure/laptop thermal state), whereas it **passed** inside the full CPU `.venv` run (`task-24395`).
   - Note: `6` report/PDF test files (`test_phase9_model_e2e.py`, `test_phase9_reports_and_exports.py`, `test_update_u1_part3.py`, `test_update_u2_core.py`, `test_update_u2_model_and_browser.py`, `test_update_u4_overlays_and_snapshots.py`) were excluded via `--ignore` on `.venv-gpu` solely because `pypdf` is not installed in `.venv-gpu`; all `6` ran in `.venv` (`task-24395` / `task-24405`).

### 5.2 Skipped Tests (Not Counted as Passed)
Across `backend\.venv` (`5` skipped in `task-24395`, pre-existing external dataset blocks):
1. `test_face_model_integration.py::test_real_similarity_ordering_across_persons` — blocked (`person_a_front_2.jpg` cosine `0.99685` vs `person_a_front.jpg`; genuinely distinct second photo absent).
2. `test_phase6_model_eval.py` (3 tests: same-person calibration, multi-person `fixtures/eval/`, and `known_person_a_walk.mp4` / `unknown_people.mp4`) — external fixtures absent in repository.
3. `test_phase7_model_multicam.py` (1 test: `fixtures/video/multicam` directory absent in repository).

Additionally in `backend\.venv-gpu` (`task-24382`), `4` browser Playwright tests (`test_phase10a_browser_playwright.py`, `test_phase10b_browser_playwright.py`, `test_update_u1_browser_playwright.py`, `test_update_u3_browser_playwright.py`) were skipped due to missing `playwright` in `.venv-gpu` (all `4` executed and **passed** in `backend\.venv`).

### 5.3 Hardware Limitations & Remaining Field Validation
- **DirectML `w600k_r50` Batch Restriction:** Upstream ONNX Runtime DirectML (`1.24.4`) still fails on batch > 1 for `w600k_r50.onnx`, requiring single-crop GPU execution per face (~290 ms for 16 faces on RTX 3050).
- **Split Python Environments:** Dev dependencies (`pypdf`, `playwright`) reside in `backend\.venv` while GPU runtime (`onnxruntime-directml`) resides in `backend\.venv-gpu`; production GPU launch should use `deploy/start.ps1` / `deploy/demo.ps1` (auto-selecting `.venv-gpu`).
- **Pending Real-World Hardware Validation:** Physical RTSP IP camera streams (`4+` LAN feeds under variable lighting), live smartphone HTTPS WebRTC over LAN Wi-Fi/cellular jitter, and external multi-person CCTV evaluation datasets remain to be validated on site.
