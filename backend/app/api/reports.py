from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import threading
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.auth.access import check_user_permission
from app.auth.security import get_current_user, require_admin
from app.errors import AppError
from app.models.user import User
from app.services import analytics_service, report_service
from app.services.runtime import MobileRuntime, get_mobile_runtime
from app.services.video_service import ShutdownAwareStreamingResponse

router = APIRouter(prefix="/api/reports", tags=["reports"])
_EXPORT_CONCURRENCY_LOCK = threading.Lock()
_STREAM_END = object()


class ReportExportRequest(BaseModel):
    report_type: Literal["person", "camera", "date", "first_last"]
    filters: dict[str, Any] = Field(default_factory=dict)
    format: Literal["csv", "pdf"]
    tz: str | None = Field(default=None, max_length=64)
    reason_category: Literal["case_investigation", "supervisor_request", "audit", "other"]
    note: str | None = Field(default=None, max_length=100)
    include_photos: bool = False
    include_names: bool = False


@router.get("/person")
async def get_person_report(
    person_id: int | None = Query(default=None, ge=1),
    from_ts: str | None = Query(default=None, alias="from"),
    to_ts: str | None = Query(default=None, alias="to"),
    camera_id: list[int] | None = Query(default=None),
    policy: str = Query(default="confirmed_and_pending"),
    tz: str | None = Query(default=None, max_length=64),
    include_names: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        with runtime.session_factory() as db:
            return analytics_service.build_person_report_sync(
                db,
                actor=current_user,
                settings=runtime.settings,
                person_id=person_id,
                from_ts=from_ts,
                to_ts=to_ts,
                camera_ids=camera_id,
                policy=policy,
                tz_name=tz,
                include_names=include_names,
            )

    return await asyncio.to_thread(_run)


@router.get("/camera")
async def get_camera_report(
    person_id: list[int] | None = Query(default=None),
    camera_id: list[int] | None = Query(default=None),
    from_ts: str | None = Query(default=None, alias="from"),
    to_ts: str | None = Query(default=None, alias="to"),
    policy: str = Query(default="confirmed_and_pending"),
    tz: str | None = Query(default=None, max_length=64),
    current_user: User = Depends(get_current_user),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        with runtime.session_factory() as db:
            return analytics_service.build_camera_report_sync(
                db,
                actor=current_user,
                settings=runtime.settings,
                person_ids=person_id,
                camera_ids=camera_id,
                from_ts=from_ts,
                to_ts=to_ts,
                policy=policy,
                tz_name=tz,
            )

    return await asyncio.to_thread(_run)


@router.get("/date")
async def get_date_report(
    person_id: list[int] | None = Query(default=None),
    camera_id: list[int] | None = Query(default=None),
    from_ts: str | None = Query(default=None, alias="from"),
    to_ts: str | None = Query(default=None, alias="to"),
    policy: str = Query(default="confirmed_and_pending"),
    tz: str | None = Query(default=None, max_length=64),
    current_user: User = Depends(get_current_user),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        with runtime.session_factory() as db:
            return analytics_service.build_date_report_sync(
                db,
                actor=current_user,
                settings=runtime.settings,
                person_ids=person_id,
                camera_ids=camera_id,
                from_ts=from_ts,
                to_ts=to_ts,
                policy=policy,
                tz_name=tz,
            )

    return await asyncio.to_thread(_run)


@router.get("/first-last")
async def get_first_last_report(
    person_id: list[int] | None = Query(default=None),
    camera_id: list[int] | None = Query(default=None),
    from_ts: str | None = Query(default=None, alias="from"),
    to_ts: str | None = Query(default=None, alias="to"),
    policy: str = Query(default="confirmed_and_pending"),
    tz: str | None = Query(default=None, max_length=64),
    include_names: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        with runtime.session_factory() as db:
            return analytics_service.build_first_last_report_sync(
                db,
                actor=current_user,
                settings=runtime.settings,
                person_ids=person_id,
                camera_ids=camera_id,
                from_ts=from_ts,
                to_ts=to_ts,
                policy=policy,
                tz_name=tz,
                include_names=include_names,
            )

    return await asyncio.to_thread(_run)


@router.post("/export")
async def export_report(
    payload: ReportExportRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> Response:
    if current_user.role.lower() not in runtime.settings.report_export_roles_set:
        raise AppError(
            403,
            "FORBIDDEN",
            "Report export is restricted to authorized administrator roles.",
        )
    if payload.include_photos:
        with runtime.session_factory() as db_perm:
            check_user_permission(
                db_perm,
                user=current_user,
                permission="biometric_view",
                endpoint="/api/reports/export",
                entity_type="biometric_access",
            )

    clean_note = payload.note.strip() if payload.note else None
    if clean_note == "":
        clean_note = None
    norm_filters = report_service.normalize_report_filters(payload.filters)

    if not _EXPORT_CONCURRENCY_LOCK.acquire(blocking=False):
        raise AppError(
            429,
            "EXPORT_BUSY",
            "Another report export is already in progress. Retry after it completes.",
        )

    if payload.format == "csv":
        shutting_down = getattr(request.app.state, "shutting_down", None)
        shutting_down_flag = getattr(request.app.state, "shutting_down_flag", None)

        def _is_stopping() -> bool:
            return bool(
                (shutting_down is not None and shutting_down.is_set())
                or (shutting_down_flag is not None and shutting_down_flag.is_set())
                or runtime.is_shutting_down()
            )

        try:
            stream_iter, resp_headers = await runtime.run_blocking(
                report_service.stream_csv_export,
                session_factory=runtime.session_factory,
                settings=runtime.settings,
                actor=current_user,
                report_type=payload.report_type,
                norm_filters=norm_filters,
                tz_name=payload.tz,
                include_names=payload.include_names,
                reason_category=payload.reason_category,
                note=clean_note,
            )
        except Exception:
            _EXPORT_CONCURRENCY_LOCK.release()
            raise

        async def _threaded_locked_csv() -> AsyncIterator[bytes]:
            it = iter(stream_iter)
            try:
                while not _is_stopping():
                    chunk = await runtime.run_blocking(next, it, _STREAM_END)
                    if chunk is _STREAM_END or _is_stopping():
                        break
                    yield chunk  # type: ignore[misc]
            finally:
                close_fn = getattr(it, "close", None)
                if callable(close_fn):
                    try:
                        await runtime.run_blocking(close_fn)
                    except Exception:
                        pass
                _EXPORT_CONCURRENCY_LOCK.release()

        return ShutdownAwareStreamingResponse(
            _threaded_locked_csv(),
            shutting_down=shutting_down,
            shutting_down_flag=shutting_down_flag,
            media_type="text/csv; charset=utf-8",
            headers=resp_headers,
        )

    def _build_pdf() -> tuple[bytes, dict[str, str]]:
        with runtime.session_factory() as db:
            return report_service.build_pdf_export_bytes(
                db,
                settings=runtime.settings,
                actor=current_user,
                report_type=payload.report_type,
                norm_filters=norm_filters,
                tz_name=payload.tz,
                include_photos=payload.include_photos,
                include_names=payload.include_names,
                reason_category=payload.reason_category,
                note=clean_note,
            )

    try:
        pdf_bytes, resp_headers = await asyncio.to_thread(_build_pdf)
    finally:
        _EXPORT_CONCURRENCY_LOCK.release()
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers=resp_headers,
    )


@router.get("/exports")
async def list_report_exports(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _admin: User = Depends(require_admin),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        with runtime.session_factory() as db:
            return report_service.list_report_exports_sync(db, limit=limit, offset=offset)

    return await asyncio.to_thread(_run)
