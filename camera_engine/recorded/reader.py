from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import time
from typing import Any, Callable

import cv2

from camera_engine.frame_processor import (
    configure_silent_opencv,
    normalize_bgr_frame,
    scrub_sensitive_text,
    utc_now,
)
from camera_engine.recorded.validate import validate_recorded_video


def _parse_utc_datetime(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("recording_started_at must include timezone.")
        return value.astimezone(timezone.utc)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("recording_started_at must include timezone.")
    return parsed.astimezone(timezone.utc)


def run_recorded_ingestion(
    *,
    file_path: str | Path,
    camera_id: int,
    camera_code: str,
    source_type: str,
    source_mode: str,
    session_id: str,
    sample_fps: float,
    max_frame_side: int,
    playback_speed: float = 0.0,
    recording_started_at: str | datetime | None = None,
    recording_time_unknown: bool = False,
    session_started_at: str | datetime | None = None,
    initial_credits: int = 8,
    poll_control: Callable[[float], list[dict[str, Any]]],
    emit: Callable[[dict[str, Any]], None],
) -> None:
    """Decode a recorded video file in video time, emitting sampled BGR frames with credit backpressure."""
    configure_silent_opencv()

    path_obj = Path(file_path)
    if not path_obj.is_file():
        emit(
            {
                "event": "error",
                "camera_id": camera_id,
                "session_id": session_id,
                "code": "MEDIA_FILE_MISSING",
                "message": "Recorded video file could not be found on disk.",
            }
        )
        return

    try:
        parsed_rec_start = _parse_utc_datetime(recording_started_at)
        parsed_sess_start = _parse_utc_datetime(session_started_at) or utc_now()
    except ValueError as exc:
        emit(
            {
                "event": "error",
                "camera_id": camera_id,
                "session_id": session_id,
                "code": "INVALID_TIMESTAMP",
                "message": str(exc),
            }
        )
        return

    cap = cv2.VideoCapture()
    if not cap.open(str(path_obj), cv2.CAP_FFMPEG):
        emit(
            {
                "event": "error",
                "camera_id": camera_id,
                "session_id": session_id,
                "code": "VIDEO_OPEN_FAILED",
                "message": "Unable to open recorded video stream.",
            }
        )
        return

    try:
        try:
            cap.set(cv2.CAP_PROP_ORIENTATION_AUTO, 1)
        except Exception:
            pass

        cap_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if not math.isfinite(cap_fps) or cap_fps <= 0.1 or cap_fps > 240.0:
            probe = validate_recorded_video(path_obj, timeout_seconds=5)
            probe_fps = (probe.details or {}).get("fps") if probe.details else None
            cap_fps = float(probe_fps) if probe_fps and 0.1 < float(probe_fps) <= 240.0 else 30.0

        nominal_step_ms = 1000.0 / cap_fps
        sample_interval_ms = 1000.0 / float(sample_fps)

        frames_decoded = 0
        frames_sampled = 0
        timestamp_anomalies = 0
        prev_pts_ms: float | None = None
        next_sample_ms = 0.0
        credits = max(1, int(initial_credits))
        stop_requested = False

        base_utc = parsed_rec_start if (not recording_time_unknown and parsed_rec_start is not None) else parsed_sess_start
        timestamp_known = (not recording_time_unknown) and (parsed_rec_start is not None)
        wall_start = time.monotonic()

        emit(
            {
                "event": "status",
                "camera_id": camera_id,
                "session_id": session_id,
                "status": "running",
                "message": "Recorded video ingestion started",
            }
        )

        def _drain_control(wait_seconds: float = 0.0) -> None:
            nonlocal credits, stop_requested
            for cmd_msg in poll_control(wait_seconds):
                cmd = cmd_msg.get("cmd")
                if cmd == "stop":
                    stop_requested = True
                elif cmd == "credit":
                    credits += max(0, int(cmd_msg.get("n", 1)))

        while not stop_requested:
            _drain_control(0.0)
            if stop_requested:
                break

            ok, frame = cap.read()
            if not ok or frame is None:
                break

            frame_index = frames_decoded
            frames_decoded += 1

            raw_pos = float(cap.get(cv2.CAP_PROP_POS_MSEC))
            est_ms = float(frame_index) * nominal_step_ms
            if math.isfinite(raw_pos) and (raw_pos > 0.0 or (frame_index == 0 and raw_pos >= 0.0)):
                pts_ms = raw_pos
            else:
                pts_ms = est_ms

            if prev_pts_ms is not None and pts_ms <= prev_pts_ms:
                timestamp_anomalies += 1
                pts_ms = prev_pts_ms + nominal_step_ms
            prev_pts_ms = pts_ms

            if pts_ms + 1e-6 < next_sample_ms:
                continue

            # Sample hit: wait for credit ack if backpressure budget exhausted
            while credits <= 0 and not stop_requested:
                _drain_control(0.05)
            if stop_requested:
                break

            # Wall-clock pacing at playback_speed (>0); 0 means as fast as possible
            if playback_speed > 0.0:
                target_wall = wall_start + (pts_ms / 1000.0) / float(playback_speed)
                while not stop_requested:
                    remaining = target_wall - time.monotonic()
                    if remaining <= 0.0:
                        break
                    _drain_control(min(0.05, remaining))
                if stop_requested:
                    break

            norm_bgr, w, h, orig_w, orig_h = normalize_bgr_frame(frame, max_side=max_frame_side)
            frames_sampled += 1
            credits -= 1
            captured_at = base_utc + timedelta(milliseconds=pts_ms)
            read_at_now = utc_now()

            emit(
                {
                    "event": "frame",
                    "camera_id": camera_id,
                    "camera_code": camera_code,
                    "source_type": source_type,
                    "source_mode": source_mode,
                    "session_id": session_id,
                    "seq": frames_sampled,
                    "captured_at_iso": captured_at.isoformat(),
                    "read_at_iso": read_at_now.isoformat(),
                    "timestamp_source": "recording_start" if timestamp_known else "unknown_clock",
                    "video_pts_ms": round(pts_ms, 3),
                    "width": w,
                    "height": h,
                    "original_width": orig_w,
                    "original_height": orig_h,
                    "timestamp_known": timestamp_known,
                    "bgr_bytes": norm_bgr.tobytes(),
                    "shape": norm_bgr.shape,
                    "frames_decoded": frames_decoded,
                    "frames_sampled": frames_sampled,
                    "timestamp_anomalies": timestamp_anomalies,
                }
            )

            next_sample_ms += sample_interval_ms
            while next_sample_ms <= pts_ms + 1e-6:
                next_sample_ms += sample_interval_ms

        if stop_requested:
            emit(
                {
                    "event": "stopped",
                    "camera_id": camera_id,
                    "session_id": session_id,
                    "reason": "user_stopped",
                    "frames_decoded": frames_decoded,
                    "frames_sampled": frames_sampled,
                    "timestamp_anomalies": timestamp_anomalies,
                }
            )
        else:
            emit(
                {
                    "event": "completed",
                    "camera_id": camera_id,
                    "session_id": session_id,
                    "reason": "eof",
                    "frames_decoded": frames_decoded,
                    "frames_sampled": frames_sampled,
                    "timestamp_anomalies": timestamp_anomalies,
                }
            )
    except Exception as exc:
        emit(
            {
                "event": "error",
                "camera_id": camera_id,
                "session_id": session_id,
                "code": "RECORDED_INGEST_ERROR",
                "message": scrub_sensitive_text(str(exc)) or "Recorded video ingestion failed.",
            }
        )
    finally:
        try:
            cap.release()
        except Exception:
            pass
