from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, UTCTimestamp, utc_now


class Detection(Base):
    __tablename__ = "detections"
    __table_args__ = (
        CheckConstraint(
            "similarity_score >= -1.0 AND similarity_score <= 1.0",
            name="ck_detections_similarity_range",
        ),
        CheckConstraint(
            "threshold_used >= 0.0 AND threshold_used <= 1.0",
            name="ck_detections_threshold_range",
        ),
        CheckConstraint("sighting_count >= 1", name="ck_detections_sighting_count_pos"),
        CheckConstraint("evidence_replacements >= 0", name="ck_detections_ev_repl_nonneg"),
        CheckConstraint(
            "review_status IN ('pending', 'verified', 'rejected')",
            name="ck_detections_review_status",
        ),
        CheckConstraint(
            "evidence_state IN ('active', 'purged', 'missing')",
            name="ck_detections_evidence_state",
        ),
        CheckConstraint(
            "timestamp_source IN ('server_receive', 'recording_start', 'recording_start_plus_pts', "
            "'recording_clock_unknown', 'unknown_clock', 'video_overlay_ocr')",
            name="ck_detections_timestamp_source",
        ),
        Index("ix_detections_person_id", "person_id"),
        Index("ix_detections_camera_id", "camera_id"),
        Index("ix_detections_event_time", "event_time"),
        Index("ix_detections_review_status", "review_status"),
        Index("ix_detections_dedup", "camera_id", "person_id", "last_seen_at"),
        Index("ix_detections_person_event_time", "person_id", "event_time"),
        Index("ix_detections_review_created", "review_status", "created_at"),
        Index("ix_detections_person_time_id", "person_id", "event_time", "id"),
        Index("ix_detections_score_status", "similarity_score", "review_status"),
        Index("ix_detections_cam_status_score", "camera_id", "review_status", "similarity_score"),
        Index("ix_detections_created_id", "created_at", "id"),
        Index("ix_detections_event_created_id", "event_time", "created_at", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    person_id: Mapped[int | None] = mapped_column(
        ForeignKey("persons.id", ondelete="SET NULL"), nullable=True
    )
    case_ref_snapshot: Mapped[str] = mapped_column(String(64), nullable=False)
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    location_id: Mapped[int | None] = mapped_column(
        ForeignKey("locations.id", ondelete="SET NULL"), nullable=True
    )
    camera_code_snapshot: Mapped[str] = mapped_column(String(32), nullable=False)
    camera_name_snapshot: Mapped[str] = mapped_column(String(100), nullable=False)
    facility_snapshot: Mapped[str] = mapped_column(String(120), nullable=False)
    location_path_snapshot: Mapped[str] = mapped_column(String(300), nullable=False)
    processing_session_id: Mapped[str] = mapped_column(
        ForeignKey("processing_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    media_id: Mapped[int | None] = mapped_column(
        ForeignKey("media_objects.id", ondelete="SET NULL"), nullable=True
    )
    evidence_state: Mapped[str] = mapped_column(String(16), nullable=False, default="active")

    event_time: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    first_seen_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    video_pts_ms_first: Mapped[float | None] = mapped_column(Float, nullable=True)
    video_pts_ms_last: Mapped[float | None] = mapped_column(Float, nullable=True)
    timestamp_source: Mapped[str] = mapped_column(String(32), nullable=False)
    time_meta_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    ingested_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    similarity_score: Mapped[float] = mapped_column(Float, nullable=False)
    threshold_used: Mapped[float] = mapped_column(Float, nullable=False)
    second_best_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    ambiguous: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    uncertain: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    model_version: Mapped[str] = mapped_column(String(128), nullable=False)
    detector_version: Mapped[str] = mapped_column(String(128), nullable=False)
    alignment_spec: Mapped[str] = mapped_column(String(64), nullable=False)

    face_px: Mapped[float] = mapped_column(Float, nullable=False)
    det_score: Mapped[float] = mapped_column(Float, nullable=False)
    bbox_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)

    sighting_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    evidence_replacements: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    track_conflict: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    review_status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    reviewed_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    review_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    person = relationship("Person", foreign_keys=[person_id])
    camera = relationship("Camera", foreign_keys=[camera_id])
    location = relationship("Location", foreign_keys=[location_id])
    processing_session = relationship("ProcessingSession", foreign_keys=[processing_session_id])
    media = relationship("MediaObject", foreign_keys=[media_id])
    reviewer = relationship("User", foreign_keys=[reviewed_by])
    reviews: Mapped[list["DetectionReview"]] = relationship(
        "DetectionReview",
        back_populates="detection",
        cascade="all, delete-orphan",
        order_by="DetectionReview.created_at.asc(), DetectionReview.id.asc()",
    )
    track_links: Mapped[list["TrackEvent"]] = relationship(
        "TrackEvent",
        back_populates="detection",
        cascade="all, delete-orphan",
        order_by="TrackEvent.id.asc()",
    )


Index(
    "ix_detections_sort_time_id",
    func.coalesce(Detection.event_time, Detection.ingested_at),
    Detection.id,
)


class Track(Base):
    """Within-camera short-horizon visual track (strictly local to session+camera; never holds person_id)."""

    __tablename__ = "tracks"
    __table_args__ = (
        CheckConstraint("frame_count >= 1", name="ck_tracks_frame_count_pos"),
        UniqueConstraint(
            "processing_session_id",
            "camera_id",
            "local_track_id",
            name="uq_tracks_session_camera_local",
        ),
        Index("ix_tracks_session_camera", "processing_session_id", "camera_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    processing_session_id: Mapped[str] = mapped_column(
        ForeignKey("processing_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True
    )
    local_track_id: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    first_pts_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_pts_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    frame_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    had_candidate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    processing_session = relationship("ProcessingSession", foreign_keys=[processing_session_id])
    camera = relationship("Camera", foreign_keys=[camera_id])
    events: Mapped[list["TrackEvent"]] = relationship(
        "TrackEvent",
        back_populates="track",
        cascade="all, delete-orphan",
        order_by="TrackEvent.id.asc()",
    )


class TrackEvent(Base):
    """Links a persisted within-camera Track to a candidate Detection event."""

    __tablename__ = "track_events"
    __table_args__ = (
        UniqueConstraint("track_id", "detection_id", name="uq_track_events_track_detection"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    track_id: Mapped[int] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    detection_id: Mapped[int] = mapped_column(
        ForeignKey("detections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    track: Mapped[Track] = relationship("Track", back_populates="events")
    detection: Mapped[Detection] = relationship("Detection", back_populates="track_links")


class DetectionReview(Base):
    __tablename__ = "detection_reviews"
    __table_args__ = (
        CheckConstraint("decision IN ('verified', 'rejected')", name="ck_detection_reviews_decision"),
        CheckConstraint(
            "previous_status IN ('pending', 'verified', 'rejected')",
            name="ck_detection_reviews_prev_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    detection_id: Mapped[int] = mapped_column(
        ForeignKey("detections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    reviewer_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    previous_status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    detection: Mapped[Detection] = relationship("Detection", back_populates="reviews")
    reviewer = relationship("User", foreign_keys=[reviewer_id])


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    updated_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    updater = relationship("User", foreign_keys=[updated_by])


class DetectionSample(Base):
    """Per-frame persisted face overlay boxes for recorded replay synchronization (no plaintext name cache)."""

    __tablename__ = "detection_samples"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('candidate', 'uncertain', 'no_match', 'low_quality')",
            name="ck_detection_samples_kind",
        ),
        CheckConstraint("video_time_ms >= 0.0", name="ck_detection_samples_video_time_nonneg"),
        CheckConstraint("frame_index >= 0", name="ck_detection_samples_frame_index_nonneg"),
        Index("ix_detection_samples_session_time", "processing_session_id", "video_time_ms", "id"),
        Index("ix_detection_samples_camera_id", "camera_id"),
        Index("ix_detection_samples_person_id", "person_id"),
        Index("ix_detection_samples_detection_id", "detection_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    processing_session_id: Mapped[str] = mapped_column(
        ForeignKey("processing_sessions.id", ondelete="CASCADE"), nullable=False
    )
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    person_id: Mapped[int | None] = mapped_column(
        ForeignKey("persons.id", ondelete="SET NULL"), nullable=True
    )
    detection_id: Mapped[int | None] = mapped_column(
        ForeignKey("detections.id", ondelete="SET NULL"), nullable=True
    )
    video_time_ms: Mapped[float] = mapped_column(Float, nullable=False)
    frame_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    ambiguous: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    uncertain: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    bbox_x1: Mapped[float] = mapped_column(Float, nullable=False)
    bbox_y1: Mapped[float] = mapped_column(Float, nullable=False)
    bbox_x2: Mapped[float] = mapped_column(Float, nullable=False)
    bbox_y2: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    processing_session = relationship("ProcessingSession", foreign_keys=[processing_session_id])
    camera = relationship("Camera", foreign_keys=[camera_id])
    person = relationship("Person", foreign_keys=[person_id])
    detection = relationship("Detection", foreign_keys=[detection_id])
