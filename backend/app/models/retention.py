from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, JSON, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, UTCTimestamp, utc_now


class Alert(Base):
    """Persistent operational alert for potential matches and live camera disconnects."""

    __tablename__ = "alerts"
    __table_args__ = (
        CheckConstraint("alert_type IN ('potential_match', 'camera_offline')", name="ck_alerts_alert_type"),
        CheckConstraint("priority IN ('normal', 'elevated')", name="ck_alerts_priority"),
        CheckConstraint("severity IN ('low', 'medium', 'high', 'critical')", name="ck_alerts_severity"),
        CheckConstraint("status IN ('open', 'acknowledged', 'resolved')", name="ck_alerts_status"),
        CheckConstraint("occurrence_count >= 1", name="ck_alerts_occurrence_pos"),
        CheckConstraint(
            "resolution IS NULL OR resolution IN ('reviewed_verified', 'reviewed_rejected', 'recovered', 'dismissed')",
            name="ck_alerts_resolution",
        ),
        Index(
            "uq_alerts_one_potential_match_per_detection",
            "detection_id",
            unique=True,
            sqlite_where=text("alert_type = 'potential_match' AND detection_id IS NOT NULL"),
        ),
        Index("ix_alerts_dedup_status", "dedup_key", "status"),
        Index("ix_alerts_status_created", "status", "created_at"),
        Index("ix_alerts_cam_type_status", "camera_id", "alert_type", "status"),
        Index("ix_alerts_created_id", "created_at", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    detection_id: Mapped[int | None] = mapped_column(
        ForeignKey("detections.id", ondelete="CASCADE"), nullable=True, index=True
    )
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True
    )
    person_id: Mapped[int | None] = mapped_column(
        ForeignKey("persons.id", ondelete="SET NULL"), nullable=True, index=True
    )
    alert_type: Mapped[str] = mapped_column(String(24), nullable=False, default="potential_match")
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="normal")
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="medium")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    dedup_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    occurrence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_occurrence_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    acknowledged_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    acknowledged_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    resolved_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    resolution: Mapped[str | None] = mapped_column(String(24), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    detection = relationship("Detection", foreign_keys=[detection_id])
    camera = relationship("Camera", foreign_keys=[camera_id])
    person = relationship("Person", foreign_keys=[person_id])
    acknowledger = relationship("User", foreign_keys=[acknowledged_by])
    resolver = relationship("User", foreign_keys=[resolved_by])


class ErasureRecord(Base):
    """Non-PII tombstone proving complete biometric/camera + media + SQLite erasure."""

    __tablename__ = "erasure_records"
    __table_args__ = (
        CheckConstraint(
            "entity_type IN ('person', 'camera')",
            name="ck_erasure_records_entity_type",
        ),
        CheckConstraint(
            "reason_category IN ('request', 'error_entry', 'court_order', 'test_data', 'retention_policy', 'other')",
            name="ck_erasure_records_reason_category",
        ),
        CheckConstraint("reason = 'redacted'", name="ck_erasure_records_reason_redacted"),
        Index("ix_erasure_records_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    erasure_ref: Mapped[str] = mapped_column(String(36), unique=True, nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="person", server_default="person"
    )
    erased_person_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    erased_camera_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    erased_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    reason_category: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    embeddings_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    media_marked: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    detections_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    samples_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    reviews_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tracks_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    alerts_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sessions_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    videos_marked: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    db_verified_clean: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    raw_bytes_verified_clean: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    actor = relationship("User", foreign_keys=[erased_by])


class RetentionRun(Base):
    """Non-PII log of retention evaluations, executions, and file purge passes."""

    __tablename__ = "retention_runs"
    __table_args__ = (
        CheckConstraint(
            "run_type IN ('dry_run', 'execute', 'purge_worker', 'scheduled')",
            name="ck_retention_runs_run_type",
        ),
        CheckConstraint(
            "status IN ('running', 'completed', 'failed')",
            name="ck_retention_runs_status",
        ),
        Index("ix_retention_runs_started_at", "started_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_type: Mapped[str] = mapped_column(String(16), nullable=False)
    triggered_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    started_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    ended_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    candidates_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    purged_counts_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    actor = relationship("User", foreign_keys=[triggered_by])
