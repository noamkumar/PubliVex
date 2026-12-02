from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, UTCTimestamp, utc_now


class CameraAssignment(Base):
    __tablename__ = "camera_assignments"
    __table_args__ = (
        UniqueConstraint("camera_id", "user_id", name="uq_camera_assignments_camera_user"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    assigned_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    assigned_at: Mapped[datetime] = mapped_column(
        UTCTimestamp(), nullable=False, default=utc_now
    )

    camera = relationship("Camera", back_populates="assignments")
    user = relationship("User", foreign_keys=[user_id])
    assigner = relationship("User", foreign_keys=[assigned_by])


class StreamSession(Base):
    __tablename__ = "stream_sessions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('connecting', 'connected', 'reconnecting', 'ended')",
            name="ck_stream_sessions_status",
        ),
        Index("ix_stream_sessions_camera_status", "camera_id", "status"),
        Index("ix_stream_sessions_started_at", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    started_at: Mapped[datetime] = mapped_column(
        UTCTimestamp(), nullable=False, default=utc_now
    )
    connected_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_frame_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    frames_received: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    reconnect_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    facing_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)

    camera = relationship("Camera", back_populates="stream_sessions")
    user = relationship("User", foreign_keys=[user_id])
