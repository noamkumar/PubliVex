from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Float, ForeignKey, Index, Integer, JSON, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, UTCTimestamp, utc_now


class ProtectedConfig(Base):
    __tablename__ = "protected_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)


class MediaObject(Base):
    __tablename__ = "media_objects"
    __table_args__ = (
        CheckConstraint(
            "media_type IN ('video', 'reference_face', 'person_reference', 'detection_evidence', 'detected_face_crop', 'report', 'legacy_asset')",
            name="ck_media_objects_media_type",
        ),
        CheckConstraint(
            "delete_state IN ('active', 'pending', 'purged', 'failed')",
            name="ck_media_objects_delete_state",
        ),
        CheckConstraint("size_bytes >= 0", name="ck_media_objects_size_nonneg"),
        Index("ix_media_objects_delete_state", "delete_state", "deleted_at"),
        Index("ix_media_objects_type_state_created", "media_type", "delete_state", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    storage_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    media_type: Mapped[str] = mapped_column(String(32), nullable=False, default="video")
    mime_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    recording_started_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    recording_time_unknown: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("1"), default=True
    )
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    is_encrypted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    delete_state: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    deleted_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    purge_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)


class Camera(Base):
    __tablename__ = "cameras"
    __table_args__ = (
        CheckConstraint("source_type IN ('CCTV', 'MOBILE')", name="ck_cameras_source_type"),
        CheckConstraint("source_mode IN ('LIVE', 'RECORDED')", name="ck_cameras_source_mode"),
        CheckConstraint(
            "status IN ('configured', 'online', 'offline', 'error', 'disabled', 'connecting', 'reconnecting')",
            name="ck_cameras_status",
        ),
        CheckConstraint(
            "clock_offset_seconds >= -86400 AND clock_offset_seconds <= 86400",
            name="ck_cameras_clock_offset",
        ),
        Index("ix_cameras_is_system", "is_system"),
        Index("ix_cameras_deleted_at", "deleted_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    camera_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    original_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    source_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    location_id: Mapped[int] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="configured")
    last_tested_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    last_test_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    clock_offset_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clock_note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    deleted_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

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
    __table_args__ = (
        CheckConstraint("protocol IN ('RTSP', 'ONVIF', 'WEBRTC', 'UPLOAD', 'FILE')", name="ck_video_sources_protocol"),
    )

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
