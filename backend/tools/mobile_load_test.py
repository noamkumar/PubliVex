from __future__ import annotations

import argparse
import asyncio
from fractions import Fraction
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any

from cryptography.fernet import Fernet
import httpx
import numpy as np
import psutil

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]
for p in (str(BACKEND_ROOT), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine
from app.services.seed_service import seed_initial_data
from camera_engine.mobile.gateway import check_webrtc_available
from sqlalchemy.orm import sessionmaker


def _make_load_video_track(
    video_track_cls: type[Any],
    video_frame_cls: type[Any],
    *,
    width: int = 640,
    height: int = 480,
    fps: int = 15,
    stream_idx: int = 0,
) -> Any:
    """Create a 640x480 @ 15fps synthetic camera stream generator for load benchmarking."""

    class _LoadVideoTrack(video_track_cls):
        kind = "video"

        def __init__(self) -> None:
            super().__init__()
            self.width = width
            self.height = height
            self.fps = fps
            self.stream_idx = stream_idx
            self._interval = 1.0 / fps
            self._counter = 0
            self._start: float | None = None
            # Pre-allocate base buffer so generator client doesn't skew measurement
            self._base = np.full((height, width, 3), 32, dtype=np.uint8)
            self._base[:, :, (stream_idx % 3)] = 160

        async def recv(self) -> Any:
            loop = asyncio.get_running_loop()
            if self._start is None:
                self._start = loop.time()
            target = self._start + self._counter * self._interval
            delay = target - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)

            img = self._base.copy()
            x = (self._counter * 8) % max(1, self.width - 32)
            img[16:64, x : x + 32, :] = 240
            frame = video_frame_cls.from_ndarray(img, format="rgb24")
            frame.pts = self._counter * int(90000 / self.fps)
            frame.time_base = Fraction(1, 90000)
            self._counter += 1
            return frame

    return _LoadVideoTrack()


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _gather_complete(pc: Any, timeout: float = 5.0) -> None:
    if pc.iceGatheringState == "complete":
        return
    done = asyncio.Event()

    @pc.on("icegatheringstatechange")
    def _on_state() -> None:
        if pc.iceGatheringState == "complete":
            done.set()

    if pc.iceGatheringState == "complete":
        return
    try:
        await asyncio.wait_for(done.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        pass


async def _wait_for_health(base_url: str, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    async with httpx.AsyncClient(base_url=base_url, timeout=2.0) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get("/api/system/health")
                if r.status_code == 200:
                    return
            except Exception:
                pass
            await asyncio.sleep(0.25)
    raise RuntimeError("Backend server did not become healthy within timeout")


async def _setup_cameras(base_url: str, count: int) -> tuple[str, list[int]]:
    async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
        tok = (await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})).json()[
            "access_token"
        ]
        hdr = {"Authorization": f"Bearer {tok}"}
        users = (await client.get("/api/users", headers=hdr)).json()
        admin_id = next(u["id"] for u in users if u["username"] == "admin")
        fac_id = (
            await client.post(
                "/api/facilities",
                headers=hdr,
                json={"name": "Load Test Campus", "facility_type": "custom"},
            )
        ).json()["id"]
        loc_id = (
            await client.post(
                f"/api/facilities/{fac_id}/locations",
                headers=hdr,
                json={"name": "Load Zone", "location_type": "zone"},
            )
        ).json()["id"]

        cam_ids: list[int] = []
        for idx in range(count):
            cam = (
                await client.post(
                    "/api/cameras",
                    headers=hdr,
                    json={
                        "camera_code": f"CAM-LT{idx+1}",
                        "name": f"Load Camera {idx+1}",
                        "source_type": "MOBILE",
                        "source_mode": "LIVE",
                        "facility_id": fac_id,
                        "location_id": loc_id,
                    },
                )
            ).json()
            cam_id = cam["id"]
            await client.put(
                f"/api/cameras/{cam_id}/operators",
                headers=hdr,
                json={"user_ids": [admin_id]},
            )
            cam_ids.append(cam_id)
        return tok, cam_ids


async def run_tier(
    *,
    base_url: str,
    token: str,
    cam_ids: list[int],
    concurrency: int,
    duration_seconds: float,
    server_proc: psutil.Process,
) -> dict[str, Any]:
    from aiortc import RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
    from av import VideoFrame

    hdr = {"Authorization": f"Bearer {token}"}
    pub_pcs: list[Any] = []
    pub_tracks: list[Any] = []
    viewer_pcs: list[Any] = []
    viewer_tasks: list[asyncio.Task[Any]] = []
    viewer_frame_counts = [0 for _ in range(concurrency)]
    viewer_errors = [0 for _ in range(concurrency)]
    sessions: list[tuple[int, str]] = []

    async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
        for i in range(concurrency):
            cam_id = cam_ids[i]
            pc = RTCPeerConnection()
            trk = _make_load_video_track(VideoStreamTrack, VideoFrame, width=640, height=480, fps=15, stream_idx=i)
            pc.addTransceiver(trk, direction="sendonly")
            offer = await pc.createOffer()
            await pc.setLocalDescription(offer)
            await _gather_complete(pc)

            r = await client.post(
                f"/api/cameras/{cam_id}/mobile/offer",
                headers=hdr,
                json={"sdp": pc.localDescription.sdp, "type": "offer", "facing_mode": "environment"},
            )
            if r.status_code != 200:
                raise RuntimeError(f"Publisher offer failed for cam {cam_id}: {r.status_code} {r.text}")
            ans = r.json()
            await pc.setRemoteDescription(RTCSessionDescription(sdp=ans["sdp"], type=ans["type"]))
            pub_pcs.append(pc)
            pub_tracks.append(trk)
            sessions.append((cam_id, ans["session_id"]))

        # Wait briefly for publisher streams to transition to connected
        for _ in range(60):
            cams_now = (await client.get("/api/cameras", headers=hdr)).json()
            ready = sum(1 for cid, _ in sessions if next(c for c in cams_now if c["id"] == cid)["status"] == "online")
            if ready == concurrency:
                break
            await asyncio.sleep(0.25)

        for i in range(concurrency):
            cam_id = cam_ids[i]
            vpc = RTCPeerConnection()
            vpc.addTransceiver("video", direction="recvonly")

            def _make_handler(slot_idx: int):
                def _on_track(vtrack: Any) -> None:
                    async def _drain() -> None:
                        try:
                            while True:
                                await vtrack.recv()
                                viewer_frame_counts[slot_idx] += 1
                        except Exception:
                            viewer_errors[slot_idx] += 1

                    viewer_tasks.append(asyncio.create_task(_drain()))

                return _on_track

            vpc.on("track", _make_handler(i))
            voffer = await vpc.createOffer()
            await vpc.setLocalDescription(voffer)
            await _gather_complete(vpc)

            vr = await client.post(
                f"/api/cameras/{cam_id}/viewer/offer",
                headers=hdr,
                json={"sdp": vpc.localDescription.sdp, "type": "offer"},
            )
            if vr.status_code != 200:
                raise RuntimeError(f"Viewer offer failed for cam {cam_id}: {vr.status_code} {vr.text}")
            vans = vr.json()
            await vpc.setRemoteDescription(RTCSessionDescription(sdp=vans["sdp"], type=vans["type"]))
            viewer_pcs.append(vpc)

        # Cache Process objects by PID so psutil.cpu_percent(interval=None) tracks deltas accurately
        tracked_procs: dict[int, psutil.Process] = {server_proc.pid: server_proc}

        def _sample_proc_tree() -> tuple[float, float]:
            try:
                for child in server_proc.children(recursive=True):
                    tracked_procs.setdefault(child.pid, child)
            except psutil.Error:
                pass
            cpu = 0.0
            rss_bytes = 0
            for pid, p in list(tracked_procs.items()):
                try:
                    cpu += p.cpu_percent(interval=None)
                    rss_bytes += p.memory_info().rss
                except psutil.Error:
                    tracked_procs.pop(pid, None)
            return cpu, rss_bytes / (1024 * 1024)

        _sample_proc_tree()  # Prime interval counters on cached Process instances
        cpu_samples: list[float] = []
        ram_samples_mb: list[float] = []
        measure_start = time.monotonic()
        baseline_counts = list(viewer_frame_counts)

        while time.monotonic() - measure_start < duration_seconds:
            await asyncio.sleep(min(2.0, max(0.2, duration_seconds - (time.monotonic() - measure_start))))
            cpu_val, ram_mb = _sample_proc_tree()
            cpu_samples.append(cpu_val)
            ram_samples_mb.append(ram_mb)

        elapsed = max(time.monotonic() - measure_start, 0.1)
        deltas = [viewer_frame_counts[i] - baseline_counts[i] for i in range(concurrency)]
        per_stream_fps = [round(d / elapsed, 2) for d in deltas]

        for t in viewer_tasks:
            t.cancel()
        for pc in viewer_pcs:
            await pc.close()
        for trk in pub_tracks:
            trk.stop()
        for pc in pub_pcs:
            await pc.close()
        for cam_id, sess_id in sessions:
            await client.post(
                f"/api/cameras/{cam_id}/mobile/stop",
                headers=hdr,
                json={"session_id": sess_id},
            )

    avg_cpu = round(sum(cpu_samples) / len(cpu_samples), 1) if cpu_samples else 0.0
    peak_ram = round(max(ram_samples_mb), 1) if ram_samples_mb else 0.0
    avg_fps = round(sum(per_stream_fps) / len(per_stream_fps), 2) if per_stream_fps else 0.0
    return {
        "streams": concurrency,
        "duration_s": round(elapsed, 1),
        "avg_cpu_pct": avg_cpu,
        "peak_ram_mb": peak_ram,
        "avg_fps_per_stream": avg_fps,
        "per_stream_fps": per_stream_fps,
        "total_viewer_frames": sum(deltas),
    }


async def run_benchmark(duration_seconds: float, levels: list[int]) -> list[dict[str, Any]]:
    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    tmp_path = Path(tempfile.mkdtemp(prefix="publivex_load_"))
    proc = None
    try:
        db_file = tmp_path / "load_test.db"
        storage_dir = tmp_path / "storage"
        storage_dir.mkdir(parents=True, exist_ok=True)
        fernet_key = Fernet.generate_key().decode("utf-8")
        bio_key = Fernet.generate_key().decode("utf-8")
        jwt_secret = "load-test-jwt-secret-key-at-least-32-chars"

        settings = Settings(
            DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
            JWT_SECRET=jwt_secret,
            SECRETS_ENCRYPTION_KEY=fernet_key,
            BIOMETRIC_ENCRYPTION_KEY=bio_key,
            STORAGE_DIR=str(storage_dir),
            MAX_ACTIVE_SOURCES=max(levels),
        )
        engine = build_engine(settings.DATABASE_URL)
        Base.metadata.create_all(bind=engine)
        SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        with SessionLocal() as db:
            seed_initial_data(db, settings)
        engine.dispose()

        env = os.environ.copy()
        env.update(
            {
                "DATABASE_URL": settings.DATABASE_URL,
                "JWT_SECRET": jwt_secret,
                "SECRETS_ENCRYPTION_KEY": fernet_key,
                "BIOMETRIC_ENCRYPTION_KEY": bio_key,
                "STORAGE_DIR": str(storage_dir),
                "MAX_ACTIVE_SOURCES": str(max(levels)),
                "SIGNALING_RATE_LIMIT_PER_MIN": "100",
                "CORS_ORIGINS": f"http://127.0.0.1:{port},http://localhost:5173",
            }
        )

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--workers",
                "1",
                "--log-level",
                "warning",
            ],
            cwd=str(BACKEND_ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        await _wait_for_health(base_url)
        server_ps = psutil.Process(proc.pid)
        token, cam_ids = await _setup_cameras(base_url, max(levels))

        results: list[dict[str, Any]] = []
        for level in levels:
            tier = await run_tier(
                base_url=base_url,
                token=token,
                cam_ids=cam_ids,
                concurrency=level,
                duration_seconds=duration_seconds,
                server_proc=server_ps,
            )
            results.append(tier)
        return results
    finally:
        if proc is not None:
            try:
                root_ps = psutil.Process(proc.pid)
                for child in root_ps.children(recursive=True):
                    child.terminate()
                root_ps.terminate()
                psutil.wait_procs([root_ps, *root_ps.children(recursive=True)], timeout=5)
            except psutil.Error:
                pass
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        shutil.rmtree(tmp_path, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark Phase 3 mobile WebRTC gateway load")
    parser.add_argument("--duration", type=float, default=60.0, help="Seconds per concurrency tier (default: 60)")
    parser.add_argument("--levels", type=int, nargs="+", default=[1, 2, 4], help="Publisher/viewer stream counts")
    args = parser.parse_args()

    ok, err = check_webrtc_available()
    if not ok:
        print(f"WebRTC dependencies unavailable ({err}); cannot run mobile WebRTC load benchmark.", file=sys.stderr)
        return 2

    results = asyncio.run(run_benchmark(args.duration, args.levels))
    print("\n| Streams | Duration (s) | Backend Avg CPU (%) | Backend Peak RAM (MB) | Measured Avg FPS/Stream | Total Viewer Frames |")
    print("| --- | ---: | ---: | ---: | ---: | ---: |")
    for row in results:
        print(
            f"| {row['streams']} | {row['duration_s']} | {row['avg_cpu_pct']} | "
            f"{row['peak_ram_mb']} | {row['avg_fps_per_stream']} | {row['total_viewer_frames']} |"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
