# PubliVex — U6 Pose-Robust & Temporal Face Recognition Report (Stage 2 Verified)

> **Stage 2 & 3 Status**: Temporal recognition, Re-ID non-freezing, quality/pose weighting, and roll-invariant alignment fixes implemented and verified against real `buffalo_l` / `w600k_r50` fixtures (`1-photo enrollment` and `multi-angle`).

---

## 1. End-to-End Recognition & Tracking Trace

Pipeline path traced across [`pipeline.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py), [`face_align.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/.venv/Lib/site-packages/insightface/utils/face_align.py), [`matcher.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/matcher.py), [`gallery_cache.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/gallery_cache.py), [`tracker.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py), and [`scheduler.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py):

```
BGR Frame -> SCRFD det_10g (det_floor=0.294) -> 5pt SimilarityTransform(112x112)
          -> w600k_r50 (+ mirrored flip if yaw_ratio>=0.28)
          -> WithinCameraTracker.update_frame()
          -> Probe quality gate (det_score, face_px) [no blur/pose weighting!]
          -> Gallery max cosine over ALL active embeddings [unranked!]
          -> Track deque aggregate (wait >=3 frames; unordered quality weights)
          -> Re-ID cache (locks no_match OR weak score for 2.0s!)
```

---

## 2. Measured Recognition Behavior Across Poses & Conditions (`w600k_r50`)

Measured against enrolled **Person A** (`person_a_front_enroll` and multi-angle `A_front + A_side`) and impostor **Person B** (`person_b_front`):

| Condition / Pose | Similarity vs Front-Only (`A_front`) | Best Multi-Angle + Flip (`A_front + A_side`) | Impostor `B` Max Cosine | Separation Margin |
|---|---:|---:|---:|---:|
| Frontal (`260.8 px`) | `0.998` | `0.998` | `0.420` | `+0.578` |
| Left / Right 3/4 warp (`±35°`) | `0.924 / 0.911` | `0.924 / 0.911` | `0.419 / 0.437` | `+0.474..+0.505` |
| Real Left Side Profile (`person_a_side`, `yaw=0.708`) | **`0.694`** (`flip=0.710`) | **`1.000`** | `0.413` | `+0.297` *(front)* / `+0.587` *(multi)* |
| Real Right Side Profile (mirrored `yaw=0.698`) | **`0.705`** (`flip=0.704`) | **`0.974`** | `0.416` | `+0.289` *(front)* / `+0.558` *(multi)* |
| Steep Profile Warp (`60°`) | `0.743` (`det=0.539`) | `0.744` | `0.363` | `+0.381` |
| Looking Down (`30°`) / Up (`-30°`) | `0.773 / 0.861` | `0.773 / 0.861` | `0.412 / 0.340` | `+0.361 / +0.521` |
| Head Tilt Roll (`25° / 45°`) | `0.978 / 0.960` | `0.978 / 0.960` | `0.442 / 0.437` | `+0.523..+0.536` |
| Motion Blur (`k=9 / k=15`) | `0.973 / 0.941` | `0.973 / 0.941` | `0.427 / 0.406` | `+0.535..+0.546` |
| Low Light (`25%` front / `30%` side) | `0.949 / 0.688` | `0.949 / 0.949` | `0.412 / 0.406` | `+0.537 / +0.282..+0.543` |
| Partial Occlusion (`28%` hat / `35%` scarf/mask) | `0.810 / 0.730` | `0.810 / 0.730` | `0.416 / 0.418` | `+0.394 / +0.312` |
| Small Side Probe (`57.1 px` in 720p, `yaw=0.574`) | `0.7057` | **`0.9569`** | **`0.4390`** | `+0.2667` *(front)* / `+0.5179` *(multi)* |
| Distant Front / Side (`36.8 px`, `det=640`) | `0.922 / 0.690` | `0.922 / 0.924` | `0.396 / 0.425` | `+0.265..+0.526` |

> **Critical Impostor Boundary Finding**: On `57–140 px` side-angle probes, impostor similarity against unrelated **Person B** reaches **`0.425–0.448`** — nearly equal to `cctv_relaxed`'s `0.45` threshold and well above `SettingsPage.jsx`'s fallback `0.36`. Lowering `match_threshold` to force side matches would cause unacceptable false accepts; **genuine multi-angle enrollment (`+0.25` to `+0.27` cosine gain)** is the safe path.

---

## 3. Confirmed Temporal & Pose Pipeline Failures

Measured in [`u6_stage1_temporal_audit.py`](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/scratch/u6_stage1_temporal_audit.py) across a 6-frame walking sequence (`weak` -> `clear` -> `clear` -> `weak` -> `weak` -> `clear`):

1. **`REID_CACHE` Locks `no_match` and Low-Score Matches ([`scheduler.py:975`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py#L975-L983))**:
   - Line 975 caches `outcome.kind == "no_match"` for `REID_INTERVAL_SECONDS = 2.0 s`. If frame 1 of a track has `det_score >= 0.60` (e.g., wearing sunglasses/side view) and scores `no_match`, subsequent clear frontal frames are skipped for 2.0s!
   - When frame 1 matches weakly (`0.6803` under heavy blur/mask in [`task-21187`]), `reid_cache_hits=4` freezes `0.6803` through clear frontal frames (`0.96+`) until the timer expires.
2. **Track Dropout on Transient Low-Quality Frames ([`task-21193`])**:
   - At `t=3.6s` (`5_weak_t3.6`), blur + occlusion dropped raw cosine to `-0.039`, failing ByteTrack's appearance gate `track_agg_min_consistency = 0.42` (`tracker.py:662`) even at IoU `1.0`. Because `det_score = 0.557 < 0.60`, ByteTrack returned `local_track_id = None` and flipped a confirmed track (`0.9431`) back to `no_match`!
3. **Unweighted / Blur-Blind Embedding Averaging ([`tracker.py:519`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py#L519-L536))**:
   - `record_track_embedding` computes `weight = det_score * face_px` without measuring **sharpness (`Laplacian`)** or **frontal/pose quality (`yaw_ratio`)** on live probes. Blurry or occluded frames remain inside `deque(maxlen=8)` and dilute clean frames.
4. **Live Overlay Hides Tracked Unknown / Low-Quality Faces by Default ([`FaceOverlay.jsx:75-79`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlay.jsx#L73-L79))**:
   - With `show_unregistered_boxes = false`, `low_quality` (distant/steep side faces waiting for a better frame) and `no_match` tracked faces are invisible on live panels.
5. **Unrotated Pose Yaw & Roll Confusion ([`pipeline.py:40-47`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py#L40-L47))**:
   - `compute_yaw_ratio` triggers `yaw = 0.605` on a `45°` tilted frontal face (`roll`), causing unnecessary mirrored inference (`>= 0.28`). Missing eye-vector projection (`roll` invariant), pitch estimate (`nose` Y ratio), and quality-aware multi-photo weighting.
6. **Multi-Face Walking Sequence (`2, 4, 8, 12` varied orientations, `N=12` mixed poses)**:
   - Stage 1 test on `tiles` grid (`frontal`, `left/right side`, `±35° 3/4`, `tilt`, `down`, `up`, `dark`, `hat`, `mask`, `unknown B`) achieved `12/12` detected, `12/12` ID match, `0` swaps on static grid, showing `det_10g + w600k_r50` handles mixed poses cleanly when both angles are enrolled and thresholds aren't diluted — whereas temporal track continuity under live motion still suffers from (1)–(3) above.

---

## 4. Stage 2 Temporal & Pose Improvements Implemented

1. **Removed Weak/No-Match Re-ID Freezing ([`scheduler.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py))**: Re-ID caching now refuses to freeze `no_match`, `uncertain`, `ambiguous`, low-margin (`< threshold + 0.08`), steep-yaw, or low-sharpness frames. In the measured `1_soft_early (0.6324) -> 2_clear (0.9739)` benchmark, identity upgraded in the very next frame (`reid_cached=False`) rather than locking `0.6324` for `2.0s`.
2. **Track Preservation Through Transient Blur & Quality-Weighted Aggregation ([`tracker.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py))**: Isolated high-IoU (`>= 0.55`) degraded/blurry observations stay linked to their active track instead of dropping `local_track_id`, while sharp opposing crossings (`det >= 0.65`) preserve full ID-swap protection. `record_track_embedding` weights observations by Laplacian sharpness and pose (`yaw_ratio`) and excludes severely blurred frames (`Laplacian < 25.0`) from `get_track_mean_embedding`.
3. **Roll-Invariant Yaw Projection + Flip Threshold Sync ([`pipeline.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py))**: Inter-ocular coordinate projection measures true yaw independent of camera/head roll (`45°` tilt corrected `0.605 -> 0.062`), and mirrored embedding generation activates smoothly at `yaw_ratio >= 0.22` (`worker.py` & `pipeline.py`).
4. **Stale Out-of-Order `seq` Guard ([`useFramePreview.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/hooks/useFramePreview.js))**: Prevents older late-arriving WebSocket `analysis_result` packets from overwriting newer recognized overlays.
5. **Single-Photo Multi-Angle Proof**: Real-model tests ([`test_u6_pose_enrollment_settings.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u6_pose_enrollment_settings.py)) verified that **1** enrolled frontal photo recognizes frontal (`0.9816`), `±35°` 3/4 (`0.9232–0.9287`), left profile (`0.7027`), and right profile (`0.7063`) at `>= 0.55` while firmly rejecting unknown `Person B` (`<= 0.4334`).
