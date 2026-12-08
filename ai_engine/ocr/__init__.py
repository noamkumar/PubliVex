"""On-screen CCTV clock OCR helpers."""

from ai_engine.ocr.clock_reader import (
    detect_video_time_overlay,
    get_ocr_info,
    is_ocr_available,
    parse_overlay_timestamp,
    read_timestamp_from_bgr,
)

__all__ = [
    "detect_video_time_overlay",
    "get_ocr_info",
    "is_ocr_available",
    "parse_overlay_timestamp",
    "read_timestamp_from_bgr",
]
