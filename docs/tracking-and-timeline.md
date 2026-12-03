# Within-Camera ByteTrack & Cross-Camera Sighting Timeline (Phase 7)

## Overview

Phase 7 maintains a chronological, per-person sighting history across registered cameras by combining:
1. **Within-camera session continuity (`WithinCameraTracker`):** dt-aware Kalman + Hungarian ByteTrack scoped strictly per `(camera_id, session_id)`.
2. **Cross-camera candidate association:** Phase 6 CNN face-embedding matches against enrolled authorized profiles plus explicit human verification policy (`pending` vs `verified` vs `rejected`).
3. **Chronological sighting timeline:** Ordered visits grouped per camera and continuous sighting window, camera clock skew adjustment (`adjusted = raw + offset`), timing uncertainty overlap flags, explicit `Unknown` unobserved gaps with active session coverage, and isolated `Unplaced Events` when recording clocks are unknown.

Local track IDs are never person identities, no cross-camera spatial inference is computed, and unobserved intervals are never interpolated.

---

## Within-Camera ByteTrack Implementation (`backend/app/services/analysis/tracker.py`)

### Package & Dependency Rationale
- Implemented in-house using `numpy` and `scipy.optimize.linear_sum_assignment` (`scipy==1.17.1`, BSD-3-Clause license) rather than PyPI wrappers (`ultralytics`/`boxmot`/`lap`) that pull PyTorch or native C build dependencies on Windows.
- Parameterizes the 8-state constant-velocity Kalman filter `(cx, cy, aspect, h, vcx, vcy, va, vh)` with actual frame-to-frame delta `dt` (`0.2–15 fps`), preventing stale velocity extrapolation when analysis frames arrive at irregular intervals (`0.5–4.0 fps`).

### Algorithm & Guardrails
- **Two-Stage ByteTrack Matching (`TrackerConfig`):**
  - **Stage 1 (High score `det_score >= TRACK_HIGH_SCORE=0.60`):** Hungarian IoU assignment (`>= TRACK_MATCH_IOU=0.30`) against active and `lost` session tracks. Only high-score unmatched detections can spawn new tentative tracks (`TRACK_MIN_CONSECUTIVE=1` promotes immediately unless raised).
  - **Stage 2 (Low score `TRACK_LOW_SCORE=0.10 <= det_score < 0.60`):** Hungarian IoU assignment strictly against remaining active `tracked` tracks (never spawns new tracks on low scores).
- **Lifecycle Guards:**
  - Unmatched tracks transition to `lost` and are pruned after `dt_since_seen > TRACK_LOST_SECONDS` (`3.0s`).
  - Gaps `> TRACK_RESET_GAP_SECONDS` (`10.0s`) or negative timestamps clear active session tracks (`tracker_resets += 1`). Out-of-order sequence numbers skip safely (`out_of_order_frames += 1`).
  - `TRACK_MAX_ACTIVE_PER_CAMERA` (`64`) evicts lost/oldest tracks when exceeded.
- **Lazy DB Persistence (`tracks` & `track_events`):**
  - Track state stays purely in memory unless a candidate match is written (`EventWriter._upsert_track_and_link_sync`). Unmatched or low-quality faces write **zero** `tracks` and **zero** `track_events` rows.
- **Dedup Priority Order (`EventWriter._should_fold_dedup`):**
  1. Same `(processing_session_id, camera_id, person_id, local_track_id)` within `TRACK_EVENT_MAX_SECONDS` (`600.0s`).
  2. Fallback: same `(camera_id, person_id)` within `DEDUP_WINDOW_SECONDS` (`30.0s`), never collapsing into a `rejected` event.
  3. Otherwise create a new `Detection` linked via `TrackEvent`.
- **Bidirectional Track Conflict:** If the same `(processing_session_id, camera_id, local_track_id)` becomes linked to two distinct `person_id`s, `track_conflict=True` is set on **all** linked `Detection` rows and surfaced prominently in API responses and UI review modals.

---

## Camera Clock Offset & Chronological Timeline (`backend/app/services/timeline_service.py`)

### Clock Offset Semantics (`PATCH /api/cameras/{camera_id}/clock`)
- Admin-only endpoint (and `CameraUpdate`) accepting `clock_offset_seconds` in `[-86400, +86400]` and optional `clock_note` (255 chars), emitting `camera_clock_updated` audit events.
- **Raw immutability:** Database `Detection.event_time`, `first_seen_at`, and `last_seen_at` store the raw ingested timestamps untouched. Timeline queries compute `adjusted = raw + clock_offset_seconds` dynamically so later offset corrections apply retroactively.

### Ordering, Uncertainty & Gaps
- **Status Policies (`status_filter`):** `confirmed_and_pending` (default), `confirmed_only`, or `all`.
- **Summary Milestones:** `first_sighting` picks the earliest non-rejected placed detection (fallback earliest placed under `all`); `last_confirmed_sighting` is populated **only** when a `verified` sighting exists (never elevated from `pending`).
- **Timing Uncertainty Windows:** Each placed detection spans `[adjusted_first - u, adjusted_last + u]` with `u = 2.0s` (`LIVE`), `u = 5.0s` (`RECORDED` with nonzero `clock_offset_seconds` or `clock_note`), or `u = 60.0s` (uncalibrated `RECORDED`). Overlapping intervals across distinct cameras flag `order_uncertain=True` and `has_order_uncertainty=True`.
- **Snapshot Relocation & Clock Calibration Rules:**
  - `camera.clock_offset_seconds` applies **only** to recorded/operator-declared clock timestamps (`recording_start`, `recording_start_plus_pts`). Live `server_receive` detections on the same camera always retain `clock_adjusted=false` and `adjusted = raw`.
  - If a camera is reassigned to a different facility/location after a detection was captured, historical detections keep their capture-time snapshots while timeline visits flag `camera_relocated=true` alongside `current_camera_location_path`.
  - Overlapping sighting intervals (`[adj_first, adj_last]`) across distinct cameras for the same person flag `same_person_overlap=true` (`has_same_person_overlap=true`) for clock or false-match verification.
  - Queries reaching `TIMELINE_MAX_EVENTS` (default `1000`, latest events kept) return `truncated=true` with `truncation_message`.
- **Unknown Gaps & Coverage:** Intervals between consecutive camera visits emit explicit `Unknown` gap objects attaching overlapping `ProcessingSession` coverage metrics (`frames_analyzed / frames_sampled`, `low_coverage` `< COVERAGE_WARN`) and counting `unknown_clock_sessions_count` (`recording_time_unknown=True` sessions whose timestamps cannot be anchored). Historical `RECORDED` sessions anchor to `[recording_started_at, recording_started_at + duration]`.
- **Unplaced Events:** Recorded detections with `event_time = NULL` (`recording_time_unknown=True`) never appear in the chronological wall-clock sequence; they appear separately under `unplaced_events` ordered by ingestion time and `video_pts_ms_first`.
- **Inactive Profiles & Audit Throttle:** Archived/resolved/inactive profiles remain queryable (`is_read_only=True`). Viewing a person timeline records `AuditLog(action="person_timeline_viewed")` throttled to once every `60s` per `(actor_id, person_id)`.

---

## P1 Tracker Fragmentation Benchmark (`test_tracker_fragmentation_and_crossing_benchmark`)

Synthetic single-face trajectory (`8.0s`, face width `0.08` normalized = `102.4 px` at `1280px` width, `TRACK_MATCH_IOU=0.30`, `TRACK_LOST_SECONDS=3.0s`) and two-face crossing trajectory measured via `WithinCameraTracker`:

| Speed | `sample_fps` | Frames | Tracks Created | Unique Track IDs | ID Switches | Continuity Note |
| --- | --- | --- | --- | --- | --- | --- |
| `51.2 px/s` (`0.04/s`) | `8.0` | `65` | `1` | `1` | `0` | Continuous track |
| `51.2 px/s` (`0.04/s`) | `4.0` | `33` | `1` | `1` | `0` | Continuous track |
| `51.2 px/s` (`0.04/s`) | `2.0` | `17` | `1` | `1` | `0` | Continuous track |
| `51.2 px/s` (`0.04/s`) | `1.0` | `9` | `1` | `1` | `0` | Continuous track |
| `51.2 px/s` (`0.04/s`) | `0.5` | `5` | `5` | `5` | `4` | Fragments (`dt=2.0s` jump drops IoU `<0.30`) |
| `102.4 px/s` (`0.08/s`) | `8.0` | `65` | `1` | `1` | `0` | Continuous track |
| `102.4 px/s` (`0.08/s`) | `4.0` | `33` | `1` | `1` | `0` | Continuous track |
| `102.4 px/s` (`0.08/s`) | `2.0` | `17` | `9` | `9` | `8` | Fragments at brisk speed |
| `102.4 px/s` (`0.08/s`) | `1.0` | `9` | `9` | `9` | `8` | Fragments at brisk speed |
| `102.4 px/s` (`0.08/s`) | `0.5` | `5` | `5` | `5` | `4` | Fragments at brisk speed |

- **2-Face Crossing (`4.0s`, fast `153.6 px/s` opposite paths):** At `4.0 fps` (`17` frames), created `10` tracks with IoU swaps around crossing (`a_ids` swapped IDs through `[1..9]`); at `2.0 fps` (`9` frames), created `12` tracks. Pure IoU tracking without appearance cues swaps/fragments on fast close crossings, confirming why `local_track_id` is strictly non-identifying and triggers `track_conflict` across linked detections whenever two `person_id`s touch one track.
- **Recommended minimum `SAMPLE_FPS`:** Use **`>= 2.0 fps`** for normal walking corridors (`~50 px/s`) and **`>= 4.0 fps`** where faster moving faces (`~100 px/s`) are expected.

---

## P2 Observed Synthetic Multi-Cam (`buffalo_l`) Results (`test_synthetic_multicam_real_buffalo_l_e2e_tracking_and_timeline`)

- **Ordered Visits:** `CAM-M1 -> CAM-M2 -> CAM-M4` (`CAM-M3` contained Person B only and produced zero Person A detections).
- **Similarity Scores by Camera:** `CAM-M1`: `[0.8796]`, `CAM-M2`: `[0.8952]`, `CAM-M4`: `[0.8970]`.
- **Tracks & Links:** `5` lazy `tracks` rows created, `6` `track_events` links persisted across all 4 clips (`close_session` leaves `0` active in-memory pools).
- **Unobserved Gaps:** `CAM-M1 -> CAM-M2` (`177.2s`, intermediate path unknown) and `CAM-M2 -> CAM-M4` (`417.0s`, intermediate path unknown, with `CAM-M3` active coverage included in gap telemetry).

---

## Names as Built (Phase 7)

- Backend tracker & persistence: `WithinCameraTracker` (`backend/app/services/analysis/tracker.py`), `EventWriter` (`backend/app/services/analysis/event_writer.py`), `Track` / `TrackEvent` (`backend/app/models/detection.py`).
- Backend timeline & routes: `timeline_service.py` (`get_person_timeline_sync`, `list_timeline_persons_sync`, `list_timeline_cameras_sync`), `backend/app/api/timeline.py` (`/api/persons/{person_id}/timeline`, `/api/timeline/persons`, `/api/timeline/cameras`), `PATCH /api/cameras/{camera_id}/clock`.
- Frontend components: `TrackingPage.jsx`, `Timeline.jsx`, `DetectionDetailModal.jsx`, `CameraClockModal.jsx` (in `CamerasPage.jsx`).

---

## Phase 7 Benchmark (`tools/analysis_load_test.py`: Tracker ON vs OFF)

Run for `60s` (`sample_fps=4.0`, `--cctv-only`, `buffalo_l` CPU worker, `FACE_ORT_INTRA_OP_THREADS=4`, `FACE_ORT_INTER_OP_THREADS=1`):

| Configuration | Streams | Total Anl FPS | Sample Coverage (`BN-RTSP-1` / Recorded) | CPU avg / peak | Total RSS avg / peak | Loop Lag p50 / p95 | Tracks / w/Events per Stream | Leftover PIDs |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Tracker OFF (`--no-tracker`)** | `1` (`BN-RTSP-1`) | `3.68` | `1.00` (`242/242`) | `691.8% / 731.3%` | `895.4 / 905.4 MB` | `10.51 / 11.34 ms` | `0 / 0` | `0` |
| **Tracker ON (default)** | `1` (`BN-RTSP-1`) | `3.65` | `0.99` (`240/242`) | `695.0% / 736.0%` | `898.4 / 912.2 MB` | `10.41 / 11.50 ms` | `1 / 1` | `0` |
| **Tracker OFF (`--no-tracker`)** | `4` (`1 RTSP + 3 REC`) | `4.23` (`0.88 + 1.04 + 1.15 + 1.16`) | `0.27` / `0.97, 0.99, 0.91` | `718.9% / 763.0%` | `1641.8 / 1655.0 MB` | `9.87 / 13.02 ms` | `0 / 0` | `0` |
| **Tracker ON (default)** | `4` (`1 RTSP + 3 REC`) | `4.08` (`0.83 + 0.99 + 1.06 + 1.20`) | `0.27` / `0.97, 1.00, 0.98` | `724.4% / 762.4%` | `1644.5 / 1657.5 MB` | `9.92 / 13.09 ms` | `1 / 1` each | `0` |

**Result:** Within-camera ByteTrack adds `< 1%` relative CPU (`+3.2–5.5%` across 12 logical CPUs) and `< 3 MB` RSS while maintaining continuous session tracks (`Trk=1`, `TrkE=1`) with zero leftover worker processes.

---

## Deviations & Known Limitations

- **Spatial Floor & Area Sighting Map (Added in Phase 9):** `/tracking` now includes a **Sighting Map** tab (`GET /api/persons/{person_id}/timeline/map`) that plots chronological visit order numbers at placed cameras over active floor-plan images with the strict non-route legend `"Numbers show the order of sightings, not a route. Gaps are unknown."`, and lists unplaced cameras, stale placements, and time-unknown detections separately (`FloorMap.jsx` demo component removed).
- **No external multi-camera CCTV video fixtures in repo:** `backend/tests/fixtures/video/multicam/` is absent, so `test_user_provided_multicam_fixtures_e2e` skips (`BLOCKED`); real ONNX `buffalo_l` validation ran end-to-end against deterministic synthetic clips (`backend/tools/make_synthetic_multicam.py`).
- **Known Limitation — Pure IoU ByteTrack without Appearance Re-ID:** Without appearance embeddings inside the tracker, close 2-face crossings at brisk speeds swap or spawn new `local_track_id`s (observed above at 153.6 px/s); identity still depends on per-frame CNN embeddings + human review + `track_conflict` alerts.
- **Known Limitation — Asynchronous Ingestion/Analysis Timing Overlap & Timeline Cap:** Identical/uncalibrated clock uncertainties across cameras can yield `order_uncertain` or `same_person_overlap` warnings rather than hard ordering, and `TIMELINE_MAX_EVENTS` defaults to `1000` (rather than `2000`) to bound JSON payload size, React timeline memory, and `p50`/`p95` SQLite query latency (`~321–518 ms` / `~368–567 ms` at 100,000 detections across 10 cameras); operators can raise `TIMELINE_MAX_EVENTS` in `.env` or narrow camera/date filters for larger histories.
