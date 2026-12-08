from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.auth.access import get_user_permissions
from app.auth.security import (
    check_login_lockout,
    generate_temporary_password,
    hash_password,
    hash_username,
    require_admin,
    revoke_user_sessions,
    validate_password_policy,
)
from app.config import Settings, get_settings
from app.database.backend import write_with_retry
from app.database.base import to_utc_iso, utc_now
from app.database.session import get_db
from app.errors import AppError
from app.models.camera import Camera
from app.models.user import (
    ALL_USER_PERMISSIONS,
    AuthSession,
    User,
    UserCameraAccess,
    UserPermission,
)
from app.schemas.auth import (
    ResetPasswordResponse,
    UserCreateRequest,
    UserCreateResponse,
    UserManageOut,
    UserUpdateRequest,
)
from app.services.audit_service import record_audit_log
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(prefix="/api/users", tags=["users"])


def _serialize_user_manage(db: Session, user: User, settings: Settings) -> UserManageOut:
    now = utc_now()
    perms = sorted(get_user_permissions(db, user))
    cam_ids = sorted(
        int(cid)
        for cid in db.scalars(
            select(UserCameraAccess.camera_id).where(UserCameraAccess.user_id == user.id)
        ).all()
    )
    idle_cutoff = now - timedelta(minutes=int(settings.SESSION_IDLE_MINUTES))
    active_sessions = db.scalar(
        select(func.count(AuthSession.id)).where(
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
            AuthSession.last_seen_at >= idle_cutoff,
        )
    ) or 0
    locked = (
        check_login_lockout(
            db,
            username_hash=hash_username(user.username),
            ip_address="__admin_check__",
            settings=settings,
        )
        is not None
    )
    return UserManageOut(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        is_active=bool(user.is_active),
        must_change_password=bool(user.must_change_password),
        password_changed_at=to_utc_iso(user.password_changed_at),
        last_login_at=to_utc_iso(user.last_login_at),
        camera_scope="all" if user.role == "admin" else (user.camera_scope or "all"),
        permissions=perms,
        camera_ids=cam_ids if user.role == "operator" and user.camera_scope == "restricted" else [],
        active_session_count=int(active_sessions),
        is_locked_out=locked,
        created_at=to_utc_iso(user.created_at) or "",
    )


def _validate_camera_ids(db: Session, camera_ids: list[int]) -> list[int]:
    unique_ids = sorted({int(c) for c in camera_ids})
    if not unique_ids:
        return []
    existing = set(
        int(cid)
        for cid in db.scalars(select(Camera.id).where(Camera.id.in_(unique_ids))).all()
    )
    missing = [cid for cid in unique_ids if cid not in existing]
    if missing:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            f"Unknown camera id(s): {missing}",
            {"camera_ids": f"Unknown camera id(s): {missing}"},
        )
    return unique_ids


@router.get("", response_model=list[UserManageOut])
def list_users(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[UserManageOut]:
    users = list(db.scalars(select(User).order_by(User.id.asc())).all())
    return [_serialize_user_manage(db, u, settings) for u in users]


@router.post("", response_model=UserCreateResponse, status_code=201)
def create_user(
    payload: UserCreateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserCreateResponse:
    username_clean = payload.username.strip()
    existing = db.scalar(select(User).where(func.lower(User.username) == username_clean.lower()))
    if existing is not None:
        raise AppError(409, "USERNAME_EXISTS", "Username already exists.")

    returned_temp: str | None = None
    if payload.password is not None:
        validate_password_policy(payload.password, username=username_clean, settings=settings)
        raw_pw = payload.password
    else:
        raw_pw = generate_temporary_password()
        returned_temp = raw_pw

    scope = "all" if payload.role == "admin" else payload.camera_scope
    cam_ids = _validate_camera_ids(db, payload.camera_ids) if scope == "restricted" else []

    user = User(
        username=username_clean,
        display_name=(payload.display_name or "").strip() or None,
        password_hash=hash_password(raw_pw),
        role=payload.role,
        is_active=True,
        must_change_password=True,
        camera_scope=scope,
    )
    db.add(user)
    db.flush()

    if payload.role == "operator":
        chosen_perms = sorted(set(payload.permissions) & set(ALL_USER_PERMISSIONS))
        for perm in chosen_perms:
            db.add(UserPermission(user_id=user.id, permission=perm))
        for cid in cam_ids:
            db.add(UserCameraAccess(user_id=user.id, camera_id=cid))

    record_audit_log(
        db,
        user_id=admin.id,
        action="USER_CREATED",
        entity_type="user",
        entity_id=str(user.id),
        details={
            "role": user.role,
            "camera_scope": user.camera_scope,
            "permissions_count": len(payload.permissions) if user.role == "operator" else len(ALL_USER_PERMISSIONS),
            "camera_access_count": len(cam_ids),
        },
    )
    db.commit()
    db.refresh(user)
    return UserCreateResponse(
        user=_serialize_user_manage(db, user, settings),
        temporary_password=returned_temp,
    )


@router.patch("/{user_id}", response_model=UserManageOut)
def update_user(
    user_id: int,
    payload: UserUpdateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> UserManageOut:
    admin_id = int(admin.id)

    def _tx(s: Session) -> UserManageOut:
        target = s.scalar(select(User).where(User.id == user_id))
        if target is None:
            raise AppError(404, "USER_NOT_FOUND", "User not found.")

        if target.id == admin_id:
            if payload.is_active is False or (payload.role is not None and payload.role != "admin"):
                raise AppError(
                    409,
                    "SELF_LOCKOUT_FORBIDDEN",
                    "Administrators cannot deactivate or demote their own account.",
                )

        will_deactivate = payload.is_active is False and target.is_active
        will_demote = payload.role is not None and payload.role != "admin" and target.role == "admin"
        if (will_deactivate or will_demote) and target.role == "admin" and target.is_active:
            active_admins = s.scalar(
                select(func.count(User.id)).where(User.role == "admin", User.is_active.is_(True))
            ) or 0
            if int(active_admins) <= 1:
                raise AppError(
                    409,
                    "LAST_ADMIN_PROTECTED",
                    "Cannot deactivate or demote the last active administrator account.",
                )

        changed_fields: list[str] = []
        should_revoke_for_access_change = False

        if payload.display_name is not None:
            cleaned_dn = payload.display_name.strip() or None
            if cleaned_dn != target.display_name:
                target.display_name = cleaned_dn
                changed_fields.append("display_name")

        if payload.role is not None and payload.role != target.role:
            target.role = payload.role
            changed_fields.append("role")
            should_revoke_for_access_change = True

        if payload.is_active is not None and payload.is_active != target.is_active:
            target.is_active = bool(payload.is_active)
            changed_fields.append("is_active")

        if target.role == "admin":
            if target.camera_scope != "all":
                target.camera_scope = "all"
                changed_fields.append("camera_scope")
            s.execute(delete(UserPermission).where(UserPermission.user_id == target.id))
            s.execute(delete(UserCameraAccess).where(UserCameraAccess.user_id == target.id))
        else:
            if payload.permissions is not None:
                new_perms = sorted(set(payload.permissions) & set(ALL_USER_PERMISSIONS))
                old_perms = sorted(get_user_permissions(s, target))
                if new_perms != old_perms:
                    s.execute(delete(UserPermission).where(UserPermission.user_id == target.id))
                    for perm in new_perms:
                        s.add(UserPermission(user_id=target.id, permission=perm))
                    changed_fields.append("permissions")
                    should_revoke_for_access_change = True

            new_scope = payload.camera_scope if payload.camera_scope is not None else target.camera_scope
            if new_scope != target.camera_scope:
                target.camera_scope = new_scope
                changed_fields.append("camera_scope")
                should_revoke_for_access_change = True

            if target.camera_scope == "all":
                had_rows = s.scalar(
                    select(func.count(UserCameraAccess.camera_id)).where(UserCameraAccess.user_id == target.id)
                ) or 0
                if int(had_rows) > 0:
                    s.execute(delete(UserCameraAccess).where(UserCameraAccess.user_id == target.id))
                    changed_fields.append("camera_ids")
                    should_revoke_for_access_change = True
            elif payload.camera_ids is not None:
                new_cids = _validate_camera_ids(s, payload.camera_ids)
                old_cids = sorted(
                    int(c)
                    for c in s.scalars(
                        select(UserCameraAccess.camera_id).where(UserCameraAccess.user_id == target.id)
                    ).all()
                )
                if new_cids != old_cids:
                    s.execute(delete(UserCameraAccess).where(UserCameraAccess.user_id == target.id))
                    for cid in new_cids:
                        s.add(UserCameraAccess(user_id=target.id, camera_id=cid))
                    changed_fields.append("camera_ids")
                    should_revoke_for_access_change = True

        if will_deactivate:
            revoke_user_sessions(
                s, user_id=target.id, reason="deactivated", runtime=runtime
            )
            record_audit_log(
                s,
                user_id=admin_id,
                action="USER_DEACTIVATED",
                entity_type="user",
                entity_id=str(target.id),
                details={"changed_fields": changed_fields},
            )
        else:
            if should_revoke_for_access_change:
                revoke_user_sessions(
                    s, user_id=target.id, reason="role_change", runtime=runtime
                )
            if changed_fields:
                record_audit_log(
                    s,
                    user_id=admin_id,
                    action="USER_UPDATED",
                    entity_type="user",
                    entity_id=str(target.id),
                    details={"changed_fields": changed_fields},
                )

        return _serialize_user_manage(s, target, settings)

    return write_with_retry(db, _tx, immediate=True)


@router.post("/{user_id}/reset-password", response_model=ResetPasswordResponse)
def reset_user_password(
    user_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> ResetPasswordResponse:
    target = db.scalar(select(User).where(User.id == user_id))
    if target is None:
        raise AppError(404, "USER_NOT_FOUND", "User not found.")

    temp_password = generate_temporary_password(16)
    target.password_hash = hash_password(temp_password)
    target.must_change_password = True
    revoke_user_sessions(
        db,
        user_id=target.id,
        reason="password_change",
        runtime=runtime,
    )
    record_audit_log(
        db,
        user_id=admin.id,
        action="USER_PASSWORD_RESET",
        entity_type="user",
        entity_id=str(target.id),
        details={"must_change_password": True},
    )
    db.commit()

    return ResetPasswordResponse(
        user_id=target.id,
        username=target.username,
        temporary_password=temp_password,
        must_change_password=True,
    )
