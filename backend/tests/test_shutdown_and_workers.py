from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from typing import Any

from alembic import command as alembic_cmd
from alembic.config import Config as AlembicConfig
import cv2
from cryptography.fernet import Fernet
import httpx
import numpy as np
import psutil
import pytest
from sqlalchemy import update
from sqlalchemy.orm import sessionmaker
import websockets

from ai_engine.worker import FakeFaceEngine
from app import serve as serve_mod
from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine
from app.main import GracefulShutdownMiddleware, create_app
from app.models.camera import MediaObject
from app.models.user import User
from app.services import alert_service, mobile_service, retention_service, video_service
from app.services.alert_service import CameraHealthMonitor
from app.services.analysis.event_writer import CandidateWriteTask, EventWriter
from app.services.analysis.gallery_cache import GalleryCache
from app.services.analysis.scheduler import AnalysisScheduler
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.background_worker import OwnedDaemonExecutor, WorkerStoppedError
from app.services.retention_service import RetentionWorker, purge_pending_media_sync
from app.services.seed_service import seed_initial_data
from app.services.session_guard import SessionGuard
from app.storage import build_media_store
from camera_engine.frame_bus import BackpressurePolicy, FrameBus, FrameConsumer
from camera_engine.frame_packet import FramePacket
from camera_engine.mobile.gateway import MobileGatewayConfig, MobileStreamManager
from camera_engine.mobile.sampler import MobileSlotSampler
from camera_engine.stream_manager import IngestConfig, StreamManager
from tests.test_phase10a_browser_playwright import _write_cert

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def _isolated_settings(tmp_path: Path, *, db_url: str = "sqlite:///:memory:") -> Settings:
    return Settings(
        DATABASE_URL=db_url,
        JWT_SECRET="shutdown-test-jwt-secret-min-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        LOG_DIR=str(tmp_path / "logs"),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
        HEALTH_MONITOR_INTERVAL_SECONDS=0.2,
        SESSION_GUARD_INTERVAL_SECONDS=0.2,
        RETENTION_PURGE_INTERVAL_SECONDS=5,
        FACE_PRELOAD=False,
    )


def _setup_migrated_db(tmp_path: Path) -> tuple[str, Settings]:
    db_file = tmp_path / "shutdown_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    alembic_cfg = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "app" / "database" / "alembic"))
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
    return db_url, settings


def _make_multi_chunk_mp4(out_path: Path, *, frames: int = 36) -> Path:
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(out_path), fourcc, 6.0, (640, 480))
    rng = np.random.default_rng(7)
    for idx in range(frames):
        frame = rng.integers(0, 255, size=(480, 640, 3), dtype=np.uint8)
        cv2.putText(frame, f"F{idx}", (20, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
        writer.write(frame)
    writer.release()
    return out_path


@pytest.mark.parametrize("slow_retention_tick", [False, True])
def test_app_serve_ctrl_break_exits_cleanly_under_active_streams_and_processing(
    tmp_path: Path, slow_retention_tick: bool
) -> None:
    """Reproduce real shutdown workload (2 slow Range streams + active processing + 2 WS + retention) and verify single CTRL_BREAK exit."""
    db_url, settings = _setup_migrated_db(tmp_path)
    cert_file = tmp_path / "cert.pem"
    key_file = tmp_path / "key.pem"
    _write_cert(cert_file, key_file)

    clip_path = _make_multi_chunk_mp4(tmp_path / "slow.mp4", frames=75)

    port = _free_port()
    hard_timeout = 12.0
    grace_seconds = 5.0
    tick_flag = tmp_path / "slow_retention_entered.flag"

    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": db_url,
            "JWT_SECRET": settings.JWT_SECRET,
            "SECRETS_ENCRYPTION_KEY": settings.SECRETS_ENCRYPTION_KEY,
            "BIOMETRIC_ENCRYPTION_KEY": settings.BIOMETRIC_ENCRYPTION_KEY,
            "STORAGE_ROOT": str(tmp_path / "storage"),
            "LOG_DIR": str(tmp_path / "logs"),
            "HOST": "127.0.0.1",
            "PORT": str(port),
            "TLS_CERT_FILE": str(cert_file),
            "TLS_KEY_FILE": str(key_file),
            "RETENTION_PURGE_INTERVAL_SECONDS": "5",
            "RETENTION_AUTORUN": "false",
            "FACE_PRELOAD": "true",
            "SHUTDOWN_GRACE_SECONDS": str(grace_seconds),
            "SHUTDOWN_HARD_TIMEOUT_SECONDS": str(hard_timeout),
            "TESTING": "1",
            "PYTHONPATH": f"{REPO_ROOT}{os.pathsep}{BACKEND_DIR}",
        }
    )

    if slow_retention_tick:
        runner_code = rf"""
import runpy, sys, time
from pathlib import Path
from app.services.retention_service import RetentionWorker

flag = Path({str(tick_flag)!r})
def _blocking_tick(self):
    flag.write_text("entered", encoding="utf-8")
    time.sleep(25.0)

RetentionWorker._tick_sync = _blocking_tick
sys.argv = ["app.serve", "--host", "127.0.0.1", "--port", "{port}", "--allow-missing-static", "--access-log"]
runpy.run_module("app.serve", run_name="__main__")
"""
        cmd = [sys.executable, "-u", "-c", runner_code]
    else:
        cmd = [
            sys.executable,
            "-u",
            "-m",
            "app.serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--allow-missing-static",
            "--access-log",
        ]

    out_path = tmp_path / "serve_stdout.log"
    err_path = tmp_path / "serve_stderr.log"
    out_fh = out_path.open("w", encoding="utf-8")
    err_fh = err_path.open("w", encoding="utf-8")

    proc = subprocess.Popen(
        cmd,
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=out_fh,
        stderr=err_fh,
        text=True,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )

    base_url = f"https://127.0.0.1:{port}"
    ws_base = f"wss://127.0.0.1:{port}"
    stop_clients = threading.Event()
    stream_conns: list[tuple[httpx.Client, Any]] = []
    ws_threads: list[threading.Thread] = []
    pre_child_pids: list[int] = []

    try:
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(
                    f"app.serve exited prematurely rc={proc.returncode}\n"
                    f"STDERR={err_path.read_text(encoding='utf-8', errors='replace')}"
                )
            try:
                if httpx.get(f"{base_url}/api/system/health", verify=False, timeout=2.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.2)

        with httpx.Client(base_url=base_url, verify=False, timeout=15.0) as client:
            tok = client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "admin123"},
            ).json()["access_token"]
            hdr = {"Authorization": f"Bearer {tok}"}

            fixture_face = BACKEND_DIR / "tests" / "fixtures" / "faces" / "person_a_front_enroll.jpg"
            with fixture_face.open("rb") as f_img:
                reg = client.post(
                    "/api/persons/register",
                    headers=hdr,
                    files={"photo": ("person.jpg", f_img, "image/jpeg")},
                    data={
                        "case_ref": "CASE-SD-1",
                        "display_name": "Shutdown Test Person",
                        "case_type": "missing_child",
                        "authorization_confirmed": "true",
                        "acknowledge_warnings": "true",
                    },
                )
                assert reg.status_code == 201, reg.text

            fac = client.post(
                "/api/facilities",
                headers=hdr,
                json={"name": "Shutdown Site", "facility_type": "custom"},
            ).json()
            loc = client.post(
                f"/api/facilities/{fac['id']}/locations",
                headers=hdr,
                json={"name": "Shutdown Zone", "location_type": "zone"},
            ).json()
            cam = client.post(
                "/api/cameras",
                headers=hdr,
                json={
                    "camera_code": "CAM-SD-1",
                    "name": "Shutdown Cam",
                    "source_type": "CCTV",
                    "source_mode": "RECORDED",
                    "facility_id": fac["id"],
                    "location_id": loc["id"],
                },
            ).json()

            with clip_path.open("rb") as cfh:
                up = client.post(
                    "/api/videos/upload",
                    headers=hdr,
                    files={"file": (clip_path.name, cfh, "video/mp4")},
                    data={"camera_id": str(cam["id"]), "title": "Slow Shutdown Range Video"},
                )
                assert up.status_code == 201, up.text
                media_id = int(up.json()["id"])

            st = client.post(
                f"/api/videos/{media_id}/process",
                headers=hdr,
                json={
                    "camera_id": cam["id"],
                    "sample_fps": 2.0,
                    "playback_speed": 1.0,
                    "recording_time_unknown": True,
                },
            )
            assert st.status_code == 200, st.text

            # Hold two slow video Range responses open (read 1024 bytes and keep stream unclosed)
            for _ in range(2):
                tk = client.post(f"/api/videos/{media_id}/playback-ticket", headers=hdr).json()["ticket"]
                c_slow = httpx.Client(base_url=base_url, verify=False, timeout=20.0)
                ctx = c_slow.stream("GET", f"/api/videos/{media_id}/stream?ticket={tk}", headers={"Range": "bytes=0-"})
                resp = ctx.__enter__()
                assert resp.status_code == 206
                first_chunk = next(resp.iter_raw(chunk_size=1024), b"")
                assert len(first_chunk) > 0
                stream_conns.append((c_slow, ctx))

            notif_tk = client.post("/api/ws-ticket", headers=hdr, json={"purpose": "notifications"}).json()["ticket"]
            frames_tk = client.post(
                "/api/ws-ticket",
                headers=hdr,
                json={"purpose": "frames", "camera_id": cam["id"]},
            ).json()["ticket"]

        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        ws_ready = [threading.Event(), threading.Event()]

        def _ws_holder(url: str, ready_evt: threading.Event) -> None:
            async def _run() -> None:
                try:
                    async with websockets.connect(url, ssl=ssl_ctx) as ws:
                        ready_evt.set()
                        while not stop_clients.is_set():
                            try:
                                await asyncio.wait_for(ws.recv(), timeout=0.4)
                            except asyncio.TimeoutError:
                                pass
                except Exception:
                    ready_evt.set()

            asyncio.run(_run())

        for idx, ws_url in enumerate(
            (
                f"{ws_base}/ws/notifications?ticket={notif_tk}",
                f"{ws_base}/ws/frames/{cam['id']}?ticket={frames_tk}",
            )
        ):
            t = threading.Thread(target=_ws_holder, args=(ws_url, ws_ready[idx]), daemon=True)
            t.start()
            ws_threads.append(t)
        for ev in ws_ready:
            assert ev.wait(timeout=10.0)

        if slow_retention_tick:
            tick_deadline = time.monotonic() + 15.0
            while time.monotonic() < tick_deadline and not tick_flag.exists():
                time.sleep(0.1)
            assert tick_flag.exists(), "RetentionWorker._tick_sync did not enter slow tick before CTRL_BREAK"

        parent_ps = psutil.Process(proc.pid)
        pre_children = parent_ps.children(recursive=True)
        pre_child_pids = [int(c.pid) for c in pre_children]
        assert len(pre_child_pids) >= 1

        # Send ONE CTRL_BREAK_EVENT while all streams, WS, and analysis are live
        t_sig = time.monotonic()
        proc.send_signal(signal.CTRL_BREAK_EVENT)
        rc = proc.wait(timeout=hard_timeout + 3.0)
        elapsed = time.monotonic() - t_sig
        assert rc == 0, f"Expected clean exit code 0, got {rc}"
        assert elapsed <= hard_timeout + 3.0, f"Shutdown took {elapsed:.2f}s (> {hard_timeout + 3.0:.2f}s)"
    finally:
        stop_clients.set()
        for c_slow, ctx in stream_conns:
            try:
                ctx.__exit__(None, None, None)
            except Exception:
                pass
            try:
                c_slow.close()
            except Exception:
                pass
        for t in ws_threads:
            t.join(timeout=2.0)
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        out_fh.close()
        err_fh.close()

    # Zero leftover child processes (psutil)
    deadline_reap = time.monotonic() + 1.5
    while time.monotonic() < deadline_reap:
        if all(not psutil.pid_exists(pid) for pid in pre_child_pids):
            break
        time.sleep(0.05)
    survivors = [pid for pid in pre_child_pids if psutil.pid_exists(pid)]
    assert survivors == [], f"Leftover child process(es) survived shutdown: {survivors}"

    stdout_txt = out_path.read_text(encoding="utf-8", errors="replace")
    stderr_txt = err_path.read_text(encoding="utf-8", errors="replace")
    log_path = tmp_path / "logs" / "publivex.log"
    log_txt = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""

    for name, blob in (("stdout", stdout_txt), ("stderr", stderr_txt), ("publivex.log", log_txt)):
        for forbidden in ("Traceback", "Exception in ASGI application", "CancelledError", "Logging error"):
            assert forbidden not in blob, f"Forbidden text {forbidden!r} found in {name}:\n{blob}"


def test_app_serve_hard_watchdog_terminates_wedged_children_and_exits(tmp_path: Path) -> None:
    """Verify SHUTDOWN_HARD_TIMEOUT_SECONDS watchdog flushes logs, terminates psutil children, logs warning, and exits."""
    db_url, settings = _setup_migrated_db(tmp_path)
    cert_file = tmp_path / "cert.pem"
    key_file = tmp_path / "key.pem"
    _write_cert(cert_file, key_file)
    port = _free_port()
    marker_pid_file = tmp_path / "child_sleep.pid"

    runner_code = rf"""
import runpy, subprocess, sys, time
from pathlib import Path
from app import serve as serve_mod

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path({str(marker_pid_file)!r}).write_text(str(child.pid), encoding="utf-8")

# Force Uvicorn shutdown to appear stalled past SHUTDOWN_HARD_TIMEOUT_SECONDS
orig_main = serve_mod.uvicorn.Server.shutdown
async def _wedged_shutdown(self, sockets=None):
    await __import__("asyncio").sleep(30.0)
serve_mod.uvicorn.Server.shutdown = _wedged_shutdown

sys.argv = ["app.serve", "--host", "127.0.0.1", "--port", "{port}", "--allow-missing-static"]
runpy.run_module("app.serve", run_name="__main__")
"""
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": db_url,
            "JWT_SECRET": settings.JWT_SECRET,
            "SECRETS_ENCRYPTION_KEY": settings.SECRETS_ENCRYPTION_KEY,
            "BIOMETRIC_ENCRYPTION_KEY": settings.BIOMETRIC_ENCRYPTION_KEY,
            "STORAGE_ROOT": str(tmp_path / "storage"),
            "LOG_DIR": str(tmp_path / "logs"),
            "HOST": "127.0.0.1",
            "PORT": str(port),
            "TLS_CERT_FILE": str(cert_file),
            "TLS_KEY_FILE": str(key_file),
            "FACE_PRELOAD": "false",
            "SHUTDOWN_GRACE_SECONDS": "1.0",
            "SHUTDOWN_HARD_TIMEOUT_SECONDS": "2.0",
            "TESTING": "1",
            "PYTHONPATH": f"{REPO_ROOT}{os.pathsep}{BACKEND_DIR}",
        }
    )

    out_path = tmp_path / "wd_stdout.log"
    err_path = tmp_path / "wd_stderr.log"
    out_fh = out_path.open("w", encoding="utf-8")
    err_fh = err_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", runner_code],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=out_fh,
        stderr=err_fh,
        text=True,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    child_pid = None
    try:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if marker_pid_file.is_file():
                try:
                    if httpx.get(f"https://127.0.0.1:{port}/api/system/health", verify=False, timeout=1.5).status_code == 200:
                        break
                except Exception:
                    pass
            time.sleep(0.2)
        child_pid = int(marker_pid_file.read_text(encoding="utf-8").strip())
        assert psutil.pid_exists(child_pid)

        t0 = time.monotonic()
        proc.send_signal(signal.CTRL_BREAK_EVENT)
        rc = proc.wait(timeout=6.0)
        elapsed = time.monotonic() - t0
        assert rc == 0
        assert elapsed <= 5.0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)
        out_fh.close()
        err_fh.close()
        if child_pid and psutil.pid_exists(child_pid):
            try:
                psutil.Process(child_pid).kill()
            except Exception:
                pass

    assert child_pid is not None and not psutil.pid_exists(child_pid)
    log_txt = (tmp_path / "logs" / "publivex.log").read_text(encoding="utf-8", errors="replace")
    assert "SHUTDOWN_HARD_TIMEOUT_SECONDS" in log_txt


def test_app_serve_refuses_reload_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    settings = _isolated_settings(tmp_path)
    monkeypatch.setattr(serve_mod, "get_settings", lambda: settings)
    rc = serve_mod.main(["--reload", "--allow-missing-static"])
    assert rc == 1
    captured = capsys.readouterr()
    assert "--reload" in captured.err


def test_owned_daemon_executor_never_blocks_interpreter_exit() -> None:
    """Confirm python exits immediately even if a task inside OwnedDaemonExecutor is sleeping 30s."""
    code = """
import time
from app.services.background_worker import OwnedDaemonExecutor
ex = OwnedDaemonExecutor(max_workers=1, thread_name_prefix="exit-test")
entered = False
ex.submit(lambda: time.sleep(30.0))
time.sleep(0.1)
ex.shutdown(wait=False, cancel_futures=True)
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{BACKEND_DIR}"
    t0 = time.monotonic()
    res = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(BACKEND_DIR), timeout=5.0)
    assert res.returncode == 0
    assert (time.monotonic() - t0) < 2.0


def test_all_background_workers_stop_under_2s_with_blocking_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify every background worker's stop() finishes in < 2.0s even when its tick is blocked in sleep."""
    monkeypatch.setenv("TESTING", "1")
    db_url, settings = _setup_migrated_db(tmp_path)
    engine = build_engine(db_url, settings=settings)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    store = build_media_store(settings)
    store.ensure_dirs()

    async def _verify_all() -> None:
        # 1. RetentionWorker
        rw_started = threading.Event()
        rw = RetentionWorker(settings=settings.model_copy(update={"RETENTION_PURGE_INTERVAL_SECONDS": 5}), session_factory=SL, store=store)
        rw._tick_sync = lambda: (rw_started.set(), time.sleep(10.0))  # type: ignore[method-assign]
        rw.start()
        # Trigger tick directly inside owned executor to simulate mid-run block
        fut = rw._ensure_executor().submit(rw._tick_sync)

        async def _await_tick() -> None:
            await asyncio.wrap_future(fut)

        rw._task = asyncio.create_task(_await_tick())
        assert await asyncio.to_thread(rw_started.wait, 2.0)
        t0 = time.monotonic()
        await rw.stop()
        assert (time.monotonic() - t0) < 2.0
        assert rw.stop_event.is_set()

        # 2. CameraHealthMonitor
        hm_started = threading.Event()
        hm = CameraHealthMonitor(settings=settings, session_factory=SL)
        hm._evaluate_sync = lambda *_a: (hm_started.set(), time.sleep(10.0), [])[2]  # type: ignore[method-assign]
        hm._settings = settings.model_copy(update={"HEALTH_MONITOR_INTERVAL_SECONDS": 0.1})
        hm.start()
        assert await asyncio.to_thread(hm_started.wait, 2.0)
        t0 = time.monotonic()
        await hm.stop()
        assert (time.monotonic() - t0) < 2.0
        assert hm.stop_event.is_set()

        # 3. SessionGuard
        sg_started = threading.Event()
        gw = MobileStreamManager(config=MobileGatewayConfig())
        sg = SessionGuard(gateway=gw, session_factory=SL, interval_seconds=0.05)

        async def _blocking_check_once() -> int:
            def _slow() -> int:
                sg_started.set()
                time.sleep(10.0)
                return 0

            return await sg._ensure_executor().run(_slow)

        sg.check_once = _blocking_check_once  # type: ignore[method-assign]
        sg.start()
        assert await asyncio.to_thread(sg_started.wait, 2.0)
        t0 = time.monotonic()
        await sg.stop()
        assert (time.monotonic() - t0) < 2.0
        assert sg.stop_event.is_set()

        # 4. EventWriter
        ew_started = threading.Event()
        ew = EventWriter(settings=settings, session_factory=SL, media_store=store)
        ew._write_one_sync = lambda _task: (ew_started.set(), time.sleep(10.0), None)[2]  # type: ignore[method-assign]
        ew.start()
        await ew.enqueue(
            CandidateWriteTask(
                session_id="s-block",
                camera_id=1,
                person_id=1,
                case_ref="C1",
                event_time=datetime.now(timezone.utc),
                first_seen_at=None,
                last_seen_at=None,
                video_pts_ms=0.0,
                timestamp_source="wall",
                ingested_at=datetime.now(timezone.utc),
                similarity_score=0.9,
                threshold_used=0.5,
                second_best_score=None,
                ambiguous=False,
                uncertain=False,
                ambiguity_margin=0.05,
                uncertain_margin=0.05,
                dedup_window_seconds=0.0,
                model_name="fake",
                model_version="1",
                detector_version="det",
                alignment_spec="arcface",
                face_px=64.0,
                det_score=0.95,
                bbox_json={"x1": 0, "y1": 0, "x2": 10, "y2": 10},
                evidence_jpeg=b"\xff\xd8\xff\xd9",
                seen_mono=time.monotonic(),
                source_mode="RECORDED",
            )
        )
        assert await asyncio.to_thread(ew_started.wait, 2.0)
        t0 = time.monotonic()
        await ew.stop()
        assert (time.monotonic() - t0) < 2.0
        assert ew.stop_event.is_set()

        # 5. AnalysisScheduler (with blocking fake engine analyze_frame)
        sch_started = threading.Event()

        class _BlockingFaceEngine(FakeFaceEngine):
            def warmup(self):
                return {"model_name": "fake", "model_version": "1", "dimension": 512}

            def status(self):
                return {"state": "ready", "model_name": "fake", "model_version": "1", "dimension": 512}

            def analyze_frame(self, *args, **kwargs):
                sch_started.set()
                time.sleep(10.0)
                return {"faces": [], "faces_detected": 0, "faces_skipped_cap": 0, "timings_ms": {"total": 1.0}}

        gc = GalleryCache(settings)
        ew2 = EventWriter(settings=settings, session_factory=SL, media_store=store)
        sch = AnalysisScheduler(
            settings=settings,
            session_factory=SL,
            face_engine=_BlockingFaceEngine(),  # type: ignore[arg-type]
            gallery_cache=gc,
            settings_manager=MatchingSettingsManager(settings),
            event_writer=ew2,
        )
        # Inject minimal 1-entry fake gallery snapshot so analyze_frame executes cleanly
        sch.start()
        sch.register_session(session_id="sch-s1", camera_id=1, camera_code="C1", source_mode="RECORDED")
        pkt = FramePacket(
            camera_id=1,
            camera_code="C1",
            source_type="CCTV",
            source_mode="RECORDED",
            session_id="sch-s1",
            seq=1,
            captured_at=datetime.now(timezone.utc),
            video_pts_ms=0.0,
            frame_bgr=np.zeros((16, 16, 3), dtype=np.uint8),
            width=16,
            height=16,
            original_width=16,
            original_height=16,
            timestamp_known=True,
            timestamp_source="wall",
            read_at=datetime.now(timezone.utc),
            received_at=datetime.now(timezone.utc),
        )
        # Monkeypatch gallery_cache.get_snapshot to return size=1 so _process_packet invokes analyze_frame
        gc.get_snapshot = lambda *a, **k: type("_S", (), {"size": 1, "excluded_incompatible": 0, "excluded_inactive": 0, "model_meta": {"model_name": "fake"}})()  # type: ignore[method-assign]
        await sch.enqueue_packet(pkt)
        assert await asyncio.to_thread(sch_started.wait, 2.0)
        t0 = time.monotonic()
        await sch.stop()
        assert (time.monotonic() - t0) < 2.0
        assert sch.stop_event.is_set()

        # 6. MobileStreamManager (blocking watchdog tick)
        gw_started = threading.Event()
        gw2 = MobileStreamManager(config=MobileGatewayConfig(frame_stall_seconds=0.4, connect_timeout_seconds=0.4))

        async def _blocking_gw_tick() -> None:
            gw_started.set()
            await asyncio.sleep(10.0)

        gw2.tick = _blocking_gw_tick  # type: ignore[method-assign]
        await gw2.start()
        assert await asyncio.to_thread(gw_started.wait, 2.0)
        t0 = time.monotonic()
        await gw2.stop()
        assert (time.monotonic() - t0) < 2.0
        assert gw2.stop_event.is_set()

        # 7. MobileSlotSampler (blocking av_frame_to_bgr)
        ms_started = threading.Event()
        bus_tmp = FrameBus()
        sampler = MobileSlotSampler(
            camera_id=1,
            camera_code="M1",
            session_id="ms-1",
            sample_fps=5.0,
            max_frame_side=640,
            gateway=type(
                "_FakeGW",
                (),
                {
                    "get_session_info": lambda _self, _cid: {"state": "connected", "frames_received": 1},
                    "get_frame_slot": lambda _self, _cid: type(
                        "_Slot",
                        (),
                        {"get_latest": lambda _s: type("_Snap", (), {"sequence": 1, "frame": object(), "captured_at_utc": datetime.now(timezone.utc)})()},
                    )(),
                },
            )(),  # type: ignore[arg-type]
            frame_bus=bus_tmp,
            on_status=lambda _m: asyncio.sleep(0),
        )
        orig_av = sys.modules["camera_engine.mobile.sampler"].av_frame_to_bgr
        sys.modules["camera_engine.mobile.sampler"].av_frame_to_bgr = lambda _f: (ms_started.set(), time.sleep(10.0), np.zeros((10, 10, 3), dtype=np.uint8))[2]
        try:
            sampler.start()
            assert await asyncio.to_thread(ms_started.wait, 2.0)
            t0 = time.monotonic()
            await sampler.stop()
            assert (time.monotonic() - t0) < 2.0
            assert sampler.stop_event.is_set()
        finally:
            sys.modules["camera_engine.mobile.sampler"].av_frame_to_bgr = orig_av

        # 8. FrameBus (blocking consumer tick)
        fb_started = threading.Event()
        fb_executor = OwnedDaemonExecutor(max_workers=1, thread_name_prefix="fb-block")
        fb = FrameBus()

        class _SlowConsumer(FrameConsumer):
            name = "slow"
            policy: BackpressurePolicy = "drop_oldest"
            queue_maxsize = 2

            async def on_frame(self, packet: FramePacket) -> None:
                def _sleep() -> None:
                    fb_started.set()
                    time.sleep(10.0)

                await fb_executor.run(_sleep)

            def close(self) -> None:
                fb_executor.shutdown(wait=False, cancel_futures=True)

        fb.register_consumer(_SlowConsumer())
        await fb.start()
        await fb.publish(pkt)
        assert await asyncio.to_thread(fb_started.wait, 2.0)
        t0 = time.monotonic()
        await fb.stop()
        assert (time.monotonic() - t0) < 2.0
        assert fb.stop_event.is_set()

        # 9. StreamManager (blocking child reaper)
        sm_started = threading.Event()
        sm = StreamManager(config=IngestConfig(), frame_bus=FrameBus(), stats_consumer=type("_SC", (), {"name": "stats", "policy": "drop_oldest", "queue_maxsize": 1})())  # type: ignore[arg-type]

        def _slow_reap(proc: Any, timeout: float) -> None:
            sm_started.set()
            time.sleep(10.0)

        sm._reap_process = _slow_reap  # type: ignore[staticmethod-assign]
        from camera_engine.stream_manager import _ActiveIngestSession

        sm._sessions[99] = _ActiveIngestSession(
            camera_id=99,
            camera_code="C99",
            session_id="sm-s99",
            source_type="CCTV",
            source_mode="RECORDED",
            started_by=1,
            sample_fps=2.0,
            max_frame_side=640,
            playback_speed=1.0,
            started_at_utc=datetime.now(timezone.utc),
            proc=type("_P", (), {"kill": lambda _s: None, "terminate": lambda _s: None, "close": lambda _s: None})(),
        )
        t0 = time.monotonic()
        await sm.stop_all()
        assert (time.monotonic() - t0) < 2.0
        assert sm.stop_event.is_set()
        assert sm_started.is_set()

    asyncio.run(_verify_all())

    # 10. Cooperative purge_pending_media_sync and GalleryCache respect stop_event between units of work
    with SL() as db:
        for i in range(4):
            db.add(
                MediaObject(
                    storage_key=f"coop-{i}.bin",
                    media_type="detection_evidence",
                    mime_type="image/jpeg",
                    size_bytes=10,
                    checksum=f"{i}" * 64,
                    is_encrypted=True,
                    is_active=False,
                    delete_state="pending",
                    deleted_at=datetime.now(timezone.utc) - timedelta(days=1),
                )
            )
        db.commit()
        stop_ev = threading.Event()
        stop_ev.set()
        purge_res = purge_pending_media_sync(db, store, stop_event=stop_ev)
        assert purge_res["purged"] == 0

    gc_stop = GalleryCache(settings)
    ev = threading.Event()
    ev.set()
    with pytest.raises(WorkerStoppedError):
        gc_stop.get_snapshot(SL, engine_meta={"model_name": "fake", "model_version": "1", "dimension": 512}, stop_event=ev)

    engine.dispose()


def test_streaming_stops_on_shutting_down_and_normal_disconnect_unchanged(tmp_path: Path) -> None:
    """Verify _aiter_file_range stops on shutting_down AND GracefulShutdownMiddleware only swallows CancelledError during shutdown."""
    clip = tmp_path / "range_stop.bin"
    payload = b"ABCD" * 65536  # 256 KB (> 4 chunks)
    clip.write_bytes(payload)

    async def _run_checks() -> None:
        stop_ev = asyncio.Event()
        stop_flag = threading.Event()
        chunks: list[bytes] = []
        async for ch in video_service._aiter_file_range(clip, 0, len(payload), stop_flag=stop_flag, stop_event=stop_ev):
            chunks.append(ch)
            stop_ev.set()
            stop_flag.set()
        assert len(chunks) == 1
        assert len(b"".join(chunks)) < len(payload)

        # Middleware: swallows CancelledError ONLY when shutting_down=True
        shutting_down = False

        async def _cancelling_app(scope, receive, send):
            raise asyncio.CancelledError("simulated cancel")

        mw = GracefulShutdownMiddleware(_cancelling_app, is_shutting_down=lambda: shutting_down)
        scope = {"type": "http", "method": "GET", "path": "/api/videos/1/stream"}

        async def _recv():
            return {"type": "http.disconnect"}

        sent_msgs: list[dict[str, Any]] = []

        async def _send(msg):
            sent_msgs.append(msg)

        # Normal client disconnect (shutting_down=False) MUST re-raise CancelledError untouched
        with pytest.raises(asyncio.CancelledError):
            await mw(scope, _recv, _send)

        # During shutdown (shutting_down=True), middleware suppresses CancelledError quietly
        shutting_down = True
        await mw(scope, _recv, _send)
        assert any(m.get("type") == "http.response.body" and m.get("more_body") is False for m in sent_msgs)

        # Other exceptions still propagate even during shutdown
        async def _failing_app(scope, receive, send):
            raise RuntimeError("real error")

        mw_err = GracefulShutdownMiddleware(_failing_app, is_shutting_down=lambda: True)
        with pytest.raises(RuntimeError, match="real error"):
            await mw_err(scope, _recv, _send)

        # ShutdownAwareStreamingResponse stops cleanly on shutdown event mid-stream
        from app.services.video_service import ShutdownAwareStreamingResponse

        res_ev = asyncio.Event()
        res_flag = threading.Event()
        chunk_idx = 0

        async def _slow_stream():
            nonlocal chunk_idx
            while True:
                chunk_idx += 1
                yield b"data-chunk\n"
                if chunk_idx == 2:
                    res_ev.set()
                    res_flag.set()
                await asyncio.sleep(0.05)

        sr = ShutdownAwareStreamingResponse(
            _slow_stream(),
            shutting_down=res_ev,
            shutting_down_flag=res_flag,
            media_type="text/plain",
        )
        sr_msgs: list[dict[str, Any]] = []

        async def _sr_recv():
            await asyncio.sleep(10.0)
            return {"type": "http.disconnect"}

        async def _sr_send(msg):
            sr_msgs.append(msg)

        await sr({"type": "http", "method": "GET", "asgi": {"spec_version": "2.3"}}, _sr_recv, _sr_send)
        assert chunk_idx == 2
        assert any(m.get("type") == "http.response.body" and m.get("more_body") is False for m in sr_msgs)

    asyncio.run(_run_checks())


def test_range_response_normal_full_read_unchanged_without_shutdown(tmp_path: Path) -> None:
    """Confirm normal Range stream response still completes full byte range cleanly when shutting_down is not set."""
    _db_url, settings = _setup_migrated_db(tmp_path)
    app = create_app(custom_settings=settings)

    sample_file = tmp_path / "sample.mp4"
    raw_data = os.urandom(200_000)
    sample_file.write_bytes(raw_data)

    resp = video_service.build_range_video_response(
        sample_file,
        "video/mp4",
        len(raw_data),
        "bytes=0-131071",
        shutting_down=app.state.shutting_down,
        shutting_down_flag=app.state.shutting_down_flag,
    )
    assert resp.status_code == 206

    async def _collect() -> bytes:
        collected: list[bytes] = []

        async def _recv():
            await asyncio.sleep(1.0)
            return {"type": "http.disconnect"}

        async def _send(msg):
            if msg.get("type") == "http.response.body":
                collected.append(msg.get("body", b""))

        await resp({"type": "http", "method": "GET", "asgi": {"spec_version": "2.3"}}, _recv, _send)
        return b"".join(collected)

    body = asyncio.run(_collect())
    assert body == raw_data[:131072]
