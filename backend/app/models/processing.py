from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, UTCTimestamp, utc_now


class ProcessingSession(Base):
    __tablename__ = "processing_sessions"
    __table_args__ = (
        CheckConstraint("source_type IN ('CCTV', 'MOBILE')", name="ck_processing_sessions_source_type"),
        CheckConstraint("source_mode IN ('LIVE', 'RECORDED')", name="ck_processing_sessions_source_mode"),
        CheckConstraint(
            "status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping', "
            "'completed', 'completed_with_errors', 'failed', 'stopped')",
            name="ck_processing_sessions_status",
        ),
        CheckConstraint("sample_fps >= 0.2 AND sample_fps <= 15.0", name="ck_processing_sessions_sample_fps"),
        CheckConstraint("session_mode IN ('batch', 'live_paced')", name="ck_processing_sessions_session_mode"),
        CheckConstraint(
            "match_profile IS NULL OR match_profile IN ('strict', 'balanced', 'cctv_relaxed')",
            name="ck_processing_sessions_match_profile",
        ),
        Index("ix_processing_sessions_camera_status", "camera_id", "status"),
        Index("ix_processing_sessions_started_at", "started_at"),
        Index(
            "uq_processing_sessions_one_active_live_per_camera",
            "camera_id",
            unique=True,
            sqlite_where=text(
                "upload_media_id IS NULL AND status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
            ),
            postgresql_where=text(
                "upload_media_id IS NULL AND status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
            ),
        ),
        Index(
            "uq_processing_sessions_one_active_video_per_pair",
            "camera_id",
            "upload_media_id",
            unique=True,
            sqlite_where=text(
                "upload_media_id IS NOT NULL AND status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
            ),
            postgresql_where=text(
                "upload_media_id IS NOT NULL AND status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
            ),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    source_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    sample_fps: Mapped[float] = mapped_column(Float, nullable=False)
    max_frame_side: Mapped[int] = mapped_column(Integer, nullable=False)
    playback_speed: Mapped[float | None] = mapped_column(Float, nullable=True)
    recording_started_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    recording_time_unknown: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    upload_media_id: Mapped[int | None] = mapped_column(
        ForeignKey("media_objects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    session_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="batch", server_default=text("'batch'")
    )
    match_profile: Mapped[str | None] = mapped_column(String(24), nullable=True)
    ocr_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    ocr_roi_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    ocr_date_format: Mapped[str | None] = mapped_column(String(16), nullable=True)
    ocr_timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ocr_verdict: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ocr_fit_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    frames_decoded: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    frames_sampled: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    frames_dropped: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    timestamp_anomalies: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reconnect_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    ended_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    started_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )

    # Phase 6 analysis & face matching telemetry
    analysis_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    frames_analyzed: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    frames_dropped_before_analysis: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    frames_skipped_busy: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    faces_detected: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    faces_evaluated: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    faces_low_quality: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    faces_skipped_cap: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    no_match_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    candidates_created: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    engine_errors: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    tracks_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tracks_with_events: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tracker_resets: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    analysis_state: Mapped[str] = mapped_column(String(32), nullable=False, default="off")
    analysis_last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)

    camera = relationship("Camera", back_populates="processing_sessions")
    user = relationship("User", foreign_keys=[started_by])
    upload_media = relationship("MediaObject", foreign_keys=[upload_media_id])
