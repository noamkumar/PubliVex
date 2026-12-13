from __future__ import annotations

from contextlib import asynccontextmanager
import asyncio
import logging
import os
import sys
import threading
import time
from typing import Any, Callable

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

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
    mobile,
    monitor,
    persons,
    processing,
    reports,
    security_check as security_check_api,
    settings as settings_api,
    timeline,
    users,
    videos,
    ws,
)
from app.config import Settings, get_settings, validate_security_settings
from app.database import backend as db_backend
from app.database.session import build_engine, get_db, get_engine, get_session_factory
from app.errors import AppError
from app.logging_config import configure_logging
from app.services import (
    alert_service,
    analytics_service,
    authorization_service,
    mobile_service,
    processing_service,
    security_check_service,
)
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


async def _shutdown_step(label: str, coro: Any, *, timeout: float = 12.0) -> None:
    try:
        await asyncio.wait_for(coro, timeout=timeout)
    except asyncio.TimeoutError:
        logger.warning("Graceful shutdown step %s timed out after %.1fs; continuing cleanup.", label, timeout)
    except Exception:
        logger.exception("Graceful shutdown step %s failed.", label)


class GracefulShutdownMiddleware:
    """Pure ASGI wrapper suppressing asyncio.CancelledError only when app shutdown is signaled."""

    def __init__(self, app: ASGIApp, *, is_shutting_down: Callable[[], bool]) -> None:
        self.app = app
        self.is_shutting_down = is_shutting_down

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope.get("type")
        if scope_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        response_started = False
        response_complete = False

        async def _tracked_send(message: Message) -> None:
            nonlocal response_started, response_complete
            msg_type = message.get("type")
            if msg_type == "http.response.start":
                response_started = True
            elif msg_type == "http.response.body" and not message.get("more_body", False):
                response_complete = True
            await send(message)

        target_send = _tracked_send if scope_type == "http" else send
        try:
            await self.app(scope, receive, target_send)
        except asyncio.CancelledError:
            if not self.is_shutting_down():
                raise
            if scope_type == "http":
                try:
                    if not response_started:
                        await asyncio.wait_for(
                            send({"type": "http.response.start", "status": 503, "headers": []}),
                            timeout=0.05,
                        )
                        await asyncio.wait_for(
                            send({"type": "http.response.body", "body": b"", "more_body": False}),
                            timeout=0.05,
                        )
                    elif not response_complete:
                        await asyncio.wait_for(
                            send({"type": "http.response.body", "body": b"", "more_body": False}),
                            timeout=0.05,
                        )
                except Exception:
                    pass
            return


def trigger_app_shutdown(app: FastAPI) -> None:
    """Mark app-level and runtime shutting_down flags safely from signal handlers or lifespan."""
    flag: threading.Event | None = getattr(app.state, "shutting_down_flag", None)
    if flag is not None:
        flag.set()
    rt = getattr(app.state, "mobile_runtime", None)
    if rt is not None and hasattr(rt, "signal_shutdown"):
        rt.signal_shutdown()
    ev: asyncio.Event | None = getattr(app.state, "shutting_down", None)
    if ev is not None:
        loop: asyncio.AbstractEventLoop | None = getattr(app.state, "_shutting_down_loop", None)
        if loop is not None and loop.is_running():
            try:
                if loop is asyncio.get_running_loop():
                    ev.set()
                else:
                    loop.call_soon_threadsafe(ev.set)
            except RuntimeError:
                loop.call_soon_threadsafe(ev.set)
        else:
            ev.set()


class SecurityHeadersAndAccessLogMiddleware:
    """Pure ASGI middleware applying security headers and access logging without BaseHTTPMiddleware buffering."""

    _CSP = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self' ws: wss:; "
        "frame-ancestors 'none'; object-src 'none'; base-uri 'self'"
    )

    def __init__(self, app: ASGIApp, *, settings: Settings) -> None:
        self.app = app
        self.settings = settings
        self.access_logger = logging.getLogger("publivex.access")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        t0 = time.perf_counter()
        method = str(scope.get("method") or "")
        path = str(scope.get("path") or "")
        scheme = str(scope.get("scheme") or "http").lower()
        status_code: int | None = None
        logged = False

        def _emit_access_log(code: int) -> None:
            nonlocal logged
            if not logged:
                logged = True
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                if elapsed_ms > 300.0:
                    self.access_logger.warning(
                        "slow_request method=%s path=%s status=%s elapsed_ms=%.1f",
                        method,
                        path,
                        code,
                        elapsed_ms,
                    )
                else:
                    self.access_logger.info(
                        "%s %s -> %s (%.1fms)",
                        method,
                        path,
                        code,
                        elapsed_ms,
                    )

        async def send_with_security_headers(message: Message) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 200))
                headers = MutableHeaders(scope=message)
                headers.setdefault("Content-Security-Policy", self._CSP)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault(
                    "Permissions-Policy",
                    "camera=(self), microphone=(), geolocation=()",
                )
                headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
                headers.setdefault("X-Frame-Options", "DENY")
                if path.startswith("/api/"):
                    headers.setdefault("Cache-Control", "no-store")
                if self.settings.HSTS_ENABLED and (
                    scheme == "https" or bool(self.settings.TLS_CERT_FILE.strip())
                ):
                    headers.setdefault(
                        "Strict-Transport-Security",
                        "max-age=31536000; includeSubDomains",
                    )
            await send(message)

        try:
            await self.app(scope, receive, send_with_security_headers)
        finally:
            _emit_access_log(status_code if status_code is not None else 500)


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
        try:
            runtime.set_event_loop(asyncio.get_running_loop())
            _app.state._shutting_down_loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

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
                await runtime.retention_worker.reconcile_on_startup_async()

        preload_task: asyncio.Task[Any] | None = None
        if active_settings.FACE_PRELOAD:
            async def _preload_face_engine() -> None:
                try:
                    await runtime.run_blocking(runtime.face_engine.start, preload=True)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Face engine preload failed: %s", exc)

            preload_task = asyncio.create_task(_preload_face_engine(), name="publivex-face-preload")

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
            trigger_app_shutdown(_app)
            step_grace = max(1.5, min(float(active_settings.SHUTDOWN_GRACE_SECONDS), 5.0))
            if preload_task is not None and not preload_task.done():
                preload_task.cancel()
                try:
                    await asyncio.wait_for(preload_task, timeout=min(1.5, step_grace))
                except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                    pass
            if getattr(runtime, "health_monitor", None) is not None:
                await _shutdown_step("health_monitor.stop", runtime.health_monitor.stop(), timeout=step_grace)
            await _shutdown_step("session_guard.stop", runtime.session_guard.stop(), timeout=step_grace)
            if getattr(runtime, "retention_worker", None) is not None:
                await _shutdown_step("retention_worker.stop", runtime.retention_worker.stop(), timeout=step_grace)
            await _shutdown_step(
                "stream_manager.stop_all",
                runtime.stream_manager.stop_all(reason="server_shutdown"),
                timeout=step_grace,
            )
            if getattr(runtime, "analysis_scheduler", None) is not None:
                await _shutdown_step("analysis_scheduler.stop", runtime.analysis_scheduler.stop(), timeout=step_grace)
            await _shutdown_step("frame_hub.close_all", runtime.frame_hub.close_all(), timeout=step_grace)
            await _shutdown_step(
                "gateway.stop",
                runtime.gateway.stop(reason="server_shutdown"),
                timeout=step_grace,
            )
            await _shutdown_step("status_hub.close_all", runtime.status_hub.close_all(), timeout=step_grace)
            await _shutdown_step(
                "face_engine.close",
                runtime.run_blocking(runtime.face_engine.close),
                timeout=min(4.0, step_grace),
            )
            runtime.shutdown_executor()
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
    app.state.shutting_down = runtime.shutting_down
    app.state.shutting_down_flag = runtime.shutting_down_flag

    if custom_settings is not None:
        app.dependency_overrides[get_settings] = lambda: custom_settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=active_settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(
        SecurityHeadersAndAccessLogMiddleware,
        settings=active_settings,
    )
    app.add_middleware(
        GracefulShutdownMiddleware,
        is_shutting_down=lambda: bool(
            app.state.shutting_down.is_set() or app.state.shutting_down_flag.is_set()
        ),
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
    app.include_router(auth.admin_router)
    app.include_router(users.router)
    app.include_router(facilities.router)
    app.include_router(cameras.router)
    app.include_router(videos.router)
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
        rt = request.app.state.mobile_runtime
        return analytics_service.build_system_health_payload(db, rt)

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
