# Video Processing & Batch Workspace (`/video-processing`)

PubliVex Update Pass U2 expands `/video-processing` into a **4-slot Batch Video Processing Workspace**, an **Uploaded Video Library**, **Automated On-Screen Clock Reading (OCR)**, and per-job **Sensitivity Profiles** for unclear CCTV footage.

---

## 1. 4-Slot Batch Workspace (`MAX_BATCH_VIDEO_SESSIONS = 4`)

- Up to **4** video analysis slots (`VideoBatchSlotCard`) can be staged simultaneously and launched individually or via **Process All Ready** alongside 4 live Dashboard panels (`MAX_CONCURRENT_PROCESSING = 8`; attempting a 5th batch job returns `409 BATCH_LIMIT_REACHED`).
- Each slot supports:
  - Uploading a new video file (`.mp4`, `.mov`, `.avi`, `.mkv`) or picking from the library,
  - Assigning either **Offline video (no camera)** (allocates `OFFLINE-VIDEO-1..8` under `"Offline videos"`, restricted operators require explicit camera scope) or a specific registered camera,
  - Selecting sampling rate (`sample_fps`), playback pacing (`playback_speed`: `as_fast_as_possible` or `0.25x..16x`), and optional per-job sensitivity profile (`strict`, `balanced`, `cctv_relaxed`),
  - Detecting/confirming the burned-in on-screen clock, tracking progress, stopping cleanly (`POST /api/processing/sessions/{session_id}/stop`), and opening **`View results`** directly at `/history?session_id=<id>`.

---

## 2. Automated On-Screen Clock Reading (`ai_engine/ocr/clock_reader.py`)

When uploaded CCTV clips have a visible burned-in date/time overlay rather than reliable container timestamps:

1. **Detection (`POST /api/videos/{media_id}/time-overlay/detect`)**:
   - Uses `rapidocr-onnxruntime` (`get_ocr_instance()`, CPU ONNX) to scan 4 center-overlapping corner presets (`top_left`, `top_right`, `bottom_left`, `bottom_right`) covering top/bottom 25% of the frame, or a user-drawn custom normalized box (`roi_norm: {x, y, w, h}`).
   - Auto-discovery bounds no-clock misses to at most 2 sampled frames (`not_found` within ~3.7s on CPU).
   - Evaluates timestamp monotonicity and linearity across sampled frames (`sample_fps`-independent evenly spaced frames), returning one of 5 verdicts:
     - `verified`: linear clock advancing consistently (`slope ~ 1.0`, residual <= `3.0s`),
     - `not_advancing`: static/frozen clock across frames,
     - `inconsistent`: clock jumps or non-monotonic timestamps (`residual > 3.0s`),
     - `ambiguous_date_format`: numeric `XX/YY/YYYY` where both day and month <= `12` (surfaces 2 `MM/DD/YYYY` vs `DD/MM/YYYY` choices for one-click disambiguation),
     - `not_found`: no readable date/time overlay found (falls back cleanly to `"Unknown clock"`).
   - Emits `video_time_overlay_detected` in `audit_logs` without writing frame pixels or PII.
2. **Supported Clock Formats & Repair**:
   - Two-line overlays (`MM/DD/YYYY\nHH:MM:SS AM/PM` including `00:xx AM`), ISO `YYYY-MM-DD HH:MM:SS`, `DD/MM/YYYY`, `DD.MM.YYYY`, time-first variants, weekday/channel prefix stripping, common OCR glyph confusion repair (`O/o -> 0`, `I/l/| -> 1`, `S -> 5`, `B -> 8`, `Z -> 2`), and timezone conversion (e.g., `Asia/Kolkata` -> UTC) plus camera `clock_offset_seconds`.
3. **Per-Event Provenance & Safety Fallback**:
   - Verified OCR runs store `timestamp_source = "video_overlay_ocr"` and audit metadata in `detections.time_meta_json` (`source: "direct"` or `"interpolated"`, raw text/confidence, timezone, offset).
   - Unverified verdicts or unreadable frames fall back cleanly to `timestamp_source = "unknown_clock"` and `event_time = NULL`.
   - If `rapidocr-onnxruntime` is unavailable at runtime, detection degrades gracefully with `ocr_available = false`.

---

## 3. Unclear CCTV Sensitivity Profiles & Track Aggregation

- **Sensitivity Profiles (`MATCH_PROFILES`)**:
  - `strict` (Operational / High-Confidence Default): `match_threshold = 0.55`, `ambiguity_margin = 0.05`, `uncertain_margin = 0.05`, `probe_min_face_px = 50`, `probe_min_det_score = 0.60`, `det_size = 640`.
  - `balanced` (Default): `match_threshold = 0.50`, `probe_min_face_px = 40`, `probe_min_det_score = 0.50`, `det_size = 800`.
  - `cctv_relaxed` (Unclear / Low-Res CCTV): `match_threshold = 0.45`, `probe_min_face_px = 32`, `probe_min_det_score = 0.40`, `det_size = 960`.
  - Operational & Demo UIs display the provisional calibration warning whenever `balanced` or `cctv_relaxed` is selected (`"Threshold values are provisional estimates pending site calibration..."`).
- **In-Memory Track Embedding Aggregation**:
  - `WithinCameraTracker.record_track_embedding` maintains up to `TRACK_AGG_MAX_FRAMES = 8` L2-normalized vectors weighted by `det_score * face_px` in memory per active `(session_id, local_track_id)` and computes an L2-mean aggregated probe once `>= 3` frames exist (guarding against ID-switches with `track_agg_min_consistency = 0.42` before associating or aggregating across overlapping boxes).
  - Track embeddings never touch SQLite/disk and are wiped immediately on session end.

---

## 4. Source Labels, Ticketed Streaming & Persisted Overlays

- Uploaded-video detections report unified source label **`"Offline video (uploaded file)"`** across Dashboard, History, Alerts, Tracking, CSV, and PDF exports while keeping `suppress_live_toast = true`.
- Seeking, replay, and reload continue to stream via `POST /api/videos/{media_id}/playback-ticket` + `GET /api/videos/{media_id}/stream` (`HTTP 206 Range`) and persist frame-by-frame boxes in `detection_samples` (`GET /api/videos/{media_id}/overlay`).
