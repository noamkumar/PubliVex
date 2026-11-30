from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import multiprocessing
from multiprocessing.connection import Connection
from pathlib import Path
import subprocess
import sys
import time
import warnings

import numpy as np
import psutil

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from camera_engine.consumers import StatsConsumer
from camera_engine.frame_bus import FrameBus, FrameConsumer
from camera_engine.frame_packet import FramePacket
from camera_engine.mobile.frame_slot import LatestFrameSlot
from camera_engine.mobile.sampler import MobileSlotSampler
from camera_engine.stream_manager import IngestConfig, StreamManager


def _crashing_worker(conn: Connection) -> None:
    try:
        conn.recv()
    except Exception:
        pass
    # Exit non-zero immediately without closing cleanly to simulate segfault / OOM kill
    sys.exit(9)


def test_ingest_worker_module_has_no_ai_or_db_imports() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys; sys.path.insert(0, {str(REPO_ROOT)!r}); "
            "import camera_engine.ingest_worker; "
            "bad = [m for m in ('ai_engine', 'sqlalchemy', 'fastapi') if m in sys.modules]; "
            "assert not bad, f'Forbidden imports: {bad}'; print('CLEAN')",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN" in proc.stdout


def test_child_worker_crash_marks_error_and_leaves_zero_zombies() -> None:
    async def _run() -> None:
        bus = FrameBus()
        stats = StatsConsumer()
        bus.register_consumer(stats)
        await bus.start()

        terminal: list[dict] = []
        done = asyncio.Event()

        async def on_evt(ev) -> None:
            if ev.event in {"error", "completed", "stopped"}:
                terminal.append({"event": ev.event, "status": ev.status, "reason": ev.reason, "msg": ev.error_message})
                done.set()

        sm = StreamManager(
            config=IngestConfig(child_stop_timeout_seconds=1.0),
            frame_bus=bus,
            stats_consumer=stats,
            on_event=on_evt,
            worker_target=_crashing_worker,
        )
        parent = psutil.Process()
        before_children = {c.pid for c in parent.children(recursive=True)}

        await sm.start_session(
            camera_id=77,
            camera_code="CAM-CRASH",
            source_type="CCTV",
            source_mode="LIVE",
            session_id="crash-1",
            started_by=1,
            started_at_utc=datetime.now(timezone.utc),
            sample_fps=2.0,
            max_frame_side=640,
            protocol="RTSP",
            url="rtsp://127.0.0.1:554/crash",
        )
        await asyncio.wait_for(done.wait(), timeout=5.0)
        assert terminal[0]["event"] == "error"
        assert sm.active_count() == 0
        await sm.stop_all()

        # Verify no lingering child processes
        after_children = {c.pid for c in parent.children(recursive=True) if c.is_running()}
        assert after_children.issubset(before_children)

    asyncio.run(_run())


def test_mobile_slot_sampler_dedupes_resizes_and_handles_stream_end() -> None:
    class _FakeMobileGw:
        def __init__(self, slot: LatestFrameSlot) -> None:
            self.slot = slot
            self.info = {"state": "connected", "frames_received": 1}

        def get_frame_slot(self, _cam_id: int) -> LatestFrameSlot | None:
            return None if self.info is None else self.slot

        def get_session_info(self, _cam_id: int):
            return self.info

    class _Collector(FrameConsumer):
        name = "mob_col"
        policy = "drop_oldest"
        queue_maxsize = 8

        def __init__(self) -> None:
            self.packets: list[FramePacket] = []

        async def on_frame(self, packet: FramePacket) -> None:
            self.packets.append(packet)

    class _FakeAvObj:
        def __init__(self, fill: int) -> None:
            self.width = 1600
            self.height = 1200
            self._arr = np.full((1200, 1600, 3), fill, dtype=np.uint8)

        def to_ndarray(self, format: str = "bgr24") -> np.ndarray:
            return self._arr

    async def _run() -> None:
        slot = LatestFrameSlot()
        gw = _FakeMobileGw(slot)
        bus = FrameBus()
        col = _Collector()
        bus.register_consumer(col)
        await bus.start()

        status_events: list[dict] = []
        done = asyncio.Event()

        async def on_st(msg: dict) -> None:
            status_events.append(msg)
            if msg.get("event") in {"stopped", "error"}:
                done.set()

        sampler = MobileSlotSampler(
            camera_id=33,
            camera_code="CAM-MOB-1",
            session_id="mob-s-1",
            sample_fps=10.0,
            max_frame_side=640,
            gateway=gw,  # type: ignore[arg-type]
            frame_bus=bus,
            on_status=on_st,
        )
        sampler.start()

        # Push frame 1 -> sampled once, NOT duplicated even across multiple ticks
        slot.put(_FakeAvObj(40), captured_at_utc=datetime.now(timezone.utc), captured_monotonic=time.monotonic())
        await asyncio.sleep(0.25)
        assert len(col.packets) == 1
        assert col.packets[0].width == 640 and col.packets[0].height == 480

        # Push frame 2 -> sampled as seq 2
        gw.info["frames_received"] = 2
        slot.put(_FakeAvObj(90), captured_at_utc=datetime.now(timezone.utc), captured_monotonic=time.monotonic())
        await asyncio.sleep(0.2)
        assert [p.seq for p in col.packets] == [1, 2]

        # Reconnecting then stream ended -> emits reconnecting status then ends cleanly
        gw.info["state"] = "reconnecting"
        await asyncio.sleep(0.15)
        gw.info = None
        await asyncio.wait_for(done.wait(), timeout=2.0)

        ev_states = [e.get("status") for e in status_events if e.get("event") == "status"]
        assert "running" in ev_states
        assert "reconnecting" in ev_states
        assert status_events[-1]["reason"] == "mobile_stream_ended"
        await bus.stop()

    asyncio.run(_run())


def test_process_model_child_pids_for_cctv_and_recorded_and_in_process_for_mobile_live(tmp_path: Path) -> None:
    """Prove CCTV live, CCTV recorded, and Mobile recorded spawn worker children, while Mobile live stays in-process."""
    import os
    from camera_engine.common import find_executable
    from camera_engine.frame_processor import utc_now

    ff = find_executable("ffmpeg")
    assert ff is not None
    clip = tmp_path / "proc_model.mp4"
    subprocess.run(
        [
            ff,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x180:rate=10",
            "-t",
            "3.0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(clip),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    class _FakeMobGw:
        def __init__(self) -> None:
            self.slot = LatestFrameSlot()

        def get_frame_slot(self, _cid: int):
            return self.slot

        def get_session_info(self, _cid: int):
            return {"state": "connected", "frames_received": 1}

    async def _run() -> None:
        bus = FrameBus()
        stats = StatsConsumer()
        bus.register_consumer(stats)
        await bus.start()
        gw = _FakeMobGw()
        sm = StreamManager(
            config=IngestConfig(live_reconnect_max_seconds=4.0, rtsp_open_timeout_ms=1000, rtsp_read_timeout_ms=1000),
            frame_bus=bus,
            stats_consumer=stats,
            mobile_gateway=gw,  # type: ignore[arg-type]
        )
        parent_pid = os.getpid()

        # 1) CCTV + LIVE -> distinct child PID
        await sm.start_session(
            camera_id=1,
            camera_code="CAM-PM-1",
            source_type="CCTV",
            source_mode="LIVE",
            session_id="pm-1",
            started_by=1,
            started_at_utc=utc_now(),
            sample_fps=2.0,
            max_frame_side=320,
            protocol="RTSP",
            url="rtsp://127.0.0.1:19991/stream",
        )
        s1 = sm.get_camera_processing_summary(1)
        assert s1["worker_pid"] is not None and s1["worker_pid"] != parent_pid
        assert psutil.pid_exists(s1["worker_pid"])

        # 2) CCTV + RECORDED -> distinct child PID
        await sm.start_session(
            camera_id=2,
            camera_code="CAM-PM-2",
            source_type="CCTV",
            source_mode="RECORDED",
            session_id="pm-2",
            started_by=1,
            started_at_utc=utc_now(),
            sample_fps=2.0,
            max_frame_side=320,
            playback_speed=0.5,
            recording_time_unknown=True,
            file_path=str(clip),
        )
        s2 = sm.get_camera_processing_summary(2)
        assert s2["worker_pid"] is not None and s2["worker_pid"] != parent_pid
        assert psutil.pid_exists(s2["worker_pid"])

        # 3) MOBILE + RECORDED -> distinct child PID
        await sm.start_session(
            camera_id=3,
            camera_code="CAM-PM-3",
            source_type="MOBILE",
            source_mode="RECORDED",
            session_id="pm-3",
            started_by=1,
            started_at_utc=utc_now(),
            sample_fps=2.0,
            max_frame_side=320,
            playback_speed=0.5,
            recording_time_unknown=True,
            file_path=str(clip),
        )
        s3 = sm.get_camera_processing_summary(3)
        assert s3["worker_pid"] is not None and s3["worker_pid"] != parent_pid
        assert psutil.pid_exists(s3["worker_pid"])

        # 4) MOBILE + LIVE -> strictly in-process, worker_pid is None
        await sm.start_session(
            camera_id=4,
            camera_code="CAM-PM-4",
            source_type="MOBILE",
            source_mode="LIVE",
            session_id="pm-4",
            started_by=1,
            started_at_utc=utc_now(),
            sample_fps=2.0,
            max_frame_side=320,
        )
        s4 = sm.get_camera_processing_summary(4)
        assert s4["worker_pid"] is None

        await sm.stop_all(reason="test_done")

    asyncio.run(_run())

