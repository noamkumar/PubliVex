# PubliVex Video Ingestion & Normalization (Phase 5–7)

## Overview

Phase 5 normalizes all four camera source combinations into a single in-memory `FramePacket` stream delivered over `FrameBus` to `FrameConsumer` subscribers (`StatsConsumer`, `PreviewConsumer`, and `FaceMatchConsumer` feeding `AnalysisScheduler` / Phase 7 `WithinCameraTracker`). Guarded lazy imports in `camera_engine/mobile/gateway.py` ensure CCTV/recorded ingestion and downstream analysis remain unaffected even if `av`/`aiortc` fail to load (`503 WEBRTC_UNAVAILABLE` only affects `MOBILE + LIVE` endpoints).

---

## Core Interfaces As Built

### `FramePacket` (`camera_engine/frame_packet.py`)

Frozen `dataclass(frozen=True, slots=True)`:

| Field | Type | Semantics / Constraints |
| --- | --- | --- |
| `camera_id` | `int` | Registered camera primary key |
| `camera_code` | `str` | Registered camera code |
| `source_type` | `Literal["CCTV", "MOBILE"]` | Camera source type |
| `source_mode` | `Literal["LIVE", "RECORDED"]` | Stream mode |
| `session_id` | `str` | Unique `ProcessingSession.session_id` |
| `seq` | `int` | Monotonic sampled frame sequence (`>= 1`) |
| `captured_at` | `datetime` | Timezone-aware UTC timestamp |
| `video_pts_ms` | `float \| None` | Container PTS in ms for recorded sources; `None` for live |
| `frame_bgr` | `np.ndarray` | Contiguous `(H, W, 3)` `uint8` BGR frame |
| `width` | `int` | Normalized frame width (`<= max_frame_side`, matches `frame_bgr.shape[1]`) |
| `height` | `int` | Normalized frame height (`<= max_frame_side`, matches `frame_bgr.shape[0]`) |
| `original_width` | `int` | Decoded upright frame width before resize |
| `original_height` | `int` | Decoded upright frame height before resize |
| `timestamp_known` | `bool` | `True` for `server_receive` and `recording_start`; `False` for `unknown_clock` |
| `timestamp_source` | `str` | One of `"server_receive"`, `"recording_start"`, `"unknown_clock"` (default `"server_receive"`) |
| `read_at` | `datetime \| None` | Timezone-aware UTC timestamp taken at frame read/decode completion |
| `received_at` | `datetime \| None` | Timezone-aware UTC timestamp taken when parent `StreamManager` receives/publishes packet |
| `sampled_mono` | `float \| None` | Parent `time.monotonic()` timestamp captured at sampling time for rolling 60s analysis coverage |

### `FrameConsumer` (`camera_engine/frame_bus.py`)

```python
BackpressurePolicy = Literal["drop_oldest", "block"]

class FrameConsumer(ABC):
    name: str
    policy: BackpressurePolicy = "drop_oldest"
    queue_maxsize: int = 4

    @abstractmethod
    async def on_frame(self, packet: FramePacket) -> None: ...

    async def on_session_ended(self, session_id: str, camera_id: int, reason: str) -> None: ...
```

---

## Source Types & Process Execution Model

| Source Type / Mode | Execution Context | Frame Source | Backpressure Policy | Timestamp Semantics & `timestamp_source` |
| --- | --- | --- | --- | --- |
| `CCTV` + `LIVE` (RTSP / ONVIF) | Spawned `camera_engine/ingest_worker.py` child (`worker_pid != parent_pid`) | Dedicated capture thread -> single latest slot | `drop_oldest` (never queues latency) | UTC receive clock (`"server_receive"`, `timestamp_known=True`) |
| `CCTV` + `RECORDED` (MP4/AVI/MKV/MOV) | Spawned `camera_engine/ingest_worker.py` child (`worker_pid != parent_pid`) | OpenCV FFMPEG reader (`CAP_PROP_POS_MSEC`) | Credit-based `block` (`RECORDED_CREDITS=8`, `0` silent drops) | `recording_started_at` UTC + `video_pts_ms` (`"recording_start"`), or session clock (`"unknown_clock"`, `timestamp_known=False`) |
| `MOBILE` + `RECORDED` (MP4/MOV) | Spawned `camera_engine/ingest_worker.py` child (`worker_pid != parent_pid`) | OpenCV FFMPEG reader + `CAP_PROP_ORIENTATION_AUTO` | Credit-based `block` (`RECORDED_CREDITS=8`, `0` silent drops) | `recording_started_at` UTC + `video_pts_ms` (`"recording_start"`), or session clock (`"unknown_clock"`, `timestamp_known=False`) |
| `MOBILE` + `LIVE` (WebRTC) | Parent FastAPI process (`MobileSlotSampler` async task, `worker_pid=None`) | Phase 3 `MobileStreamManager.get_frame_slot()` | `drop_oldest` (de-duped by `slot.sequence`) | `FrameSnapshot.captured_at_utc` (`"server_receive"`, `timestamp_known=True`) |

### Deliberate Architectural Note (`MOBILE` + `LIVE`)

Unlike `CCTV` and `RECORDED` sources—which decode compressed video inside isolated `multiprocessing.get_context("spawn")` worker children—`MOBILE` + `LIVE` WebRTC frames already arrive decoded inside the parent FastAPI process (`MobileStreamManager` / `aiortc`). Running `MobileSlotSampler` in-process avoids copying raw uncompressed frames over IPC pipes, converts `av.VideoFrame` -> BGR + resizes inside `asyncio.to_thread()`, de-duplicates identical `slot.sequence` frames, transitions to `"waiting_for_source"` when the publisher stops (preserving the same `session_id` if the mobile publisher reconnects), and pushes identical `FramePacket` instances into the same `FrameBus`.

---

## Status Enums & Camera Status Contract

### Processing Session States (`ProcessingSession.status` & `IngestStatusEvent.status`)

- Non-terminal active states (enforced by partial unique index `uq_processing_sessions_one_active_per_camera`):
  `starting`, `running`, `reconnecting`, `waiting_for_source`, `stopping`
- Terminal states:
  `completed`, `completed_with_errors`, `failed`, `stopped`
- UI idle fallback state when no active session exists: `idle`

### Camera Registry Status (`Camera.status`) Across Layers

1. **Database (`backend/app/models/camera.py`, `alembic/versions/0001_phase2_initial.py`–`0004_phase5_ingestion.py`):**
   `status: Mapped[str] = mapped_column(String(16), nullable=False, default="configured")` (no SQL `CHECK` constraint).
2. **API Schema (`backend/app/schemas/camera.py`):**
   `status: str` in `CameraOut` and `CameraTestResponse` (not narrowed to `Literal`).
3. **Runtime / Ingest / Gateway Values:**
   `configured`, `online`, `offline`, `error`, `disabled`, `connecting`, `reconnecting`.
   - **Processing + Gateway status contract:** While attempting RTSP reconnection (`IngestStatusEvent.status == "reconnecting"`), `Camera.status` is updated to `"offline"` with `Camera.last_test_message = "Reconnecting"`, and returns to `"online"` once frames resume.
   - **Phase 3 `MOBILE + LIVE` gateway:** `MobileStreamManager` tracks WebRTC session states `"connecting"` and `"reconnecting"` inside the in-memory stream summary while `/api/cameras/{id}/mobile/offer`, `/viewer/offer`, and `MOBILE+LIVE` `/processing/start` return `503 WEBRTC_UNAVAILABLE` if `av`/`aiortc` cannot import.
4. **Frontend Badges (`StatusBadge.jsx`, `StreamStatusBadge.jsx`):**
   Maps `configured`, `online`, `connecting`, `reconnecting`, `offline`, `error`, `disabled`, `demo` plus all processing states (`idle`, `starting`, `running`, `waiting_for_source`, `stopping`, `completed`, `completed_with_errors`, `failed`, `stopped`).

---

## Processing & Ingestion Error Codes As Built

- **HTTP / API / Service Error Codes:**
  `CAMERA_NOT_FOUND`, `CAMERA_DISABLED`, `ALREADY_PROCESSING`, `PROCESSING_LIMIT_REACHED`, `PROCESSING_ACTIVE`, `MOBILE_STREAM_OFFLINE`, `WEBRTC_UNAVAILABLE`, `ANALYSIS_UNAVAILABLE`, `RECORDING_START_REQUIRED`, `RECORDING_TIME_FUTURE`, `RECORDING_TIME_OUT_OF_RANGE`, `VIDEO_FILE_MISSING`, `PROCESSING_START_FAILED`, `TOO_MANY_VIEWERS`, `VALIDATION_ERROR`
- **Worker / Session Warning & Terminal Reasons:**
  `RTSP_UNREACHABLE`, `VIDEO_FILE_MISSING`, `UNSUPPORTED_CODEC`, `CORRUPT_VIDEO`, `TRUNCATED_OR_CORRUPT`, `INVALID_TIMESTAMP`, `RECORDED_INGEST_ERROR`, `child_crashed`, `worker_respawning`, `user_stopped`, `server_shutdown`, `eof`

---

## API & WebSocket Contract

Registered processing endpoints under FastAPI:
- `GET /api/processing/status` — aggregate active-count and per-camera processing status overview
- `GET /api/processing/sessions` — session history filtered by `camera_id`, `status`, `limit`
- `GET /api/processing/sessions/{session_id}` — single session record detail
- `POST /api/cameras/{camera_id}/processing/start` — starts processing (RBAC, `MAX_CONCURRENT_PROCESSING=4`, recorded timestamp validation including `< 1990` and `> RECORDING_START_MAX_FUTURE_MINUTES=5` checks and ISO timezone -> UTC conversion)
- `POST /api/cameras/{camera_id}/processing/stop` — stops active session cleanly and terminates any child worker
- `GET /api/cameras/{camera_id}/processing/status` — camera summary + active runtime metrics (`worker_pid`, `reconnect_count`, `latency_p50_ms`, `latency_p95_ms`, `frames_decoded`, `frames_sampled`, `frames_dropped`, `actual_fps`, `last_video_pts_ms`)
- `PATCH /api/cameras/{camera_id}/processing-settings` — admin-only update of `sample_fps` and `max_frame_side` (`409 PROCESSING_ACTIVE` while session active; `PATCH /api/cameras/{camera_id}` enforces the same lock)

### Frame Preview Wire Protocol (`/ws/frames/{camera_id}`)

- Authenticated via single-use `POST /api/auth/ws-ticket` (`purpose="frames"`), strict Origin validation, and `MAX_VIEWER_CONNECTIONS=8` (`429 TOO_MANY_VIEWERS` when cap reached).
- Initial & status messages (`processing_status`):
  ```json
  {
    "type": "processing_status",
    "event": "status",
    "camera_id": 1,
    "processing": { "...summary fields..." },
    "reason": "...",
    "error_message": "..."
  }
  ```
- Each preview frame is transmitted as a **paired WebSocket sequence**:
  1. UTF-8 text JSON frame:
     ```json
     {
       "type": "frame_meta",
       "camera_id": 1,
       "camera_code": "CAM-001",
       "source_type": "CCTV",
       "source_mode": "LIVE",
       "session_id": "...",
       "seq": 12,
       "captured_at": "2026-11-30T12:00:00+00:00",
       "timestamp_source": "server_receive",
       "video_pts_ms": null,
       "width": 960,
       "height": 540,
       "original_width": 1920,
       "original_height": 1080,
       "timestamp_known": true
     }
     ```
  2. Immediately followed by one binary WebSocket frame containing raw JPEG bytes (`FRAME_JPEG_QUALITY=80`, encoded only when subscribers exist).
- Heartbeat: client `{"type": "ping"}` -> server `{"type": "pong", "server_time": "<utc-iso>"}`.

### Status Broadcast Wire Protocol (`/ws/status`)

- Initial snapshot: `{"type": "snapshot", "cameras": [ ...camera dicts with "processing" summary... ]}`
- Processing updates & coalesced stats:
  ```json
  {
    "type": "processing_state",
    "event": "status | stats | completed | completed_with_errors | stopped | error",
    "camera_id": 1,
    "camera_code": "CAM-001",
    "status": "online | offline | error | null",
    "processing": { "...summary fields..." },
    "reason": "...",
    "error_message": "..."
  }
  ```
- Heartbeat: client `{"type": "ping"}` -> server `{"type": "pong", "server_time": "<utc-iso>"}`.

---

## Empirical OpenCV, Codec, Child Lifecycle & RTSP Observations (`cv2==5.1.0`, `ffmpeg-9.1`, `MediaMTX v1.21.2`)

1. **Open/Read Timeouts:** Passing `[cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, ms, cv2.CAP_PROP_READ_TIMEOUT_MSEC, ms]` directly in `VideoCapture.open(url, cv2.CAP_FFMPEG, params)` alongside `OPENCV_FFMPEG_CAPTURE_OPTIONS="rtsp_transport;tcp|stimeout;..."` fails fast on closed RTSP ports with `RTSP_UNREACHABLE`.
2. **Real RTSP Publisher Keyframe Cadence:** Against `MediaMTX v1.21.2` over loopback TCP, `VideoCapture.open()` waits for SPS/PPS + first IDR keyframe before `read()` succeeds, emits `timestamp_source="server_receive"`, isolates slow consumers with `drop_oldest` (drops counted, bounded lag), maps publisher loss to `reconnecting` / `Camera.status="offline"` (`"Reconnecting"`), recovers to `"online"` with `reconnect_count >= 1`, and leaves zero orphans on stop.
3. **Mobile Portrait Orientation (`phone_portrait.mp4` vs Display Matrix):**
   - `phone_portrait.mp4` is coded `478x850` H.264 with no rotation metadata -> emits `478x850`.
   - `disp_matrix_90.mp4` carries Display Matrix 90 deg -> OpenCV `5.1.0` `CAP_PROP_ORIENTATION_AUTO` rotates internally to upright portrait `180x320`.
4. **Recorded Error & Truncation Semantics:**
   - Truncated faststart MP4 whose decoded stream falls `< 85%` of container header frames/duration finishes as `completed_with_errors` with warning `TRUNCATED_OR_CORRUPT`.
   - Non-video garbage bytes renamed `.mp4` fail with `CORRUPT_VIDEO`; unsupported codec (`png` in `.mov` test) fails with `UNSUPPORTED_CODEC` and `ffmpeg ... -c:v libx264` re-encode advice; `30` consecutive decode failures terminate with `failed` (`CORRUPT_VIDEO`); missing files fail with `VIDEO_FILE_MISSING`.
5. **Windows Spawn Pipe Death Detection:** On Windows `multiprocessing("spawn")`, killing a child via `TerminateProcess` (`proc.kill()`) does not always immediately unblock a synchronous `conn.recv()`. Polling `conn.poll(0.1)` + checking `not proc.is_alive()` lets the watchdog & crash handler detect dead workers within `<= 0.15s` and either respawn (`LIVE`) or terminate with `child_crashed` (`RECORDED`).
6. **Child Secret Isolation:** RTSP URLs, ONVIF credentials, and decrypted passwords are passed over the spawn `Pipe()` strictly post-launch—never in CLI arguments (`psutil.cmdline()`), child `environ`, parent logs, child `stdout`/`stderr` (`os.devnull`), `processing_sessions`, `audit_logs`, or API JSON.

---

## 60-Second Load Benchmark (`backend/tools/ingest_load_test.py`, `sample_fps=4.0`)

- **Latency definition:** `packet.received_at - packet.read_at` in ms (from worker frame read/decode completion or mobile slot grab to parent `FrameBus.publish` enqueue).
- **Synthetic caveat:** Streams are local MP4 loops, `MediaMTX v1.21.2` TCP RTSP relays (`1920x1080@15fps`, `-c:v copy` from pre-encoded H.264 clip), and an in-memory `_SyntheticMobileGateway` pushing `640x480` `_FakeMobAvFrame` frames at `15fps` into `LatestFrameSlot` (bypassing real `aiortc` DTLS/VP8 decode); NOT physical WAN IP cameras or mobile hardware.

| Scenario (60s @ 4.0 fps) | Streams | Emitted FPS per Source | Total Emitted Frames | Drops | Latency p50 / p95 (ms) | Parent+Child CPU avg / peak | Total RSS avg / peak | Loop Lag p50 / p95 / max (ms) | Leftover PIDs |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Mixed 1 (`BENCH-RTSP-1`) | 1 | `4.00` | `233` | `0` | `41.95 / 79.98` | `34.2% / 56.9%` | `238.0 / 245.4 MB` | `8.81 / 14.65 / 52.32` | `0` |
| Mixed 2 (`RTSP-1`, `REC-2`) | 2 | `4.00`, `4.00` | `232`, `240` | `0`, `0` | `38.05 / 73.26`, `7.45 / 12.23` | `85.7% / 118.5%` | `418.1 / 431.5 MB` | `7.85 / 15.06 / 44.07` | `0` |
| Mixed 4 (`RTSP-1`, `REC-2`, `MOB-LIVE`, `MOB-REC`) | 4 | `4.00`, `4.00`, `3.97`, `4.00` | `231`, `240`, `241`, `240` | `0` | `36.65 / 73.66`, `6.80 / 11.83`, `19.61 / 52.32`, `7.35 / 11.84` | `138.0% / 177.6%` | `601.5 / 622.3 MB` | `5.91 / 16.10 / 33.95` | `0` |
| Worst-case RTSP (`4 x 1080p@15fps` via MediaMTX) | 4 | `4.01` x4 | `228, 228, 229, 229` | `0` | `44.86–50.51 / 77.73–83.84` | `141.8% / 250.9%` | `745.0 / 790.8 MB` | `10.10 / 14.79 / 26.76` | `0` |

---

## Deviations & Known Limitations

### Complete Deviations from Phase 5 Baseline Specification
1. **`DEFAULT_SAMPLE_FPS = 2.0` (`backend/app/config.py:73`):** Default sample rate is `2.0` rather than `4.0` to keep default CPU headroom lower across 4 concurrent streams; operators/benchmarks can override up to `4.0` per camera (`PATCH /processing-settings`) or `--fps 4.0`.
2. **Error code `PROCESSING_LIMIT_REACHED` (`processing_service.py`, `stream_manager.py`):** Uses `PROCESSING_LIMIT_REACHED` rather than `PROCESSING_LIMIT`.
3. **Session state `failed` (`ProcessingSession.status` / `IngestStatusEvent.status`):** Uses `"failed"` for terminal errors (with `"error"` event name on IPC/WS and `error_message` populated) instead of storing `"error"` as a session state.
4. **In-process `MOBILE` + `LIVE` execution (`MobileSlotSampler`):** Runs inside the parent FastAPI process (`worker_pid=None`) rather than spawning a child process, since `aiortc` already decodes frames in-process.
5. **Recorded `playback_speed` extension:** Adds optional `playback_speed` (`"as_fast_as_possible"` / `0.0` default, or `1.0`, `2.0`, `4.0`) beyond baseline recorded API/UI while keeping credit-based `block` backpressure intact.
6. **`Camera.status` typing (`models/camera.py`, `schemas/camera.py`):** No DB `CHECK` constraint or strict Pydantic `Literal`; `MOBILE + LIVE` retains Phase 3 `"connecting"`/`"reconnecting"` while `CCTV + LIVE` maps RTSP `reconnecting` -> `Camera.status = "offline"` (`"Reconnecting"`).
7. **Synthetic benchmark harness (`backend/tools/ingest_load_test.py`):** Includes both mixed `1/2/4` streams and `--worst-case-rtsp` (`4 x 1080p@15fps`), with `MOBILE+LIVE` using `_SyntheticMobileGateway`.

### Known Limitations
- **External `phone_hevc.mov` absent:** Real device HEVC fixture `backend/tests/fixtures/video/phone_hevc.mov` is not present in the workspace, so the real-file HEVC test skips while the synthesized `libx265` `.mov` test validates HEVC decoding.
- **Mobile load path bypasses DTLS/VP8:** `ingest_load_test.py` tests `MOBILE+LIVE` via `_SyntheticMobileGateway`; real `aiortc` DTLS/VP8 -> `StreamManager` integration is covered separately by `test_real_aiortc_publisher_feeds_processing_stop_waiting_and_resume_same_session`.
- **Zero/missing FPS fallback:** Recorded videos reporting `CAP_PROP_FPS <= 0` fall back to `15.0` fps spacing when `CAP_PROP_POS_MSEC` is unavailable or non-advancing.
- **Storage path vs `.gitignore`:** Default `Settings.storage_videos_dir` resolves to `<repo>/storage/videos`; `.gitignore` matches `backend/storage/` (directory slash rule).
