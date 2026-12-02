from __future__ import annotations

from contextlib import asynccontextmanager
import asyncio
import logging
import os
import sys
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session, sessionmaker
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import admin_storage, auth, cameras, detections, facilities, mobile, monitor, persons, processing, settings as settings_api, timeline, users, ws
from app.config import Settings, get_settings, validate_security_settings
from app.database.session import build_engine, get_db, get_engine, get_session_factory
from app.errors import AppError
from app.services import mobile_service, processing_service
from app.services.runtime import build_mobile_runtime
from app.services.seed_service import seed_initial_data

logger = logging.getLogger(__name__)


def _detect_multi_worker_count() -> int | None:
    for env_key in ("WEB_CONCURRENCY", "UVICORN_WORKERS"):
        raw = (os.environ.get(env_key) or "").strip()
        if raw.isdigit() and int(raw) > 1:
            return int(raw)

    argv = sys.argv
    for idx, arg in enumerate(argv):
        if arg.startswith("--workers="):
            val = arg.split("=", 1)[1]
            if val.isdigit() and int(val) > 1:
                return int(val)
        elif arg in {"--workers", "-w"} and idx + 1 < len(argv):
            val = argv[idx + 1]
            if val.isdigit() and int(val) > 1:
                return int(val)
    return None


def warn_if_multiple_workers() -> int | None:
    workers = _detect_multi_worker_count()
    if workers is not None:
        logger.warning(
            "Multiple Uvicorn/ASGI workers (%s) detected. Phase 3 mobile WebRTC stream state lives "
            "in memory inside ONE worker; run with --workers 1 so signaling, viewers, and status sockets match.",
            workers,
        )
    return workers


def create_app(
    custom_settings: Settings | None = None,
    *,
    testing_fake_face_engine: Any = None,
) -> FastAPI:
    active_settings = custom_settings or get_settings()

    if custom_settings is not None:
        owned_engine = build_engine(active_settings.DATABASE_URL, settings=active_settings)
        runtime_session_factory = sessionmaker(
            bind=owned_engine, autoflush=False, autocommit=False, expire_on_commit=False
        )
        runtime_engine = owned_engine
    else:
        owned_engine = None
        runtime_engine = get_engine()
        runtime_session_factory = get_session_factory()

    runtime = build_mobile_runtime(
        settings=active_settings,
        session_factory=runtime_session_factory,
        owned_engine=owned_engine,
        testing_fake_face_engine=testing_fake_face_engine,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        warn_if_multiple_workers()
        validate_security_settings(active_settings)
        if runtime.media_store is not None:
            runtime.media_store.ensure_dirs()

        inspector = inspect(runtime_engine)
        if inspector.has_table("users"):
            with runtime_session_factory() as session:
                seed_initial_data(session, active_settings)
                if inspector.has_table("stream_sessions"):
                    mobile_service.reconcile_stale_streams_sync(session, reason="server_restart")
                if inspector.has_table("processing_sessions"):
                    processing_service.reconcile_stale_processing_sync(session, reason="server_restart")
                if inspector.has_table("system_settings") and getattr(runtime, "settings_manager", None) is not None:
                    runtime.settings_manager.load_from_db(session)
            if (
                inspector.has_table("media_objects")
                and any(c["name"] == "delete_state" for c in inspector.get_columns("media_objects"))
                and getattr(runtime, "retention_worker", None) is not None
            ):
                await asyncio.to_thread(runtime.retention_worker.reconcile_on_startup)

        if active_settings.FACE_PRELOAD:
            try:
                await asyncio.to_thread(runtime.face_engine.start, preload=True)
            except Exception as exc:
                logger.warning("Face engine preload failed: %s", exc)

        await runtime.gateway.start()
        if getattr(runtime, "analysis_scheduler", None) is not None:
            runtime.analysis_scheduler.start()
        if getattr(runtime, "retention_worker", None) is not None and inspector.has_table("media_objects"):
            runtime.retention_worker.start()
        runtime.session_guard.start()
        try:
            yield
        finally:
            await runtime.session_guard.stop()
            if getattr(runtime, "retention_worker", None) is not None:
                await runtime.retention_worker.stop()
            await runtime.stream_manager.stop_all(reason="server_shutdown")
            if getattr(runtime, "analysis_scheduler", None) is not None:
                await runtime.analysis_scheduler.stop()
            await runtime.frame_hub.close_all()
            await runtime.gateway.stop(reason="server_shutdown")
            await runtime.status_hub.close_all()
            await asyncio.to_thread(runtime.face_engine.close)
            if inspect(runtime_engine).has_table("stream_sessions"):
                with runtime_session_factory() as session:
                    mobile_service.reconcile_stale_streams_sync(session, reason="server_shutdown")
            if inspect(runtime_engine).has_table("processing_sessions"):
                with runtime_session_factory() as session:
                    processing_service.reconcile_stale_processing_sync(session, reason="server_shutdown")
            if owned_engine is not None:
                owned_engine.dispose()

    app = FastAPI(title="PubliVex API", version="0.5.0", lifespan=lifespan)
    app.state.mobile_runtime = runtime

    if custom_settings is not None:
        app.dependency_overrides[get_settings] = lambda: custom_settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=active_settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_payload())

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        fields: dict[str, str] = {}
        for err in exc.errors():
            loc = [str(part) for part in err.get("loc", []) if part not in {"body", "query", "path"}]
            field_name = ".".join(loc) if loc else "request"
            fields[field_name] = err.get("msg", "Invalid value")
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request validation failed.",
                    "fields": fields,
                }
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": f"HTTP_{exc.status_code}",
                    "message": str(exc.detail),
                    "fields": {},
                }
            },
        )

    app.include_router(auth.router)
    app.include_router(users.router)
    app.include_router(facilities.router)
    app.include_router(cameras.router)
    app.include_router(mobile.router)
    app.include_router(monitor.router)
    app.include_router(ws.router)
    app.include_router(persons.router)
    app.include_router(processing.router)
    app.include_router(detections.router)
    app.include_router(timeline.router)
    app.include_router(settings_api.router)
    app.include_router(admin_storage.router)

    @app.get("/api/system/health")
    def system_health(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
        db.execute(text("SELECT 1"))
        rt = request.app.state.mobile_runtime
        eng_status = rt.face_engine.status()
        storage_metrics = admin_storage.compute_sqlite_and_storage_metrics(
            db, settings=rt.settings, runtime=rt
        )
        analysis_block: dict[str, Any] = {
            "engine_state": eng_status.get("state", "not_loaded"),
            "gallery_size": 0,
            "gallery_excluded_incompatible": 0,
            "gallery_excluded_inactive": 0,
            "active_analysis_sessions": 0,
            "scheduler_queue_depths": {"sessions": {}, "writer_queue_depth": 0},
            "coverage_warn": rt.settings.COVERAGE_WARN,
            "tracking_enabled": active_settings.TRACKING_ENABLED,
            "ort_intra_op_threads": active_settings.FACE_ORT_INTRA_OP_THREADS,
            "ort_inter_op_threads": active_settings.FACE_ORT_INTER_OP_THREADS,
        }
        if getattr(rt, "gallery_cache", None) is not None:
            if eng_status.get("model_version"):
                snap = rt.gallery_cache.get_snapshot(rt.session_factory, engine_meta=eng_status)
                analysis_block["gallery_size"] = snap.size
                analysis_block["gallery_excluded_incompatible"] = snap.excluded_incompatible
                analysis_block["gallery_excluded_inactive"] = snap.excluded_inactive
            else:
                gm = rt.gallery_cache.current_metrics()
                analysis_block["gallery_size"] = gm["gallery_size"]
                analysis_block["gallery_excluded_incompatible"] = gm["gallery_excluded_incompatible"]
                analysis_block["gallery_excluded_inactive"] = gm["gallery_excluded_inactive"]
        if getattr(rt, "analysis_scheduler", None) is not None:
            analysis_block["active_analysis_sessions"] = rt.analysis_scheduler.active_analysis_session_count()
            analysis_block["scheduler_queue_depths"] = rt.analysis_scheduler.scheduler_queue_depths()

        return {
            "status": "ok",
            "database": storage_metrics["database"],
            "storage": storage_metrics["storage"],
            "last_retention_run": storage_metrics["last_retention_run"],
            "last_integrity_run": storage_metrics["last_integrity_run"],
            "last_backup_at": storage_metrics["last_backup_at"],
            "backup_stale": storage_metrics["backup_stale"],
            "warnings": storage_metrics["warnings"],
            "phase": "8",
            "workers": 1,
            "mobile_gateway": rt.gateway.health_snapshot(),
            "processing": rt.stream_manager.health_snapshot(),
            "face_engine": {
                **eng_status,
                "license_note_url": "/docs/face-model-license.md",
            },
            "analysis": analysis_block,
        }

    return app


app = create_app()
