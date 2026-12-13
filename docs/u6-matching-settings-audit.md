# PubliVex — U6 Face Matching & Quality Settings Audit (Stage 2 Implemented & Verified)

> **Stage 2 & 3 Status**: Sensitivity preset decoupling (`match_threshold = 0.55` preserved across presets), UI/backend parity, `det_size`/`max_frame_side` UI controls, pipeline-stage risk explanations, and safe `'uncertain_only'` triage implemented cleanly. [`backend/publivex.db`](file:///c:/Users/mahal/Desktop/PubliVex/backend/publivex.db) untouched.

---

## 1. Settings Inventory & Backend Consumer Mapping

Every configurable threshold and display setting was traced across [`config.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/config.py), [`settings_store.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/settings_store.py), [`api/settings.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/settings.py), [`schemas/detection.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/schemas/detection.py), [`runtime.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/runtime.py), [`scheduler.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py), [`tracker.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py), [`event_writer.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/event_writer.py), [`alert_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/alert_service.py), [`detection_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/detection_service.py), [`person_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/person_service.py), and [`SettingsPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/SettingsPage.jsx).

| Category | Setting / Field | Current Default | Exposed in UI (`SettingsPage.jsx`) | Actual Backend Consumer(s) & Audit Notes |
|---|---|---|---|---|
| **1. Enrollment Quality** | `FACE_MIN_DET_SCORE` | `0.70` | Read-only config | [`pipeline.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py) enrollment gate — **LEAKS** into [`runtime.py:505`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/runtime.py#L500-L512) -> [`worker.py:357`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py#L357-L358) setting global live SCRFD `det_floor = 0.294`. |
| **1. Enrollment Quality** | `FACE_MIN_FACE_PX` | `80 px` | Static tip/message | [`pipeline.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py) hard-fails sharp `50–79 px` side photos (`FACE_TOO_SMALL`, `skip_embedding=True`). No `HIGH`/`MEDIUM`/`LOW` quality tier exists. |
| **1. Enrollment Quality** | `FACE_MAX_YAW_RATIO` | `0.35` | Warning banner | `compute_yaw_ratio` ([`pipeline.py:40-47`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py#L40-L47)) uses unrotated X displacement (`yaw=0.605` on `45°` frontal roll) and prints `"frontal pose recommended"` (`HIGH_YAW_HEURISTIC`). |
| **1. Enrollment Quality** | `FACE_BLUR_WARN_LAPLACIAN` | `40.0` | Warning check | Enrollment-only soft warning; **not** used in live probe quality weighting (`tracker.py:519` uses `det_score * face_px` only). |
| **2. Detector Confidence** | `probe_min_det_score` | `0.60` (`strict`) / `0.50` / `0.40` | Yes (Candidate Threshold form) | Applied **post-SCRFD** in matcher/pipeline probe gate (`low_quality` if below), **not** passed into `SCRFDDetectorWrapper.detect()`. Meanwhile `tracker.py:105` hardcodes `TRACK_HIGH_SCORE = 0.60` for new track init. |
| **3. Probe Min Size** | `probe_min_face_px` | `50 px` (`strict`) / `40 px` / `32 px` | Yes (Candidate Threshold form) | Filters live/recorded faces below threshold into `low_quality`. Note: when `show_unregistered_boxes = false`, `low_quality` tracks are hidden from live view ([`FaceOverlay.jsx:75-79`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlay.jsx#L73-L79)). |
| **4. Identity Similarity** | `match_threshold` | `0.55` (`strict`) | Yes (`Match threshold`) | **Unintended drift**: switching profile in UI/backend changes `match_threshold` (`0.55 -> 0.50 -> 0.45` backend; `0.55 -> 0.45 -> 0.36` stale frontend fallback), colliding with measured side-angle impostor peak **`0.448`**. |
| **5. Ambiguity Margin** | `ambiguity_margin` | `0.05` (`strict`) / `0.06` (`cctv_relaxed`) | Yes | Flags candidate as ambiguous when top-1 minus top-2 similarity is within margin (`top1 - top2 < ambiguity_margin`). Note stale frontend `balanced` fallback uses `0.04` and `cctv_relaxed` uses `0.03`. |
| **6. Uncertain Margin** | `uncertain_margin` | `0.05` (`strict`) / `0.06` (`cctv_relaxed`) | Yes | Marks candidate `uncertain` within `[match_threshold - uncertain_margin, match_threshold)` and draws amber `"Name?"` on live overlay. |
| **7. Event Dedup** | `dedup_window_seconds` | `30 s` | Yes | Prevents duplicate `Detection` event rows & alerts for the same `(camera_id, person_id/track)` inside the configured window. |
| **8. Review Policy** | `review_policy` | `'off'` (demo) / `'required'` (operational) | Yes (demo only; operational locked) | **Critical Audit Gap**: When `'off'`, `event_writer.py:921` & `alert_service.py:927` (`reconcile_potential_match_alerts_sync`) suppress `potential_match` triage alerts, and `detection_service.py:630-635` raises `409 REVIEW_DISABLED` for **all** detections including `uncertain`/`ambiguous`. |
| **9. Detector Resolution** | `det_size` | `640` / `800` / `960` (profile-based) | **NO** (missing in `SettingsPage.jsx`!) | Schema [`MatchingSettingsOut`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/schemas/detection.py#L16-L17) / `MatchingSettingsUpdate` (`schemas/detection.py:34-35`) expose `det_size` & `max_frame_side`, but **UI omits inputs and save payload**. Worse, [`scheduler.py:722-723`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py#L712-L724) clamps `eff_det_size = min(eff_det_size, 480)` when `sess.match_profile` is unset and `DETECTOR_PROFILE == "balanced"`. |
| **9. Max Frame Side** | `max_frame_side` | `1280` (`strict`/`balanced`) / `1920` (`cctv_relaxed`) | **NO** (missing in `SettingsPage.jsx`!) | Controls input frame normalization ceiling in `scheduler.py` before passing to AI worker (`1920` preserves `1080p` distant detail; `960` / `1280` halves it). |
| **Live Performance** | `GATE_MAX_IDLE_SECONDS`, `REID_INTERVAL_SECONDS` | `1.0 s`, `2.0 s` | Env/runtime config | [`scheduler.py:975`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py#L975-L983) caches `no_match` & weak early scores (`0.6803`) for `2.0 s`, blocking instant upgrade when frontal frame arrives next. |
| **Live Display** | `overlay_style`, `show_unregistered_boxes`, `snapshot_draw_box` | `'reference'`, `false`, `false` | Yes (Live display tab) | When `show_unregistered_boxes = false`, `low_quality` & `no_match` tracked faces are invisible on live streams despite active detection. |

---

## 2. Critical Settings Findings

### Finding 1 — Frontend vs. Backend Sensitivity Profile Drift
Comparing backend [`settings_store.py:50-81`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/settings_store.py#L50-L81) against frontend fallback presets in [`SettingsPage.jsx:133-140`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/SettingsPage.jsx#L133-L147):

| Profile Key | Backend (`settings_store.py:50-81`) | Frontend Fallback (`SettingsPage.jsx:133-137`) | Drift Impact |
|---|---|---|---|
| `strict` | `thr=0.55, amb=0.05, unc=0.05, det=0.60, px=50, det_size=640, max_frame=1280` | `thr=0.55, amb=0.05, unc=0.05, det=0.60, px=50, det_size=640` | Matches parameters except `max_frame_side` hidden |
| `balanced` | `thr=0.50, amb=0.05, unc=0.05, det=0.50, px=40, det_size=800, max_frame=1280` | `thr=0.45, amb=0.04, unc=0.05, det=0.50, px=40, det_size=640` | UI fallback pushes `thr=0.45` (`+0.05` looser), `det_size=640` (`-160 px`) |
| `cctv_relaxed` | `thr=0.45, amb=0.06, unc=0.06, det=0.40, px=32, det_size=960, max_frame=1920` | `thr=0.36, amb=0.03, unc=0.06, det=0.38, px=26, det_size=960` | `SettingsPage.jsx:140` initializes unconfigured demo fallback to **`0.36`**; impostor peak **`0.448`** creates severe false-accept risk if saved! |

### Finding 2 — Silent Lowering of Identity Verification Threshold Under Detector Profiles
- On `57–140 px` side-angle probes against unrelated **Person B** ([`docs/u6-pose-recognition-report.md`](file:///c:/Users/mahal/Desktop/PubliVex/docs/u6-pose-recognition-report.md), [`docs/u6-enrollment-quality-report.md`](file:///c:/Users/mahal/Desktop/PubliVex/docs/u6-enrollment-quality-report.md)), unrelated impostor cosine similarity reaches **`0.425–0.448`**.
- Both backend `MATCH_PROFILES` (`0.55 -> 0.50 -> 0.45`) and frontend fallbacks (`0.55 -> 0.45 -> 0.36`) couple **detector sensitivity** (how aggressively small/angled faces are captured) to **identity verification strictness** (`match_threshold`).
- **Rule Violation Risk**: A distant or low-quality CCTV camera needs higher `det_size` (`800/960`), higher `max_frame_side` (`1280/1920`), lower `probe_min_det_score` (`0.35–0.45`), and smaller `probe_min_face_px` (`28–36 px`) to **detect and track** faces — NOT a lower `match_threshold` (`0.36` or `0.45`), which would promote false identity matches! Identity verification (`match_threshold`) should stay decoupled at `0.55` unless an admin explicitly overrides and acknowledges false-match risk.

### Finding 3 — `det_size` & `max_frame_side` Omitted from Settings Form + Live `480` Override
- Even though `det_size` and `max_frame_side` are part of the backend `MatchingSettingsOut` / `MatchingSettingsUpdate` schema contract (`schemas/detection.py:16-17, 34-35`), `SettingsPage.jsx` neither renders form controls for them nor includes them in `handleSaveMatching` (`SettingsPage.jsx:138-197`).
- Simultaneously, `scheduler.py:722-723` silently overrides `eff_det_size = min(eff_det_size, 480)` whenever `sess.match_profile` is unset and `DETECTOR_PROFILE == "balanced"`, dropping `18 px` 1080p faces to `0%` detection recall (`MISS / MISS`) while the Settings UI leads operators to believe `det_size = 640` is active.

### Finding 4 — `review_policy='off'` Eliminates Uncertain-Match Triage
- In demo mode (`review_policy == 'off'`), `event_writer.py:921`, `alert_service.py:927`, and `detection_service.py:630-635` suppress **every** review alert (`potential_match`) and return `409 REVIEW_DISABLED` on review submission.
- Consequently, borderline candidates (`uncertain`, `ambiguous`, `track_conflict`) have **no safe workflow** separating them from verified matches vs unknown faces while still allowing operators/admins to inspect or resolve ambiguous hits without reverting confirmed `"Detected"` demo simplicity.

---

## 3. Stage 2 Applied Preset Separation & Safe Triage Verification

1. **Decoupled Sensitivity Presets ([`settings_store.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/settings_store.py), [`SettingsPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/SettingsPage.jsx))**:
   - **Clear and close CCTV (`strict`)**: `det_size=640`, `max_frame_side=1280`, `probe_min_det_score=0.60`, `probe_min_face_px=50`, `match_threshold=0.55`.
   - **Normal CCTV (`balanced`, demo default)**: `det_size=800`, `max_frame_side=1280`, `probe_min_det_score=0.50`, `probe_min_face_px=40`, `match_threshold=0.55`.
   - **Distant and low-quality CCTV (`cctv_relaxed`)**: `det_size=960`, `max_frame_side=1920`, `probe_min_det_score=0.40`, `probe_min_face_px=32`, `match_threshold=0.55`.
   - Switching presets **never lowers** `match_threshold` below `0.55` and preserves higher custom admin thresholds via `max(current, preset.match_threshold)`. Frontend drifted `0.36`/`0.45` fallbacks removed; backend `available_profiles` is authoritative.
2. **`det_size` & `max_frame_side` UI + Stage Documentation ([`SettingsPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/SettingsPage.jsx))**: Exposed `Detector Input Size` (`480`/`640`/`800`/`960`) and `Max Frame Side` (`960`/`1280`/`1920`) selects with per-field pipeline-stage notes, false-match risk warnings, similarity-vs-probability notices, and provisional badges.
3. **Safe Uncertain-Match Triage (`review_policy = 'uncertain_only'`)**:
   - Confident matches in `'uncertain_only'` mode remain auto-detected (`Detected`, no `potential_match` alert, `POST /review` returns `409 REVIEW_NOT_REQUIRED`).
   - Uncertain/ambiguous/track-conflict events route safely to `potential_match` alerts and human review (`DetectionDetailModal.jsx`, `DetectionHistoryPage.jsx`).
   - U4 `'off'` compliance in demo mode remains 100% intact, and `DEPLOYMENT_MODE=operational` startup gates strictly enforce `'required'` (`authorization_service.py`).
