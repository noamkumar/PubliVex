from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, UTCTimestamp, utc_now


class AuthorizationRecord(Base):
    __tablename__ = "authorization_records"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'revoked')", name="ck_authorization_records_status"),
        Index("ix_authorization_records_facility_id", "facility_id"),
        Index(
            "ix_authorization_records_fac_status_until",
            "facility_id",
            "status",
            "valid_until",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    facility_id: Mapped[int] = mapped_column(
        ForeignKey("facilities.id", ondelete="RESTRICT"), nullable=False
    )
    purpose: Mapped[str] = mapped_column(String(500), nullable=False)
    legal_basis_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    authorizing_organization: Mapped[str] = mapped_column(String(200), nullable=False)
    valid_from: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False)
    valid_until: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    revoked_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
