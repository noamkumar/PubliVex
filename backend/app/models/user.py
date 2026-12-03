from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, UTCTimestamp, utc_now

ALL_USER_PERMISSIONS: tuple[str, ...] = (
    "biometric_view",
    "enroll",
    "review",
    "processing_control",
)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'operator')", name="ck_users_role"),
        CheckConstraint("camera_scope IN ('all', 'restricted')", name="ck_users_camera_scope"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    display_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="operator")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    password_changed_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    camera_scope: Mapped[str] = mapped_column(String(16), nullable=False, default="all")
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)


class UserPermission(Base):
    __tablename__ = "user_permissions"
    __table_args__ = (
        CheckConstraint(
            "permission IN ('biometric_view', 'enroll', 'review', 'processing_control')",
            name="ck_user_permissions_permission",
        ),
        Index("ix_user_permissions_user_id", "user_id"),
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    permission: Mapped[str] = mapped_column(String(32), primary_key=True)


class UserCameraAccess(Base):
    __tablename__ = "user_camera_access"
    __table_args__ = (
        Index("ix_user_camera_access_user_id", "user_id"),
        Index("ix_user_camera_access_camera_id", "camera_id"),
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True
    )


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        CheckConstraint(
            "revoke_reason IS NULL OR revoke_reason IN "
            "('logout', 'password_change', 'deactivated', 'role_change', 'admin_revoke', 'expired', 'idle')",
            name="ck_auth_sessions_revoke_reason",
        ),
        Index("ix_auth_sessions_user_id", "user_id"),
        Index("ix_auth_sessions_expires_at", "expires_at"),
        Index("ix_auth_sessions_user_revoked", "user_id", "revoked_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(120), nullable=True)


class AuthFailure(Base):
    __tablename__ = "auth_failures"
    __table_args__ = (
        Index("ix_auth_failures_user_time", "username_sha256", "failed_at"),
        Index("ix_auth_failures_ip_time", "ip_address", "failed_at"),
        Index("ix_auth_failures_failed_at", "failed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    ip_address: Mapped[str] = mapped_column(String(64), nullable=False)
    failed_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    unlocked_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
