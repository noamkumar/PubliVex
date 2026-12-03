from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, Float, ForeignKey, Index, Integer, JSON, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, UTCTimestamp, utc_now


class FloorPlan(Base):
    """Floor/area schematic PNG/JPEG linked to a facility location node (confidential topology asset)."""

    __tablename__ = "floor_plans"
    __table_args__ = (
        CheckConstraint("width_px > 0", name="ck_floor_plans_width_pos"),
        CheckConstraint("height_px > 0", name="ck_floor_plans_height_pos"),
        Index(
            "uq_floor_plans_one_active_per_location",
            "location_id",
            unique=True,
            sqlite_where=text("is_active = 1"),
        ),
        Index("ix_floor_plans_facility_sort", "facility_id", "sort_order", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    facility_id: Mapped[int] = mapped_column(
        ForeignKey("facilities.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    location_id: Mapped[int] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    media_id: Mapped[int] = mapped_column(
        ForeignKey("media_objects.id", ondelete="RESTRICT"), nullable=False
    )
    width_px: Mapped[int] = mapped_column(Integer, nullable=False)
    height_px: Mapped[int] = mapped_column(Integer, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    facility = relationship("Facility", foreign_keys=[facility_id])
    location = relationship("Location", foreign_keys=[location_id])
    media = relationship("MediaObject", foreign_keys=[media_id])
    creator = relationship("User", foreign_keys=[created_by])
    placements = relationship(
        "CameraPlacement",
        back_populates="floor_plan",
        order_by="CameraPlacement.camera_id.asc()",
    )


class CameraPlacement(Base):
    """Normalized (0..1) admin-defined placement of a camera on an uploaded floor plan."""

    __tablename__ = "camera_placements"
    __table_args__ = (
        CheckConstraint("x_norm >= 0.0 AND x_norm <= 1.0", name="ck_camera_placements_x_norm"),
        CheckConstraint("y_norm >= 0.0 AND y_norm <= 1.0", name="ck_camera_placements_y_norm"),
        CheckConstraint("note IS NULL OR length(note) <= 100", name="ck_camera_placements_note_len"),
        Index("ix_camera_placements_floor_plan_id", "floor_plan_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    floor_plan_id: Mapped[int] = mapped_column(
        ForeignKey("floor_plans.id", ondelete="RESTRICT"), nullable=False
    )
    x_norm: Mapped[float] = mapped_column(Float, nullable=False)
    y_norm: Mapped[float] = mapped_column(Float, nullable=False)
    note: Mapped[str | None] = mapped_column(String(100), nullable=True)
    placed_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    placed_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    camera = relationship("Camera", foreign_keys=[camera_id])
    floor_plan = relationship("FloorPlan", back_populates="placements", foreign_keys=[floor_plan_id])
    actor = relationship("User", foreign_keys=[placed_by])


class ReportExport(Base):
    """Non-PII log of CSV/PDF report exports generated on demand (files are never saved to disk)."""

    __tablename__ = "report_exports"
    __table_args__ = (
        CheckConstraint(
            "report_type IN ('person', 'camera', 'date', 'first_last')",
            name="ck_report_exports_report_type",
        ),
        CheckConstraint("format IN ('csv', 'pdf')", name="ck_report_exports_format"),
        CheckConstraint("row_count >= 0", name="ck_report_exports_row_count_nonneg"),
        CheckConstraint(
            "reason_category IN ('case_investigation', 'supervisor_request', 'audit', 'other')",
            name="ck_report_exports_reason_category",
        ),
        CheckConstraint("note IS NULL OR note = 'redacted'", name="ck_report_exports_note_redacted"),
        Index("ix_report_exports_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    report_type: Mapped[str] = mapped_column(String(24), nullable=False)
    format: Mapped[str] = mapped_column(String(8), nullable=False)
    filter_keys: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    include_photos: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    include_names: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reason_category: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str | None] = mapped_column(String(100), nullable=True)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    user = relationship("User", foreign_keys=[user_id])
