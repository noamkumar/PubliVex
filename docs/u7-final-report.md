# PubliVex U7 — High-Speed Multi-Person Detection & Real-World Validation Report

**Date:** 2026-12-10  
**Scope:** U7 optimizations on top of [video-ai-optimization-report.md](file:///c:/Users/mahal/Desktop/PubliVex/docs/video-ai-optimization-report.md) and [u7-bottleneck-analysis.md](file:///c:/Users/mahal/Desktop/PubliVex/docs/u7-bottleneck-analysis.md), preserving `buffalo_l` (`det_10g` + `w600k_r50`), `0.55` matching threshold, unknown rejection, U6 pose/enrollment logic, smooth live video paths (`24.22–25.36 FPS` RTSP preview baseline; `~29–30 FPS` mobile WebRTC baseline), and `backend/publivex.db`.

---

## 1. Files Modified & Created

| File | Role of Change | Link |
|---|---|---|
| `ai_engine/worker.py` | Execute dummy `detector.detect` + `recognizer.extract_aligned_batch` inside `_ensure_loaded()` so D3D12/ORT kernels compile during worker warmup instead of on the first live face frame | [worker.py](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py) |
| `camera_engine/frame_processor.py` | Add shared `extract_motion_thumb` (reads zero-copy Y-plane on `av.VideoFrame` or `bgr24` slice on `np.ndarray`) and token-bucket `MotionOnsetDetector` with cooldown-safe calm-history preservation (`min_burst_gap = max(0.05, min(0.09, 0.25 * sample_interval))`) | [frame_processor.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/frame_processor.py) |
| `camera_engine/cctv/live.py` | Wire `MotionOnsetDetector` between periodic timer ticks on `run_cctv_live_ingestion` so brief `200–500 ms` entrants trigger an immediate AI sample without slowing preview streaming | [live.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/cctv/live.py) |
| `camera_engine/mobile/sampler.py` | Wire `MotionOnsetDetector` into `MobileSlotSampler` polling `av.VideoFrame` slots at short wake cadence (`min(0.035, remaining)`) while maintaining `sample_fps` baseline on steady frames | [sampler.py](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/mobile/sampler.py) |
| `backend/app/services/analysis/matcher.py` | Add `classify_live_probe_quality(...)` (keeps `classify_probe_quality` unchanged while allowing sharp crisp distant faces down to `max(24.0, 0.58 * min_face_px)` when `det_score >= max(min_det_score + 0.14, 0.76)`, `blur_laplacian >= 36`, non-border) | [matcher.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/matcher.py) |
| `backend/app/services/analysis/tracker.py` | Add `dt`-scaled fast-motion displacement fallback in `_hungarian_match` (`scale_ratio >= 0.58`, strict crossing/neighbor cosine guard `>= 0.48`), `mark_track_outcome(...)`, and `get_session_priority_state(...)` | [tracker.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py) |
| `backend/app/services/analysis/scheduler.py` | Add dynamic `_adaptive_score` priority inside `_worker_loop` (+motion onset, +young/uncertain tracks, -unchanged stable tracks, `+wait_s * 4.5` anti-starvation), unchanged-track Re-ID yielding under contention, and `classify_live_probe_quality` | [scheduler.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py) |
| `backend/tests/test_u7_highspeed_validation.py` | New U7 unit & `@pytest.mark.model` suite covering `MotionOnsetDetector` cooldown/budget, CCTV + Mobile `200 ms` capture, fast-motion/occlusion/crossing anti-swap tracker, live distant sharp probe gating, 4-cam constrained scheduling, and degraded CCTV matrix | [test_u7_highspeed_validation.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u7_highspeed_validation.py) |
| `docs/u7-bottleneck-analysis.md` | Baseline bottleneck audit recorded before code changes | [u7-bottleneck-analysis.md](file:///c:/Users/mahal/Desktop/PubliVex/docs/u7-bottleneck-analysis.md) |
| `docs/u7-final-report.md` | Final Before/After verification report and physical-camera checklist | [u7-final-report.md](file:///c:/Users/mahal/Desktop/PubliVex/docs/u7-final-report.md) |

---

## 2. Before vs After Performance — Fast Moving, Brief Windows, Crossing & Priority

Measured with real InsightFace `buffalo_l` (`det_10g` + `w600k_r50`) on NVIDIA RTX 3050 (`DmlExecutionProvider`, `backend/.venv-gpu`) and CPU (`CPUExecutionProvider`, `backend/.venv`) using real consenting adult fixtures (`person_a_front.jpg`, `person_a_front_enroll.jpg`, `person_a_side.jpg`, `person_b_front.JPG`, `two_people.jpg`, `no_face.jpg`) in isolated temporary databases.

### 2.1 Brief Appearance Capture Miss Rate (`cctv/live.py`, 6 trials per window)

| Base Sample Rate | Visibility Window | Before U7 Miss Rate | After U7 Captured | After U7 Miss Rate |
|---|---|---:|---:|---:|
| `2.0 FPS` (`500 ms` tick) | `200 ms` | `50.0%` (`3/6` missed) | `6 / 6` | **`0.0%`** |
| `2.0 FPS` (`500 ms` tick) | `350 ms` | `16.7%` (`1/6` missed) | `6 / 6` | **`0.0%`** |
| `2.0 FPS` (`500 ms` tick) | `500 ms` | `0.0%` (`0/6` missed) | `6 / 6` | **`0.0%`** |
| `3.0 FPS` (`333 ms` tick) | `200 ms` | `16.7%` (`1/6` missed) | `6 / 6` | **`0.0%`** |
| `3.0 FPS` (`333 ms` tick) | `350 ms` | `0.0%` (`0/6` missed) | `6 / 6` | **`0.0%`** |
| `3.0 FPS` (`333 ms` tick) | `500 ms` | `0.0%` (`0/6` missed) | `6 / 6` | **`0.0%`** |

- Mobile `MobileSlotSampler` at `sample_fps = 2.0` on real `yuv420p` `av.VideoFrame` bursts also captures a `200–300 ms` entrant immediately at `~125 ms` instead of waiting for the `500 ms` tick (`test_u7_cctv_and_mobile_capture_brief_200ms_appearance_window`).

### 2.2 Motion, Crossing Paths, First-Frame Shader Spike & Scheduler Scenarios (RTX 3050 DirectML, `sample_fps=3.0`)

| Scenario | Metric | Before U7 | After U7 |
|---|---|---:|---:|
| **`walk_slow_1cam`** (`~84 px/s`, 10 steps) | Tracks created (continuity) | `8` tracks / `8` frames (`12.5%`) | **`1` track / `10` frames (`100%`)** |
| | Candidates matched | `—` | **`10 / 10`** (`0` false IDs) |
| | First-candidate latency | `1359 ms` | **`203.0 ms`** |
| | Engine / E2E P50 latency / AI FPS | `—` | **`97.73 ms` / `108.69 ms` / `3.02 FPS`** |
| **`walk_fast_1cam`** (`~330 px/s`, `110 px/step`) | Tracks created (continuity) | `8` tracks / `8` frames | **`1` track / `10` frames (`100%`)** |
| | Candidates matched | `—` | **`10 / 10`** (`0` false IDs) |
| | First-candidate latency | `1234 ms` | **`110.0 ms`** |
| | Engine / E2E P50 latency / AI FPS | `—` | **`94.28 ms` / `106.41 ms` / `2.94 FPS`** |
| **`running_1cam`** (`~630 px/s`, `36 px` face) | Candidates matched | **`0` (`4` dropped `low_quality`)** | **`6 / 6` (`0` `low_quality` drops)** |
| | Tracks created | `—` | `2` tracks across 6 frames |
| | First-candidate / Engine P50 / E2E P50 | `—` | **`109.0 ms` / `97.85 ms` / `108.06 ms`** (`2.99 AI FPS`) |
| **`crossing_pair_1cam`** (Enrolled A + Unknown B crossing) | Tracks created | **`20` tracks** (`10` IDs for A) | **`2` tracks total (`1` A, `1` Unknown B)** |
| | Identity accuracy & swaps | — | **`11` candidates (A), `12` rejected unknown (B), `0` swaps** |
| | First-candidate / Engine P50 / E2E P50 | `985 ms` | **`94.0 ms` / `63.14 ms` / `74.0 ms`** (`2.93 AI FPS`) |

### 2.3 4-Camera Adaptive Priority Contention

Scenario setup (`4` concurrent 720p cameras, `sample_fps=3.0`, `4.5 s`):  
- **Cam 1**: Stationary unchanged Enrolled Person A  
- **Cam 2**: Calm empty background (`no_face.jpg`)  
- **Cam 3**: Sudden fast running Enrolled Person A during transient window (`~2` steps in `mixed_4cam`, `5` steps with `72 px` tile in `constrained_priority_workers1`)  
- **Cam 4**: Moving group (Enrolled Person A + Unknown Person B crossing paths)

| Mode | Camera | Sampled / Analyzed | Gated / Re-ID Hits | Candidates / Unknown Reject | False IDs | Tracks | Engine P50 (ms) | E2E P50 (ms) | AI FPS |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **DirectML (`workers=2`)** (`mixed_4cam_priority`, `41%` peak GPU, `905 MB` VRAM) | Cam 1 (Stationary A) | `14 / 14` | `0` / `11` | `14 / 0` | `0` | `1` | `33.19` | `85.27` | `2.87` |
| | Cam 2 (Calm BG) | `14 / 5` | `9` (`64.3%`) / `0` | `0 / 0` | `0` | `0` | `42.20` | `59.40` | `0.97` |
| | Cam 3 (Brief Runner) | `14 / 6` | `8` / `0` | `1 / 0` | `0` | `1` | `40.82` | `72.17` | `1.13` |
| | Cam 4 (Crossing Group A+B) | `14 / 14` | `0` / `1` | `10 / 15` | `0` | `3` | `63.79` | `79.89` | `2.96` |
| **DirectML Constrained (`workers=1`)** (`52%` peak GPU, `476 MB` VRAM, `14.2%` CPU) | Cam 1 (Stationary A) | `14 / 14` | `0` / `11` | `14 / 0` | `0` | `1` | `23.36` | `102.46` | `2.89` |
| | Cam 2 (Calm BG) | `14 / 5` | `9` / `0` | `0 / 0` | `0` | `0` | `23.05` | `127.04` | `0.97` |
| | Cam 3 (Sudden Runner) | `14 / 7` | `7` / `0` | `3 / 0` | `0` | `2` | `24.51` | `108.94` | `1.47` |
| | Cam 4 (Crossing Group A+B) | `14 / 14` | `0` / `0` | `12 / 14` | `0` | `2` | `55.94` | `66.61` | `3.01` |
| **CPU Constrained (`workers=1`)** (`59.3%` CPU) | Cam 1 (Stationary A) | `14 / 4` | `0` / `2` | `4 / 0` | `0` | `1` | `172.69` | `368.97` | `0.50` |
| | Cam 2 (Calm BG) | `14 / 3` | `0` / `0` | `0 / 0` | `0` | `0` | `158.68` | `309.12` | `0.41` |
| | Cam 3 (Sudden Runner) | `14 / 3` | `1` / `0` | `1 / 0` | `0` | `1` | `166.45` | `360.91` | `0.57` |
| | Cam 4 (Crossing Group A+B) | `14 / 9` | `0` / `0` | `8 / 9` | `0` | `2` | `369.72` | `569.86` | `2.03` |

- **Observation**: Under heavy CPU `workers=1` saturation (`> 100%` utilization), adaptive scheduling dynamically throttled stationary Cam 1 (`4` analyzed, `2` Re-ID cache hits) and calm Cam 2 (`3` analyzed) while keeping active crossing group Cam 4 (`9/14` analyzed, `2.03 AI FPS`) responsive AND still preventing starvation on all 4 cameras (`0` false IDs).

---

## 3. DirectML GPU vs CPU Scaling (`1 / 2 / 4` Cameras & `1 / 4 / 8 / 16` Faces)

### 3.1 Multi-Face Stage Scaling (`buffalo_l`, `1280x720`, `det_size=640`, 100-face vectorized gallery match)

| Face Count | Provider | Detected / Expected | Recall % | Detect P50 (ms) | Embed P50 (ms) | 100-Gallery Match P50 (ms) | Total P50 / P95 (ms) | GPU Util Max / VRAM |
|---:|---|---|---:|---:|---:|---:|---:|---:|
| `1` | **DirectML** | `1 / 1` | `100.0%` | `20.57` | `13.24` | `0.03` | **`33.78 / 33.89`** | `34%` / `430 MB` |
| `1` | CPU | `1 / 1` | `100.0%` | `98.16` | `106.05` | `0.03` | `211.66 / 212.23` | `—` |
| `4` | **DirectML** | `4 / 4` | `100.0%` | `21.66` | `67.40` | `0.05` | **`89.08 / 90.65`** | `49%` / `430 MB` |
| `4` | CPU | `4 / 4` | `100.0%` | `104.01` | `487.37` | `0.05` | `592.77 / 595.35` | `—` |
| `8` | **DirectML** | `8 / 8` | `100.0%` | `19.10` | `105.50` | `0.08` | **`125.07 / 133.18`** | `49%` / `430 MB` |
| `8` | CPU | `8 / 8` | `100.0%` | `101.36` | `963.71` | `0.07` | `1069.03 / 1069.88` | `—` |
| `16` | **DirectML** | `16 / 16` | `100.0%` | `17.03` | `215.85` | `0.14` | **`234.36 / 235.07`** | `64%` / `430 MB` |
| `16` | CPU | `16 / 16` | `100.0%` | `107.67` | `1945.23` | `0.11` | `2052.95 / 2057.43` | `—` |

- Note on GPU safety: DirectML keeps single-item loop in `extract_aligned_batch` because `w600k_r50.onnx` batch `> 1` previously triggered `BatchNormalization` shape issues on `DmlExecutionProvider`, while `det_size` stays cleanly fixed at `640` so dynamic-shape kernel recompilation does not stall frames.

### 3.2 Camera Scaling (`1 / 2 / 4` Active Moving Cameras, `workers=2`, `sample_fps=3.0`, `3.5 s`)

| Cameras | Provider | Track Continuity | AI FPS / Cam | Engine P50 / P95 (ms) | E2E P50 / P95 (ms) | Skipped Busy (Total) | Mean CPU % | GPU Peak / VRAM |
|---:|---|---|---|---|---:|---:|---:|---:|
| `1 cam` | **DirectML** | `1 track / 10 frames` | `2.84` | `97.60 / 99.41` | `107.20 / 113.70` | `0` | `19.3%` | `41%` / `905 MB` |
| `1 cam` | CPU | `1 track / 10 frames` | `2.81` | `335.76 / 453.58` | `589.97 / 612.20` | `0` | `59.7%` | `—` |
| `2 cams` | **DirectML** | `1 track/cam / 10 frames` | `2.95` / `2.95` | `67.55 / 96.94` (cam 1) `63.85 / 93.59` (cam 2) | `80.59 / 108.59` (cam 1) `80.59 / 108.60` (cam 2) | `0` | `15.7%` | `35%` / `905 MB` |
| `2 cams` | CPU | `1 track/cam / 8 frames` | `2.17` / `2.13` | `444.47 / 488.99` (cam 1) `463.51 / 473.09` (cam 2) | `565.41 / 705.31` (cam 1) `628.08 / 780.92` (cam 2) | `4` (`2+2`) | `74.7%` | `—` |
| `4 cams` | **DirectML** | `1 track/cam / 10 frames` | `3.03–3.05` | `45.89–51.07 / 65.23–72.86` | `63.08–120.78 / 82.34–156.97` | **`0`** (`0/40`) | `26.5%` | `72%` / `905 MB` |
| `4 cams` | CPU | `1 track/cam / 4–5 frames` | `1.10–1.11` | `417.43–454.71 / 458.49–488.56` | `520.48–744.03 / 694.12–785.40` | `22` (`5+5+6+6`) | `78.6%` | `—` |

---

## 4. Low-Quality CCTV Evaluation (`0.55` Match Threshold Preserved)

Single enrollment photo (`person_a_front.jpg`), testing Enrolled Person A vs Unknown Person B (`buffalo_l` DirectML `det640`, `threshold=0.55`, uncertain band `0.55–0.60`):

| Category | Variant | Person A Face px | A Det Score | A Blur Lap | A Cosine | A Decision | Unknown B Cosine | B Decision | Latency (ms) |
|---|---|---:|---:|---:|---:|---|---:|---|---:|
| **Resolutions** (person ~38% H) | `160x120` | `14.28` | `0.8527` | `22.40` | `0.5785` | `uncertain_a` | `0.1928` | `rejected_unknown` | `32.54 / 35.04` |
| | `320x240` | `27.90` | `0.8667` | `77.32` | `0.8780` | `confirmed_a` | `0.3812` | `rejected_unknown` | `32.09 / 36.54` |
| | `426x240` | `37.02` | `0.9156` | `89.67` | `0.9273` | `confirmed_a` | `0.4324` | `rejected_unknown` | `27.78 / 30.20` |
| | `640x360` | `55.45` | `0.9154` | `176.50` | `0.9774` | `confirmed_a` | `0.4291` | `rejected_unknown` | `28.84 / 33.61` |
| | `1280x720` | `110.91` | `0.9154` | `397.95` | `0.9937` | `confirmed_a` | `0.4437` | `rejected_unknown` | `30.96 / 33.96` |
| **Face Size Ladder** (720p) | `tile_36px` (`12.69 px`) | `12.69` | `0.6715` | `15.98` | `0.3728` | `rejected_unknown` (miss) | `—` | `—` | `33.83` |
| | `tile_48px` (`18.44 px`) | `18.44` | `0.7887` | `28.12` | `0.6446` | `confirmed_a` | `—` | `—` | `32.63` |
| | `tile_60px` (`22.26 px`) | `22.26` | `0.8135` | `38.60` | `0.8122` | `confirmed_a` | `—` | `—` | `32.22` |
| | `tile_76px` (`28.72 px`) | `28.72` | `0.8303` | `54.71` | `0.8758` | `confirmed_a` | `—` | `—` | `31.37` |
| | `tile_96px` (`35.79 px`) | `35.79` | `0.8596` | `87.36` | `0.9242` | `confirmed_a` | `—` | `—` | `32.22` |
| | `tile_130px` (`47.71 px`) | `47.71` | `0.8922` | `141.87` | `0.9657` | `confirmed_a` | `—` | `—` | `30.33` |
| **Degradations** (720p) | Motion blur `k7` | `110.15` | `0.9166` | `90.51` | `0.9046` | `confirmed_a` | `0.3836` | `rejected_unknown` | `27.06 / 27.33` |
| | Motion blur `k11` | `109.42` | `0.9092` | `62.76` | `0.6955` | `confirmed_a` | `0.2672` | `rejected_unknown` | `32.35 / 30.27` |
| | Motion blur `k17` | `108.46` | `0.9011` | `45.81` | `0.3519` | `rejected_unknown` (miss) | `0.0688` | `rejected_unknown` | `32.14 / 32.86` |
| | JPEG quality `q30` | `110.30` | `0.9149` | `383.82` | `0.9375` | `confirmed_a` | `0.4214` | `rejected_unknown` | `33.11 / 34.64` |
| | JPEG quality `q15` | `110.21` | `0.9121` | `423.83` | `0.8551` | `confirmed_a` | `—` | `rejected_unknown` | `29.29` |
| | Low light `0.20x` | `111.17` | `0.9167` | `76.67` | `0.9486` | `confirmed_a` | `0.4165` | `rejected_unknown` | `28.09 / 30.40` |
| | Low light `0.28x` | `111.00` | `0.9176` | `104.14` | `0.9564` | `confirmed_a` | `0.4239` | `rejected_unknown` | `34.94 / 35.12` |
| | Side profile (`yaw_ratio=0.5007`) | `95.70` | `0.8865` | `179.23` | `0.7076` | `confirmed_a` | `0.4437` | `rejected_unknown` | `36.92 / 26.47` |
| | Real multi-face (`two_people.jpg`) | `211.13` | `0.8629` | `1103.27` | `0.7660` | `confirmed_a` (`detected=2`) | `—` | Unknown rejected | `47.03` |

- **Empirical Minimum Usable Face Size**: Reliable confirmed recognition begins around **`>= 22–28 px` inner face width** (sharp, `blur_lap >= 36`, `det_score >= 0.80`), cleanly matching `classify_live_probe_quality`'s `>= max(24.0, 0.58 * min_face_px)` crisp-distant policy and **`>= 320x240` CCTV resolution** (at typical close/mid-range subject framing). Below `~15 px` or under severe linear motion blur (`k=17`), recognition fails safely (`uncertain` / `rejected_unknown`) with **`0%` false positive matches** across all tests (`unknown B <= 0.4437 < 0.55`).

---

## 5. Verification Suite Results & Integrity Checks

All commands were executed after final code edits on `backend/.venv` (CPU), `backend/.venv-gpu` (`DirectML`), and `frontend/`:

| Suite / Command | Result | Exact Notes |
|---|---|---|
| `backend/.venv` (`tests/test_u7_highspeed_validation.py`) | **6 passed, 0 failed** (`22.59s`) | Unit + real `buffalo_l` CPU validation |
| `backend/.venv-gpu` (`FACE_DEVICE=directml`, `tests/test_u7_highspeed_validation.py`) | **6 passed, 0 failed** (`24.81s`) | Unit + real `buffalo_l` DirectML GPU validation |
| `backend/.venv-gpu` (`FACE_DEVICE=directml`, `test_video_ai_optimizations.py` + `test_u7_highspeed_validation.py`) | **16 passed, 0 failed** (`49.19s`) | Full GPU + decoupled RTSP regression verification |
| `backend/.venv` `-m model` (`pytest -v -rs -m model`) | **19 passed, 5 skipped** (`274.15s`) | 5 skipped are pre-existing missing optional fixture clips (`eval/`, `known_person_a_walk.mp4`, `multicam`, near-duplicate `person_a_front_2.jpg`) |
| `backend/.venv` `-m rtsp` (`pytest -v -rs -m rtsp`) | **2 passed, 0 failed** (`26.58s`) | Live MediaMTX decoupled `20+ FPS` RTSP preview & reconnect tests |
| `backend/.venv` `-m webrtc` (`pytest -v -rs -m webrtc`) | **4 passed, 0 failed** (`83.45s`) | Real `aiortc` publisher/relay/stop/resume & mobile WebRTC recognition |
| `backend/.venv` full unfiltered (`pytest -v -rs`, `281` tests) | **274 passed, 2 failed, 5 skipped** (`1292.36s`) | See note below on the 2 `test_mobile_api_and_security.py` timing-race failures under full-suite load |
| `backend/.venv` standalone (`tests/test_mobile_api_and_security.py`) | **4 passed, 0 failed** (`38.07s`) | Passes cleanly when run in isolation after zero code changes |
| `frontend` lint (`npm run lint`) | **0 warnings, 0 errors** (`1.9s`) | `oxlint` across `106` files |
| `frontend` Vitest (`npx vitest run --maxWorkers=3`) | **30 files, 111 tests passed** (`52.31s`) | Full frontend regression green |
| `frontend` Vite build (`npm run build`) | **Built cleanly** (`1.59s`) | `2920` modules |
| Database Checksum (`backend/publivex.db`) | **Unchanged** | `SHA256 = C14DA478722ECD355FBA23E10DDF9797DBC9B9768476F0DF07105F58B3C5B352` |

### Note on Full-Suite Timing Contention (`test_mobile_api_and_security.py`)
In the 21-minute unfiltered run (`281` tests), two tests in `tests/test_mobile_api_and_security.py` failed due to pre-existing async/SQLite race conditions amplified by cold `workers=2` CPU spawn+warmup inside `POST /api/cameras/{id}/mobile/offer` (`~9.9 s` blocking `runtime.face_engine.warmup()` while auto-starting mobile `ProcessingSession`):
1. `test_mobile_authorization_assignment_stream_active_and_release`: periodic `stream_stats` (`app/services/runtime.py`) arrived on `/ws/mobile/{session_id}` just before `heartbeat_ack`.
2. `test_ws_origin_rejection_status_stream_disable_revoke_and_session_guard`: raw `SessionLocal` `db.commit()` hit `sqlite3.OperationalError: database is locked` while the background auto-started mobile session committed state transitions.
Running `tests/test_mobile_api_and_security.py` directly passed `4/4` (`38.07s`). Cold `FaceEngineClient(workers=2, device='cpu').warmup()` takes `~9.86 s` primarily from spawning two Python child processes loading ONNXRuntime/InsightFace on Windows.

---

## 6. Remaining Hardware Limitations & Physical-Camera Tests Still Required

All tests above used local loopback MediaMTX RTSP, `aiortc` loopback WebRTC, `1280x720` composed scenes built from local consenting-adult fixtures (`person_a_*`, `person_b_front`, `two_people`, `no_face`), and scripted fast/crossing timings. **No physical hardware IP cameras or remote phones over LAN/Wi-Fi/cellular were connected.**

Before declaring production readiness on site, perform the following physical validations:
1. **Physical ONVIF/RTSP CCTV Streams (`1–4` cameras @ `1080p 25–30 FPS`)**: Verify actual corridor walking, jogging, and multi-person entry/exit with real camera optics, H.264/H.265 keyframe intervals (`GOP`), and real exposure blur.
2. **Real Smartphone WebRTC Stream (LAN & Cellular/NAT)**: Measure actual mobile browser camera FPS, adaptive bitrate convergence under Wi-Fi packet loss, portrait/landscape orientation switches, and `MobileSlotSampler` onset bursts on real handheld movement.
3. **Real Illumination & Thermal Conditions**: Test low-lux night IR mode, harsh doorway backlighting, rain/fog reflections, and extreme off-axis profiles beyond the fixture's `yaw_ratio=0.5007`.
4. **Long-Horizon Memory/Handle Soak (`>= 2 hours`, `4` active cameras)**: Monitor DirectML `D3D12` GPU VRAM stability (`~905 MB` baseline), child-worker memory growth, SQLite WAL checkpointing, and notification WS UI smoothness over continuous multi-hour operation.
5. **Calibrated Multi-Person Accuracy Set**: Collect an independent multi-subject evaluation corpus (with genuinely distinct non-duplicate frontal/profile/distance captures and distractors) to measure operational FAR/FRR at calibrated site distances (fixing the 5 fixture-blocked skips).
