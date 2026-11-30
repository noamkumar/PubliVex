from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, utc_now


class ProtectedConfig(Base):
    __tablename__ = "protected_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class MediaObject(Base):
    __tablename__ = "media_objects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    storage_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    media_type: Mapped[str] = mapped_column(String(32), nullable=False, default="video")
    mime_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_encrypted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class Camera(Base):
    __tablename__ = "cameras"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    camera_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    source_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    location_id: Mapped[int] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="configured")
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    location = relationship("Location", back_populates="cameras")
    video_source: Mapped["VideoSource | None"] = relationship(
        "VideoSource", back_populates="camera", uselist=False, cascade="all, delete-orphan"
    )
    assignments = relationship(
        "CameraAssignment", back_populates="camera", cascade="all, delete-orphan"
    )
    stream_sessions = relationship(
        "StreamSession", back_populates="camera", cascade="all, delete-orphan"
    )
    processing_sessions = relationship(
        "ProcessingSession", back_populates="camera", cascade="all, delete-orphan"
    )


class VideoSource(Base):
    __tablename__ = "video_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    protocol: Mapped[str] = mapped_column(String(16), nullable=False)
    masked_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    has_credentials: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    protected_config_ref: Mapped[int | None] = mapped_column(
        ForeignKey("protected_configs.id", ondelete="SET NULL"), nullable=True
    )
    upload_media_id: Mapped[int | None] = mapped_column(
        ForeignKey("media_objects.id", ondelete="SET NULL"), nullable=True
    )
    sample_fps: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_frame_side: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    camera: Mapped[Camera] = relationship("Camera", back_populates="video_source")
    protected_config: Mapped[ProtectedConfig | None] = relationship("ProtectedConfig")
    upload_media: Mapped[MediaObject | None] = relationship("MediaObject")
