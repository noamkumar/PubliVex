"""Phase 10A security hardening: auth_sessions, auth_failures, user_permissions, user_camera_access, authorization_records.

Revision ID: 0010_phase10a_security_hardening
Revises: 0009_phase9_tombstone_redaction
Create Date: 2026-12-03 06:22:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = "0010_phase10a_security_hardening"
down_revision = "0009_phase9_tombstone_redaction"
branch_labels = None
depends_on = None

SQLITE_NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

ALL_PERMISSIONS = ("biometric_view", "enroll", "review", "processing_control")


def _ensure_users_indexes() -> None:
    op.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_username ON users (username)"))


def upgrade() -> None:
    conn = op.get_bind()

    with op.batch_alter_table("users", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.add_column(sa.Column("display_name", sa.String(length=120), nullable=True))
        batch_op.add_column(
            sa.Column(
                "must_change_password",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
        batch_op.add_column(sa.Column("password_changed_at", sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column("last_login_at", sa.String(length=40), nullable=True))
        batch_op.add_column(
            sa.Column(
                "camera_scope",
                sa.String(length=16),
                nullable=False,
                server_default="all",
            )
        )
        batch_op.create_check_constraint("ck_users_camera_scope", "camera_scope IN ('all', 'restricted')")
    _ensure_users_indexes()

    op.create_table(
        "user_permissions",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("permission", sa.String(length=32), primary_key=True),
        sa.CheckConstraint(
            "permission IN ('biometric_view', 'enroll', 'review', 'processing_control')",
            name="ck_user_permissions_permission",
        ),
    )
    op.create_index("ix_user_permissions_user_id", "user_permissions", ["user_id"])

    op.create_table(
        "user_camera_access",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("camera_id", sa.Integer(), sa.ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True),
    )
    op.create_index("ix_user_camera_access_user_id", "user_camera_access", ["user_id"])
    op.create_index("ix_user_camera_access_camera_id", "user_camera_access", ["camera_id"])

    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.Column("expires_at", sa.String(length=40), nullable=False),
        sa.Column("last_seen_at", sa.String(length=40), nullable=False),
        sa.Column("revoked_at", sa.String(length=40), nullable=True),
        sa.Column("revoke_reason", sa.String(length=32), nullable=True),
        sa.Column("user_agent", sa.String(length=120), nullable=True),
        sa.CheckConstraint(
            "revoke_reason IS NULL OR revoke_reason IN "
            "('logout', 'password_change', 'deactivated', 'role_change', 'admin_revoke', 'expired', 'idle')",
            name="ck_auth_sessions_revoke_reason",
        ),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])
    op.create_index("ix_auth_sessions_expires_at", "auth_sessions", ["expires_at"])
    op.create_index("ix_auth_sessions_user_revoked", "auth_sessions", ["user_id", "revoked_at"])

    op.create_table(
        "auth_failures",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("username_sha256", sa.String(length=64), nullable=False),
        sa.Column("ip_address", sa.String(length=64), nullable=False),
        sa.Column("failed_at", sa.String(length=40), nullable=False),
        sa.Column("unlocked_at", sa.String(length=40), nullable=True),
    )
    op.create_index("ix_auth_failures_user_time", "auth_failures", ["username_sha256", "failed_at"])
    op.create_index("ix_auth_failures_ip_time", "auth_failures", ["ip_address", "failed_at"])
    op.create_index("ix_auth_failures_failed_at", "auth_failures", ["failed_at"])

    op.create_table(
        "authorization_records",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("facility_id", sa.Integer(), sa.ForeignKey("facilities.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("purpose", sa.String(length=500), nullable=False),
        sa.Column("legal_basis_ref", sa.String(length=200), nullable=False),
        sa.Column("authorizing_organization", sa.String(length=200), nullable=False),
        sa.Column("valid_from", sa.String(length=40), nullable=False),
        sa.Column("valid_until", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.Column("revoked_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("revoked_at", sa.String(length=40), nullable=True),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.CheckConstraint("status IN ('active', 'revoked')", name="ck_authorization_records_status"),
    )
    op.create_index("ix_authorization_records_facility_id", "authorization_records", ["facility_id"])
    op.create_index(
        "ix_authorization_records_fac_status_until",
        "authorization_records",
        ["facility_id", "status", "valid_until"],
    )

    # Hard Rule 1: Existing operator accounts keep full access after migration (camera_scope='all', all 4 permissions).
    conn.execute(text("UPDATE users SET camera_scope = 'all'"))
    op_rows = conn.execute(text("SELECT id FROM users WHERE role = 'operator'")).fetchall()
    for (op_id,) in op_rows:
        for perm in ALL_PERMISSIONS:
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO user_permissions (user_id, permission) "
                    "VALUES (:uid, :perm)"
                ),
                {"uid": int(op_id), "perm": perm},
            )


def downgrade() -> None:
    op.drop_index("ix_authorization_records_fac_status_until", table_name="authorization_records")
    op.drop_index("ix_authorization_records_facility_id", table_name="authorization_records")
    op.drop_table("authorization_records")

    op.drop_index("ix_auth_failures_failed_at", table_name="auth_failures")
    op.drop_index("ix_auth_failures_ip_time", table_name="auth_failures")
    op.drop_index("ix_auth_failures_user_time", table_name="auth_failures")
    op.drop_table("auth_failures")

    op.drop_index("ix_auth_sessions_user_revoked", table_name="auth_sessions")
    op.drop_index("ix_auth_sessions_expires_at", table_name="auth_sessions")
    op.drop_index("ix_auth_sessions_user_id", table_name="auth_sessions")
    op.drop_table("auth_sessions")

    op.drop_index("ix_user_camera_access_camera_id", table_name="user_camera_access")
    op.drop_index("ix_user_camera_access_user_id", table_name="user_camera_access")
    op.drop_table("user_camera_access")

    op.drop_index("ix_user_permissions_user_id", table_name="user_permissions")
    op.drop_table("user_permissions")

    with op.batch_alter_table("users", naming_convention=SQLITE_NAMING) as batch_op:
        batch_op.drop_constraint("ck_users_camera_scope", type_="check")
        batch_op.drop_column("camera_scope")
        batch_op.drop_column("last_login_at")
        batch_op.drop_column("password_changed_at")
        batch_op.drop_column("must_change_password")
        batch_op.drop_column("display_name")
    _ensure_users_indexes()
