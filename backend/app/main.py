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

from app.api import auth, cameras, facilities, mobile, monitor, persons, processing, users, ws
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
        owned_engine = build_engine(active_settings.DATABASE_URL)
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
        active_settings.storage_videos_dir.mkdir(parents=True, exist_ok=True)
        active_settings.storage_reference_faces_dir.mkdir(parents=True, exist_ok=True)

        inspector = inspect(runtime_engine)
        if inspector.has_table("users"):
            with runtime_session_factory() as session:
                seed_initial_data(session, active_settings)
                if inspector.has_table("stream_sessions"):
                    mobile_service.reconcile_stale_streams_sync(session, reason="server_restart")
                if inspector.has_table("processing_sessions"):
                    processing_service.reconcile_stale_processing_sync(session, reason="server_restart")

        if active_settings.FACE_PRELOAD:
            try:
                await asyncio.to_thread(runtime.face_engine.start, preload=True)
            except Exception as exc:
                logger.warning("Face engine preload failed: %s", exc)

        await runtime.gateway.start()
        runtime.session_guard.start()
        try:
            yield
        finally:
            await runtime.session_guard.stop()
            await runtime.stream_manager.stop_all(reason="server_shutdown")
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

    @app.get("/api/system/health")
    def system_health(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
        db.execute(text("SELECT 1"))
        rt = request.app.state.mobile_runtime
        return {
            "status": "ok",
            "database": "ok",
            "phase": "5",
            "workers": 1,
            "mobile_gateway": rt.gateway.health_snapshot(),
            "processing": rt.stream_manager.health_snapshot(),
            "face_engine": {
                **rt.face_engine.status(),
                "license_note_url": "/docs/face-model-license.md",
            },
        }

    return app


app = create_app()
