# PubliVex — U5 Optimization Report

> Update Pass **U5** improvements for real-time recognition latency, side-angle recall, mobile live WebRTC video quality/FPS, and multi-face processing — built strictly atop the unmodified U4 codebase, models (`buffalo_l/det_10g` & `buffalo_l/w600k_r50`), matching thresholds, and unknown-rejection rules. Development database [`backend/publivex.db`](file:///c:/Users/mahal/Desktop/PubliVex/backend/publivex.db) remained untouched (`SHA-256: 75f691216f398d6231aff591ea88bee5a06e6657a0683117b9bc3e9a565cd019`).

---

## 1. Preserved Invariants & Architecture Constraints

- **Model & Threshold Integrity**: Retained `buffalo_l/det_10g` + `buffalo_l/w600k_r50` (512-D L2-normalized cosine) and all existing profile thresholds (`balanced` `0.55`, `cctv_relaxed` `0.45`). Unknown rejection remains enforced end-to-end (`no_match=54, candidates_created=0` on `phone_portrait.mp4`).
- **U4 Behavior Preserved**: Reference photo overlays, plain unannotated context/evidence snapshots, demo `review_policy='off'`, secure deletion/tombstones, and camera/RBAC scopes remain unchanged.
- **Not Verified in Local Environment**:
  - **GPU Acceleration (CUDA / DirectML)**: **NOT VERIFIED** — only `['AzureExecutionProvider', 'CPUExecutionProvider']` exist on this host (active: `CPUExecutionProvider`).
  - **Physical Smartphone Hardware / WAN Cellular**: **NOT VERIFIED** — tested via local `aiortc` loopback and headless Chromium fake-camera `.y4m` WebRTC streams.

---

## 2. Implemented Optimizations by U5 Objective

### Objective 1 — Fast Real-Time Face Detection & Recognition

1. **CPU ONNX Runtime Thread Auto-Capping** ([`ai_engine/worker.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py))
   - **Root Cause**: Leaving `ort_intra_op_threads=0` on a 12-thread Intel hybrid P+E CPU caused ORT to oversubscribe 12 threads across heterogeneous cores (`417.26 ms` baseline at `det=480`, `workers=1`).
   - **Change**: Automatically caps `intra_threads = min(4, max(2, cpu_count // 2))` when `workers == 1`, and `min(4, max(2, cpu_count // (workers * 2)))` when `workers >= 2`, with `inter_threads = 1`.
   - **Measured Result**: `workers=1, det=480` p50 dropped **`417.26 ms -> 143.81 ms` (2.90x speedup)**.

2. **Batched ArcFace Extraction & Per-Crop Error Isolation** ([`ai_engine/cnn_model/recognizer.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/cnn_model/recognizer.py))
   - Added `align_face`, `_normalize_raw_vector`, and `extract_aligned_batch` to pass `N` aligned `112x112` crops into a single `self._rec_model.get_feat(aligned_crops)` forward pass (`max abs diff = 0.00e+00` vs single-crop extraction), automatically falling back per crop only if the batch raises.

3. **Non-Blocking Multi-Worker Face Sharding** ([`ai_engine/worker.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py), [`ai_engine/feature_extraction/pipeline.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py))
   - Added `split_threshold=4` in `run_frame_analysis` (active when `_worker_target is _worker_main` and `workers >= 2`) so frames with `>= 4` unskipped faces shard the second half of `pending_embed_jobs` across idle workers via `_finish_pending_embeds_parallel` / `embed_aligned_batch` command.

4. **Scheduler Critical-Path Reordering, Single-Per-Frame OCR & Fast Re-ID Miss Fallback** ([`backend/app/services/analysis/scheduler.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py))
   - Broadcasts `self._on_analysis_result` (`analysis_result` WebSocket overlay) **immediately after matching**, before `crop_face_context_jpeg`, `ocr_region`, and `EventWriter.enqueue`.
   - Moved `ocr_region` outside the per-face loop so RapidOCR runs **at most once per sampled frame** (`12` calls instead of `27` on `u5_multi_face.mp4`), cutting Batch+OCR wall time from `47.91 s` to `30.51 s` (`100%` frame coverage).
   - Replaced duplicate full `analyze_frame` invocation on Re-ID cache miss with targeted `FaceEngineClient.embed_face_landmarks` (skipping redundant `det_10g`).

---

### Objective 2 — Side-Angle Face Recognition

1. **Symmetric Mirrored Probe Augmentation (`yaw_ratio >= 0.28`)** ([`ai_engine/feature_extraction/pipeline.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py), [`backend/app/services/analysis/matcher.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/matcher.py))
   - Pipeline computes planar eye/nose asymmetry (`yaw_ratio`). When `yaw_ratio >= 0.28`, it aligns and batches `np.ascontiguousarray(aligned_bgr[:, ::-1, :])` (`flip_embedding_bytes`).
   - `match_probe_against_gallery(..., flip_probe_vec=...)` evaluates `max(raw, flip, normalized(raw + flip))` across the enrolled gallery without modifying thresholds.
   - **Measured Result**: Raised opposite-direction side-angle matching against multi-angle gallery from `0.6936` to **`0.9329`** and `person_a_side_small59px` to **`0.9270`** while keeping `phone_portrait.mp4` unknowns at max `0.2916` (and `no_match=54 / 54`).
2. **SCRFD Floor & Multi-Angle Enrollment UI Guidance** ([`ai_engine/worker.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py), [`frontend/src/pages/RegisteredFacesPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/RegisteredFacesPage.jsx))
   - Tuned SCRFD floor to `min(0.35, max(0.18, cfg.min_det_score * 0.42))` to retain steeper profile candidates for quality/similarity filtering.
   - Clarified guidance in [`RegisteredFacesPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/RegisteredFacesPage.jsx) recommending 3–4 frontal + left/right ~45° side photos.

---

### Objective 3 — Mobile Live Video Quality & Received FPS

1. **720p @ 30 fps / 2 Mbps Config & Adaptive Constraints** ([`backend/app/config.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/config.py), [`backend/.env`](file:///c:/Users/mahal/Desktop/PubliVex/backend/.env), [`backend/.env.example`](file:///c:/Users/mahal/Desktop/PubliVex/backend/.env.example), [`backend/app/schemas/mobile.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/schemas/mobile.py), [`backend/app/api/mobile.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/mobile.py), [`camera_engine/mobile/gateway.py`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/mobile/gateway.py), [`frontend/src/services/mobileStream.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/services/mobileStream.js), [`frontend/src/pages/MobileCamera.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/MobileCamera.jsx))
   - Raised caps from `640x480 @ 15 fps` (`500 kbps`) to **`1280x720 @ 30 fps` (`max_bitrate_bps = 2_000_000`)** with `OverconstrainedError` ideal fallback for portrait mobile sensors.
   - Set WebRTC `RTCRtpSender` `degradationPreference: 'maintain-resolution'`, `contentHint: 'motion'`, `maxBitrate: 2_000_000`, `maxFramerate: 30` pre-offer and post-answer. Note: Playwright testing caught that `'balanced'` caused Chromium BWE startup probes against `aiortc` to lock onto `640x360`; switching to `'maintain-resolution'` unlocked true **`1280x720 @ 30.0 fps`** end-to-end delivery to server and Dashboard.
   - Reduced server & browser ICE gathering timeout from `5.0s`/`4.0s` to `1.5s` (negotiation overhead drops to `53.1 ms` in non-mDNS `aiortc`, `6,415.8 ms` in Windows Chromium mDNS/link-local runs vs `8,751 ms` baseline).

2. **Honest Separated FPS Telemetry & Lifecycle Polish** ([`backend/app/services/runtime.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/runtime.py), [`frontend/src/services/mobileStream.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/services/mobileStream.js), [`frontend/src/services/monitorStream.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/services/monitorStream.js), [`frontend/src/pages/MobileCamera.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/MobileCamera.jsx), [`frontend/src/components/LivePanel.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx))
   - Wired `MobileRuntime.on_stats_sample` to push `stream_stats` to `/ws/mobile/{session_id}` (fixing publisher `Server FPS: 0.0` -> live **`29.6–33.0 fps`**).
   - Added real `Outbound WebRTC` encoded resolution/FPS via `pc.getStats()` on MobileCamera, real `Viewer` decoded FPS on Dashboard (`inbound-rtp.framesDecoded`), server `Rx` FPS, and `AI` FPS.
   - Added `replaceVideoTrack()` on front/back toggle so camera flip swaps the track cleanly in-session.
   - Consolidated `MobileSlotSampler` (`camera_engine/mobile/sampler.py`) `av_frame_to_bgr` + `normalize_bgr_frame` into `_decode_and_normalize_av_frame` with `15 ms` fixed-phase loop polling.

---

### Objective 4 — Reliable Multi-Face Processing & Overlay Synchronization

- **Zero Redundant WS JPEGs for Native `<video>` Viewers** ([`backend/app/services/frame_hub.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/frame_hub.py), [`backend/app/api/ws.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/ws.py), [`frontend/src/services/ws.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/services/ws.js), [`frontend/src/hooks/useFramePreview.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/hooks/useFramePreview.js), [`frontend/src/components/LivePanel.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx)): Subscribing with `?frames=0` (`includeFrames=false`) drops `/ws/frames` JPEG encoding and bandwidth to **`0 B`** during WebRTC/HTML5 video playback while preserving low-latency `analysis_result` delivery.
- **Ghost-Box, Memory Leak & Multi-Face Label Fixes** ([`frontend/src/hooks/useFramePreview.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/hooks/useFramePreview.js), [`frontend/src/utils/syncPlayback.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/utils/syncPlayback.js), [`frontend/src/components/LivePanel.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx), [`frontend/src/components/FaceOverlayFrame.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlayFrame.jsx), [`frontend/src/components/FaceOverlay.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlay.jsx)): Prevents holding revoked `blob:` URLs on FIFO eviction, resets caches on `session_id` switches, returns `[]` immediately when next frame has 0 faces, handles `<video>` `onResize` for phone orientation flips, scales `0..100%` coordinates into `0..1000` before `avoidLabelOverlaps`, and removes `transition-opacity` clash.
