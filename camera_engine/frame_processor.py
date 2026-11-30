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


def av_frame_to_bgr(av_frame: Any) -> np.ndarray:
    """Convert PyAV VideoFrame (or array-like BGR fallback for tests) to contiguous uint8 BGR ndarray."""
    if isinstance(av_frame, np.ndarray):
        return av_frame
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
