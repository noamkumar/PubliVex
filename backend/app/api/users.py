from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth.security import require_admin
from app.database.session import get_db
from app.models.user import User
from app.schemas.mobile import UserSummaryOut
from app.services import mobile_service

router = APIRouter(prefix="/api/users", tags=["users"])


@router.get("", response_model=list[UserSummaryOut])
def list_users(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[UserSummaryOut]:
    return mobile_service.list_users_for_assignment(db)
