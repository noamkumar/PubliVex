# PubliVex Phase 5 — Video Ingestion & Normalization

## Overview

Phase 5 normalizes all four camera source combinations into a single in-memory `FramePacket` stream delivered over `FrameBus` to `FrameConsumer` subscribers (`StatsConsumer` and `PreviewConsumer`), ending cleanly before Phase 6 face detection / matching (`ai_engine` is never imported by `camera_engine`).

---

## Source Types & Process Execution Model

| Source Type / Mode | Execution Context | Frame Source | Backpressure Policy | Timestamp Semantics & Source |
| --- | --- | --- | --- | --- |
| `CCTV` + `LIVE` (RTSP / ONVIF) | Spawned `camera_engine/ingest_worker.py` child (`worker_pid != parent_pid`) | Dedicated capture thread -> single latest slot | `drop_oldest` (never queues latency) | UTC receive clock (`timestamp_source="server_receive"`, `timestamp_known=true`) |
| `CCTV` + `RECORDED` (MP4/AVI/MKV/MOV) | Spawned `camera_engine/ingest_worker.py` child (`worker_pid != parent_pid`) | OpenCV FFMPEG reader (`CAP_PROP_POS_MSEC`) | Credit-based `block` (`RECORDED_CREDITS=8`, `0` silent drops) | `recording_started_at` UTC + `video_pts_ms` (`"recording_start"`), or session clock (`"unknown_clock"`, `timestamp_known=false`) |
| `MOBILE` + `RECORDED` (MP4/MOV) | Spawned `camera_engine/ingest_worker.py` child (`worker_pid != parent_pid`) | OpenCV FFMPEG reader + `CAP_PROP_ORIENTATION_AUTO` | Credit-based `block` (`RECORDED_CREDITS=8`, `0` silent drops) | `recording_started_at` UTC + `video_pts_ms` (`"recording_start"`), or session clock (`"unknown_clock"`, `timestamp_known=false`) |
| `MOBILE` + `LIVE` (WebRTC) | Parent FastAPI process (`MobileSlotSampler` asyncio task, `worker_pid=None`) | Phase 3 `MobileStreamManager.get_frame_slot()` | `drop_oldest` (de-duped by `slot.sequence`) | `FrameSnapshot.captured_at_utc` (`timestamp_source="server_receive"`, `timestamp_known=true`) |

### Deliberate Architectural Note (`MOBILE` + `LIVE`)

Unlike `CCTV` and `RECORDED` sources—which decode compressed video inside isolated `multiprocessing.get_context("spawn")` worker children—`MOBILE` + `LIVE` WebRTC frames already arrive decoded inside the parent FastAPI process (`MobileStreamManager` / `aiortc`). Running `MobileSlotSampler` in-process avoids copying raw uncompressed frames over IPC pipes, converts `av.VideoFrame` -> BGR + resizes inside `asyncio.to_thread()`, de-duplicates identical `slot.sequence` frames, and pushes identical `FramePacket` instances into the same `FrameBus`.

---

## API & WebSocket Contract

Registered processing endpoints under FastAPI:
- `GET /api/processing/status` — aggregate active-count and per-camera processing status overview
- `GET /api/processing/sessions` — session history filtered by `camera_id`, `status`, `limit`
- `GET /api/processing/sessions/{session_id}` — single session record detail
- `POST /api/cameras/{camera_id}/processing/start` — starts processing (validates RBAC, concurrency limit `MAX_CONCURRENT_PROCESSING=4`, recorded timestamp rules)
- `POST /api/cameras/{camera_id}/processing/stop` — stops active session cleanly and terminates any child worker
- `GET /api/cameras/{camera_id}/processing/status` — camera summary + active runtime metrics (`worker_pid`, `reconnect_count`, `latency_p50_ms`, `latency_p95_ms`, `frames_decoded`, `frames_sampled`, `frames_dropped`, `actual_fps`)
- `PATCH /api/cameras/{camera_id}/processing-settings` — admin-only update of `sample_fps` and `max_frame_side` (locked with `409 PROCESSING_ACTIVE` whenever the camera has an active session; `PATCH /api/cameras/{camera_id}` enforces the same lock)

### Frame Preview Wire Protocol (`/ws/frames/{camera_id}`)

- Authenticated via single-use `POST /api/auth/ws-ticket` (`purpose="frames"`) and strict Origin validation.
- Each preview frame is transmitted as a **paired WebSocket sequence**:
  1. UTF-8 text JSON frame (`{"type": "frame_meta", "camera_id", "camera_code", "source_type", "source_mode", "session_id", "seq", "captured_at", "timestamp_source", "video_pts_ms", "width", "height", "original_width", "original_height", "timestamp_known"}`)
  2. Immediately followed by one binary WebSocket frame containing the raw JPEG bytes (encoded in memory only when subscribers exist).
- Frontend `useFramePreview` pairs text metadata with binary `Blob` frames, renders via `URL.createObjectURL`, revokes prior ObjectURLs immediately on frame replacement, and closes WebSockets / revokes ObjectURLs on unmount.

---

## Empirical OpenCV, Codec & RTSP Observations (`cv2==5.1.0`, `ffmpeg-9.1`, `MediaMTX v1.21.2`)

1. **Open/Read Timeouts:** Passing `[cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, ms, cv2.CAP_PROP_READ_TIMEOUT_MSEC, ms]` directly in `VideoCapture.open(url, cv2.CAP_FFMPEG, params)` alongside `OPENCV_FFMPEG_CAPTURE_OPTIONS="rtsp_transport;tcp|stimeout;..."` triggers `_opencv_ffmpeg_interrupt_callback` on closed/dead RTSP ports cleanly (`~615–625 ms` at `600 ms` config), failing fast with `RTSP_UNREACHABLE`.
2. **Real RTSP Publisher Keyframe Cadence:** Against `MediaMTX v1.21.2` over loopback TCP, `VideoCapture.open()` waits for SPS/PPS + first IDR keyframe before `read()` succeeds. Publishers with a 1-second GOP (`-g <fps>`) open in ~`2.4s`, emit steady frames (`4.07 fps` observed vs `4.0` target, `timestamp_source="server_receive"`), isolate slow consumers with `drop_oldest` (`2` drops observed, max lag `426.09 ms`), recover `reconnecting -> online` with `reconnect_count >= 1`, and terminate child PIDs cleanly on `/stop`.
3. **Mobile Portrait Orientation (`phone_portrait.mp4` vs Display Matrix):**
   - Real `backend/tests/fixtures/video/phone_portrait.mp4` inspects via `ffprobe` as coded `478x850` H.264 with empty tags (`tags={}`) and no Display Matrix side data (pixels already stored upright portrait); ingestion emits `478x850`.
   - Synthetic `disp_matrix_90.mp4` (`-display_rotation 90 -c copy`) inspects via `ffprobe` as coded `320x180` landscape with `side_data_type: "Display Matrix", rotation: 90`; OpenCV `5.1.0` reports `CAP_PROP_ORIENTATION_AUTO=1.0` and `CAP_PROP_ORIENTATION_META=270.0` and rotates frames internally to `(320, 180, 3)` before normalization, emitting `180x320` upright pixels without manual transpose.
4. **HEVC `.mov` Support (`SYNTHETIC`):** `phone_hevc.mov` was not supplied in the workspace; OpenCV `5.1.0` FFMPEG decoded a synthesized `libx265` `.mov` (`synth_hevc.mov`) cleanly to upright BGR frames.
5. **Child Secret Isolation:** RTSP URLs, ONVIF credentials, and decrypted passwords are passed over the spawn `Pipe()` strictly post-launch—never in CLI arguments (`psutil.cmdline()`), child `environ`, parent logs, child `stdout`/`stderr` (`os.devnull`), `processing_sessions`, `audit_logs`, or API JSON.

---

## Deviations & Known Limitations

- **Recorded Playback Pacing Extension (Deviation):** Added optional `playback_speed` control (`as_fast_as_possible` / `0.0`, `1x`, `2x`, `4x`) beyond the baseline Phase 5 prompt so operators can inspect recorded streams near real time or batch-fast. Default is **`as_fast_as_possible` (`0.0`)** in backend schemas, worker runtime, and UI. Credit-based `block` backpressure applies identically under both `0.0` and paced speeds with `0` silent drops.
- **CPU / Synthetic Stream Benchmark Limitations (`backend/tools/ingest_load_test.py`):** 60-second benchmarks (`1`, `2`, `4` streams at `2.0` sample fps, `12` logical cores) run against local looping `cctv_like_1080p.mp4`, `MediaMTX` loopback RTSP (`1920x1080@15fps`), and synthetic in-process `MOBILE/LIVE` frames—not physical WAN RTSP IP cameras or hardware smartphones over WebRTC.
- **Absent External Fixtures:** External real-device `phone_hevc.mov` is absent in `backend/tests/fixtures/video/` (substituted with synthesized `libx265` `.mov` marked `SYNTHETIC`). Also note Phase 4 `person_a_front_2.jpg` remains absent in `backend/tests/fixtures/faces/` (1 skipped model test).
