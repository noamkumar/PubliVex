from __future__ import annotations

from datetime import datetime, timezone
import json
import subprocess
import time
from pathlib import Path

from camera_engine.common import ProbeResult, find_executable, parse_fps, sanitize_error_text


def _parse_iso_creation_time(raw_value: object) -> str | None:
    if not isinstance(raw_value, str):
        return None
    raw = raw_value.strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    if dt < datetime(1990, 1, 1, tzinfo=timezone.utc):
        return None
    return dt.isoformat().replace("+00:00", "Z")


def validate_recorded_video(file_path: str | Path, timeout_seconds: int = 10) -> ProbeResult:
    """Validate that a local recorded video file exists, is readable, and has a decodable video stream with duration > 0."""
    start = time.monotonic()
    path = Path(file_path)
    if not path.is_file():
        return ProbeResult(
            status="error",
            message="Recorded video file not found on disk",
            latency_ms=int((time.monotonic() - start) * 1000),
            details=None,
        )

    ffprobe_bin = find_executable("ffprobe")
    if not ffprobe_bin:
        return ProbeResult(
            status="error",
            message="ffprobe not found - install FFmpeg",
            latency_ms=int((time.monotonic() - start) * 1000),
            details=None,
        )

    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=codec_name,width,height,r_frame_rate,avg_frame_rate,duration:stream_tags=creation_time:format=duration:format_tags=creation_time",
        "-of",
        "json",
        str(path),
    ]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=int(timeout_seconds) + 3,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return ProbeResult(
            status="error",
            message="Video validation timed out",
            latency_ms=int((time.monotonic() - start) * 1000),
            details=None,
        )
    except OSError as exc:
        return ProbeResult(
            status="error",
            message=sanitize_error_text(str(exc)) or "Failed to launch ffprobe",
            latency_ms=int((time.monotonic() - start) * 1000),
            details=None,
        )

    elapsed_ms = int((time.monotonic() - start) * 1000)
    if proc.returncode != 0:
        msg = sanitize_error_text(proc.stderr) or "Corrupt or unsupported video file"
        return ProbeResult(status="error", message=msg, latency_ms=elapsed_ms, details=None)

    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return ProbeResult(status="error", message="Invalid ffprobe metadata output", latency_ms=elapsed_ms, details=None)

    streams = payload.get("streams") or []
    if not streams:
        return ProbeResult(
            status="error",
            message="No decodable video stream found in file",
            latency_ms=elapsed_ms,
            details=None,
        )

    stream = streams[0]
    codec = stream.get("codec_name")
    width = stream.get("width")
    height = stream.get("height")
    fps = parse_fps(stream.get("avg_frame_rate")) or parse_fps(stream.get("r_frame_rate"))

    raw_dur = stream.get("duration") or (payload.get("format") or {}).get("duration")
    try:
        duration_seconds = float(raw_dur) if raw_dur is not None else 0.0
    except (TypeError, ValueError):
        duration_seconds = 0.0

    if not codec or not width or not height or duration_seconds <= 0:
        return ProbeResult(
            status="error",
            message="Video stream missing valid dimensions or positive duration",
            latency_ms=elapsed_ms,
            details=None,
        )

    fmt_tags = (payload.get("format") or {}).get("tags") or {}
    stream_tags = stream.get("tags") or {}
    suggested_start = _parse_iso_creation_time(fmt_tags.get("creation_time")) or _parse_iso_creation_time(
        stream_tags.get("creation_time")
    )

    return ProbeResult(
        status="online",
        message="Recorded video file verified",
        latency_ms=elapsed_ms,
        details={
            "codec": str(codec),
            "width": int(width),
            "height": int(height),
            "fps": fps,
            "suggested_recording_started_at": suggested_start,
        },
        duration_seconds=round(duration_seconds, 2),
    )
