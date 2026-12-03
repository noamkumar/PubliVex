from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, Query

from app.auth.access import CameraScope, get_camera_scope
from app.auth.security import get_current_user
from app.models.user import User
from app.schemas.timeline import (
    PersonTimelineResponse,
    TimelineCamerasResponse,
    TimelinePersonListResponse,
)
from app.services import analytics_service, timeline_service
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(tags=["timeline"])


@router.get("/api/timeline/persons", response_model=TimelinePersonListResponse)
async def list_timeline_persons(
    q: str | None = Query(default=None, max_length=100),
    case_type: str | None = Query(default=None),
    status: str | None = Query(default=None),
    with_events_only: bool = Query(default=False),
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> TimelinePersonListResponse:
    def _run() -> TimelinePersonListResponse:
        with runtime.session_factory() as db:
            return timeline_service.list_timeline_persons_sync(
                db,
                q=q,
                case_type=case_type,
                status_filter=status,
                with_events_only=with_events_only,
                scope=scope,
            )

    return await asyncio.to_thread(_run)


@router.get("/api/persons/{person_id}/timeline", response_model=PersonTimelineResponse)
async def get_person_timeline(
    person_id: int,
    status_filter: Literal["confirmed_only", "confirmed_and_pending", "all"] = Query(
        default="confirmed_and_pending"
    ),
    from_ts: str | None = Query(default=None),
    to_ts: str | None = Query(default=None),
    camera_id: int | None = Query(default=None, ge=1),
    current_user: User = Depends(get_current_user),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonTimelineResponse:
    def _run() -> PersonTimelineResponse:
        with runtime.session_factory() as db:
            return timeline_service.get_person_timeline_sync(
                db,
                person_id=person_id,
                actor=current_user,
                settings=runtime.settings,
                status_filter=status_filter,
                from_ts=from_ts,
                to_ts=to_ts,
                camera_id=camera_id,
            )

    return await asyncio.to_thread(_run)


@router.get("/api/persons/{person_id}/timeline/map")
async def get_person_timeline_map(
    person_id: int,
    status_filter: Literal["confirmed_only", "confirmed_and_pending", "all"] = Query(
        default="confirmed_and_pending"
    ),
    from_ts: str | None = Query(default=None),
    to_ts: str | None = Query(default=None),
    camera_id: int | None = Query(default=None, ge=1),
    tz: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict:
    def _run() -> dict:
        with runtime.session_factory() as db:
            return analytics_service.get_tracking_map_sync(
                db,
                person_id=person_id,
                actor=current_user,
                settings=runtime.settings,
                status_filter=status_filter,
                from_ts=from_ts,
                to_ts=to_ts,
                camera_id=camera_id,
                tz_name=tz,
            )

    return await asyncio.to_thread(_run)


@router.get("/api/timeline/cameras", response_model=TimelineCamerasResponse)
async def list_timeline_cameras(
    _current_user: User = Depends(get_current_user),
    scope: CameraScope = Depends(get_camera_scope),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> TimelineCamerasResponse:
    def _run() -> TimelineCamerasResponse:
        with runtime.session_factory() as db:
            return timeline_service.list_timeline_cameras_sync(db, scope=scope)

    return await asyncio.to_thread(_run)
