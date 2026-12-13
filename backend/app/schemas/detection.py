from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class MatchingSettingsOut(BaseModel):
    match_threshold: float
    ambiguity_margin: float
    uncertain_margin: float
    probe_min_det_score: float
    probe_min_face_px: int
    dedup_window_seconds: float
    match_profile: str = "cctv_relaxed"
    det_size: int = 960
    max_frame_side: int = 1920
    available_profiles: dict[str, dict[str, Any]] = Field(default_factory=dict)
    profile_warning: str = "PROVISIONAL: presets adjust detector resolution, confidence, and face size while keeping identity match threshold at 0.55."
    review_policy: Literal["off", "required", "optional", "uncertain_only"] = "off"
    settings_version: int = 1
    updated_by: str | None = None
    updated_at: str | None = None
    warning: str = "PROVISIONAL / UNCALIBRATED. Similarity scores are not probabilities."


class MatchingSettingsUpdate(BaseModel):
    match_profile: str | None = None
    match_threshold: float | None = Field(default=None, ge=0.20, le=0.95)
    ambiguity_margin: float | None = Field(default=None, ge=0.0, le=0.30)
    uncertain_margin: float | None = Field(default=None, ge=0.0, le=0.30)
    probe_min_det_score: float | None = Field(default=None, ge=0.30, le=0.95)
    probe_min_face_px: int | None = Field(default=None, ge=20, le=300)
    det_size: int | None = Field(default=None, ge=320, le=1280)
    max_frame_side: int | None = Field(default=None, ge=640, le=1920)
    dedup_window_seconds: float | None = Field(default=None, ge=0.0, le=600.0)
    review_policy: Literal["off", "required", "optional", "uncertain_only"] | None = None


class ReviewPolicyOut(BaseModel):
    review_policy: Literal["off", "required", "optional", "uncertain_only"]
    deployment_mode: Literal["demo", "operational"]
    locked: bool = False


class ReviewPolicyUpdate(BaseModel):
    review_policy: Literal["off", "required", "optional", "uncertain_only"]


class LiveOverlaySettingsOut(BaseModel):
    show_names: bool
    uncertain_shows_name: bool = True
    show_score: bool
    show_no_match_label: bool
    show_landmarks: bool
    overlay_style: Literal["reference", "green"] = "reference"
    name_bar_size: Literal["compact", "standard", "large"] = "standard"
    show_unregistered_boxes: bool = False
    show_case_type_tag: bool = False
    snapshot_draw_box: bool = False
    deployment_mode: Literal["demo", "operational"] = "demo"
    updated_by: str | None = None
    updated_at: str | None = None
    warning: str = "Displaying person names on a shared screen exposes personal data; ensure authorized viewers only."


class LiveOverlaySettingsUpdate(BaseModel):
    show_names: bool | None = None
    uncertain_shows_name: bool | None = None
    show_score: bool | None = None
    show_no_match_label: bool | None = None
    show_landmarks: bool | None = None
    overlay_style: Literal["reference", "green"] | None = None
    name_bar_size: Literal["compact", "standard", "large"] | None = None
    show_unregistered_boxes: bool | None = None
    show_case_type_tag: bool | None = None
    snapshot_draw_box: bool | None = None


class MatchingCalibrationOut(BaseModel):
    calibrated: bool = False
    recorded_at: str | None = None
    genuine_comparisons: int = 0
    impostor_comparisons: int = 0
    zero_fa_threshold: float | None = None
    eer_threshold: float | None = None
    far_95_upper_bound: float | None = None
    note: str = "PROVISIONAL / UNCALIBRATED; small samples are not statistically meaningful and scores are not probabilities."


class MatchingSettingsResponse(BaseModel):
    settings: MatchingSettingsOut
    calibration: MatchingCalibrationOut


class DetectionReviewOut(BaseModel):
    id: int
    reviewer_id: int
    reviewer_username: str
    decision: str
    reason: str
    previous_status: str
    created_at: str


class ScoreContextOut(BaseModel):
    calibrated: bool = False
    impostor_comparisons: int | None = None
    impostor_at_or_above: int | None = None
    genuine_comparisons: int | None = None
    genuine_below: int | None = None
    note: str = "not calibrated"


class DetectionVideoMetaOut(BaseModel):
    ref: str | None = None
    media_id: int | None = None
    title: str | None = None
    original_filename: str | None = None
    available: bool = False


class DetectionSourceOut(BaseModel):
    type: str | None = None
    label: str = "Unknown source"
    source_type: str | None = None
    source_mode: str | None = None
    video: DetectionVideoMetaOut | None = None


class DetectionListItemOut(BaseModel):
    id: int
    detection_ref: str = ""
    evidence_state: str = "active"
    person_id: int | None = None
    case_ref_snapshot: str
    person_display_name: str | None = None
    camera_id: int
    location_id: int | None = None
    camera_code_snapshot: str
    camera_name_snapshot: str
    camera_deleted: bool = False
    facility_snapshot: str
    location_path_snapshot: str
    processing_session_id: str
    source_type: str | None = None
    source_mode: str | None = None
    source_label: str = "Unknown source"
    source: DetectionSourceOut | None = None
    event_time: str | None = None
    first_seen_at: str | None = None
    last_seen_at: str | None = None
    video_pts_ms_first: float | None = None
    video_pts_ms_last: float | None = None
    timestamp_source: str
    time_meta_json: dict[str, Any] | None = None
    ingested_at: str
    similarity_score: float
    threshold_used: float
    second_best_score: float | None = None
    ambiguous: bool = False
    uncertain: bool = False
    model_name: str
    model_version: str
    detector_version: str
    alignment_spec: str
    face_px: float
    det_score: float
    bbox_json: dict[str, Any]
    sighting_count: int
    evidence_replacements: int
    track_conflict: bool = False
    local_track_id: int | None = None
    local_track_session_id: str | None = None
    track_summary: dict[str, Any] | None = None
    review_status: str
    reviewed_by: int | None = None
    reviewed_by_username: str | None = None
    reviewed_at: str | None = None
    review_reason: str | None = None
    has_evidence: bool = False
    has_reference_image: bool = False
    created_at: str
    updated_at: str


class StoredRecordOut(BaseModel):
    detection_ref: str
    person_ref: str
    timestamp_utc: str | None = None
    timestamp_source: str
    similarity_score: float
    threshold_used: float
    review_status: str
    evidence_state: str
    storage_backend: str = "local"
    track_scope_note: str = "Within-camera session track only; never a person identity."
    review_history_count: int = 0


class DetectionDetailOut(DetectionListItemOut):
    reviews: list[DetectionReviewOut] = Field(default_factory=list)
    score_context: ScoreContextOut
    stored_record: StoredRecordOut | None = None


class DetectionListResponse(BaseModel):
    items: list[DetectionListItemOut]
    total: int
    page: int
    page_size: int


class DetectionReviewRequest(BaseModel):
    decision: Literal["verified", "rejected"]
    reason: str = Field(..., min_length=3, max_length=500)
    expected_review_status: Literal["pending", "verified", "rejected"] | None = None

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if len(cleaned) < 3:
            raise ValueError("Review reason must be at least 3 characters.")
        return cleaned


class ReviewStatsBandOut(BaseModel):
    band_start: float
    band_end: float
    label: str
    pending: int = 0
    verified: int = 0
    rejected: int = 0


class ReviewStatsResponse(BaseModel):
    bands: list[ReviewStatsBandOut]
    total_reviewed: int
    since: str | None = None
    note: str = "Small numbers are not statistically meaningful. Similarity scores are not probabilities."
