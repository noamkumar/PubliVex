from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth.security import require_admin
from app.config import Settings, get_settings
from app.database.backend import write_with_retry
from app.database.session import get_db
from app.models.user import User
from app.services.audit_service import record_audit_log
from app.services.security_check_service import run_security_check_sync

router = APIRouter(prefix="/api/admin/security-check", tags=["admin-security"])


@router.get("")
def get_security_check(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    return run_security_check_sync(db, settings=settings, check_host_acls=True)


@router.post("")
def post_security_check(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    report = run_security_check_sync(db, settings=settings, check_host_acls=True)
    if db.in_transaction():
        db.commit()
    write_with_retry(
        db,
        lambda s: record_audit_log(
            s,
            user_id=admin.id,
            action="SECURITY_CHECK_RUN",
            entity_type="system",
            entity_id="security_check",
            details={
                "overall_status": report["overall_status"],
                "summary": report["summary"],
            },
        ),
        immediate=True,
    )
    return report
