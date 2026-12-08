from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, UTCTimestamp, utc_now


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
