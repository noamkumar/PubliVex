from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

TIMELINE_DISCLAIMER = (
    "Chronological candidate/confirmed sightings across registered cameras only. "
    "Unobserved intervals are shown as Unknown; only observed camera records are presented."
)


class TimelinePersonSummaryOut(BaseModel):
    person_id: int
    case_ref: str
    display_name: str
    case_type: str
    status: str
    has_reference_image: bool = False
    is_read_only: bool = False
    total_events: int = 0
    verified_count: int = 0
    pending_count: int = 0
    rejected_count: int = 0
    unplaced_count: int = 0
    track_conflict_count: int = 0
    distinct_cameras_confirmed: int = 0
    first_sighting_at: str | None = None
    last_confirmed_at: str | None = None
    last_confirmed_camera_code: str | None = None
    last_confirmed_camera_name: str | None = None
    last_confirmed_location_path: str | None = None


class TimelinePersonListResponse(BaseModel):
    items: list[TimelinePersonSummaryOut]
    total: int


class TimelineDetectionItemOut(BaseModel):
    id: int
    person_id: int | None = None
    case_ref_snapshot: str
    camera_id: int
    camera_code_snapshot: str
    camera_name_snapshot: str
    camera_deleted: bool = False
    facility_snapshot: str
    location_path_snapshot: str
    source_mode: str | None = None
    source_type: str | None = None
    source_label: str = "Unknown source"
    processing_session_id: str
    event_time: str | None = None
    first_seen_at: str | None = None
    last_seen_at: str | None = None
    adjusted_event_time: str | None = None
    adjusted_first_seen_at: str | None = None
    adjusted_last_seen_at: str | None = None
    clock_offset_seconds: int = 0
    clock_note: str | None = None
    clock_adjusted: bool = False
    uncertainty_seconds: float | None = None
    uncertainty_start: str | None = None
    uncertainty_end: str | None = None
    order_uncertain: bool = False
    same_person_overlap: bool = False
    camera_relocated: bool = False
    current_camera_location_path: str | None = None
    video_pts_ms_first: float | None = None
    video_pts_ms_last: float | None = None
    timestamp_source: str
    similarity_score: float
    threshold_used: float
    ambiguous: bool = False
    uncertain: bool = False
    track_conflict: bool = False
    local_track_id: int | None = None
    local_track_scope_note: str | None = None
    sighting_count: int
    evidence_replacements: int = 0
    bbox_json: dict[str, Any] = Field(default_factory=dict)
    review_status: str
    has_evidence: bool = False
    is_first_sighting: bool = False
    is_last_confirmed_sighting: bool = False
    evidence_url: str


class TimelineVisitOut(BaseModel):
    visit_id: str
    entry_type: Literal["visit"] = "visit"
    camera_id: int
    camera_code: str
    camera_name: str
    camera_deleted: bool = False
    facility_name: str
    location_path: str
    source_type: str | None = None
    source_mode: str | None = None
    source_label: str = "Unknown source"
    first_seen_at: str
    last_seen_at: str
    raw_first_seen_at: str
    raw_last_seen_at: str
    duration_seconds: float = 0.0
    clock_offset_seconds: int = 0
    clock_adjusted: bool = False
    uncertainty_seconds: float = 0.0
    uncertainty_start: str
    uncertainty_end: str
    order_uncertain: bool = False
    same_person_overlap: bool = False
    camera_relocated: bool = False
    current_camera_location_path: str | None = None
    sighting_count_sum: int = 0
    best_similarity_score: float = 0.0
    verified_count: int = 0
    pending_count: int = 0
    rejected_count: int = 0
    track_conflict: bool = False
    is_first_sighting: bool = False
    is_last_confirmed_sighting: bool = False
    detections: list[TimelineDetectionItemOut] = Field(default_factory=list)


class TimelineCameraCoverageOut(BaseModel):
    camera_id: int
    camera_code: str
    camera_name: str
    location_path: str
    session_id: str
    source_mode: str
    status: str
    frames_sampled: int = 0
    frames_analyzed: int = 0
    coverage: float = 0.0
    low_coverage: bool = False
    clock_offset_seconds: int = 0


class TimelineGapOut(BaseModel):
    gap_id: str
    entry_type: Literal["gap"] = "gap"
    label: str = "Unknown"
    gap_start: str
    gap_end: str
    duration_seconds: float
    from_camera_id: int
    from_camera_code: str
    to_camera_id: int
    to_camera_code: str
    note: str
    camera_coverage: list[TimelineCameraCoverageOut] = Field(default_factory=list)
    unknown_clock_sessions_count: int = 0
    low_coverage_count: int = 0


class TimelineCameraRecordOut(BaseModel):
    camera_id: int
    camera_code: str
    camera_name: str
    camera_deleted: bool = False
    facility_name: str
    location_path: str
    source_type: str | None = None
    source_mode: str | None = None
    source_label: str = "Unknown source"
    clock_offset_seconds: int = 0
    clock_note: str | None = None
    event_count: int = 0
    verified_count: int = 0
    pending_count: int = 0
    rejected_count: int = 0
    unplaced_count: int = 0
    first_seen_at: str | None = None
    last_seen_at: str | None = None
    best_similarity_score: float = 0.0


class PersonTimelineResponse(BaseModel):
    person: TimelinePersonSummaryOut
    disclaimer: str = TIMELINE_DISCLAIMER
    status_filter: Literal["confirmed_only", "confirmed_and_pending", "all"]
    total_matching_events: int = 0
    confirmed_count: int = 0
    pending_count: int = 0
    rejected_count: int = 0
    unplaced_count: int = 0
    track_conflict_count: int = 0
    has_order_uncertainty: bool = False
    has_same_person_overlap: bool = False
    truncated: bool = False
    truncation_message: str | None = None
    camera_scope_notice: str | None = None
    first_sighting: TimelineDetectionItemOut | None = None
    last_confirmed_sighting: TimelineDetectionItemOut | None = None
    last_machine_matched_event: TimelineDetectionItemOut | None = None
    review_policy: Literal["off", "required", "optional", "uncertain_only"] = "required"
    last_confirmed_caption: str | None = None
    visits: list[TimelineVisitOut] = Field(default_factory=list)
    gaps: list[TimelineGapOut] = Field(default_factory=list)
    unplaced_events: list[TimelineDetectionItemOut] = Field(default_factory=list)
    camera_records: list[TimelineCameraRecordOut] = Field(default_factory=list)


class TimelineCameraSummaryItemOut(BaseModel):
    camera_id: int
    camera_code: str
    camera_name: str
    source_type: str
    source_mode: str
    source_label: str = "Unknown source"
    status: str
    location_path: str
    facility_name: str
    clock_offset_seconds: int = 0
    clock_note: str | None = None
    total_detections: int = 0
    verified_detections: int = 0
    pending_detections: int = 0
    rejected_detections: int = 0
    sessions_count: int = 0
    last_detection_at: str | None = None


class TimelineCamerasResponse(BaseModel):
    items: list[TimelineCameraSummaryItemOut]
    total: int
