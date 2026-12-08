from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def _normalize_optional_iso_utc(v: str | None) -> str | None:
    if v is None or str(v).strip() == "":
        return None
    raw = str(v).strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Enter a valid ISO-8601 datetime with timezone (e.g. 2026-11-30T10:00:00Z).") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Timestamp must include an explicit timezone or 'Z' UTC suffix.")
    utc_dt = parsed.astimezone(timezone.utc)
    if utc_dt < datetime(1990, 1, 1, tzinfo=timezone.utc):
        raise ValueError("Timestamp cannot be earlier than 1990-01-01T00:00:00Z.")
    return utc_dt.isoformat().replace("+00:00", "Z")


class VideoSessionSummaryOut(BaseModel):
    id: str
    camera_id: int
    camera_code: str | None = None
    camera_name: str | None = None
    source_type: str
    source_mode: str
    session_mode: str = "batch"
    status: str
    sample_fps: float
    playback_speed: float | None = None
    recording_started_at: str | None = None
    recording_time_unknown: bool = False
    match_profile: str | None = None
    ocr_enabled: bool = False
    ocr_verdict: str | None = None
    frames_decoded: int = 0
    frames_sampled: int = 0
    frames_analyzed: int = 0
    candidates_created: int = 0
    sample_count: int = 0
    started_at: str
    ended_at: str | None = None
    analysis_state: str = "off"


class VideoLibraryItemOut(BaseModel):
    id: int
    title: str
    original_filename: str | None = None
    mime_type: str
    size_bytes: int
    checksum: str
    duration_seconds: float | None = None
    is_active: bool
    recording_started_at: str | None = None
    recording_time_unknown: bool = True
    suggested_recording_started_at: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    attached_camera_ids: list[int] = Field(default_factory=list)
    attached_camera_codes: list[str] = Field(default_factory=list)
    active_processing: bool = False
    session_count: int = 0
    latest_session: VideoSessionSummaryOut | None = None
    sessions: list[VideoSessionSummaryOut] = Field(default_factory=list)


class VideoUpdateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    recording_started_at: str | None = Field(default=None, max_length=64)
    recording_time_unknown: bool | None = None

    @field_validator("recording_started_at")
    @classmethod
    def _val_ts(cls, v: str | None) -> str | None:
        return _normalize_optional_iso_utc(v)


class VideoSelectActiveRequest(BaseModel):
    camera_id: int


class VideoProcessRequest(BaseModel):
    camera_id: int | None = None
    sample_fps: float | None = Field(default=None, ge=0.2, le=15.0)
    max_frame_side: int | None = Field(default=None, ge=240, le=1920)
    playback_speed: float | Literal["as_fast_as_possible"] | None = None
    recording_started_at: str | None = Field(default=None, max_length=64)
    recording_time_unknown: bool | None = None
    confirm_reprocess: bool = False
    session_mode: Literal["batch", "live_paced"] = "batch"
    match_profile: Literal["strict", "balanced", "cctv_relaxed"] | None = None
    ocr_enabled: bool = False
    ocr_roi_json: dict[str, Any] | None = None
    ocr_date_format: Literal["auto", "MDY", "DMY", "YMD"] | None = "auto"
    ocr_timezone: str | None = Field(default=None, max_length=64)
    ocr_verdict: str | None = Field(default=None, max_length=40)
    ocr_fit_json: dict[str, Any] | None = None

    @field_validator("recording_started_at")
    @classmethod
    def _val_ts(cls, v: str | None) -> str | None:
        return _normalize_optional_iso_utc(v)


class VideoTimeOverlayDetectRequest(BaseModel):
    roi_norm: dict[str, float] | None = None
    date_format: Literal["auto", "MDY", "DMY", "YMD"] = "auto"
    timezone: str | None = Field(default=None, max_length=64)


class VideoTimeOverlayDetectOut(BaseModel):
    ocr_available: bool
    verdict: str
    detected_roi_norm: dict[str, Any] | None = None
    detected_format: str | None = None
    inferred_timezone: str | None = None
    base_utc: str | None = None
    slope: float | None = None
    max_residual_seconds: float | None = None
    suggested_options: list[dict[str, Any]] = Field(default_factory=list)
    roi_preview_data_url: str | None = None
    samples: list[dict[str, Any]] = Field(default_factory=list)
    elapsed_ms: float | None = None
    reason: str | None = None


class PlaybackTicketOut(BaseModel):
    media_id: int
    ticket: str
    expires_in_seconds: int
    stream_path: str
