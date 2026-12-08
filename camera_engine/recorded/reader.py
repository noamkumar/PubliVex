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
    session_mode: str = "batch",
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
                "code": "VIDEO_FILE_MISSING",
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
        probe = validate_recorded_video(path_obj, timeout_seconds=5)
        codec = (probe.details or {}).get("codec") if probe.details else None
        if probe.status == "online" and codec:
            emit(
                {
                    "event": "error",
                    "camera_id": camera_id,
                    "session_id": session_id,
                    "code": "UNSUPPORTED_CODEC",
                    "message": (
                        f"Unsupported video codec '{codec}'. Re-encode to H.264 MP4 "
                        "(e.g. ffmpeg -i input -c:v libx264 -pix_fmt yuv420p output.mp4)."
                    ),
                }
            )
        else:
            emit(
                {
                    "event": "error",
                    "camera_id": camera_id,
                    "session_id": session_id,
                    "code": "CORRUPT_VIDEO",
                    "message": "Corrupt or unreadable video file; upload a valid MP4/MOV/AVI/MKV clip.",
                }
            )
        return

    try:
        try:
            cap.set(cv2.CAP_PROP_ORIENTATION_AUTO, 1)
        except Exception:
            pass

        probe_cache: Any = None
        cap_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if not math.isfinite(cap_fps) or cap_fps <= 0.1 or cap_fps > 240.0:
            probe_cache = validate_recorded_video(path_obj, timeout_seconds=5)
            probe_fps = (probe_cache.details or {}).get("fps") if probe_cache.details else None
            cap_fps = float(probe_fps) if probe_fps and 0.1 < float(probe_fps) <= 240.0 else 30.0

        cap_frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        nominal_step_ms = 1000.0 / cap_fps
        sample_interval_ms = 1000.0 / float(sample_fps)

        frames_decoded = 0
        frames_sampled = 0
        timestamp_anomalies = 0
        consec_decode_errors = 0
        max_consec_decode_errors = 30
        prev_pts_ms: float | None = None
        last_pts_ms = 0.0
        next_sample_ms = 0.0
        credits = max(1, int(initial_credits))
        stop_requested = False
        corrupt_abort = False
        truncated_warning = False

        base_utc = parsed_rec_start if (not recording_time_unknown and parsed_rec_start is not None) else parsed_sess_start
        timestamp_known = (not recording_time_unknown) and (parsed_rec_start is not None)
        wall_start = time.monotonic()
        last_hb_mono = wall_start

        emit(
            {
                "event": "status",
                "camera_id": camera_id,
                "session_id": session_id,
                "status": "running",
                "message": "Recorded video ingestion started",
            }
        )

        def _maybe_heartbeat() -> None:
            nonlocal last_hb_mono
            now_m = time.monotonic()
            if (now_m - last_hb_mono) >= 1.0:
                last_hb_mono = now_m
                emit({"event": "heartbeat", "camera_id": camera_id, "session_id": session_id})

        def _drain_control(wait_seconds: float = 0.0) -> None:
            nonlocal credits, stop_requested
            for cmd_msg in poll_control(wait_seconds):
                cmd = cmd_msg.get("cmd")
                if cmd == "stop":
                    stop_requested = True
                elif cmd == "credit":
                    credits += max(0, int(cmd_msg.get("n", 1)))
            _maybe_heartbeat()

        while not stop_requested:
            _drain_control(0.0)
            if stop_requested:
                break

            pos_before = float(cap.get(cv2.CAP_PROP_POS_FRAMES) or 0.0)
            try:
                ok, frame = cap.read()
                read_exc = False
            except Exception:
                ok, frame = False, None
                read_exc = True

            if not ok or frame is None or getattr(frame, "size", 1) == 0:
                pos_after = float(cap.get(cv2.CAP_PROP_POS_FRAMES) or 0.0)
                explicit_corrupt = read_exc or (ok and (frame is None or getattr(frame, "size", 1) == 0))
                pos_advanced = pos_after > pos_before

                # Real EOF on container when read() returns False without advancing and not an explicit corrupt frame
                if not explicit_corrupt and not pos_advanced and consec_decode_errors >= 1:
                    if frames_decoded == 0:
                        corrupt_abort = True
                    elif cap_frame_count > 5 and frames_decoded < int(cap_frame_count * 0.85):
                        truncated_warning = True
                    else:
                        if probe_cache is None and path_obj.is_file() and path_obj.stat().st_size > 128:
                            probe_cache = validate_recorded_video(path_obj, timeout_seconds=5)
                        expected_dur_ms = (
                            float(probe_cache.duration_seconds) * 1000.0
                            if probe_cache is not None and probe_cache.duration_seconds
                            else 0.0
                        )
                        if expected_dur_ms > 1500.0 and last_pts_ms < (expected_dur_ms * 0.85):
                            truncated_warning = True
                    break

                consec_decode_errors += 1
                if consec_decode_errors >= max_consec_decode_errors:
                    corrupt_abort = True
                    break
                continue

            consec_decode_errors = 0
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
            last_pts_ms = pts_ms

            if pts_ms + 1e-6 < next_sample_ms:
                continue

            eff_mode = "live_paced" if str(session_mode or "batch").strip().lower() == "live_paced" else "batch"
            eff_speed = 1.0 if eff_mode == "live_paced" else float(playback_speed)

            if eff_mode == "live_paced":
                _drain_control(0.0)
            else:
                # Sample hit: wait for credit ack if backpressure budget exhausted
                while credits <= 0 and not stop_requested:
                    _drain_control(0.05)
            if stop_requested:
                break

            # Wall-clock pacing at eff_speed (>0); 0 means as fast as possible
            if eff_speed > 0.0:
                target_wall = wall_start + (pts_ms / 1000.0) / float(eff_speed)
                while not stop_requested:
                    remaining = target_wall - time.monotonic()
                    if remaining <= 0.0:
                        break
                    _drain_control(min(0.05, remaining))
                if stop_requested:
                    break

            norm_bgr, w, h, orig_w, orig_h = normalize_bgr_frame(frame, max_side=max_frame_side)
            frames_sampled += 1
            if eff_mode == "batch":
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
                    "session_mode": eff_mode,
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
        elif corrupt_abort:
            if probe_cache is None:
                probe_cache = validate_recorded_video(path_obj, timeout_seconds=5)
            codec = (probe_cache.details or {}).get("codec") if probe_cache and probe_cache.details else None
            if frames_decoded == 0 and probe_cache is not None and probe_cache.status == "online" and codec:
                emit(
                    {
                        "event": "error",
                        "camera_id": camera_id,
                        "session_id": session_id,
                        "code": "UNSUPPORTED_CODEC",
                        "frames_decoded": frames_decoded,
                        "frames_sampled": frames_sampled,
                        "timestamp_anomalies": timestamp_anomalies,
                        "message": (
                            f"Codec '{codec}' produced 0 decoded frames; re-encode to H.264 MP4 "
                            "(e.g. ffmpeg -i input -c:v libx264 -pix_fmt yuv420p output.mp4)."
                        ),
                    }
                )
            else:
                emit(
                    {
                        "event": "error",
                        "camera_id": camera_id,
                        "session_id": session_id,
                        "code": "CORRUPT_VIDEO",
                        "frames_decoded": frames_decoded,
                        "frames_sampled": frames_sampled,
                        "timestamp_anomalies": timestamp_anomalies,
                        "message": "Recorded video failed decoding (corrupt stream or 30 consecutive decode errors).",
                    }
                )
        elif truncated_warning:
            emit(
                {
                    "event": "completed_with_errors",
                    "camera_id": camera_id,
                    "session_id": session_id,
                    "warning": "TRUNCATED_OR_CORRUPT",
                    "reason": "TRUNCATED_OR_CORRUPT",
                    "frames_decoded": frames_decoded,
                    "frames_sampled": frames_sampled,
                    "timestamp_anomalies": timestamp_anomalies,
                    "message": "Video stream ended early before declared container duration (TRUNCATED_OR_CORRUPT).",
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
