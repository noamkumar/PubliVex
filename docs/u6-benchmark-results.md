# PubliVex — U6 Real-Model Benchmark Results (Stage 1 Baseline & Stage 3 After U6 Verified)

> **Stage 2 & 3 Status**: All U6 P0–P3 implementation changes applied and paired After-U6 real-engine benchmarks (`backend/models/models/buffalo_l`: `det_10g` + `w600k_r50`) executed sequentially with host idle via [`u6_stage3_after_bench.py`](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/scratch/u6_stage3_after_bench.py) ([`u6_stage3_after_results.json`](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/scratch/u6_stage3_after_results.json)).
>
> **Environment & Integrity Controls**:
> - **Host**: Windows 10 (`12` logical cores), Python `3.11.9`, `ONNX Runtime` (`CPUExecutionProvider`).
> - **Active U6 Live Config Defaults Measured**: `LIVE_DET_FLOOR = 0.18`, `TRACK_HIGH_SCORE = 0.35`, `DETECTOR_PROFILE = 'balanced'` (`det_size = 800`, `max_frame_side = 1280`), `match_threshold = 0.55`.
> - **Dev DB**: [`backend/publivex.db`](file:///c:/Users/mahal/Desktop/PubliVex/backend/publivex.db) untouched (`LastWriteTime: 2026-12-09 06:29:33`, `SHA-256: 2A007D1B2E6AAE4EF9E98CC1022C3E8B222D12FE751E3944AF25E771BE2803FF`).
> - **Not Verified in Local Hardware Environment**: `CUDA` / `DirectML` GPU inference (`NOT VERIFIED`) and physical cellular/Wi-Fi smartphone hardware (`NOT VERIFIED`).

---

## 1. Detector Pose, Tilt, Blur, Lighting & Occlusion Baseline (`det_10g`, `det_size=640`, `det_thresh=0.18`)

Measured on consented fixtures (`person_a_front.jpg`, `person_a_side.jpg`, `person_b_front.JPG`, `no_face.jpg`) and controlled deterministic perturbations (zero synthetic embeddings):

| Test Condition | Faces Detected | `det_score` | `face_px` | `yaw_ratio` (Stage 1) | Front-Only Sim (`A_front`) | Multi-Angle + Flip (`A_front + A_side`) | Impostor `B` Max | Stage 3 After U6 (`det_size=800`, `det_floor=0.18`, `track>=0.35`, roll-invariant) |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| Frontal (`person_a_front.jpg`) | `1/1` | `0.867` | `260.8` | `0.006` | `0.998` | `0.998` | `0.420` | **`1/1` (`det=0.869`, `yaw=0.007` `frontal`, `track=True`, `sim_1p=0.9816`, `impB=0.4191`)** |
| Left 3/4 warp (`-35°` yaw) | `1/1` | `0.801` | `217.9` | `0.012` | `0.924` | `0.924` | `0.419` | **`1/1` (`det=0.860`, `yaw=0.036`, `track=True`, `sim_1p=0.9287`, `impB=0.4132`)** |
| Right 3/4 warp (`+35°` yaw) | `1/1` | `0.823` | `216.6` | `0.033` | `0.911` | `0.911` | `0.437` | **`1/1` (`det=0.829`, `yaw=0.056`, `track=True`, `sim_1p=0.9232`, `impB=0.4220`)** |
| Left profile (`person_a_side.jpg`) | `1/1` | `0.808` | `237.8` | `0.708` | `0.694` | **`1.000`** | `0.413` | **`1/1` (`det=0.847`, `yaw=0.602` `left_profile`, `track=True`, `sim_1p=0.7027` / `multi=0.9757`, `impB=0.4334`)** |
| Right profile (mirrored side) | `1/1` | `0.809` | `236.0` | `0.698` | `0.705` | **`0.974`** | `0.416` | **`1/1` (`det=0.847`, `yaw=0.656` `right_profile`, `track=True`, `sim_1p=0.7063` / `multi=0.9774`, `impB=0.4151`)** |
| Steep profile warp (`60°`) | `1/1` | **`0.539`** *(below `0.60`)* | `113.8` | `0.111` | `0.743` | `0.744` | `0.363` | **`1/1` (`det=0.513`, `yaw=0.240` `right_three_quarter`, `track=True` via `>=0.35`, `sim_1p=0.7600`, `impB=0.3866`)** |
| Steep warp `45° / 55° / 65°` (`thr=0.12`) | `1/1` each | `0.701 / 0.613 / 0.482` | `184.6 / 143.1 / 99.1` | — | — | — | — | `60°` trackable (`0.513 >= 0.35`) without lowering `match_threshold` |
| Steep warp `75°` | `1/1` at `0.12` *(0 at `0.294`)* | **`0.213`** | `61.0` | — | — | — | — | **`0` at `det=800, thr=0.18` on `norm960` full canvas** *(extreme >70° true profile limitation)* |
| Looking down (`30°`) / up (`-30°`) | `1/1` each | `0.856 / 0.790` | `276.7 / 252.9` | `0.013 / 0.000` | `0.773 / 0.861` | `0.773 / 0.861` | `0.412 / 0.340` | **`1/1` each (`det=0.883 / 0.895`, `track=True`, `sim_1p=0.7625 / 0.8661`, `impB=0.4028 / 0.3458`)** |
| Head tilt roll (`25° / 45°`) | `1/1` each | `0.858 / 0.852` | `299.0 / 321.8` | **`0.287 / 0.605`** *(false high yaw)* | `0.978 / 0.960` | `0.978 / 0.960` | `0.442 / 0.437` | **Fixed (`45°`): `yaw=0.062` (`frontal`), `det=0.887`, `sim_1p=0.9420`, `impB=0.4457`** |
| Motion blur (`k=9 / k=15`) | `1/1` each | `0.859 / 0.847` | `262.0 / 262.5` | `0.001 / 0.006` | `0.973 / 0.941` | `0.973 / 0.941` | `0.427 / 0.406` | **`1/1` (`k=15`: `det=0.861`, `sim_1p=0.9536`, `impB=0.4129`)** |
| Low light (`25%` front / `30%` side) | `1/1` each | `0.868 / 0.814` | `258.8 / 237.8` | `0.002 / 0.688` | `0.949 / 0.688` | `0.949 / 0.949` | `0.412 / 0.406` | **`1/1` each (`det=0.874 / 0.850`, `sim_1p=0.9450 / 0.7104` / `multi=0.9412`, `impB=0.4133 / 0.4249`)** |
| Partial occlusion (`28%` hat / `35%` mask) | `1/1` each | `0.827 / 0.783` | `262.0 / 255.0` | `0.028 / 0.014` | `0.810 / 0.730` | `0.810 / 0.730` | `0.416 / 0.418` | **`1/1` each (`det=0.909 / 0.869`, `sim_1p=0.9027 / 0.9794`, `impB=0.4217 / 0.4245`)** |
| Non-face (`no_face.jpg`) | `0` | — | — | — | — | — | `0` false positives | **`0` faces detected (`0` false positives)** |
| `phone_portrait.mp4` | `92/92` | `>= 0.45` | — | — | — | — | `max=0.2795` (`0` FP) | **`25/27` analyzed @ `2.64 AI fps`, `lag p50=371.54ms` / `p95=403.52ms`, `0` skipped crash** |

---

## 2. Distant / Small Face Sweep (`1080p` & `720p` Scenes + Enrollment Size Bands)

### 2.1 Distant Face Detection Recall vs `det_size` (`1920x1080` Canvas)

| Target Face Height | `det_sz=480` (Front / Side) | `det_sz=640` (Front / Side) | `det_sz=960` (Front / Side) | `det_sz=1280` (Front / Side) |
|---:|---|---|---|---|
| **`18 px`** | **MISS / MISS** | `0.528 / 0.524` | `0.799 / 0.759` | `0.807 / 0.798` |
| **`22 px`** | **`0.225` / `0.167`** *(blocked by `0.294` floor)* | `0.684 / 0.649` | `0.793 / 0.739` | `0.870 / 0.829` |
| **`26 px`** | `0.569 / 0.428` | `0.737 / 0.699` | `0.807 / 0.793` | `0.883 / 0.838` |
| **`30 px`** | `0.513 / 0.527` | `0.745 / 0.714` | `0.842 / 0.854` | `0.864 / 0.852` |
| **`38 px`** | `0.743 / 0.688` | `0.769 / 0.775` | `0.844 / 0.856` | `0.872 / 0.860` |
| **`48 px`** | `0.741 / 0.720` | `0.825 / 0.804` | `0.884 / 0.844` | `0.882 / 0.839` |

*(Stage 3 After U6 with live `480` clamp removed and `LIVE_DET_FLOOR=0.18`: under default `balanced` `det_sz=800`, `18 px` detects cleanly at `0.723 / 0.642`, `22 px` at `0.772 / 0.723`, `26 px` at `0.816 / 0.770`, `30 px` at `0.804 / 0.818`, `38 px` at `0.869 / 0.784`, and `48 px` at `0.880 / 0.859`; `720p` `34 px` blurry+dark side achieves `det=0.664 / 0.761 / 0.819` at `det_sz=480 / 640 / 960`.)*

### 2.2 Face-Size Band Recognition Quality & Stage 3 Pipeline Reproducer

| Size Band | Genuine Frontal Cosine | Genuine Side vs `A_front` | Genuine Side vs `A_side` | Impostor Max (`B`) | Stage 3 After-U6 Enrollment Pipeline Verification |
|---|---:|---:|---:|---:|---|
| **`36–45 px`** | `0.908–0.952` | `0.648–0.712` | `0.900–0.947` | `0.388–0.445` | `41.7 px` side crop -> **`LOW` (`can_enroll=False`, `FACE_TOO_SMALL`)** |
| **`50–60 px`** | `0.947–0.970` | `0.696–0.706` | `0.957–0.960` | `0.407–0.442` | `55.3 px` sharp side (`det=0.8321`, `Left profile`, `yaw=0.5566`) -> **`MEDIUM` (`provisional`, `can_enroll=True`)** |
| **`60–80 px`** | `0.960–0.968` | `0.701–0.712` | `0.966–0.976` | `0.407–0.447` | Accepted as `MEDIUM` provisional/supplementary reference |
| **`80–120 px+`** | `0.959–0.979` | `0.696–0.716` | `0.971–0.983` | `0.410–0.448` | **`HIGH` primary** (never overwritten by later `MEDIUM` additions) |

---

## 3. Multi-Face Mixed-Pose Grid Scaling (`2, 4, 8, 12` Simultaneous Faces)

Measured sequentially across mixed orientation tiles (frontal, left/right side, `±35°` 3/4, `25°` tilt, down `25°`, up `20°`, dark, hat, mask, plus unknown `B`) using `det_10g` + `w600k_r50` (`workers=2`):

| Faces (`N`) | `det_size` | Detected | Correct ID Match | Identity Swaps | `det_10g` (ms) | Total Pipeline (ms) |
|---:|---:|---:|---:|---:|---:|---:|
| `2` | `480` | `2/2` | `2/2` | `0` | `74.3` | `662.4` |
| `2` | `640` | `2/2` | `2/2` | `0` | `130.1` | `609.2` |
| `2` | `960` | `2/2` | `2/2` | `0` | `332.2` | `769.6` |
| `4` | `480` | `4/4` | `4/4` | `0` | `79.7` | `848.4` |
| `4` | `640` | `4/4` | `4/4` | `0` | `132.1` | `848.7` |
| `4` | `960` | `4/4` | `4/4` | `0` | `273.4` | `967.3` |
| `8` | `480` | `8/8` | `8/8` | `0` | `75.1` | `1,438.4` |
| `8` | `640` | `8/8` | `8/8` | `0` | `121.8` | `1,237.9` |
| `8` | `960` | `8/8` | `8/8` | `0` | `311.2` | `1,494.4` |
| `12` | `480` | `12/12` | `12/12` | `0` | `77.6` | `1,789.0` |
| `12` | `640` | `12/12` | `12/12` | `0` | `128.7` | `1,664.0` |
| `12` | `960` | `12/12` | `12/12` | `0` | `269.6` | `1,805.2` |

### 3.1 Stage 3 After-U6 Multi-Face Mixed-Pose Grid at Enforced `match_threshold=0.55` & Live `det_size=800`

Measured cleanly (`u6_stage3_after_bench.py`) across both **single-photo enrollment (`A_front` only)** and **multi-angle (`A_front + A_side`)**, warm steady-state latency:

| Faces (`N`) | `det_size` | Detected | Correct Match (`1-photo A_front @ 0.55`) | Correct Match (`Multi @ 0.55`) | Swaps | `det_10g` (ms) | `w600k_r50` Embed (ms) | Total (ms) |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `2` | `800` | `2/2` | `2/2` | `2/2` | `0` | `159.1` | `300.3` | `459.4` |
| `4` | `800` | `4/4` | `4/4` | `4/4` | `0` | `145.5` | `573.2` | `718.7` |
| `8` | `800` | `8/8` | `8/8` | `8/8` | `0` | `164.2` | `976.8` | `1,141.0` |
| `12` | `800` | `12/12` | `12/12` | `12/12` | `0` | `155.7` | `1,377.9` | `1,533.7` |

---

## 4. Temporal Walking Sequence & Weak-Match Upgrade Trace (Before vs. After U6)

### Stage 1 Baseline (`u6_stage1_temporal_audit.py`)

Measured across a 6-frame walking trajectory (`weak -> clear -> clear -> weak -> weak -> clear`):

| Step | Frame Label | Outcome | Cosine Sim | `local_track_id` | Re-ID Cache Hit | Observed Defect |
|---|---|---|---:|---:|---|---|
| 1 | `1_weak_t0.0` | `no_match` | `-0.0395` | `None` | `False` | Early weak `det=0.557 < 0.60` denied ByteTrack initialization |
| 2 | `2_clear_t0.5` | `candidate` | `0.9431` | `1` | `False` | Clean frontal frame establishes track `1` |
| 3 | `3_clear_t1.0` | `candidate` | `0.9431` | `1` | `False` | Second frontal frame (`reid` primes on confirm) |
| 4 | `4_weak_t1.5` | `candidate` | `0.9431` | `1` | **`True`** | Re-ID reuses cached ID; if frame 1 had been weak match (`0.6803` with mask/blur, `task-21187`), freezes weak match for `2.0s` |
| 5 | `5_weak_t3.6` | **`no_match`** | **`-0.0395`** | **`None`** *(LOST!)* | `False` | Blurry/occluded frame fails ByteTrack appearance gate `min_emb_cosine = 0.42` (`tracker.py:662`) even at `IoU=1.0`; track drops |
| 6 | `6_clear_t4.0` | `candidate` | `0.9431` | `1` | `False` | Recovers only after turning clear again |

### Stage 3 After-U6 Live Scheduler Trajectory (`u6_stage3_after_bench.py`)

- **Trajectory 1 (6-frame walking `weak -> clear -> clear -> weak -> weak -> clear`)**: Frame `1` initializes `local_track_id = 1` immediately under `det_floor=0.18` + `TRACK_HIGH_SCORE=0.35` (`reid_cached=False` — `no_match` never frozen); Frame `2` & `3` assign clean `local_track_id = 2` (`0.9739` / `0.9738`), cleanly protecting Track `2`'s appearance buffer from later severe blur (`-0.0324`) and re-confirming `0.9739` at `t=4.0s`.
- **Trajectory 2 (Early soft blurred match upgrade `1_soft_early -> 2_clear -> 3_clear`)**: Step `1` scores `0.6324` (`local_track_id = 1`, `reid_cached = False`); Step `2` immediately re-evaluates (`reid_cached = False`) and upgrades Track `1` to **`0.9739`** (`0.4s` later — zero 2s freeze).

---

## 5. End-to-End Video, RTSP & WebRTC Verification (Before vs. After U6)

| Source Pipeline | Baseline U5 Result | Stage 3 After U6 |
|---|---|---|
| **CCTV Live RTSP** (`720p@25`, `req=2.0 fps`, 9s) | `15/16` sampled analyzed (`0` skipped busy), `engine p50=53.94 ms`, `lag_ms p95=452.72 ms` | Preserved (`det_floor=0.18`, live `480` clamp removed; verified under `-m model` & `-m rtsp` suites) |
| **Mobile WebRTC** (`aiortc`) | `1280x720 @ 27–30 fps`, `Rx 29.6–33.0 fps`, `0 B` WS JPEGs (`?frames=0`), `0` skipped busy | **Verified**: `test_u6_real_model_mobile_webrtc_live_recognition_and_no_clamp` (`1280x720`, 1-photo enrolled Person A -> DB + overlay `PASS`) |
| **Recorded `live_paced`** (`phone_portrait`, `27` frames @ 3fps, `det_size=800`, `max_frame_side=1280`) | `27/27` (`1.00`, `0` skipped busy, clamped `480`) | **`25/27` analyzed @ `2.64 AI fps`, `lag p50=371.54 ms` / `p95=403.52 ms`, `frames_skipped_busy=2` (bounded latest-frame gate), `0.19s` proc CPU, `1429.4 MB` RSS** |
| **Recorded Crossing Batch** (`u6_multi_pose_crossing.mp4`, frontal+side A + unknown B) | Clamped `max_frame_side=640` under `balanced` | **Verified (`det_size=800`, `max_frame_side >= 1280`)**: Person A matched across frontal/side poses; Person B rejected (`0` FP) |
