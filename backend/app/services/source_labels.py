from __future__ import annotations

from typing import Any

from app.errors import AppError
from app.models.camera import MediaObject
from app.storage import InvalidStorageKeyError, MediaStore, MediaStorageError


OFFLINE_VIDEO_SOURCE_LABEL = "Offline video (uploaded file)"

SOURCE_KEY_TO_PAIR: dict[str, tuple[str, str]] = {
    "live_cctv": ("CCTV", "LIVE"),
    "live_mobile": ("MOBILE", "LIVE"),
    "recorded_cctv": ("CCTV", "RECORDED"),
    "recorded_mobile": ("MOBILE", "RECORDED"),
    "offline_video": ("CCTV", "RECORDED"),
}

PAIR_TO_SOURCE_INFO: dict[tuple[str, str], tuple[str, str]] = {
    ("CCTV", "LIVE"): ("live_cctv", "Live CCTV"),
    ("MOBILE", "LIVE"): ("live_mobile", "Live mobile camera"),
    ("CCTV", "RECORDED"): ("recorded_cctv", OFFLINE_VIDEO_SOURCE_LABEL),
    ("MOBILE", "RECORDED"): ("recorded_mobile", OFFLINE_VIDEO_SOURCE_LABEL),
}


def derive_detection_source(source_type: str | None, source_mode: str | None) -> tuple[str | None, str]:
    """Return canonical (key, human_label) for a camera or processing-session source pair."""
    st = (source_type or "").strip().upper()
    sm = (source_mode or "").strip().upper()
    found = PAIR_TO_SOURCE_INFO.get((st, sm))
    if found is not None:
        return found
    return None, "Unknown source"


def normalize_source_filter(source: str | None) -> tuple[str, str] | None:
    """Normalize a source query parameter into (source_type, source_mode), or None for all."""
    if source is None:
        return None
    raw = str(source).strip()
    if not raw or raw.lower() == "all":
        return None
    low = raw.lower()
    if low == "offline_video" or low == "recorded":
        return ("*", "RECORDED")
    if low in SOURCE_KEY_TO_PAIR:
        return SOURCE_KEY_TO_PAIR[low]
    if ":" in raw:
        left, right = raw.split(":", 1)
        pair = (left.strip().upper(), right.strip().upper())
        if pair in PAIR_TO_SOURCE_INFO:
            return pair
    raise AppError(
        422,
        "VALIDATION_ERROR",
        "Invalid source filter.",
        {"source": "Use live_cctv, live_mobile, offline_video, recorded_cctv, recorded_mobile, or all."},
    )


def build_recorded_video_meta(
    media: MediaObject | None,
    *,
    media_store: MediaStore | None = None,
    source_mode: str | None = None,
) -> dict[str, Any] | None:
    """Build non-secret metadata + availability for an uploaded source video, or None for live sources."""
    if (source_mode or "").strip().upper() != "RECORDED":
        return None
    if media is None:
        return {
            "ref": None,
            "media_id": None,
            "title": None,
            "original_filename": None,
            "available": False,
        }
    active_row = bool(media.is_active) and getattr(media, "delete_state", "active") == "active"
    available = active_row
    if active_row and media_store is not None:
        try:
            available = bool(media_store.exists(media.media_type, media.storage_key))
        except (InvalidStorageKeyError, MediaStorageError, OSError):
            available = False
    return {
        "ref": f"VID-{int(media.id):06d}",
        "media_id": int(media.id),
        "title": media.title or media.original_filename or f"Video #{media.id}",
        "original_filename": media.original_filename,
        "available": bool(available),
    }


def build_source_info(
    *,
    source_type: str | None,
    source_mode: str | None,
    upload_media: MediaObject | None = None,
    media_store: MediaStore | None = None,
) -> dict[str, Any]:
    """Build structured source descriptor shared across detections, feed, alerts, timeline, and reports."""
    st = (source_type or "").strip().upper() or None
    sm = (source_mode or "").strip().upper() or None
    key, label = derive_detection_source(st, sm)
    return {
        "type": key,
        "label": label,
        "source_type": st,
        "source_mode": sm,
        "video": build_recorded_video_meta(
            upload_media,
            media_store=media_store,
            source_mode=sm,
        ),
    }


def format_camera_snapshot_label(
    *,
    camera: Any | None,
    code_snapshot: str | None,
    name_snapshot: str | None,
) -> tuple[str, str, bool]:
    """Return (camera_code, camera_name, camera_deleted), tagging archived/removed cameras cleanly."""
    is_deleted = camera is None or getattr(camera, "deleted_at", None) is not None
    orig_code = getattr(camera, "original_code", None) if camera is not None else None
    raw_code = (
        code_snapshot
        or orig_code
        or (getattr(camera, "camera_code", None) if camera is not None and not is_deleted else None)
        or "DELETED"
    )
    raw_name = (
        name_snapshot
        or (getattr(camera, "name", None) if camera is not None else None)
        or "Deleted Camera"
    )
    if is_deleted and "(deleted camera)" not in raw_name:
        raw_name = f"{raw_name} (deleted camera)"
    return str(raw_code), str(raw_name), bool(is_deleted)
