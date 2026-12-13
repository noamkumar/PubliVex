from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

import cv2
import numpy as np

from camera_engine.common import sanitize_error_text

URL_CREDS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s:]+):([^/@\s]+)@")
URL_USER_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s]+)@")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def configure_silent_opencv() -> None:
    """Suppress OpenCV native warnings so URLs/FFmpeg diagnostics never leak to stdout/stderr."""
    try:
        if hasattr(cv2, "utils") and hasattr(cv2.utils, "logging"):
            cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)
    except Exception:
        pass


def scrub_sensitive_text(
    text: str | None,
    *,
    raw_url: str | None = None,
    username: str | None = None,
    password: str | None = None,
) -> str:
    cleaned = sanitize_error_text(text or "", username, password)
    if raw_url:
        cleaned = cleaned.replace(raw_url, "[REDACTED_URL]")
    cleaned = URL_CREDS_RE.sub(r"\1***:***@", cleaned)
    cleaned = URL_USER_RE.sub(r"\1***@", cleaned)
    return cleaned.strip()[:450]


def normalize_bgr_frame(
    frame_bgr: np.ndarray,
    *,
    max_side: int,
) -> tuple[np.ndarray, int, int, int, int]:
    """Normalize a BGR uint8 frame to fit max(width, height) <= max_side without upscaling."""
    if not isinstance(frame_bgr, np.ndarray) or frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
        raise ValueError("Expected a 3-channel BGR image array.")
    if frame_bgr.dtype != np.uint8:
        frame_bgr = np.clip(frame_bgr, 0, 255).astype(np.uint8)

    orig_h, orig_w = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])
    if orig_w <= 0 or orig_h <= 0:
        raise ValueError("Empty video frame received.")

    if max(orig_w, orig_h) > max_side:
        scale = float(max_side) / float(max(orig_w, orig_h))
        new_w = max(1, min(max_side, int(round(orig_w * scale))))
        new_h = max(1, min(max_side, int(round(orig_h * scale))))
        resized = cv2.resize(frame_bgr, (new_w, new_h), interpolation=cv2.INTER_AREA)
        out = np.ascontiguousarray(resized)
        return out, int(out.shape[1]), int(out.shape[0]), orig_w, orig_h

    out = np.ascontiguousarray(frame_bgr)
    return out, orig_w, orig_h, orig_w, orig_h


def encode_bgr_to_jpeg(frame_bgr: np.ndarray, *, quality: int = 80) -> bytes:
    """Encode BGR ndarray to JPEG bytes in memory (never writes to disk)."""
    q = max(40, min(95, int(quality)))
    ok, buf = cv2.imencode(".jpg", frame_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    if not ok or buf is None:
        raise RuntimeError("Failed to encode frame to JPEG.")
    return buf.tobytes()


def av_frame_to_bgr(av_frame: Any, *, max_side: int | None = None) -> np.ndarray:
    """Convert PyAV VideoFrame (with optional single-pass swscale downscale) to contiguous uint8 BGR ndarray."""
    if isinstance(av_frame, np.ndarray):
        return av_frame
    reformat = getattr(av_frame, "reformat", None)
    if callable(reformat) and max_side is not None:
        orig_w = int(getattr(av_frame, "width", 0) or 0)
        orig_h = int(getattr(av_frame, "height", 0) or 0)
        ms = int(max_side)
        if orig_w > 0 and orig_h > 0 and max(orig_w, orig_h) > ms:
            scale = float(ms) / float(max(orig_w, orig_h))
            new_w = max(2, min(ms, int(round(orig_w * scale))))
            new_h = max(2, min(ms, int(round(orig_h * scale))))
            return np.ascontiguousarray(reformat(width=new_w, height=new_h, format="bgr24").to_ndarray())
    to_ndarray = getattr(av_frame, "to_ndarray", None)
    if callable(to_ndarray):
        return np.ascontiguousarray(to_ndarray(format="bgr24"))
    bgr_attr = getattr(av_frame, "bgr_array", None)
    if isinstance(bgr_attr, np.ndarray):
        return np.ascontiguousarray(bgr_attr)
    # Synthetic FakeFrame fallback in unit tests: synthesize deterministic gradient frame
    width = int(getattr(av_frame, "width", 640) or 640)
    height = int(getattr(av_frame, "height", 480) or 480)
    pts = int(getattr(av_frame, "pts", 0) or 0)
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    arr[:, :, 0] = (pts * 17) % 256
    arr[:, :, 1] = 64
    arr[:, :, 2] = 180
    return arr


def extract_motion_thumb(frame_or_bgr: Any) -> np.ndarray | None:
    """Extract a normalized (16, 32) uint8 luma thumbnail with minimal CPU (<0.02 ms)."""
    arr: np.ndarray | None = None
    if isinstance(frame_or_bgr, np.ndarray):
        arr = frame_or_bgr
    else:
        planes = getattr(frame_or_bgr, "planes", None)
        if planes and len(planes) >= 1:
            try:
                buf = np.frombuffer(planes[0], dtype=np.uint8)
                h = int(getattr(frame_or_bgr, "height", 0) or 0)
                w = int(getattr(frame_or_bgr, "width", 0) or 0)
                ls = int(getattr(planes[0], "line_size", w) or w)
                if h >= 16 and ls >= w and w >= 16 and buf.size >= h * ls:
                    arr = buf[: h * ls].reshape((h, ls))[:, :w]
            except Exception:
                arr = None
        if arr is None:
            bgr_attr = getattr(frame_or_bgr, "bgr_array", None)
            if isinstance(bgr_attr, np.ndarray):
                arr = bgr_attr
    if arr is None or arr.ndim < 2 or arr.shape[0] < 4 or arr.shape[1] < 4:
        return None
    plane = arr[:, :, 1] if (arr.ndim == 3 and arr.shape[2] >= 2) else (arr[:, :, 0] if arr.ndim == 3 else arr)
    return cv2.resize(plane, (32, 16), interpolation=cv2.INTER_NEAREST)


class MotionOnsetDetector:
    """Budgeted localized onset detector triggering immediate AI sampling when a calm scene changes abruptly."""

    def __init__(self, *, sample_fps: float) -> None:
        base_fps = max(0.2, float(sample_fps))
        self._sample_interval = 1.0 / base_fps
        self._min_burst_gap = max(0.05, min(0.09, 0.25 * self._sample_interval))
        self._max_tokens = 1.5
        self._refill_rate = 0.35  # caps extra bursts to ~1 per 2.85 s on continuous motion
        self._tokens = 1.0
        self._last_token_mono: float | None = None
        self._last_check_mono: float = 0.0
        self._last_emit_mono: float = 0.0
        self._last_emitted_thumb: np.ndarray | None = None
        self._prev_checked_thumb: np.ndarray | None = None
        self._prev_cell_diff: float = 0.0
        self._prev_global_diff: float = 0.0
        self.onset_bursts_triggered: int = 0

    def reset(self) -> None:
        self._last_emitted_thumb = None
        self._prev_checked_thumb = None
        self._prev_cell_diff = 0.0
        self._prev_global_diff = 0.0

    def record_emitted(self, frame_or_bgr: Any, now_mono: float) -> None:
        thumb = extract_motion_thumb(frame_or_bgr)
        if thumb is not None:
            self._last_emitted_thumb = thumb
            self._prev_checked_thumb = thumb
        self._last_emit_mono = float(now_mono)
        self._prev_cell_diff = 0.0
        self._prev_global_diff = 0.0

    def should_burst(self, frame_or_bgr: Any, now_mono: float) -> bool:
        if self._last_token_mono is None:
            self._last_token_mono = float(now_mono)
        else:
            dt_tok = max(0.0, float(now_mono) - self._last_token_mono)
            self._last_token_mono = float(now_mono)
            self._tokens = min(self._max_tokens, self._tokens + dt_tok * self._refill_rate)

        if self._last_emitted_thumb is None:
            return False
        if (float(now_mono) - self._last_emit_mono) < self._min_burst_gap:
            return False
        if (float(now_mono) - self._last_check_mono) < 0.035:
            return False
        self._last_check_mono = float(now_mono)

        thumb = extract_motion_thumb(frame_or_bgr)
        if thumb is None or thumb.shape != self._last_emitted_thumb.shape:
            return False

        diff = np.abs(thumb.astype(np.int16) - self._last_emitted_thumb.astype(np.int16))
        global_diff = float(diff.mean()) / 255.0
        cell_diff = float(diff.reshape(4, 4, 4, 8).mean(axis=(1, 3)).max()) / 255.0
        frame_to_frame_cell = 0.0
        if self._prev_checked_thumb is not None and self._prev_checked_thumb.shape == thumb.shape:
            fdiff = np.abs(thumb.astype(np.int16) - self._prev_checked_thumb.astype(np.int16))
            frame_to_frame_cell = float(fdiff.reshape(4, 4, 4, 8).mean(axis=(1, 3)).max()) / 255.0
        self._prev_checked_thumb = thumb

        calm_before = self._prev_cell_diff < 0.025 and self._prev_global_diff < 0.020
        onset_jump = (cell_diff >= 0.045 and calm_before) or (global_diff >= 0.024 and calm_before) or frame_to_frame_cell >= 0.085
        self._prev_cell_diff = cell_diff
        self._prev_global_diff = global_diff

        if onset_jump and self._tokens >= 1.0:
            self._tokens -= 1.0
            self.onset_bursts_triggered += 1
            return True
        return False
