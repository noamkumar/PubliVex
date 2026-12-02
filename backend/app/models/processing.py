from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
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
        Index("ix_processing_sessions_camera_status", "camera_id", "status"),
        Index("ix_processing_sessions_started_at", "started_at"),
        Index(
            "uq_processing_sessions_one_active_per_camera",
            "camera_id",
            unique=True,
            sqlite_where=text("status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"),
            postgresql_where=text(
                "status IN ('starting', 'running', 'reconnecting', 'waiting_for_source', 'stopping')"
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
