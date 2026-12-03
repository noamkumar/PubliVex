from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from typing import Any

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import psutil
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine, get_db
from app.main import create_app
from app.models.camera import Camera
from app.models.processing import ProcessingSession
from app.services.seed_service import seed_initial_data
from camera_engine.common import find_executable
from camera_engine.frame_bus import BackpressurePolicy, FrameConsumer
from camera_engine.frame_packet import FramePacket
from tests.conftest import auth_header


def _find_mediamtx() -> str | None:
    env_p = os.environ.get("MEDIAMTX_PATH", "").strip()
    if env_p and Path(env_p).is_file():
        return env_p
    if sys.platform == "win32":
        try:
            import winreg

            for root, sub in (
                (winreg.HKEY_CURRENT_USER, r"Environment"),
                (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            ):
                try:
                    with winreg.OpenKey(root, sub) as key:
                        val, _ = winreg.QueryValueEx(key, "MEDIAMTX_PATH")
                        if val and Path(str(val).strip()).is_file():
                            return str(val).strip()
                except OSError:
                    continue
        except Exception:
            pass
    return find_executable("mediamtx")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_tcp_port(host: str, port: int, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {host}:{port}")


def _spawn_ffmpeg_rtsp_publisher(ff_bin: str, rtsp_url: str, *, width: int = 1280, height: int = 720, fps: int = 15) -> subprocess.Popen:
    return subprocess.Popen(
        [
            ff_bin,
            "-re",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size={width}x{height}:rate={fps}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-pix_fmt",
            "yuv420p",
            "-g",
            str(fps),
            "-keyint_min",
            str(fps),
            "-f",
            "rtsp",
            "-rtsp_transport",
            "tcp",
            rtsp_url,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class _SlowDropConsumer(FrameConsumer):
    name = "rtsp_slow_test_consumer"
    policy: BackpressurePolicy = "drop_oldest"
    queue_maxsize = 2

    def __init__(self, delay: float = 0.45) -> None:
        self.delay = delay
        self.packets: list[FramePacket] = []
        self.entry_latencies_ms: list[float] = []

    async def on_frame(self, packet: FramePacket) -> None:
        self.packets.append(packet)
        if packet.received_at is not None:
            self.entry_latencies_ms.append((datetime.now(timezone.utc) - packet.received_at).total_seconds() * 1000.0)
        await asyncio.sleep(self.delay)


@pytest.mark.rtsp
def test_real_rtsp_mediamtx_end_to_end_slow_consumer_reconnect_unreachable_and_clean_stop(tmp_path: Path) -> None:
    mtx_bin = _find_mediamtx()
    ff_bin = find_executable("ffmpeg")
    if not mtx_bin:
        pytest.skip("MediaMTX binary not found (set MEDIAMTX_PATH or install mediamtx); skipping real RTSP server test.")
    if not ff_bin:
        pytest.skip("ffmpeg not found")

    port = _free_port()
    closed_port = _free_port()
    cfg_file = tmp_path / "mediamtx.yml"
    cfg_file.write_text(
        f"rtspAddress: 127.0.0.1:{port}\n"
        "rtspTransports: [tcp]\n"
        "rtmp: no\n"
        "hls: no\n"
        "webrtc: no\n"
        "srt: no\n"
        "moq: no\n"
        "api: no\n"
        "paths:\n"
        "  all_others:\n",
        encoding="utf-8",
    )

    db_file = tmp_path / "rtsp_e2e.db"
    st_dir = tmp_path / "storage"
    st_dir.mkdir(parents=True, exist_ok=True)

    cfg = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        STORAGE_DIR=str(st_dir),
        LIVE_RECONNECT_MAX_SECONDS=12.0,
        RTSP_OPEN_TIMEOUT_MS=1500,
        RTSP_READ_TIMEOUT_MS=1500,
        RTSP_TRANSPORT="tcp",
    )
    engine = build_engine(cfg.DATABASE_URL)
    Base.metadata.create_all(bind=engine)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL() as sdb:
        from tests.conftest import clear_test_must_change_password

        seed_initial_data(sdb, cfg)
        clear_test_must_change_password(sdb)
    app = create_app(custom_settings=cfg)

    def _override():
        db = SL()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override

    mtx_proc = subprocess.Popen([mtx_bin, str(cfg_file)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ff_proc = None
    try:
        _wait_tcp_port("127.0.0.1", port, timeout=10.0)
        rtsp_url = f"rtsp://127.0.0.1:{port}/livecam"
        ff_proc = _spawn_ffmpeg_rtsp_publisher(ff_bin, rtsp_url, width=1280, height=720, fps=15)
        time.sleep(1.5)

        parent_proc = psutil.Process()
        before_pids = {
            c.pid
            for c in parent_proc.children(recursive=True)
            if c.pid not in {mtx_proc.pid, ff_proc.pid}
        }

        with TestClient(app) as client:
            rt = app.state.mobile_runtime
            slow_consumer = _SlowDropConsumer(delay=0.55)
            recorded_packets: list[FramePacket] = []

            class _ObsConsumer(FrameConsumer):
                name = "rtsp_observer"
                policy: BackpressurePolicy = "drop_oldest"
                queue_maxsize = 32

                async def on_frame(self, packet: FramePacket) -> None:
                    recorded_packets.append(packet)

            rt.frame_bus.register_consumer(slow_consumer)
            rt.frame_bus.register_consumer(_ObsConsumer())

            ah = auth_header(client, "admin", "admin123")
            fac = client.post("/api/facilities", headers=ah, json={"name": "RTSP Site", "facility_type": "custom"}).json()
            loc = client.post(
                f"/api/facilities/{fac['id']}/locations",
                headers=ah,
                json={"name": "Gate", "location_type": "zone"},
            ).json()

            cam = client.post(
                "/api/cameras",
                headers=ah,
                json={
                    "camera_code": "CAM-MTX-1",
                    "name": "MediaMTX Live",
                    "source_type": "CCTV",
                    "source_mode": "LIVE",
                    "facility_id": fac["id"],
                    "location_id": loc["id"],
                    "protocol": "RTSP",
                    "stream_url": rtsp_url,
                    "sample_fps": 4.0,
                    "max_frame_side": 640,
                },
            ).json()
            cam_id = cam["id"]

            # 1) Start live RTSP processing -> server_receive timestamps, camera status online, bounded slow consumer
            st_resp = client.post(
                f"/api/cameras/{cam_id}/processing/start",
                headers=ah,
                json={"analysis_enabled": False},
            )
            assert st_resp.status_code == 200, st_resp.text
            sess_id = st_resp.json()["id"]

            deadline = time.monotonic() + 10.0
            live_status = None
            while time.monotonic() < deadline:
                s = client.get(f"/api/cameras/{cam_id}/processing/status", headers=ah).json()
                if s["processing"]["state"] == "running" and s["processing"]["frames_sampled"] >= 8:
                    live_status = s
                    break
                time.sleep(0.25)
            assert live_status is not None
            live_worker_pid = int(live_status["processing"]["worker_pid"])
            assert live_status["camera_status"] == "online"
            assert live_status["processing"]["frames_dropped"] > 0
            assert 1.5 <= live_status["processing"]["actual_fps"] <= 5.5
            assert live_worker_pid != os.getpid()
            assert len(recorded_packets) >= 6
            assert all(p.timestamp_source == "server_receive" for p in recorded_packets)
            assert slow_consumer.entry_latencies_ms
            assert max(slow_consumer.entry_latencies_ms) < 2500.0
            print(
                f"\nOBS rtsp_live status={live_status['camera_status']} fps={live_status['processing']['actual_fps']} "
                f"sampled={live_status['processing']['frames_sampled']} dropped={live_status['processing']['frames_dropped']} "
                f"slow_max_lag_ms={round(max(slow_consumer.entry_latencies_ms), 2)} worker_pid={live_worker_pid}"
            )

            # 2) Kill publisher -> transitions to reconnecting (camera not online)
            ff_proc.terminate()
            ff_proc.wait(timeout=4)
            ff_proc = None

            reconn_deadline = time.monotonic() + 8.0
            saw_reconnecting = False
            while time.monotonic() < reconn_deadline:
                s = client.get(f"/api/cameras/{cam_id}/processing/status", headers=ah).json()
                if s["processing"]["state"] == "reconnecting":
                    saw_reconnecting = True
                    assert s["camera_status"] == "offline"
                    cam_row = client.get(f"/api/cameras/{cam_id}", headers=ah).json()
                    assert cam_row["status"] == "offline"
                    assert cam_row["last_test_message"] == "Reconnecting"
                    break
                time.sleep(0.2)
            assert saw_reconnecting

            # 3) Restart publisher -> recovers running & online with reconnect_count incremented
            ff_proc = _spawn_ffmpeg_rtsp_publisher(ff_bin, rtsp_url, width=1280, height=720, fps=15)
            time.sleep(1.0)
            recover_deadline = time.monotonic() + 12.0
            recovered = None
            while time.monotonic() < recover_deadline:
                s = client.get(f"/api/cameras/{cam_id}/processing/status", headers=ah).json()
                if s["processing"]["state"] == "running" and int(s["processing"]["reconnect_count"]) >= 1:
                    recovered = s
                    break
                time.sleep(0.25)
            assert recovered is not None
            assert recovered["camera_status"] == "online"
            assert recovered["processing"]["reconnect_count"] >= 1

            # 4) Stop cleanly leaves no child worker processes
            stop_resp = client.post(f"/api/cameras/{cam_id}/processing/stop", headers=ah)
            assert stop_resp.status_code == 200
            assert stop_resp.json()["stopped"] is True
            time.sleep(0.5)
            assert not psutil.pid_exists(live_worker_pid)
            test_helpers = {mtx_proc.pid} | ({ff_proc.pid} if ff_proc is not None else set())
            after_pids = {
                c.pid
                for c in parent_proc.children(recursive=True)
                if c.is_running() and c.pid not in test_helpers
            }
            assert after_pids.issubset(before_pids)

            # 5) Dead publisher / closed port -> RTSP_UNREACHABLE & camera offline
            cam_closed = client.post(
                "/api/cameras",
                headers=ah,
                json={
                    "camera_code": "CAM-MTX-DEAD",
                    "name": "Closed RTSP Port",
                    "source_type": "CCTV",
                    "source_mode": "LIVE",
                    "facility_id": fac["id"],
                    "location_id": loc["id"],
                    "protocol": "RTSP",
                    "stream_url": f"rtsp://127.0.0.1:{closed_port}/dead",
                },
            ).json()

            # Temporarily shorten reconnect max on runtime config for fast closed-port assertion
            rt.stream_manager.config = rt.stream_manager.config.__class__(
                **{
                    "max_concurrent": rt.stream_manager.config.max_concurrent,
                    "default_sample_fps": rt.stream_manager.config.default_sample_fps,
                    "max_frame_side": rt.stream_manager.config.max_frame_side,
                    "jpeg_quality": rt.stream_manager.config.jpeg_quality,
                    "live_reconnect_max_seconds": 1.2,
                    "rtsp_open_timeout_ms": 600,
                    "rtsp_read_timeout_ms": 600,
                    "rtsp_transport": "tcp",
                    "recorded_credits": 8,
                    "child_stop_timeout_seconds": 3.0,
                }
            )
            r_dead = client.post(
                f"/api/cameras/{cam_closed['id']}/processing/start",
                headers=ah,
                json={"analysis_enabled": False},
            )
            assert r_dead.status_code == 200
            dead_id = r_dead.json()["id"]

            dead_deadline = time.monotonic() + 8.0
            dead_final = None
            while time.monotonic() < dead_deadline:
                sess = client.get(f"/api/processing/sessions/{dead_id}", headers=ah).json()
                cam_obj = client.get(f"/api/cameras/{cam_closed['id']}", headers=ah).json()
                if sess["status"] == "failed":
                    dead_final = (sess, cam_obj)
                    break
                time.sleep(0.25)
            assert dead_final is not None
            sess_dead, cam_dead_obj = dead_final
            assert sess_dead["end_reason"] == "RTSP_UNREACHABLE"
            assert cam_dead_obj["status"] == "offline"
    finally:
        if ff_proc is not None:
            ff_proc.terminate()
            ff_proc.wait(timeout=4)
        mtx_proc.terminate()
        mtx_proc.wait(timeout=4)
        engine.dispose()
