# PubliVex U7 — Bottleneck Analysis (Before U7 Optimizations)

**Baseline Reference:** [video-ai-optimization-report.md](file:///c:/Users/mahal/Desktop/PubliVex/docs/video-ai-optimization-report.md) & `u7_baseline_directml.json` (measured on NVIDIA RTX 3050 DirectML, `backend/.venv-gpu`, using real enrolled/unknown fixtures `person_a_front.jpg`, `person_a_front_enroll.jpg`, `person_a_side.jpg`, `person_b_front.JPG`, `two_people.jpg`, `no_face.jpg`).

---

## Confirmed Bottlenecks & Measured Evidence

### 1. Fixed-Interval AI Sampling Misses Brief & Fast Entries (`cctv/live.py`, `mobile/sampler.py`)
- **Code cause**: Both `run_cctv_live_ingestion` (`camera_engine/cctv/live.py:239,370`) and `MobileSlotSampler` (`camera_engine/mobile/sampler.py:95,176`) gate AI emission using a rigid periodic timer (`next_sample_mono += 1.0 / sample_fps`), ignoring cheap frame-to-frame motion between ticks even though `25–30 FPS` decoded frames are already present in memory.
- **Measured impact**:
  - At `sample_fps = 2.0` (`500 ms` spacing): a face visible for **`200 ms`** was missed **`50.0%` (`3/6`)** of the time; a **`350 ms`** window was missed **`16.7%` (`1/6`)** of the time.
  - Even at `sample_fps = 3.0` (`333 ms` spacing): a **`200 ms`** window still missed **`16.7%`**.

### 2. IoU-Only Tracker Association Breaks Continuity on Normal/Fast Walkers (`tracker.py`)
- **Code cause**: `_hungarian_match` (`backend/app/services/analysis/tracker.py:303,349`) requires `iou_mat[r, c] >= 0.30` (`match_iou`) unconditionally. Small/medium CCTV face boxes (e.g., `~40–65 px` wide, `0.03–0.05` normalized) shifted by `28–110 px` across a `333–500 ms` AI interval have **`IoU = 0.0 < 0.30`** before Kalman velocity converges (or during turns/acceleration). Additionally, `tracks_created` increments without centroid-distance fallback or embedding-assisted re-linking against lost tracks.
- **Measured impact**:
  - `walk_slow_1cam` (`~84 px/s`, `1` person, `8` analyzed frames): created **`8` separate tracks** (`tracks_with_events = 8`, `0` Re-ID cache hits, `12.5%` continuity).
  - `walk_fast_1cam` (`~330 px/s`, `1` person, `8` analyzed frames): created **`8` separate tracks** (`tracks_with_events = 8`, `0` Re-ID hits).
  - `crossing_pair_1cam` (`2` people crossing, `11` analyzed frames): created **`20` tracks** (`17` active tracks, `10` distinct track IDs for Person A, `0` Re-ID hits).
  - *Severity*: Destroys U6 temporal embedding aggregation (`track_agg_max_frames`) and causes duplicate detection events on every moving step.

### 3. Static Round-Robin GPU Scheduling Wastes Budget on Unchanged Tracks (`scheduler.py`)
- **Code cause**: `AnalysisScheduler._worker_loop` (`scheduler.py:649-665`) schedules ready sessions strictly via static weights (`weight=3` for all live cameras) and ignores scene novelty:
  - A camera with a stably recognized unchanged face (`Re-ID` fresh, same centroid) receives identical weight (`3`) and sampling rate as a camera with sudden entry motion, a brand-new track (`frame_count <= 2`), or an `uncertain`/`ambiguous` match.
- **Measured impact (`mixed_4cam_priority`)**:
  - Static stationary Cam 1 executed **`13` frames (`3.20 AI FPS`, `10` Re-ID cache hits)** while sudden-runner Cam 3 (`400 ms` appearance) ran only `6` frames (`1.34 AI FPS`, detecting `1` frame of the runner) and group/new-entry Cam 4 analyzed `12` frames (`3` fragmented tracks).

### 4. `PROBE_MIN_FACE_PX = 50` Discards Clearly Recognizable Distant/Moving Faces (`config.py`, `settings_store.py`)
- **Measured face-size sensitivity (`1280x720`, DirectML `buffalo_l det640`, enrolled only on `person_a_front.jpg`)**:
  - `12.69 px` (`tile_36px`): `det_score=0.6715`, `cosine_a=0.3728` -> **unusable** (`rejected_unknown`).
  - `14.28 px` (`160x120` res): `det_score=0.8527`, `cosine_a=0.5785` -> `uncertain_a` (unknown B rejected `0.1928`).
  - `18.44 px` (`tile_48px`): `det_score=0.7887`, `cosine_a=0.6446` -> borderline usable (`blur_lap=28.12`).
  - `22.26 px` (`tile_60px`): `det_score=0.8135`, **`cosine_a=0.8122`** (`confirmed_a`).
  - `28.72 px` (`tile_76px`): `det_score=0.8303`, **`cosine_a=0.8758`** (`confirmed_a`).
  - `35.79 px` (`tile_96px`): `det_score=0.8596`, **`cosine_a=0.9242`** (`confirmed_a`).
  - `47.71 px` (`tile_130px`): `det_score=0.8922`, **`cosine_a=0.9657`** (`confirmed_a`).
  - Across `160x120`, `320x240`, `426x240`, `640x360`, `1280x720`, `blur_k7/k11`, `jpeg_q30/q15`, `low_light 0.20/0.28`, and `side_profile_a` (`yaw=0.5007`, `cos=0.7076`): Unknown Person B stayed `0.0688–0.4437` (**0% false positive rate**). Only extreme `blur_k17` dropped A to `0.3519`.
- **Code gap**: In `running_1cam` (`tile=96px` -> `36px` face), `det_10g` detected **100% (`4/4`)** of faces at high confidence (`~0.86`), yet **all 4 (`100%`) were dropped as `low_quality` (`candidates_created=0`)** purely because `strict` profile defaults enforce `PROBE_MIN_FACE_PX = 50` even though `28–48 px` faces achieve `0.87–0.96` cosine similarity! Meanwhile `settings_store.py` already shows `strict` / `balanced` (`40 px`) / `cctv_relaxed` (`32 px`), yet `balanced`/`cctv_relaxed` on DirectML still get clamped cleanly to `det_size=640`, and live `strict` rejects sharp `32–49 px` faces (`det_score >= 0.72`).

---

## Minimal Targeted Optimization Plan (Smallest Reliable Fixes)

1. **Motion-Triggered Opportunistic AI Burst Sampling (`cctv/live.py`, `mobile/sampler.py`)**:
   - While preserving user-configured `sample_fps` baseline on steady scenes (and NEVER blocking the `25+ FPS` preview stream or `30 FPS` WebRTC), compare a tiny `32x18` strided green-channel luminance slice between decoded frames. When significant new motion appears after an idle period (cooldown-bounded burst up to `max(6.0, sample_fps * 2.5)` FPS for transient windows), emit an immediate AI sample frame instead of waiting up to `500 ms`, cutting `200–500 ms` miss rates cleanly!
2. **Adaptive Priority Scheduling & Unchanged-Track Throttling (`scheduler.py`, `tracker.py`)**:
   - Compute dynamic per-session priority in `AnalysisScheduler._worker_loop` combining: (a) newly created / young tracks (`frame_count <= 2`) & uncertain/borderline matches (`+boost`), (b) motion magnitude since last analyzed frame (`+boost`), and (c) unchanged stably-recognized tracks (all active tracks recognized with fresh Re-ID -> deprioritized / lowered cadence while still periodic-checked). Prevents static/already-ID'd cameras from consuming scarce GPU cycles ahead of new/fast/uncertain faces without starving any camera (strict max wait bound).
3. **Velocity + Centroid-Distance + Appearance-Guarded Tracker Association (`tracker.py`)**:
   - Keep `0.30` IoU as primary Stage 1 score, plus when `IoU < min_iou` allow association ONLY if normalized centroid distance scaled by `max(dt, 0.25)` and box size is within physically plausible walking/running displacement (`<= 2.8 * face_diag + 0.14 * min(dt, 0.75)`), box height scale ratio is consistent (`0.55..1.85`), AND (if embeddings exist on both track & det) cosine similarity meets `min_emb_cosine` (`0.42`, strict `>= 0.48` whenever another neighbor/track is within crossing proximity!). Never transfer `cached_outcome` across distinct track IDs and block ambiguous crossing matches.
4. **Distant Sharp-Face Floor & Adaptive Unsharp Rescue (`matcher.py` / `scheduler.py`, `config.py`)**:
   - Keep matching similarity threshold strictly at **`0.55`** (`unknown` rejected, `0.55–0.60` marked uncertain).
   - In `classify_probe_quality`, allow sharp high-confidence small faces (`face_px >= 28` when `det_score >= max(min_det_score, 0.75)` in demo/normal live mode unless explicitly overridden tighter? Wait — check existing unit tests on `classify_probe_quality` and `PROBE_MIN_FACE_PX`! Better: keep explicit `classify_probe_quality(det_score, face_px, min_det_score, min_face_px)` pure & strict for explicit unit tests, and add an opt-in / live-aware helper `classify_live_probe_quality(..., allow_sharp_distant=...)` or lower `min_face_px` in `balanced`/`strict` carefully only if unit tests stay 100% untouched!). Let's verify unit tests on `PROBE_MIN_FACE_PX` before touching any default!
