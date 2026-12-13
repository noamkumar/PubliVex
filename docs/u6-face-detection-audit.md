# PubliVex — U6 Face Detection Audit & Stage 2 Fix Verification

> **Stage 2 & 3 Status**: P0–P3 fixes implemented and verified against `backend/models/models/buffalo_l` (`det_10g` + `w600k_r50`) while preserving `buffalo_l` and leaving [`backend/publivex.db`](file:///c:/Users/mahal/Desktop/PubliVex/backend/publivex.db) untouched (`LastWriteTime: 2026-12-09 06:29:33`, `SHA-256: 2A007D1B2E6AAE4EF9E98CC1022C3E8B222D12FE751E3944AF25E771BE2803FF`).

---

## 1. Audited Detector Implementation

- **Model**: InsightFace `buffalo_l` — `det_10g.onnx` (`16.9 MB`, SCRFD 10GF with 5-point landmarks; `fmc=3`, strides `[8, 16, 32]`, `num_anchors=2`, `nms_thresh=0.4`).
- **Wrapper**: [`SCRFDDetectorWrapper`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/face_detection/detector.py#L31-L82) calls `self._det_model.detect(bgr_image, input_size=input_size, max_num=0, metric="default")`.
- **Initialization & Floor**: [`_load_real_models`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py#L357-L358) sets:
  ```python
  det_floor = min(0.35, max(0.18, cfg.min_det_score * 0.42))
  app.prepare(ctx_id=ctx_id, det_thresh=det_floor, det_size=(cfg.det_size, cfg.det_size))
  ```
- **Pipeline Consumers**:
  - Live/recorded frames call `run_frame_analysis(..., det_size=eff_det_size, max_faces=20)` ([`pipeline.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py#L434-L456)), then sort by `area DESC`.
  - Scheduler (`scheduler.py:722-723`) overrides `eff_det_size = min(eff_det_size, 480)` whenever `DETECTOR_PROFILE == "balanced"` on `live_paced` sessions without an explicit `sess.match_profile`.
  - Tracker ([`tracker.py:105, 695`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py#L102-L114)) sets `high_score = 0.60`, `low_score = 0.10`, and initializes new tracks **only** from `det_score >= 0.60`.

---

## 2. Real-Engine Diagnostic Results (`det_10g` / `buffalo_l`)

### 2.1 Pose, Orientation, Lighting, Blur & Occlusion Sweep (`det_size=640`, `det_thresh=0.18`)

Measured on real consented fixtures (`person_a_front.jpg`, `person_a_side.jpg`, `no_face.jpg`) and deterministic warps/degradations:

| Condition | Faces Detected | `det_score` | `face_px` | Computed `yaw_ratio` | Passes Current `det_floor` (`0.294`) | Passes `strict` Probe Gate (`>= 0.60`) | Creates Entry ByteTrack (`>= 0.60`) |
|---|---:|---:|---:|---:|---|---|---|
| Frontal (`person_a_front.jpg`) | 1 | `0.867` | `260.8` | `0.006` | Yes | Yes | Yes |
| Left 3/4 warp (`-35°` yaw) | 1 | `0.801` | `217.9` | `0.012` | Yes | Yes | Yes |
| Right 3/4 warp (`+35°` yaw) | 1 | `0.823` | `216.6` | `0.033` | Yes | Yes | Yes |
| Left profile (`person_a_side.jpg`) | 1 | `0.808` | `237.8` | `0.708` | Yes | Yes | Yes |
| Right profile (mirrored side) | 1 | `0.809` | `236.0` | `0.698` | Yes | Yes | Yes |
| Steep profile warp (`60°` yaw) | 1 | **`0.539`** | `113.8` | `0.111` | Yes | **No (`low_quality`)** | **No** |
| Synthetic warp `45° / 55° / 65°` (`thr=0.12`) | 1 | `0.701 / 0.613 / 0.482` | `184.6 / 143.1 / 99.1` | — | Yes | 45°/55° Yes, 65° No | 65° **No** |
| Steep warp `75°` (`thr=0.12`) | 1 | **`0.213`** | `61.0` | — | **No (discarded < `0.294`)** | **No** | **No** |
| Looking down (`30°` pitch) | 1 | `0.856` | `276.7` | `0.013` | Yes | Yes | Yes |
| Looking up (`-30°` pitch) | 1 | `0.790` | `252.9` | `0.000` | Yes | Yes | Yes |
| Head tilt (`25° / 45°` roll) | 1 | `0.858 / 0.852` | `299.0 / 321.8` | **`0.287 / 0.605`** *(false high yaw)* | Yes | Yes | Yes |
| Motion blur (`k=9 / k=15`) | 1 | `0.859 / 0.847` | `262.0 / 262.5` | `0.001 / 0.006` | Yes | Yes | Yes |
| Low light (`25%` front / `30%` side) | 1 | `0.868 / 0.814` | `258.8 / 237.8` | `0.002 / 0.688` | Yes | Yes | Yes |
| Partial occlusion (`28%` hat / `35%` mask) | 1 | `0.827 / 0.783` | `262.0 / 255.0` | `0.028 / 0.014` | Yes | Yes | Yes |
| 720p `34 px` side + dark `0.25x` + blur `k=7` (`det_sz=480/640/960`) | 1 | `0.664 / 0.761 / 0.819` | `33.4–34.1` | — | Yes | Yes | Yes |
| Non-face scene (`no_face.jpg`) | **`0`** | — | — | — | 0 false positives | — | — |

### 2.2 Distant / Tiny Face Detection in 1080p (`1920x1080`) Scene

| Target Face Size | `det_sz=480` (Front / Side) | `det_sz=640` (Front / Side) | `det_sz=960` (Front / Side) | `det_sz=1280` (Front / Side) |
|---:|---|---|---|---|
| **`18 px`** | **MISS / MISS** | `0.528 / 0.524` | `0.799 / 0.759` | `0.807 / 0.798` |
| **`22 px`** | **`0.225` / `0.167`** *(below `0.294` floor!)* | `0.684 / 0.649` | `0.793 / 0.739` | `0.870 / 0.829` |
| **`26 px`** | `0.569 / 0.428` | `0.737 / 0.699` | `0.807 / 0.793` | `0.883 / 0.838` |
| **`30 px`** | `0.513 / 0.527` | `0.745 / 0.714` | `0.842 / 0.854` | `0.864 / 0.852` |
| **`38 px`** | `0.743 / 0.688` | `0.769 / 0.775` | `0.844 / 0.856` | `0.872 / 0.860` |
| **`48 px`** | `0.741 / 0.720` | `0.825 / 0.804` | `0.884 / 0.844` | `0.882 / 0.839` |

*(Real video `phone_portrait.mp4`, 46 sampled frames across `thr=0.18, 0.294, 0.45`: `92/92` faces detected, `min_px=63.1`, zero false detections.)*

---

## 3. Root Causes Blocking Pose & Distance Detection

1. **Enrollment Threshold Leaked into Global Detector Floor**: [`runtime.py:505`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/runtime.py#L500-L512) initializes `FaceEngineConfig(min_det_score=settings.FACE_MIN_DET_SCORE)` (`0.70` enrollment quality rule), locking SCRFD `det_floor` to `0.294` (`worker.py:357`) and discarding `75°` profiles (`0.213`) and distant small faces (`0.167–0.225`). Furthermore, `SCRFDDetectorWrapper.detect` never accepts per-call `det_thresh`, so changing probe sensitivity at runtime cannot reach `det_10g`.
2. **Unannounced `480` Live Clamping**: [`scheduler.py:722-723`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py#L712-L724) clamps live RTSP/Mobile frames to `det_size=480` under default `DETECTOR_PROFILE='balanced'`, cutting 1080p effective scale to `0.25x` (`18 px -> 4.5 px`), causing 100% miss at `18 px` and `< 0.23` score at `22 px`.
3. **ByteTrack Entry Gate (`high_score = 0.60`)**: [`tracker.py:105, 695`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py#L102-L114) drops `0.30–0.59` detections at track initialization, preventing off-angle walkers from being tracked until they turn frontal.
4. **False Side-Angle Rejection via Unrotated Yaw Heuristic**: [`compute_yaw_ratio`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py#L40-L47) measures raw horizontal X displacement, classifying a `45°`-rolled frontal face (`sim=0.960`) as `yaw=0.605`.
5. **Model Assessment (`det_10g` vs Replacement)**: `det_10g` detects `3/4`, `±45–65°` yaw, up/down pitch, tilted roll, blur, low light, partial occlusion, and down to `18 px` 1080p faces cleanly when not throttled by `det_size=480` or `0.294` floor. **Replacing `buffalo_l` is NOT warranted.**

---

## 4. Stage 2 Changes Implemented & Verified (`buffalo_l` Preserved)

1. **Decoupled Live SCRFD Floor (`0.18`) from Enrollment Quality (`0.70`)**: [`config.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/config.py) introduces `LIVE_DET_FLOOR = 0.18`, wired through [`runtime.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/runtime.py) and [`worker.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py), while per-call `det_thresh` & `input_size` now reach `SCRFDDetectorWrapper.detect` ([`detector.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/face_detection/detector.py)).
2. **Removed Silent `480` and `640` Resolution Caps**: [`scheduler.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py) no longer clamps `balanced` live streams to `det_size=480`, and [`processing_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/processing_service.py) uses `settings_manager.current().max_frame_side` (`1280`/`1920`) instead of clamping `balanced` sessions to `640`.
3. **Lowered ByteTrack Init Gate Only (`0.60 -> 0.35`)**: `TRACK_HIGH_SCORE = 0.35` lets off-angle (`60°` yaw `det=0.513`) and distant small faces initialize tracks without weakening `match_threshold` (`0.55`).
4. **Roll-Invariant Yaw Fix**: [`compute_pose_metrics`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py#L44-L116) eliminates false `yaw=0.605` on `45°` tilted frontal faces (`After: yaw=0.062 frontal`).
5. **Remaining Limitation**: On extreme `>= 75°` synthetic planar perspective warps across a `960px` scene (`det < 0.18`), `det_10g` still drops detection; true near-profile `~90°` ears-only angles remain outside 5-point SCRFD coverage.
