from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.access import CameraScope, get_camera_scope
from app.auth.security import get_current_user, require_admin
from app.config import Settings, get_settings
from app.database.session import get_db
from app.models.user import User
from app.services import floorplan_service
from app.services.image_intake import intake_uploaded_floorplan_image
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(tags=["floor-plans"])


class FloorPlanUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    sort_order: int | None = None
    is_active: bool | None = None


class CameraPlacementRequest(BaseModel):
    floor_plan_id: int = Field(..., ge=1)
    x_norm: float = Field(..., ge=0.0, le=1.0)
    y_norm: float = Field(..., ge=0.0, le=1.0)
    note: str | None = Field(default=None, max_length=100)


class FloorPlanMarkerCoordsRequest(BaseModel):
    x_norm: float = Field(..., ge=0.0, le=1.0)
    y_norm: float = Field(..., ge=0.0, le=1.0)
    note: str | None = Field(default=None, max_length=100)


@router.get("/api/floor-plans")
def list_floor_plans(
    facility_id: int | None = Query(default=None, ge=1),
    include_inactive: bool = Query(default=True),
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    return floorplan_service.list_floor_plans_overview_sync(
        db,
        facility_id=facility_id,
        include_inactive=include_inactive,
        runtime=runtime,
        scope=scope,
    )


@router.post("/api/floor-plans", status_code=201)
async def create_floor_plan(
    facility_id: int = Form(...),
    location_id: int = Form(...),
    name: str = Form(...),
    sort_order: int = Form(0),
    replace_active: bool = Form(False),
    file: UploadFile = File(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    processed = await intake_uploaded_floorplan_image(file, settings)
    store = runtime.media_store
    return floorplan_service.upload_floor_plan_sync(
        db,
        facility_id=facility_id,
        location_id=location_id,
        name=name,
        image=processed,
        sort_order=sort_order,
        replace_active=replace_active,
        actor=admin,
        settings=settings,
        store=store,
    )


@router.put("/api/floor-plans/{plan_id}/image")
async def replace_floor_plan_image(
    plan_id: int,
    file: UploadFile = File(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    processed = await intake_uploaded_floorplan_image(file, settings)
    return floorplan_service.replace_floor_plan_image_sync(
        db,
        plan_id=plan_id,
        image=processed,
        actor=admin,
        settings=settings,
        store=runtime.media_store,
    )


@router.patch("/api/floor-plans/{plan_id}")
def update_floor_plan(
    plan_id: int,
    payload: FloorPlanUpdateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return floorplan_service.update_floor_plan_sync(
        db,
        plan_id=plan_id,
        name=payload.name,
        sort_order=payload.sort_order,
        is_active=payload.is_active,
        actor=admin,
    )


@router.get("/api/floor-plans/{plan_id}/image")
def get_floor_plan_image(
    plan_id: int,
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> Response:
    raw, mime_type = floorplan_service.get_floor_plan_image_bytes_sync(
        db,
        plan_id=plan_id,
        settings=settings,
        store=runtime.media_store,
        scope=scope,
    )
    return Response(
        content=raw,
        media_type=mime_type,
        headers={
            "Cache-Control": "no-store, private",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.put("/api/cameras/{camera_id}/placement")
def upsert_camera_placement(
    camera_id: int,
    payload: CameraPlacementRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return floorplan_service.place_camera_sync(
        db,
        camera_id=camera_id,
        floor_plan_id=payload.floor_plan_id,
        x_norm=payload.x_norm,
        y_norm=payload.y_norm,
        note=payload.note,
        actor=admin,
    )


@router.put("/api/floor-plans/{plan_id}/placements/{camera_id}")
def upsert_plan_camera_placement(
    plan_id: int,
    camera_id: int,
    payload: FloorPlanMarkerCoordsRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return floorplan_service.place_camera_sync(
        db,
        camera_id=camera_id,
        floor_plan_id=plan_id,
        x_norm=payload.x_norm,
        y_norm=payload.y_norm,
        note=payload.note,
        actor=admin,
    )


@router.delete("/api/cameras/{camera_id}/placement")
@router.delete("/api/floor-plans/{plan_id}/placements/{camera_id}")
def delete_camera_placement(
    camera_id: int,
    plan_id: int | None = None,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _ = plan_id
    return floorplan_service.remove_camera_placement_sync(
        db,
        camera_id=camera_id,
        actor=admin,
    )
