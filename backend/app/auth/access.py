from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import time
from typing import Any

from fastapi import Depends, Request
from sqlalchemy import false, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.auth.security import get_current_user
from app.database.backend import write_with_retry
from app.database.session import get_db
from app.errors import AppError
from app.models.user import ALL_USER_PERMISSIONS, User, UserCameraAccess, UserPermission
from app.services.audit_service import record_audit_log

CAMERA_SCOPE_NOTICE = "Some results may be hidden by your camera access."
HUMAN_VERIFICATION_NOTICE = (
    "A candidate is not an identity decision and does not trigger police or security action. "
    "Follow your organisation's verification procedure."
)

_BIOMETRIC_DENIED_AUDIT_CACHE: dict[tuple[int, str], float] = {}
BIOMETRIC_DENIED_THROTTLE_SECONDS = 300.0


@dataclass(frozen=True, slots=True)
class CameraScope:
    """Server-enforced per-user camera visibility scope."""

    user_id: int
    role: str
    is_all: bool
    allowed_camera_ids: frozenset[int]

    def allows(self, camera_id: int | None) -> bool:
        if self.is_all:
            return True
        if camera_id is None:
            return False
        return int(camera_id) in self.allowed_camera_ids

    def require_camera(self, camera_id: int) -> None:
        if not self.allows(camera_id):
            # Hard Rule 2: return exact same 404 shape/code as nonexistent camera.
            raise AppError(404, "CAMERA_NOT_FOUND", "Camera not found.")

    def predicate(self, camera_column: Any) -> ColumnElement[bool] | None:
        if self.is_all:
            return None
        if not self.allowed_camera_ids:
            return false()
        return camera_column.in_(sorted(self.allowed_camera_ids))

    def filter(self, stmt: Any, camera_column: Any) -> Any:
        pred = self.predicate(camera_column)
        if pred is None:
            return stmt
        return stmt.where(pred)

    def as_summary(self) -> dict[str, Any]:
        return {
            "type": "all" if self.is_all else "restricted",
            "allowed_camera_count": None if self.is_all else len(self.allowed_camera_ids),
            "restricted": not self.is_all,
        }


def load_camera_scope(db: Session, user: User) -> CameraScope:
    if user.role == "admin" or (user.camera_scope or "all") == "all":
        return CameraScope(
            user_id=user.id,
            role=user.role,
            is_all=True,
            allowed_camera_ids=frozenset(),
        )
    cam_ids = frozenset(
        int(cid)
        for cid in db.scalars(
            select(UserCameraAccess.camera_id).where(UserCameraAccess.user_id == user.id)
        ).all()
    )
    return CameraScope(
        user_id=user.id,
        role=user.role,
        is_all=False,
        allowed_camera_ids=cam_ids,
    )


def get_user_permissions(db: Session, user: User) -> frozenset[str]:
    if user.role == "admin":
        return frozenset(ALL_USER_PERMISSIONS)
    rows = db.scalars(
        select(UserPermission.permission).where(UserPermission.user_id == user.id)
    ).all()
    return frozenset(str(p) for p in rows)


def get_camera_scope(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CameraScope:
    return load_camera_scope(db, current_user)


def check_user_permission(
    db: Session,
    *,
    user: User,
    permission: str,
    endpoint: str | None = None,
    entity_type: str = "access",
    entity_id: str | int | None = None,
) -> None:
    if user.role == "admin":
        return
    perms = get_user_permissions(db, user)
    if permission in perms:
        return
    if permission == "biometric_view":
        key = (user.id, endpoint or entity_type)
        now_m = time.monotonic()
        last_m = _BIOMETRIC_DENIED_AUDIT_CACHE.get(key)
        if last_m is None or (now_m - last_m) >= BIOMETRIC_DENIED_THROTTLE_SECONDS:
            _BIOMETRIC_DENIED_AUDIT_CACHE[key] = now_m
            actor_id = int(user.id)
            ep_label = endpoint or entity_type
            ent_id = str(entity_id) if entity_id is not None else None
            write_with_retry(
                db,
                lambda s: record_audit_log(
                    s,
                    user_id=actor_id,
                    action="PERMISSION_DENIED_BIOMETRIC_VIEW",
                    entity_type=entity_type,
                    entity_id=ent_id,
                    details={"endpoint": ep_label, "permission": permission},
                ),
                immediate=True,
            )
    raise AppError(
        403,
        "PERMISSION_DENIED",
        f"Missing required permission '{permission}'.",
    )


def require_permission(permission: str) -> Callable[..., User]:
    if permission not in ALL_USER_PERMISSIONS:
        raise ValueError(f"Unknown permission constant: {permission!r}")

    def _dep(
        request: Request,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        check_user_permission(
            db,
            user=current_user,
            permission=permission,
            endpoint=request.url.path,
            entity_type="biometric" if permission == "biometric_view" else permission,
        )
        return current_user

    _dep.__name__ = f"require_permission_{permission}"
    setattr(_dep, "_required_permission", permission)
    return _dep
