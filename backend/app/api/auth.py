from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.security import create_access_token, get_current_user, verify_password
from app.config import Settings, get_settings
from app.database.session import get_db
from app.errors import AppError
from app.models.user import User
from app.schemas.auth import LoginRequest, LoginResponse, UserSummary
from app.services.audit_service import record_audit_log

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> LoginResponse:
    username_clean = payload.username.strip()
    user = db.scalar(select(User).where(func.lower(User.username) == username_clean.lower()))

    if not user or not user.is_active or not verify_password(payload.password, user.password_hash):
        record_audit_log(
            db,
            user_id=user.id if user else None,
            action="LOGIN_FAILED",
            entity_type="auth",
            entity_id=username_clean or None,
            details={"reason": "Invalid credentials or inactive account"},
        )
        db.commit()
        raise AppError(401, "INVALID_CREDENTIALS", "Invalid username or password.")

    token = create_access_token(user, settings)
    record_audit_log(
        db,
        user_id=user.id,
        action="LOGIN_SUCCEEDED",
        entity_type="auth",
        entity_id=user.username,
        details={"role": user.role},
    )
    db.commit()

    return LoginResponse(
        access_token=token,
        token_type="bearer",
        user=UserSummary(username=user.username, role=user.role),
    )


@router.get("/me", response_model=UserSummary)
def get_me(current_user: User = Depends(get_current_user)) -> UserSummary:
    return UserSummary(username=current_user.username, role=current_user.role)
