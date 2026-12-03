from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.security import require_admin
from app.config import Settings, get_settings
from app.database.session import get_db
from app.models.camera import Camera
from app.models.facility import Location
from app.models.user import User
from app.services import authorization_service
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(prefix="/api/authorization-records", tags=["authorization-records"])


class AuthorizationCreateRequest(BaseModel):
    facility_id: int = Field(..., ge=1)
    purpose: str = Field(..., min_length=5, max_length=500)
    legal_basis_ref: str = Field(..., min_length=3, max_length=200)
    authorizing_organization: str = Field(..., min_length=2, max_length=200)
    valid_from: str = Field(..., min_length=10, max_length=64)
    valid_until: str = Field(..., min_length=10, max_length=64)
    note: str | None = Field(default=None, max_length=200)


class AuthorizationRevokeRequest(BaseModel):
    note: str | None = Field(default=None, max_length=200)


@router.get("")
def list_authorization_records(
    facility_id: int | None = Query(default=None, ge=1),
    status: str | None = Query(default=None),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    return authorization_service.list_authorization_records_sync(
        db,
        settings=settings,
        facility_id=facility_id,
        status_filter=status,
    )


@router.post("", status_code=201)
def create_authorization_record(
    payload: AuthorizationCreateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return authorization_service.create_authorization_record_sync(
        db,
        facility_id=payload.facility_id,
        purpose=payload.purpose,
        legal_basis_ref=payload.legal_basis_ref,
        authorizing_organization=payload.authorizing_organization,
        valid_from=payload.valid_from,
        valid_until=payload.valid_until,
        note=payload.note,
        actor=admin,
    )


@router.post("/{record_id}/revoke")
async def revoke_authorization_record(
    record_id: int,
    payload: AuthorizationRevokeRequest | None = None,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    updated, fac_id = authorization_service.revoke_authorization_record_sync(
        db,
        record_id=record_id,
        note=payload.note if payload else None,
        actor=admin,
    )
    if db.in_transaction():
        db.commit()

    stopped_camera_ids: list[int] = []
    if runtime.settings.is_operational:
        active_auth = authorization_service.get_active_authorization_for_facility(db, fac_id)
        if active_auth is None:
            fac_cam_ids = list(
                db.scalars(
                    select(Camera.id)
                    .join(Location, Camera.location_id == Location.id)
                    .where(Location.facility_id == fac_id)
                ).all()
            )
            if db.in_transaction():
                db.commit()
            for cid in fac_cam_ids:
                if cid in runtime.stream_manager.active_camera_ids():
                    stopped = await runtime.stream_manager.stop_session(
                        cid,
                        reason="authorization_ended",
                    )
                    if stopped is not None:
                        stopped_camera_ids.append(cid)

    return {
        "record": updated,
        "stopped_camera_ids": stopped_camera_ids,
    }
