from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.mobile import AssignedOperatorOut, StreamSummaryOut
from app.schemas.processing import ProcessingSummaryOut

CAMERA_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{2,31}$")

SOURCE_TYPES = Literal["CCTV", "MOBILE"]
SOURCE_MODES = Literal["LIVE", "RECORDED"]
PROTOCOLS = Literal["RTSP", "ONVIF", "WEBRTC", "UPLOAD"]


class CameraCreate(BaseModel):
    camera_code: str = Field(min_length=3, max_length=32)
    name: str = Field(min_length=2, max_length=100)
    source_type: SOURCE_TYPES
    source_mode: SOURCE_MODES | None = None
    facility_id: int
    location_id: int
    is_enabled: bool = True
    protocol: PROTOCOLS | None = None
    stream_url: str | None = None
    host: str | None = None
    port: int | None = None
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=256)
    sample_fps: float | None = Field(default=None, ge=0.2, le=15.0)
    max_frame_side: int | None = Field(default=None, ge=240, le=1920)
    clock_offset_seconds: int | None = Field(default=None, ge=-86400, le=86400)
    clock_note: str | None = Field(default=None, max_length=255)

    @field_validator("camera_code")
    @classmethod
    def validate_camera_code(cls, v: str) -> str:
        normalized = v.strip().upper()
        if not CAMERA_CODE_RE.match(normalized):
            raise ValueError(
                "Camera ID must be 3-32 uppercase alphanumeric characters, hyphens, or underscores, starting with a letter or digit."
            )
        return normalized

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 2 or len(cleaned) > 100:
            raise ValueError("Camera name must be between 2 and 100 characters.")
        return cleaned


class CameraUpdate(BaseModel):
    camera_code: str | None = None
    name: str | None = Field(default=None, min_length=2, max_length=100)
    source_type: SOURCE_TYPES | None = None
    source_mode: SOURCE_MODES | None = None
    facility_id: int | None = None
    location_id: int | None = None
    is_enabled: bool | None = None
    protocol: PROTOCOLS | None = None
    stream_url: str | None = None
    clear_stream: bool = False
    host: str | None = None
    port: int | None = None
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=256)
    sample_fps: float | None = Field(default=None, ge=0.2, le=15.0)
    max_frame_side: int | None = Field(default=None, ge=240, le=1920)
    clock_offset_seconds: int | None = Field(default=None, ge=-86400, le=86400)
    clock_note: str | None = Field(default=None, max_length=255)

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if len(cleaned) < 2 or len(cleaned) > 100:
            raise ValueError("Camera name must be between 2 and 100 characters.")
        return cleaned

    @field_validator("clock_note")
    @classmethod
    def normalize_clock_note(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class CameraClockUpdate(BaseModel):
    clock_offset_seconds: int = Field(ge=-86400, le=86400)
    clock_note: str | None = Field(default=None, max_length=255)

    @field_validator("clock_note")
    @classmethod
    def normalize_clock_note(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class FacilityRef(BaseModel):
    id: int
    name: str
    facility_type: str


class LocationRef(BaseModel):
    id: int
    name: str
    type: str
    path: str


class MediaRef(BaseModel):
    original_filename: str
    size_bytes: int
    duration_seconds: float | None = None


class SourceOut(BaseModel):
    protocol: str
    masked_url: str | None = None
    has_credentials: bool = False
    media: MediaRef | None = None
    sample_fps: float | None = None
    max_frame_side: int | None = None


class CameraOut(BaseModel):
    id: int
    camera_id: str
    name: str
    source_type: str
    source_mode: str
    has_live_stream: bool = False
    stream_status_label: str | None = None
    is_enabled: bool
    is_system: bool = False
    status: str
    last_tested_at: str | None = None
    last_test_message: str | None = None
    clock_offset_seconds: int = 0
    clock_note: str | None = None
    created_at: str
    updated_at: str
    facility: FacilityRef
    location: LocationRef
    source: SourceOut
    stream: StreamSummaryOut | None = None
    processing: ProcessingSummaryOut | None = None
    assigned_operators: list[AssignedOperatorOut] | None = None
    is_assigned_to_me: bool = False


class CameraDeletePreviewResponse(BaseModel):
    camera_id: int
    camera_code: str
    name: str
    is_system: bool = False
    detections_count: int
    sessions_count: int
    active_sessions_count: int
    videos_count: int
    tracks_count: int
    alerts_count: int
    samples_count: int


class CameraArchiveDeleteResponse(BaseModel):
    deleted: bool = True
    archived: bool = True
    camera_id: int
    original_code: str
    detections_kept: int
    sessions_stopped: int
    videos_marked: int
    assignments_removed: int
    scope_removed: int


class CameraEraseRequest(BaseModel):
    confirm_camera_code: str = Field(min_length=1, max_length=64)
    reason_category: str = Field(min_length=1, max_length=32)
    reason: str = Field(min_length=1, max_length=500)


class CameraEraseResponse(BaseModel):
    erasure_ref: str
    entity_type: str = "camera"
    erased_camera_id: int
    reason_category: str
    detections_deleted: int
    samples_deleted: int
    reviews_deleted: int
    tracks_deleted: int
    alerts_deleted: int
    sessions_deleted: int
    videos_marked: int
    media_marked: int
    media_files_purged: int
    media_files_failed: int
    db_verified_clean: bool
    raw_bytes_verified_clean: bool
    created_at: str


class ProbeDetails(BaseModel):
    codec: str
    width: int
    height: int
    fps: float | None = None


class CameraTestResponse(BaseModel):
    status: str
    message: str
    latency_ms: int
    details: ProbeDetails | None = None
    tested_at: str
