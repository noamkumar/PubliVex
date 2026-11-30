from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, utc_now


class ProcessingSession(Base):
    __tablename__ = "processing_sessions"
    __table_args__ = (
        Index("ix_processing_sessions_camera_status", "camera_id", "status"),
        Index("ix_processing_sessions_started_at", "started_at"),
        Index(
            "uq_processing_sessions_one_active_per_camera",
            "camera_id",
            unique=True,
            sqlite_where=text("status IN ('starting', 'running', 'stopping')"),
            postgresql_where=text("status IN ('starting', 'running', 'stopping')"),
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
    recording_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recording_time_unknown: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    frames_decoded: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    frames_sampled: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    frames_dropped: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    timestamp_anomalies: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reconnect_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    started_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )

    camera = relationship("Camera", back_populates="processing_sessions")
    user = relationship("User", foreign_keys=[started_by])
