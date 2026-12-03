from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import multiprocessing
from multiprocessing.connection import Connection
import os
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


def _silent_hanging_worker(conn: Connection) -> None:
    try:
        conn.recv()
    except Exception:
        return
    # Deliberately go silent without sending heartbeats or frames until watchdog kills PID
    time.sleep(30.0)


def _healthy_fake_live_worker(conn: Connection) -> None:
    from datetime import datetime, timezone

    try:
        req = conn.recv()
    except Exception:
        return
    cid = int(req["camera_id"])
    ccode = str(req["camera_code"])
    sid = str(req["session_id"])
    conn.send(
        {
            "event": "status",
            "camera_id": cid,
            "session_id": sid,
            "status": "running",
            "camera_status": "online",
            "reconnect_count": 0,
            "message": "Fake live active",
        }
    )
    frame_bytes = np.full((120, 160, 3), 80, dtype=np.uint8).tobytes()
    seq = 0
    while True:
        if conn.poll(0.05):
            try:
                cmd = conn.recv()
                if isinstance(cmd, dict) and cmd.get("cmd") == "stop":
                    break
            except Exception:
                break
        seq += 1
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            conn.send(
                {
                    "event": "frame",
                    "camera_id": cid,
                    "camera_code": ccode,
                    "source_type": "CCTV",
                    "source_mode": "LIVE",
                    "session_id": sid,
                    "seq": seq,
                    "captured_at_iso": now_iso,
                    "read_at_iso": now_iso,
                    "timestamp_source": "server_receive",
                    "video_pts_ms": None,
                    "width": 160,
                    "height": 120,
                    "original_width": 160,
                    "original_height": 120,
                    "timestamp_known": True,
                    "bgr_bytes": frame_bytes,
                    "shape": (120, 160, 3),
                    "frames_decoded": seq,
                    "frames_sampled": seq,
                    "timestamp_anomalies": 0,
                }
            )
        except Exception:
            break
    try:
        conn.send({"event": "stopped", "camera_id": cid, "session_id": sid, "reason": "user_stopped"})
    except Exception:
        pass


def _slow_closing_recorded_worker(conn: Connection) -> None:
    try:
        conn.recv()
    except Exception:
        return
    while True:
        if conn.poll(0.1):
            try:
                cmd = conn.recv()
                if isinstance(cmd, dict) and cmd.get("cmd") == "stop":
                    break
            except Exception:
                break
        time.sleep(0.05)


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
            config=IngestConfig(child_stop_timeout_seconds=1.0, live_reconnect_max_seconds=0.6),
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
        assert terminal[0]["status"] == "failed"
        assert terminal[0]["reason"] == "child_crashed"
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

        # Reconnecting then publisher stops -> waiting_for_source, resumes with new slot without duplicating old sequence, explicit stop ends cleanly
        gw.info["state"] = "reconnecting"
        await asyncio.sleep(0.15)
        gw.info = None
        await asyncio.sleep(0.25)
        ev_states = [e.get("status") for e in status_events if e.get("event") == "status"]
        assert "running" in ev_states
        assert "reconnecting" in ev_states
        assert "waiting_for_source" in ev_states
        assert not done.is_set()

        await sampler.stop(reason="user_stopped")
        await asyncio.wait_for(done.wait(), timeout=2.0)
        assert status_events[-1]["event"] == "stopped"
        assert status_events[-1]["reason"] == "user_stopped"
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


def test_watchdog_kills_silent_live_child_and_reconnects() -> None:
    async def _run() -> None:
        bus = FrameBus()
        stats = StatsConsumer()
        bus.register_consumer(stats)
        await bus.start()

        events: list[dict] = []
        recovered = asyncio.Event()

        async def on_evt(ev) -> None:
            events.append(
                {
                    "event": ev.event,
                    "status": ev.status,
                    "camera_status": ev.camera_status,
                    "reconnect_count": ev.reconnect_count,
                    "pid": ev.worker_pid,
                }
            )
            if ev.status == "running" and ev.reconnect_count >= 1:
                recovered.set()

        sm = StreamManager(
            config=IngestConfig(
                live_reconnect_max_seconds=6.0,
                child_silence_timeout_seconds=1.2,
                child_stop_timeout_seconds=1.5,
            ),
            frame_bus=bus,
            stats_consumer=stats,
            on_event=on_evt,
            worker_target=_silent_hanging_worker,
        )
        summary0 = await sm.start_session(
            camera_id=301,
            camera_code="CAM-WD-1",
            source_type="CCTV",
            source_mode="LIVE",
            session_id="wd-1",
            started_by=1,
            started_at_utc=datetime.now(timezone.utc),
            sample_fps=4.0,
            max_frame_side=320,
            protocol="RTSP",
            url="rtsp://127.0.0.1:8554/wd",
        )
        first_pid = summary0["worker_pid"]
        assert first_pid is not None
        # After silent child starts, respawned child uses _healthy_fake_live_worker
        sm._worker_target = _healthy_fake_live_worker  # noqa: SLF001

        await asyncio.wait_for(recovered.wait(), timeout=8.0)
        summary_after = sm.get_camera_processing_summary(301)
        assert summary_after["state"] == "running"
        assert summary_after["reconnect_count"] >= 1
        assert summary_after["worker_pid"] is not None
        assert summary_after["worker_pid"] != first_pid
        assert not psutil.pid_exists(first_pid)
        assert any(e["status"] == "reconnecting" and e["camera_status"] == "offline" for e in events)

        await sm.stop_all()

    asyncio.run(_run())


def test_killing_child_respawns_live_and_fails_recorded_with_child_crashed(tmp_path: Path) -> None:
    async def _run() -> None:
        bus = FrameBus()
        stats = StatsConsumer()
        bus.register_consumer(stats)
        await bus.start()

        rec_terminal: list[dict] = []
        rec_done = asyncio.Event()
        live_recovered = asyncio.Event()

        async def on_evt(ev) -> None:
            if ev.camera_id == 302 and ev.event in {"error", "completed", "stopped"}:
                rec_terminal.append({"event": ev.event, "status": ev.status, "reason": ev.reason})
                rec_done.set()
            if ev.camera_id == 303 and ev.status == "running" and ev.reconnect_count >= 1:
                live_recovered.set()

        sm = StreamManager(
            config=IngestConfig(live_reconnect_max_seconds=4.0, child_stop_timeout_seconds=1.5),
            frame_bus=bus,
            stats_consumer=stats,
            on_event=on_evt,
            worker_target=_slow_closing_recorded_worker,
        )

        # 1) RECORDED child killed -> immediately fails with child_crashed
        rec_sum = await sm.start_session(
            camera_id=302,
            camera_code="CAM-KREC",
            source_type="CCTV",
            source_mode="RECORDED",
            session_id="kill-rec-1",
            started_by=1,
            started_at_utc=datetime.now(timezone.utc),
            sample_fps=2.0,
            max_frame_side=320,
            recording_time_unknown=True,
            file_path=str(tmp_path / "dummy.mp4"),
        )
        rec_pid = int(rec_sum["worker_pid"])
        psutil.Process(rec_pid).kill()
        await asyncio.wait_for(rec_done.wait(), timeout=5.0)
        assert rec_terminal[0]["status"] == "failed"
        assert rec_terminal[0]["reason"] == "child_crashed"

        # 2) LIVE child killed -> respawns new worker PID and recovers running
        sm._worker_target = _healthy_fake_live_worker  # noqa: SLF001
        live_sum = await sm.start_session(
            camera_id=303,
            camera_code="CAM-KLIVE",
            source_type="CCTV",
            source_mode="LIVE",
            session_id="kill-live-1",
            started_by=1,
            started_at_utc=datetime.now(timezone.utc),
            sample_fps=4.0,
            max_frame_side=320,
            protocol="RTSP",
            url="rtsp://127.0.0.1:8554/klive",
        )
        first_live_pid = int(live_sum["worker_pid"])
        await asyncio.sleep(0.3)
        psutil.Process(first_live_pid).kill()
        await asyncio.wait_for(live_recovered.wait(), timeout=6.0)
        new_live_sum = sm.get_camera_processing_summary(303)
        assert new_live_sum["worker_pid"] is not None
        assert int(new_live_sum["worker_pid"]) != first_live_pid
        assert new_live_sum["reconnect_count"] >= 1

        await sm.stop_all()

    asyncio.run(_run())


def test_closing_parent_pipe_makes_child_exit_quickly() -> None:
    from camera_engine.ingest_worker import ingest_worker_main

    ctx = multiprocessing.get_context("spawn")
    p_conn, c_conn = ctx.Pipe(duplex=True)
    proc = ctx.Process(target=ingest_worker_main, args=(c_conn,), daemon=True)
    proc.start()
    c_conn.close()

    # Send start against unreachable RTSP port so worker enters retry backoff loop
    p_conn.send(
        {
            "cmd": "start",
            "camera_id": 304,
            "camera_code": "CAM-PIPE",
            "source_type": "CCTV",
            "source_mode": "LIVE",
            "session_id": "pipe-exit-1",
            "sample_fps": 2.0,
            "max_frame_side": 320,
            "protocol": "RTSP",
            "url": "rtsp://127.0.0.1:19993/pipe",
            "open_timeout_ms": 500,
            "read_timeout_ms": 500,
            "rtsp_transport": "tcp",
            "live_reconnect_max_seconds": 30.0,
        }
    )
    time.sleep(0.4)
    # Close parent pipe end -> child detects EOF and exits within a couple seconds
    t0 = time.monotonic()
    p_conn.close()
    proc.join(timeout=4.0)
    elapsed = time.monotonic() - t0
    assert not proc.is_alive()
    assert elapsed < 4.0


def test_four_parallel_recorded_sessions_complete_without_orphans(tmp_path: Path) -> None:
    from camera_engine.common import find_executable

    ff = find_executable("ffmpeg")
    if not ff:
        return

    clip = tmp_path / "parallel4.mp4"
    subprocess.run(
        [
            ff,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x180:rate=10",
            "-t",
            "2.0",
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

    async def _run() -> None:
        bus = FrameBus()
        stats = StatsConsumer()
        bus.register_consumer(stats)
        await bus.start()
        completed: dict[int, dict] = {}
        all_done = asyncio.Event()

        async def on_evt(ev) -> None:
            if ev.event in {"completed", "completed_with_errors", "error", "stopped"}:
                completed[ev.camera_id] = {
                    "event": ev.event,
                    "status": ev.status,
                    "sampled": ev.frames_sampled,
                    "dropped": ev.frames_dropped,
                }
                if len(completed) == 4:
                    all_done.set()

        sm = StreamManager(
            config=IngestConfig(max_concurrent=4, recorded_credits=6, child_stop_timeout_seconds=3.0),
            frame_bus=bus,
            stats_consumer=stats,
            on_event=on_evt,
        )
        parent = psutil.Process()
        before_pids = {c.pid for c in parent.children(recursive=True)}

        for idx in range(4):
            await sm.start_session(
                camera_id=400 + idx,
                camera_code=f"CAM-PAR-{idx}",
                source_type="MOBILE" if idx == 3 else "CCTV",
                source_mode="RECORDED",
                session_id=f"par-{idx}",
                started_by=1,
                started_at_utc=datetime.now(timezone.utc),
                sample_fps=2.0,
                max_frame_side=320,
                playback_speed=0.0,
                recording_time_unknown=True,
                file_path=str(clip),
            )

        await asyncio.wait_for(all_done.wait(), timeout=20.0)
        await sm.stop_all()
        await asyncio.sleep(0.3)

        assert len(completed) == 4
        for idx in range(4):
            res = completed[400 + idx]
            assert res["status"] == "completed"
            assert res["sampled"] >= 3
            assert res["dropped"] == 0

        after_pids = {c.pid for c in parent.children(recursive=True) if c.is_running()}
        assert after_pids.issubset(before_pids)

    asyncio.run(_run())


def test_c1_stdio_ipc_launch_from_different_cwd_stdio_isolation_and_parent_death(tmp_path: Path) -> None:
    """Prove C1: launch from C:\\, fd 1/2 devnull isolation with stray print & fake credential, and child exit on parent death."""
    repo_root = Path(__file__).resolve().parents[2]
    diff_cwd = Path(os.path.splitdrive(str(repo_root))[0] + os.sep)
    if not diff_cwd.is_dir():
        diff_cwd = tmp_path

    # (a) Server process launched from a different cwd (e.g. C:\) starts --stdio-ipc worker cleanly
    a_script = tmp_path / "run_from_other_cwd.py"
    a_script.write_text(
        "\n".join(
            [
                "import asyncio, json, os, sys",
                f"sys.path.insert(0, {str(repo_root)!r})",
                "from datetime import datetime, timezone",
                "from camera_engine.stream_manager import IngestConfig, StreamManager",
                "from camera_engine.frame_bus import FrameBus",
                "from camera_engine.consumers import StatsConsumer",
                "async def main():",
                "    bus = FrameBus(); stats = StatsConsumer(); bus.register_consumer(stats); await bus.start()",
                "    sm = StreamManager(config=IngestConfig(max_concurrent=2), frame_bus=bus, stats_consumer=stats)",
                "    summary = await sm.start_session(camera_id=901, camera_code='C1-CWD', source_type='CCTV', source_mode='RECORDED', session_id='c1-cwd-1', started_by=1, started_at_utc=datetime.now(timezone.utc), sample_fps=2.0, max_frame_side=320, playback_speed=0.0, recording_time_unknown=True, file_path=__import__('sys').argv[1])",
                "    await asyncio.sleep(0.5)",
                "    snap = sm.get_camera_processing_summary(901)",
                "    await sm.stop_all()",
                "    await bus.stop()",
                "    print('C1_A_JSON=' + json.dumps({'cwd': os.getcwd(), 'worker_pid': summary.get('worker_pid'), 'state': snap.get('state')}))",
                "asyncio.run(main())",
            ]
        ),
        encoding="utf-8",
    )
    bad_vid = tmp_path / "missing_clip.mp4"
    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc_a = subprocess.run(
        [sys.executable, str(a_script), str(bad_vid)],
        cwd=str(diff_cwd),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc_a.returncode == 0, proc_a.stderr
    a_line = [ln for ln in proc_a.stdout.splitlines() if ln.startswith("C1_A_JSON=")]
    assert a_line, proc_a.stdout
    a_data = json.loads(a_line[0].split("=", 1)[1])
    assert Path(a_data["cwd"]).resolve() == diff_cwd.resolve()
    assert int(a_data["worker_pid"]) > 0
    print("C1_A_RESULT=", a_data)

    # (b) Child's fd 1 & fd 2 are redirected to devnull; stray print and fake credential cannot corrupt IPC or stderr
    b_runner = tmp_path / "c1_b_child.py"
    b_runner.write_text(
        "\n".join(
            [
                "import os, sys",
                f"sys.path.insert(0, {str(repo_root)!r})",
                "import camera_engine.ingest_worker as iw",
                "orig_entry = iw.ingest_worker_main",
                "def wrapped(conn):",
                "    print('STRAY_PRINT_SHOULD_NOT_CORRUPT_IPC')",
                "    os.write(1, b'RAW_FD1_NOISE\\n')",
                "    sys.stderr.write('rtsp://admin:FAKE_CREDENTIAL_SECRET@10.9.9.9/live\\n')",
                "    os.write(2, b'RAW_FD2_SECRET_Password123!\\n')",
                "    req = conn.recv()",
                "    conn.send({'event': 'probe_ok', 'camera_id': req['camera_id'], 'secret_seen': False})",
                "    conn.close()",
                "iw.ingest_worker_main = wrapped",
                "sys.argv = ['camera_engine.ingest_worker', '--stdio-ipc']",
                "iw.main()",
            ]
        ),
        encoding="utf-8",
    )
    from camera_engine.stream_manager import _PopenPipeConn

    p_b = subprocess.Popen(
        [sys.executable, str(b_runner)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(diff_cwd),
    )
    pconn_b = _PopenPipeConn(p_b)
    pconn_b.send({"cmd": "start", "camera_id": 902})
    msg_b = pconn_b._rx_queue.get(timeout=5.0)  # noqa: SLF001
    pconn_b.close()
    stderr_b = p_b.stderr.read() if p_b.stderr else b""
    p_b.wait(timeout=5.0)
    assert msg_b == {"event": "probe_ok", "camera_id": 902, "secret_seen": False}
    assert b"FAKE_CREDENTIAL_SECRET" not in stderr_b
    assert b"RAW_FD2_SECRET" not in stderr_b
    print("C1_B_RESULT=", {"ipc_msg": msg_b, "stderr_len": len(stderr_b)})

    # (c) Killing parent process terminates the spawned --stdio-ipc child cleanly
    pid_file = tmp_path / "child_pid.txt"
    parent_script = tmp_path / "parent_holder.py"
    parent_script.write_text(
        "\n".join(
            [
                "import os, subprocess, sys, time",
                f"sys.path.insert(0, {str(repo_root)!r})",
                "from camera_engine.stream_manager import _PopenPipeConn",
                "env = os.environ.copy()",
                f"env['PYTHONPATH'] = {str(repo_root)!r}",
                f"p = subprocess.Popen([sys.executable, '-m', 'camera_engine.ingest_worker', '--stdio-ipc'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd={str(repo_root)!r}, env=env)",
                "conn = _PopenPipeConn(p)",
                "conn.send({'cmd': 'start', 'camera_id': 903, 'camera_code': 'C1-PDIE', 'source_type': 'CCTV', 'source_mode': 'LIVE', 'session_id': 'pdie-1', 'sample_fps': 2.0, 'max_frame_side': 320, 'protocol': 'RTSP', 'url': 'rtsp://127.0.0.1:19991/dead', 'open_timeout_ms': 400, 'read_timeout_ms': 400, 'rtsp_transport': 'tcp', 'live_reconnect_max_seconds': 60.0})",
                f"open({str(pid_file)!r}, 'w').write(str(p.pid))",
                "while True:",
                "    time.sleep(1.0)",
            ]
        ),
        encoding="utf-8",
    )
    parent_proc = subprocess.Popen([sys.executable, str(parent_script)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    child_pid = 0
    try:
        wait_pid = time.monotonic() + 10.0
        while time.monotonic() < wait_pid:
            if pid_file.is_file() and pid_file.read_text().strip().isdigit():
                child_pid = int(pid_file.read_text().strip())
                break
            time.sleep(0.05)
        assert child_pid > 0
        assert psutil.pid_exists(child_pid)
        psutil.Process(parent_proc.pid).kill()
        parent_proc.wait(timeout=5.0)

        t_die0 = time.monotonic()
        wait_die = t_die0 + 8.0
        while time.monotonic() < wait_die:
            if not psutil.pid_exists(child_pid):
                break
            time.sleep(0.1)
        die_elapsed = round(time.monotonic() - t_die0, 3)
        assert not psutil.pid_exists(child_pid)
        print("C1_C_RESULT=", {"parent_pid": parent_proc.pid, "child_pid": child_pid, "child_exited": True, "elapsed_seconds": die_elapsed})
    finally:
        if psutil.pid_exists(parent_proc.pid):
            psutil.Process(parent_proc.pid).kill()
        if child_pid and psutil.pid_exists(child_pid):
            psutil.Process(child_pid).kill()


