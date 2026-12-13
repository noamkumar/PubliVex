from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

CASE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{1,63}$")
CASE_TYPES = Literal["missing_child", "criminal", "other"]


class EngineHealthOut(BaseModel):
    state: str
    model_name: str | None = None
    model_version: str | None = None
    dimension: int | None = None
    detector: str | None = None
    detector_version: str | None = None
    device: str | None = None
    providers_in_use: list[str] = Field(default_factory=list)
    preload: bool = False
    ocr_available: bool = False
    ocr_engine: str | None = None
    last_error: str | None = None
    license_note_url: str = "/docs/face-model-license.md"


class FaceAnalysisResponse(BaseModel):
    engine: dict[str, Any]
    image: dict[str, int]
    faces_found: int
    primary_face: dict[str, Any] | None = None
    checks: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[dict[str, Any]] = Field(default_factory=list)
    hard_failures: list[dict[str, Any]] = Field(default_factory=list)
    can_enroll: bool
    quality_summary: dict[str, Any] | None = None
    aligned_preview: str | None = None
    embedding: dict[str, Any]
    timings_ms: dict[str, float]


class PersonCreateRequest(BaseModel):
    case_ref: str = Field(min_length=2, max_length=64)
    display_name: str = Field(min_length=2, max_length=100)
    case_type: CASE_TYPES
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("case_ref")
    @classmethod
    def validate_case_ref(cls, v: str) -> str:
        cleaned = v.strip()
        if not CASE_REF_RE.match(cleaned):
            raise ValueError(
                "Case reference ID must be 2-64 characters starting with alphanumeric and containing only A-Z, a-z, 0-9, ., _, /, -."
            )
        return cleaned

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 2 or len(cleaned) > 100:
            raise ValueError("Display name must be between 2 and 100 characters.")
        return cleaned

    @field_validator("notes")
    @classmethod
    def validate_notes(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class PersonUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    case_ref: str | None = None
    display_name: str | None = Field(default=None, min_length=2, max_length=100)
    case_type: CASE_TYPES | None = None
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if len(cleaned) < 2 or len(cleaned) > 100:
            raise ValueError("Display name must be between 2 and 100 characters.")
        return cleaned

    @field_validator("notes")
    @classmethod
    def validate_notes(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return v.strip()


class PersonDeactivateRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 3:
            raise ValueError("Deactivation reason must be at least 3 characters.")
        return cleaned


class PersonModelSummaryOut(BaseModel):
    name: str
    version: str
    dimension: int


class PersonEmbeddingOut(BaseModel):
    id: int
    person_id: int
    model_name: str
    model_version: str
    dimension: int
    detector_name: str
    detector_version: str
    det_score: float
    face_px: float | None = None
    bbox: dict[str, float] | None = None
    checks: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[dict[str, Any]] = Field(default_factory=list)
    quality_tier: str | None = None
    recommended_role: str | None = None
    is_primary_reference: bool = False
    pose_category: str | None = None
    pose_label: str | None = None
    yaw_ratio: float | None = None
    sharpness_laplacian: float | None = None
    has_image: bool = False
    is_active: bool = True
    created_at: str


class PersonListItemOut(BaseModel):
    id: int
    case_ref: str
    display_name: str
    case_type: str
    status: str
    enrollment_status: str
    created_at: str
    created_by: str
    has_reference_image: bool
    active_photo_count: int = 0
    model: PersonModelSummaryOut | None = None


class PersonListResponse(BaseModel):
    items: list[PersonListItemOut]
    total: int
    page: int
    page_size: int


class PersonDetailOut(BaseModel):
    id: int
    case_ref: str
    display_name: str
    case_type: str
    notes: str | None = None
    status: str
    enrollment_status: str
    created_at: str
    updated_at: str
    created_by: str
    has_reference_image: bool
    active_photo_count: int = 0
    max_reference_photos: int = 5
    embeddings: list[PersonEmbeddingOut] = Field(default_factory=list)
    model: PersonModelSummaryOut | None = None
    detector: dict[str, str] | None = None
    alignment_spec: str | None = None
    embedding_normalization: str | None = None
    similarity_metric: str | None = None
    det_score: float | None = None
    face_px: float | None = None
    bbox: dict[str, float] | None = None
    checks: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[dict[str, Any]] = Field(default_factory=list)
    primary_quality_tier: str | None = None
    authorization_confirmed: bool = False
    warnings_acknowledged: bool = False
    enrolled_by: str | None = None
    enrolled_at: str | None = None
    replace_count: int = 0


class PersonRegisterResponse(BaseModel):
    person: PersonDetailOut
    analysis: FaceAnalysisResponse


class PersonDeletePreviewOut(BaseModel):
    person_id: int
    case_ref: str
    display_name: str
    embeddings_count: int
    media_count: int
    detections_count: int
    samples_count: int = 0
    reviews_count: int
    track_links_count: int
    can_delete_all: bool = True
    can_remove_recognition: bool = True


class PersonDeleteResponse(BaseModel):
    person_id: int
    mode: Literal["all", "recognition_only"]
    person_deleted: bool
    erasure_ref: str | None = None
    embeddings_deleted: int = 0
    media_purged: int = 0
    detections_deleted: int = 0
    samples_deleted: int = 0
    enrollment_status: str | None = None
    audit_action: str
