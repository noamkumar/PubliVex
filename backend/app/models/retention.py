from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, UTCTimestamp, utc_now


class Alert(Base):
    """Schema placeholder for Phase 9 alerts workflow (not populated in Phase 8)."""

    __tablename__ = "alerts"
    __table_args__ = (
        CheckConstraint("severity IN ('low', 'medium', 'high', 'critical')", name="ck_alerts_severity"),
        CheckConstraint(
            "status IN ('open', 'acknowledged', 'dismissed', 'resolved')",
            name="ck_alerts_status",
        ),
        Index("ix_alerts_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    detection_id: Mapped[int] = mapped_column(
        ForeignKey("detections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True
    )
    person_id: Mapped[int | None] = mapped_column(
        ForeignKey("persons.id", ondelete="SET NULL"), nullable=True, index=True
    )
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="medium")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    acknowledged_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    acknowledged_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    detection = relationship("Detection", foreign_keys=[detection_id])
    camera = relationship("Camera", foreign_keys=[camera_id])
    person = relationship("Person", foreign_keys=[person_id])
    acknowledger = relationship("User", foreign_keys=[acknowledged_by])


class ErasureRecord(Base):
    """Non-PII tombstone proving complete biometric + media + SQLite erasure."""

    __tablename__ = "erasure_records"
    __table_args__ = (
        CheckConstraint(
            "reason_category IN ('request', 'error_entry', 'court_order', 'test_data', 'retention_policy', 'other')",
            name="ck_erasure_records_reason_category",
        ),
        CheckConstraint("length(trim(reason)) >= 10", name="ck_erasure_records_reason_min_len"),
        Index("ix_erasure_records_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    erasure_ref: Mapped[str] = mapped_column(String(36), unique=True, nullable=False, index=True)
    erased_person_id: Mapped[int] = mapped_column(Integer, nullable=False)
    erased_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    reason_category: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    embeddings_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    media_marked: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    detections_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reviews_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tracks_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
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
