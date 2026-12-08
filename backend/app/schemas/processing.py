from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class ProcessingSummaryOut(BaseModel):
    state: str = "idle"
    session_id: str | None = None
    session_mode: str | None = None
    worker_pid: int | None = None
    sample_fps: float | None = None
    max_frame_side: int | None = None
    playback_speed: float | None = None
    frames_decoded: int = 0
    frames_sampled: int = 0
    frames_dropped: int = 0
    timestamp_anomalies: int = 0
    reconnect_count: int = 0
    actual_fps: float = 0.0
    latency_p50_ms: float | None = None
    latency_p95_ms: float | None = None
    last_video_pts_ms: float | None = None
    last_frame_at: str | None = None
    width: int | None = None
    height: int | None = None
    error_message: str | None = None
    analysis: dict[str, Any] | None = None


class CameraProcessingSettingsUpdate(BaseModel):
    sample_fps: float | None = Field(default=None, ge=0.2, le=15.0)
    max_frame_side: int | None = Field(default=None, ge=240, le=1920)


class ProcessingStartRequest(BaseModel):
    sample_fps: float | None = Field(default=None, ge=0.2, le=15.0)
    max_frame_side: int | None = Field(default=None, ge=240, le=1920)
    playback_speed: float | Literal["as_fast_as_possible"] | None = None
    recording_started_at: str | None = Field(default=None, max_length=64)
    recording_time_unknown: bool = False
    analysis_enabled: bool | None = None
    session_mode: Literal["batch", "live_paced"] | None = None
    match_profile: Literal["strict", "balanced", "cctv_relaxed"] | None = None
    upload_media_id: int | None = None
    ocr_enabled: bool = False
    ocr_roi_json: dict[str, Any] | None = None
    ocr_date_format: Literal["auto", "MDY", "DMY", "YMD"] = "auto"
    ocr_timezone: str | None = Field(default=None, max_length=64)
    ocr_verdict: str | None = Field(default=None, max_length=40)
    ocr_fit_json: dict[str, Any] | None = None

    @field_validator("recording_started_at")
    @classmethod
    def validate_recording_started_at(cls, v: str | None) -> str | None:
        if v is None or str(v).strip() == "":
            return None
        raw = str(v).strip()
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("Enter a valid ISO-8601 datetime with timezone (e.g. 2026-11-30T10:00:00Z).") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("recording_started_at must include an explicit timezone or 'Z' UTC suffix.")
        utc_dt = parsed.astimezone(timezone.utc)
        if utc_dt < datetime(1990, 1, 1, tzinfo=timezone.utc):
            raise ValueError("recording_started_at cannot be earlier than 1990-01-01T00:00:00Z.")
        return utc_dt.isoformat().replace("+00:00", "Z")

    @field_validator("playback_speed")
    @classmethod
    def validate_playback_speed(
        cls, v: float | Literal["as_fast_as_possible"] | None
    ) -> float | Literal["as_fast_as_possible"] | None:
        if v is None or v == "as_fast_as_possible":
            return v
        val = float(v)
        if val == 0.0:
            return 0.0
        if not (0.25 <= val <= 16.0):
            raise ValueError("playback_speed must be 'as_fast_as_possible' (or 0) or between 0.25 and 16.0.")
        return val


class ProcessingSessionOut(BaseModel):
    id: str
    camera_id: int
    camera_code: str | None = None
    camera_name: str | None = None
    source_type: str
    source_mode: str
    session_mode: str = "batch"
    status: str
    sample_fps: float
    max_frame_side: int
    playback_speed: float | None = None
    recording_started_at: str | None = None
    recording_time_unknown: bool = False
    upload_media_id: int | None = None
    match_profile: str | None = None
    ocr_enabled: bool = False
    ocr_verdict: str | None = None
    ocr_roi_json: dict[str, Any] | None = None
    ocr_date_format: str | None = None
    ocr_timezone: str | None = None
    frames_decoded: int = 0
    frames_sampled: int = 0
    frames_dropped: int = 0
    timestamp_anomalies: int = 0
    reconnect_count: int = 0
    started_at: str
    ended_at: str | None = None
    end_reason: str | None = None
    error_message: str | None = None
    started_by: int
    started_by_username: str | None = None
    analysis_enabled: bool = False
    analysis_state: str = "off"
    analysis: dict[str, Any] | None = None
    live_stats: ProcessingSummaryOut | None = None


class ProcessingStopResponse(BaseModel):
    camera_id: int
    session_id: str | None = None
    stopped: bool
    status: str
    message: str
    session: ProcessingSessionOut | None = None
