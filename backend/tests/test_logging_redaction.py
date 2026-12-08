from __future__ import annotations

import asyncio
from contextlib import ExitStack
import copy
import io
import logging
import logging.config
import os
import socket
import subprocess
import sys
import time
import traceback
from pathlib import Path

from alembic import command as alembic_cmd
from alembic.config import Config as AlembicConfig
from cryptography.fernet import Fernet
import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.orm import sessionmaker
import uvicorn.config

from app import logging_config, serve as serve_mod
from app.config import Settings, get_settings
from app.database.session import build_engine
from app.main import SecurityHeadersAndAccessLogMiddleware, _shutdown_step, create_app
from app.models.user import User
from app.services import video_service
from app.services.seed_service import seed_initial_data
from tests.test_phase10a_browser_playwright import _write_cert


def _isolated_settings(tmp_path: Path, *, db_url: str = "sqlite:///:memory:") -> Settings:
    return Settings(
        DATABASE_URL=db_url,
        JWT_SECRET="logging-redaction-test-jwt-secret-32chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        LOG_DIR=str(tmp_path / "logs"),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
    )


def _install_strict_handle_error(handler: logging.Handler, errors: list[BaseException]) -> None:
    def _fail_on_error(record: logging.LogRecord) -> None:
        _exc_type, exc_val, _tb = sys.exc_info()
        errors.append(exc_val if exc_val is not None else RuntimeError(f"Logging error on {record!r}"))

    handler.handleError = _fail_on_error  # type: ignore[method-assign]


def test_uvicorn_access_and_bearer_redaction_through_console_and_file_handlers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logging_config, "_CONFIGURED_LOG_FILE", None)
    orig_dict = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    logging.config.dictConfig(orig_dict)

    settings = _isolated_settings(tmp_path)
    log_file = logging_config.configure_logging(settings)
    assert log_file is not None

    root_logger = logging.getLogger()
    uv_access_logger = logging.getLogger("uvicorn.access")

    file_handler = next(
        h for h in root_logger.handlers if getattr(h, "_publivex_managed_file", False)
    )
    console_handler = next(
        h for h in root_logger.handlers if getattr(h, "_publivex_managed_console", False)
    )
    uv_console_handler = uv_access_logger.handlers[0]

    pv_console_buf = io.StringIO()
    uv_console_buf = io.StringIO()
    orig_pv_stream = console_handler.stream
    orig_uv_stream = uv_console_handler.stream
    errors: list[BaseException] = []

    try:
        console_handler.setStream(pv_console_buf)
        uv_console_handler.setStream(uv_console_buf)
        for h in (file_handler, console_handler, uv_console_handler):
            _install_strict_handle_error(h, errors)

        # (a) Feed Uvicorn-style 5-tuple access record containing ?ticket=abc123
        access_args = ("::1:0", "GET", "/api/videos/19/stream?ticket=abc123", "1.1", 206)
        access_rec = uv_access_logger.makeRecord(
            name="uvicorn.access",
            level=logging.INFO,
            fn="uvicorn",
            lno=1,
            msg='%s - "%s %s HTTP/%s" %d',
            args=access_args,
            exc_info=None,
        )
        uv_console_handler.handle(access_rec)
        assert access_rec.args == access_args
        assert isinstance(access_rec.args, tuple) and len(access_rec.args) == 5

        console_handler.handle(access_rec)
        file_handler.handle(access_rec)
        assert access_rec.args == access_args

        # Also test Bearer token across both single-arg access record and formatted %s arg
        bearer_access_rec = uv_access_logger.makeRecord(
            name="uvicorn.access",
            level=logging.INFO,
            fn="uvicorn",
            lno=1,
            msg='%s - "%s %s HTTP/%s" %d',
            args=("127.0.0.1:5000", "GET", "/api/system/health Authorization=Bearer secretBearerTok99", "1.1", 200),
            exc_info=None,
        )
        uv_console_handler.handle(bearer_access_rec)
        console_handler.handle(bearer_access_rec)
        file_handler.handle(bearer_access_rec)

        split_bearer_rec = logging.getLogger("app.test").makeRecord(
            name="app.test",
            level=logging.WARNING,
            fn="test",
            lno=1,
            msg="Header Authorization: Bearer %s failed check",
            args=("SplitBearerSecret77",),
            exc_info=None,
        )
        console_handler.handle(split_bearer_rec)
        file_handler.handle(split_bearer_rec)
        assert split_bearer_rec.args == ("SplitBearerSecret77",)

        file_handler.flush()
        uv_out = uv_console_buf.getvalue()
        pv_out = pv_console_buf.getvalue()
        file_out = log_file.read_text(encoding="utf-8")

        assert errors == [], f"Unexpected logging errors: {errors}"
        for output in (uv_out, pv_out, file_out):
            assert "abc123" not in output
            assert "secretBearerTok99" not in output
            assert "SplitBearerSecret77" not in output
            assert "/api/videos/19/stream?ticket=[REDACTED] HTTP/1.1" in output
            assert "Bearer [REDACTED]" in output
        assert '::1:0 - "GET /api/videos/19/stream?ticket=[REDACTED] HTTP/1.1" 206 Partial Content' in uv_out
        assert '::1:0 - "GET /api/videos/19/stream?ticket=[REDACTED] HTTP/1.1" 206' in pv_out
        assert '::1:0 - "GET /api/videos/19/stream?ticket=[REDACTED] HTTP/1.1" 206' in file_out
    finally:
        console_handler.setStream(orig_pv_stream)
        uv_console_handler.setStream(orig_uv_stream)


def test_websocket_handshake_and_unusual_args_redaction_without_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logging_config, "_CONFIGURED_LOG_FILE", None)
    logging.config.dictConfig(copy.deepcopy(uvicorn.config.LOGGING_CONFIG))

    settings = _isolated_settings(tmp_path)
    log_file = logging_config.configure_logging(settings)
    assert log_file is not None

    root_logger = logging.getLogger()
    uv_access = logging.getLogger("uvicorn.access")
    uv_error = logging.getLogger("uvicorn.error")

    file_handler = next(
        h for h in root_logger.handlers if getattr(h, "_publivex_managed_file", False)
    )
    console_handler = next(
        h for h in root_logger.handlers if getattr(h, "_publivex_managed_console", False)
    )
    uv_access_handler = uv_access.handlers[0]
    uv_default_handler = logging.getLogger("uvicorn").handlers[0]

    pv_buf = io.StringIO()
    uv_acc_buf = io.StringIO()
    uv_def_buf = io.StringIO()
    orig_pv = console_handler.stream
    orig_uv_acc = uv_access_handler.stream
    orig_uv_def = uv_default_handler.stream
    errors: list[BaseException] = []

    try:
        console_handler.setStream(pv_buf)
        uv_access_handler.setStream(uv_acc_buf)
        uv_default_handler.setStream(uv_def_buf)
        for h in (file_handler, console_handler, uv_access_handler, uv_default_handler):
            _install_strict_handle_error(h, errors)

        # WebSocket HTTP upgrade handshake on uvicorn.access (5-tuple)
        ws_access_rec = uv_access.makeRecord(
            name="uvicorn.access",
            level=logging.INFO,
            fn="ws",
            lno=10,
            msg='%s - "%s %s HTTP/%s" %d',
            args=("10.250.27.51:55512", "GET", "/ws/status?ticket=wsUpgradeSecret1", "1.1", 101),
            exc_info=None,
        )
        uv_access_handler.handle(ws_access_rec)
        console_handler.handle(ws_access_rec)
        file_handler.handle(ws_access_rec)

        # WebSocket accepted line with 3-tuple and color_message extra on uvicorn.error
        ws_msg_rec = uv_error.makeRecord(
            name="uvicorn.error",
            level=logging.INFO,
            fn="ws",
            lno=20,
            msg="WebSocket %s %s",
            args=("/ws/frames/4?ticket=wsFrameSecret2", "[accepted]"),
            exc_info=None,
            extra={"color_message": "WebSocket \x1b[1m%s\x1b[0m %s"},
        )
        uv_default_handler.handle(ws_msg_rec)
        console_handler.handle(ws_msg_rec)
        file_handler.handle(ws_msg_rec)

        # Unusual args: dict mapping
        dict_rec = logging.LogRecord(
            name="app.unusual",
            level=logging.INFO,
            pathname="u.py",
            lineno=1,
            msg="Map GET %(path)s auth=%(auth)s",
            args={"path": "/ws/mobile?ticket=dictTickSecret3", "auth": "Bearer dictBearSecret4"},  # type: ignore[arg-type]
            exc_info=None,
        )
        assert logging_config._REDACTOR.filter(dict_rec) is True
        assert isinstance(dict_rec.args, dict)
        uv_default_handler.handle(dict_rec)
        console_handler.handle(dict_rec)
        file_handler.handle(dict_rec)

        # Unusual args: empty args tuple with literal % sign and password=%-free message
        pct_rec = logging.LogRecord(
            name="app.unusual",
            level=logging.INFO,
            pathname="u.py",
            lineno=2,
            msg="Upload 100% finished ?ticket=pctTickSecret5 password=PctPassword6!",
            args=(),
            exc_info=None,
        )
        uv_default_handler.handle(pct_rec)
        console_handler.handle(pct_rec)
        file_handler.handle(pct_rec)

        # Unusual args: heterogeneous tuple (non-str object, int, None, str)
        mixed_rec = logging.LogRecord(
            name="app.unusual",
            level=logging.INFO,
            pathname="u.py",
            lineno=3,
            msg="Obj=%r code=%d extra=%s flag=%s",
            args=({"k": 1}, 42, "rtsp://u:MixedRtspPass7@cam/stream", None),
            exc_info=None,
        )
        uv_default_handler.handle(mixed_rec)
        console_handler.handle(mixed_rec)
        file_handler.handle(mixed_rec)

        # Unusual args: non-string msg
        int_rec = logging.LogRecord(
            name="app.unusual",
            level=logging.INFO,
            pathname="u.py",
            lineno=4,
            msg=123456,  # type: ignore[arg-type]
            args=(),
            exc_info=None,
        )
        uv_default_handler.handle(int_rec)
        console_handler.handle(int_rec)
        file_handler.handle(int_rec)

        file_handler.flush()
        acc_text = uv_acc_buf.getvalue()
        def_text = uv_def_buf.getvalue()
        pv_text = pv_buf.getvalue()
        file_text = log_file.read_text(encoding="utf-8")

        assert errors == [], f"Unexpected logging errors: {errors}"
        assert '10.250.27.51:55512 - "GET /ws/status?ticket=[REDACTED] HTTP/1.1" 101 Switching Protocols' in acc_text
        for secret in (
            "wsUpgradeSecret1",
            "wsFrameSecret2",
            "dictTickSecret3",
            "dictBearSecret4",
            "pctTickSecret5",
            "PctPassword6!",
            "MixedRtspPass7",
        ):
            assert secret not in acc_text
            assert secret not in def_text
            assert secret not in pv_text
            assert secret not in file_text
        assert "[REDACTED]" in acc_text
        assert "[REDACTED]" in def_text
        assert "[REDACTED]" in pv_text
        assert "[REDACTED]" in file_text
        assert "123456" in file_text
    finally:
        console_handler.setStream(orig_pv)
        uv_access_handler.setStream(orig_uv_acc)
        uv_default_handler.setStream(orig_uv_def)


def test_injected_secrets_in_messages_and_exceptions_are_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logging_config, "_CONFIGURED_LOG_FILE", None)
    logging.config.dictConfig(copy.deepcopy(uvicorn.config.LOGGING_CONFIG))
    settings = _isolated_settings(tmp_path)
    log_file = logging_config.configure_logging(settings)
    assert log_file is not None

    root_logger = logging.getLogger()
    file_handler = next(
        h for h in root_logger.handlers if getattr(h, "_publivex_managed_file", False)
    )
    console_handler = next(
        h for h in root_logger.handlers if getattr(h, "_publivex_managed_console", False)
    )
    pv_buf = io.StringIO()
    orig_pv = console_handler.stream
    errors: list[BaseException] = []
    fernet_blob = Fernet.generate_key().decode("utf-8")
    fake_fernet_tok = "gAAAAABnTestFernetPayload1234567890abcdef=="
    fake_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"

    try:
        console_handler.setStream(pv_buf)
        _install_strict_handle_error(console_handler, errors)
        _install_strict_handle_error(file_handler, errors)

        try:
            raise RuntimeError(
                f"Exc fail ?ticket=ExcTicketSecret99 password=ExcPassSecret88! rtsp://cam:ExcRtspPass77@10.0.0.9/live jwt={fake_jwt}"
            )
        except RuntimeError:
            rec = logging.getLogger("app.exc").makeRecord(
                name="app.exc",
                level=logging.ERROR,
                fn="exc.py",
                lno=55,
                msg="Failed call Bearer %s token=%s secret_key=%s",
                args=("ExcBearerSecret66", fake_fernet_tok, fernet_blob),
                exc_info=sys.exc_info(),
            )

        console_handler.handle(rec)
        file_handler.handle(rec)
        file_handler.flush()

        console_text = pv_buf.getvalue()
        file_text = log_file.read_text(encoding="utf-8")
        assert errors == []
        for secret in (
            "ExcTicketSecret99",
            "ExcPassSecret88!",
            "ExcRtspPass77",
            "ExcBearerSecret66",
            "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
            "gAAAAABnTestFernetPayload",
            fernet_blob,
        ):
            assert secret not in console_text
            assert secret not in file_text
            assert secret not in (rec.exc_text or "")
        assert "[REDACTED]" in console_text
        assert "[REDACTED_JWT]" in console_text
        assert "[REDACTED_TOKEN]" in console_text
        assert "[REDACTED]" in file_text
    finally:
        console_handler.setStream(orig_pv)


def test_app_serve_subprocess_range_stream_ticket_no_logging_error_and_redacted(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    backend_dir = repo_root / "backend"
    fixtures_video = backend_dir / "tests" / "fixtures" / "video"
    clip_candidates = [p for p in fixtures_video.glob("*.mp4") if p.is_file()]
    if not clip_candidates:
        pytest.skip("No sample mp4 fixture in backend/tests/fixtures/video")
    sample_clip = clip_candidates[0]

    db_file = tmp_path / "serve_log_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cmd.upgrade(alembic_cfg, "head")

    jwt_secret = "serve-log-redaction-jwt-secret-min-32chars"
    sec_key = Fernet.generate_key().decode("utf-8")
    bio_key = Fernet.generate_key().decode("utf-8")
    log_dir = tmp_path / "logs"
    storage_dir = tmp_path / "storage"
    settings = Settings(
        DATABASE_URL=db_url,
        JWT_SECRET=jwt_secret,
        SECRETS_ENCRYPTION_KEY=sec_key,
        BIOMETRIC_ENCRYPTION_KEY=bio_key,
        STORAGE_ROOT=str(storage_dir),
        LOG_DIR=str(log_dir),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
    )
    engine = build_engine(db_url, settings=settings)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL() as db:
        seed_initial_data(db, settings)
        db.execute(update(User).values(must_change_password=False))
        db.commit()
    engine.dispose()

    cert_file = tmp_path / "srv_cert.pem"
    key_file = tmp_path / "srv_key.pem"
    _write_cert(cert_file, key_file)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": db_url,
            "JWT_SECRET": jwt_secret,
            "SECRETS_ENCRYPTION_KEY": sec_key,
            "BIOMETRIC_ENCRYPTION_KEY": bio_key,
            "STORAGE_ROOT": str(storage_dir),
            "LOG_DIR": str(log_dir),
            "HOST": "127.0.0.1",
            "PORT": str(port),
            "TLS_CERT_FILE": str(cert_file),
            "TLS_KEY_FILE": str(key_file),
            "DEBUG_DOCS": "false",
            "DEPLOYMENT_MODE": "demo",
            "PYTHONPATH": f"{repo_root};{backend_dir}",
        }
    )

    out_path = tmp_path / "app_serve_stdout.log"
    err_path = tmp_path / "app_serve_stderr.log"
    out_fh = out_path.open("w", encoding="utf-8")
    err_fh = err_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "app.serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--allow-missing-static",
            "--access-log",
        ],
        cwd=str(backend_dir),
        env=env,
        stdout=out_fh,
        stderr=err_fh,
        text=True,
    )

    base_url = f"https://127.0.0.1:{port}"
    issued_ticket = ""
    try:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            assert proc.poll() is None, f"app.serve exited early: {err_path.read_text(encoding='utf-8', errors='replace')}"
            try:
                if httpx.get(f"{base_url}/api/system/health", verify=False, timeout=2.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.2)

        with httpx.Client(base_url=base_url, verify=False, timeout=10.0) as client:
            login_resp = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
            assert login_resp.status_code == 200, login_resp.text
            hdr = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

            with sample_clip.open("rb") as fh:
                up = client.post(
                    "/api/videos/upload",
                    headers=hdr,
                    files={"file": (sample_clip.name, fh, "video/mp4")},
                    data={"title": "Range Ticket Redact Clip"},
                )
            assert up.status_code == 201, up.text
            media_id = int(up.json()["id"])

            t_resp = client.post(f"/api/videos/{media_id}/playback-ticket", headers=hdr)
            assert t_resp.status_code == 200, t_resp.text
            issued_ticket = t_resp.json()["ticket"]
            assert len(issued_ticket) >= 12

            rng_resp = client.get(
                f"/api/videos/{media_id}/stream?ticket={issued_ticket}",
                headers={"Range": "bytes=0-127"},
            )
            assert rng_resp.status_code == 206, rng_resp.text
            assert len(rng_resp.content) == 128
            assert rng_resp.headers.get("X-Content-Type-Options") == "nosniff"

            # Wait briefly for the post-response access-log coroutine & file buffer to flush before terminating on Windows
            flush_deadline = time.monotonic() + 5.0
            stream_log_line = f"GET /api/videos/{media_id}/stream -> 206"
            while time.monotonic() < flush_deadline:
                cur_log = (log_dir / "publivex.log").read_text(encoding="utf-8", errors="replace") if (log_dir / "publivex.log").is_file() else ""
                if stream_log_line in cur_log:
                    break
                time.sleep(0.05)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        out_fh.close()
        err_fh.close()

    stdout_txt = out_path.read_text(encoding="utf-8", errors="replace")
    stderr_txt = err_path.read_text(encoding="utf-8", errors="replace")
    log_txt = (log_dir / "publivex.log").read_text(encoding="utf-8", errors="replace")

    for blob_name, blob in (("stdout", stdout_txt), ("stderr", stderr_txt), ("publivex.log", log_txt)):
        assert "--- Logging error ---" not in blob, f"Logging error found in {blob_name}:\n{blob}"
        assert "not enough values to unpack" not in blob, f"Unpack error found in {blob_name}:\n{blob}"
        if issued_ticket:
            assert issued_ticket not in blob, f"Raw ticket leaked into {blob_name}:\n{blob}"
    assert "ticket=[REDACTED]" in stdout_txt, f"Expected redacted uvicorn.access line in stdout:\n{stdout_txt}"
    assert f"GET /api/videos/{media_id}/stream -> 206" in log_txt


def test_pure_asgi_middleware_removes_base_http_middleware_from_streaming_stack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixtures_video = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "video"
    clip_candidates = [p for p in fixtures_video.glob("*.mp4") if p.is_file()]
    if not clip_candidates:
        pytest.skip("No sample mp4 fixture in backend/tests/fixtures/video")
    sample_clip = clip_candidates[0]

    db_file = tmp_path / "pure_asgi.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    alembic_cfg = AlembicConfig(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "app" / "database" / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cmd.upgrade(alembic_cfg, "head")

    settings = _isolated_settings(tmp_path, db_url=db_url)
    engine = build_engine(db_url, settings=settings)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL() as db:
        seed_initial_data(db, settings)
        db.execute(update(User).values(must_change_password=False))
        db.commit()
    engine.dispose()

    app = create_app(custom_settings=settings)
    assert any(m.cls is SecurityHeadersAndAccessLogMiddleware for m in app.user_middleware)
    assert all("BaseHTTPMiddleware" not in repr(m.cls) for m in app.user_middleware)

    layers: list[str] = []
    cur_layer: object | None = app.build_middleware_stack()
    while cur_layer is not None:
        layers.append(f"{type(cur_layer).__module__}.{type(cur_layer).__name__}")
        cur_layer = getattr(cur_layer, "app", None)
    assert "app.main.SecurityHeadersAndAccessLogMiddleware" in layers
    assert all("starlette.middleware.base" not in layer for layer in layers)

    captured_handler_stacks: list[list[str]] = []
    captured_stream_stacks: list[list[str]] = []
    middleware_seen_paths: list[str] = []
    orig_resolve = video_service.resolve_stream_media_for_user
    orig_iter = video_service._iter_file_range
    orig_mw_call = SecurityHeadersAndAccessLogMiddleware.__call__

    async def _spied_mw_call(self, scope, receive, send):
        if scope.get("type") == "http":
            middleware_seen_paths.append(str(scope.get("path") or ""))
        return await orig_mw_call(self, scope, receive, send)

    def _spied_resolve(*args, **kwargs):
        captured_handler_stacks.append([frame.filename.replace("\\", "/") for frame in traceback.extract_stack()])
        return orig_resolve(*args, **kwargs)

    def _spied_iter(file_path: Path, start: int, length: int):
        captured_stream_stacks.append([frame.filename.replace("\\", "/") for frame in traceback.extract_stack()])
        return orig_iter(file_path, start, length)

    monkeypatch.setattr(SecurityHeadersAndAccessLogMiddleware, "__call__", _spied_mw_call)
    monkeypatch.setattr(video_service, "resolve_stream_media_for_user", _spied_resolve)
    monkeypatch.setattr(video_service, "_iter_file_range", _spied_iter)

    async def _run_streaming_request() -> tuple[int, dict[str, str], bytes]:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                tok = (await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})).json()["access_token"]
                hdr = {"Authorization": f"Bearer {tok}"}
                with sample_clip.open("rb") as fh:
                    up = await client.post(
                        "/api/videos/upload",
                        headers=hdr,
                        files={"file": (sample_clip.name, fh, "video/mp4")},
                        data={"title": "ASGI Stack Clip"},
                    )
                assert up.status_code == 201, up.text
                mid = int(up.json()["id"])
                t_resp = await client.post(f"/api/videos/{mid}/playback-ticket", headers=hdr)
                ticket = t_resp.json()["ticket"]
                res = await client.get(
                    f"/api/videos/{mid}/stream?ticket={ticket}",
                    headers={"Range": "bytes=0-63"},
                )
                return res.status_code, dict(res.headers), res.content

    status_code, headers, content = asyncio.run(_run_streaming_request())
    assert status_code == 206
    assert len(content) == 64
    assert headers.get("x-content-type-options") == "nosniff"
    assert "content-security-policy" in {k.lower() for k in headers}
    assert any(p.endswith("/stream") for p in middleware_seen_paths)
    assert len(captured_handler_stacks) >= 1
    assert len(captured_stream_stacks) >= 1
    handler_frames = "\n".join(captured_handler_stacks[0])
    stream_frames = "\n".join(captured_stream_stacks[0])
    assert "starlette/middleware/base.py" not in handler_frames
    assert "starlette/middleware/base.py" not in stream_frames


def test_graceful_shutdown_timeout_and_uvicorn_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Bounded async shutdown helper must not hang indefinitely if one teardown step stalls.
    async def _check_shutdown_bounds() -> None:
        async def _stalled() -> None:
            await asyncio.sleep(30.0)

        t0 = time.monotonic()
        await _shutdown_step("stalled_test_component", _stalled(), timeout=0.05)
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0

    asyncio.run(_check_shutdown_bounds())

    # Verify app.serve configures uvicorn.Config with bounded timeout_graceful_shutdown
    captured_cfg: list[object] = []

    class _FakeServer:
        def __init__(self, cfg: object) -> None:
            captured_cfg.append(cfg)

        def run(self) -> None:
            return None

    monkeypatch.setattr(serve_mod.uvicorn, "Server", _FakeServer)
    settings = _isolated_settings(tmp_path, db_url="sqlite:///:memory:")
    monkeypatch.setattr(serve_mod, "get_settings", lambda: settings)
    rc = serve_mod.main(["--host", "127.0.0.1", "--port", "8443", "--allow-missing-static"])
    assert rc == 0
    assert len(captured_cfg) == 1
    assert getattr(captured_cfg[0], "timeout_graceful_shutdown", None) == 5
