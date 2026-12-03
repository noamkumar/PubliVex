from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query

from app.auth.security import get_current_user
from app.models.user import User
from app.services import analytics_service
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("/summary")
async def get_dashboard_summary(
    tz: str | None = Query(default=None, max_length=64),
    current_user: User = Depends(get_current_user),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        with runtime.session_factory() as db:
            return analytics_service.get_dashboard_summary_sync(
                db,
                tz_name=tz,
                settings=runtime.settings,
                runtime=runtime,
                use_cache=True,
                actor=current_user,
            )

    return await asyncio.to_thread(_run)


@router.get("/series")
async def get_dashboard_series(
    bucket: Literal["hour", "day"] = Query(default="hour"),
    from_ts: str | None = Query(default=None, alias="from"),
    to_ts: str | None = Query(default=None, alias="to"),
    tz: str | None = Query(default=None, max_length=64),
    group: Literal["review_status", "camera"] = Query(default="review_status"),
    current_user: User = Depends(get_current_user),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        with runtime.session_factory() as db:
            return analytics_service.get_dashboard_series_sync(
                db,
                bucket=bucket,
                from_ts=from_ts,
                to_ts=to_ts,
                tz_name=tz,
                group=group,
                default_tz=runtime.settings.REPORT_DEFAULT_TZ,
                actor=current_user,
            )

    return await asyncio.to_thread(_run)
