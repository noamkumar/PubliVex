from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.auth.access import CameraScope, get_camera_scope
from app.auth.security import require_admin
from app.database.session import get_db
from app.models.user import User
from app.schemas.facility import FacilityCreate, FacilityOut, FacilityUpdate, LocationCreate, LocationNode, LocationUpdate
from app.services import facility_service

router = APIRouter(prefix="/api", tags=["facilities"])


@router.get("/facilities", response_model=list[FacilityOut])
def get_facilities(
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
) -> list[FacilityOut]:
    return facility_service.list_facilities(db, scope=scope)


@router.post("/facilities", response_model=FacilityOut, status_code=status.HTTP_201_CREATED)
def create_facility(
    payload: FacilityCreate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> FacilityOut:
    return facility_service.create_facility(db, payload, admin)


@router.patch("/facilities/{facility_id}", response_model=FacilityOut)
def update_facility(
    facility_id: int,
    payload: FacilityUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> FacilityOut:
    return facility_service.update_facility(db, facility_id, payload, admin)


@router.post("/facilities/{facility_id}/locations", response_model=LocationNode, status_code=status.HTTP_201_CREATED)
def create_location(
    facility_id: int,
    payload: LocationCreate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> LocationNode:
    return facility_service.create_location(db, facility_id, payload, admin)


@router.patch("/locations/{location_id}", response_model=LocationNode)
def update_location(
    location_id: int,
    payload: LocationUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> LocationNode:
    return facility_service.update_location(db, location_id, payload, admin)


@router.delete("/locations/{location_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_location(
    location_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> Response:
    facility_service.delete_location(db, location_id, admin)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
