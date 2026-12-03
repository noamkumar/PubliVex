from __future__ import annotations

from contextlib import asynccontextmanager
import asyncio
import logging
import os
import sys
import time
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session, sessionmaker
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import (
    admin_storage,
    alerts,
    audit as audit_api,
    auth,
    authorization as authorization_api,
    cameras,
    dashboard,
    demo,
    detections,
    facilities,
    floor_plans,
    mobile,
    monitor,
    persons,
    processing,
    reports,
    security_check as security_check_api,
    settings as settings_api,
    timeline,
    users,
    ws,
)
from app.config import Settings, get_settings, validate_security_settings
from app.database import backend as db_backend
from app.database.session import build_engine, get_db, get_engine, get_session_factory
from app.errors import AppError
from app.logging_config import configure_logging
from app.services import alert_service, authorization_service, mobile_service, processing_service, security_check_service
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
        configure_logging(active_settings)
        warn_if_multiple_workers()
        validate_security_settings(active_settings)

        rev_ok, db_rev, code_head = db_backend.check_database_revision_up_to_date(runtime_engine)
        if not rev_ok:
            msg = "Database needs an upgrade. Run: python -m app.cli db-upgrade"
            logger.error("%s (current=%s, head=%s)", msg, db_rev, code_head)
            raise RuntimeError(msg)

        if runtime.media_store is not None:
            runtime.media_store.ensure_dirs()

        inspector = inspect(runtime_engine)
        if inspector.has_table("users"):
            with runtime_session_factory() as session:
                seed_initial_data(session, active_settings)
                if active_settings.is_operational:
                    op_errors = authorization_service.validate_operational_startup_gates(
                        session, active_settings
                    )
                    sec_report = security_check_service.run_security_check_sync(
                        session, settings=active_settings, check_host_acls=True
                    )
                    sec_failures = [
                        f"{c['id']}: {c['message']}"
                        for c in sec_report["checks"]
                        if c["status"] == "FAIL"
                    ]
                    all_op_failures = op_errors + [e for e in sec_failures if e not in op_errors]
                    if all_op_failures:
                        joined = "; ".join(all_op_failures)
                        logger.error("Operational startup refused: %s", joined)
                        raise RuntimeError(f"Operational mode startup refused: {joined}")
                if inspector.has_table("stream_sessions"):
                    mobile_service.reconcile_stale_streams_sync(session, reason="server_restart")
                if inspector.has_table("processing_sessions"):
                    processing_service.reconcile_stale_processing_sync(session, reason="server_restart")
                if inspector.has_table("alerts") and any(c["name"] == "alert_type" for c in inspector.get_columns("alerts")):
                    alert_service.reconcile_camera_offline_alerts_on_startup_sync(session)
                    alert_service.reconcile_potential_match_alerts_sync(session, settings=active_settings)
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
        if getattr(runtime, "health_monitor", None) is not None and inspector.has_table("alerts"):
            runtime.health_monitor.start()
        runtime.session_guard.start()
        try:
            yield
        finally:
            if getattr(runtime, "health_monitor", None) is not None:
                await runtime.health_monitor.stop()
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

    docs_enabled = bool(active_settings.DEBUG_DOCS) and not active_settings.is_operational
    app = FastAPI(
        title="PubliVex API",
        version="0.5.0",
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )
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

    access_logger = logging.getLogger("publivex.access")

    @app.middleware("http")
    async def security_headers_and_access_log_middleware(request: Request, call_next: Any):
        t0 = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        access_logger.info(
            "%s %s -> %s (%.1fms)",
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self' ws: wss:; "
            "frame-ancestors 'none'; object-src 'none'; base-uri 'self'",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(self), microphone=(), geolocation=()",
        )
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        if active_settings.HSTS_ENABLED and (
            request.url.scheme == "https" or bool(active_settings.TLS_CERT_FILE.strip())
        ):
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response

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
    app.include_router(auth.admin_router)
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
    app.include_router(alerts.router)
    app.include_router(floor_plans.router)
    app.include_router(dashboard.router)
    app.include_router(reports.router)
    app.include_router(authorization_api.router)
    app.include_router(audit_api.router)
    app.include_router(security_check_api.router)
    app.include_router(demo.router)

    if custom_settings is not None:
        def _override_get_db():
            db = runtime_session_factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = _override_get_db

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

        from app.services.analysis.settings_store import (  # noqa: PLC0415
            LiveOverlaySettingsManager,
            get_effective_review_policy,
        )

        overlay_mgr = getattr(rt, "overlay_settings_manager", None) or LiveOverlaySettingsManager(rt.settings)
        overlay_cfg = overlay_mgr.load_from_db(db).as_dict()
        review_policy = get_effective_review_policy(db, rt.settings)

        return {
            "status": "ok",
            "deployment_mode": rt.settings.deployment_mode_normalized,
            "demo_banner_text": auth.DEMO_BANNER_TEXT if not rt.settings.is_operational else None,
            "review_policy": review_policy,
            "live_overlay": overlay_cfg,
            "database": storage_metrics["database"],
            "storage": storage_metrics["storage"],
            "last_retention_run": storage_metrics["last_retention_run"],
            "last_integrity_run": storage_metrics["last_integrity_run"],
            "last_backup_at": storage_metrics["last_backup_at"],
            "backup_stale": storage_metrics["backup_stale"],
            "warnings": storage_metrics["warnings"],
            "phase": "10B",
            "workers": 1,
            "mobile_gateway": rt.gateway.health_snapshot(),
            "processing": rt.stream_manager.health_snapshot(),
            "notifications": {
                "subscribers": rt.status_hub.total_notification_subscribers(),
                "max_clients": active_settings.NOTIFY_MAX_CLIENTS,
            },
            "face_engine": {
                **eng_status,
                "license_note_url": "/docs/face-model-license.md",
            },
            "analysis": analysis_block,
        }

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa_or_static(full_path: str):
        norm = full_path.lstrip("/")
        first_seg = norm.split("/", 1)[0] if norm else ""
        if first_seg in {"api", "ws", "storage", "docs", "redoc", "openapi.json"}:
            raise StarletteHTTPException(status_code=404, detail="Not Found")
        dist_root = active_settings.static_dir_path.resolve()
        index_file = dist_root / "index.html"
        if not index_file.is_file():
            raise AppError(
                503,
                "FRONTEND_NOT_BUILT",
                f"Frontend build directory missing ({dist_root}). Run: cd frontend && npm run build",
            )
        if norm:
            candidate = (dist_root / norm).resolve()
            try:
                candidate.relative_to(dist_root)
            except ValueError as exc:
                raise StarletteHTTPException(status_code=404, detail="Not Found") from exc
            if candidate.is_file():
                if norm.startswith("assets/"):
                    return FileResponse(
                        candidate,
                        headers={"Cache-Control": "public, max-age=31536000, immutable"},
                    )
                if norm == "index.html":
                    return FileResponse(
                        candidate,
                        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
                    )
                return FileResponse(candidate)
        return FileResponse(
            index_file,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    return app


app = create_app()
