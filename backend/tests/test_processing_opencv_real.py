from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

VIDEO_FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "video"

from camera_engine.cctv.live import run_cctv_live_ingestion
from camera_engine.common import find_executable
from camera_engine.consumers import StatsConsumer
from camera_engine.frame_bus import FrameBus, FrameConsumer
from camera_engine.frame_packet import FramePacket
from camera_engine.recorded.reader import run_recorded_ingestion
from camera_engine.stream_manager import IngestConfig, StreamManager


def _ffmpeg_or_skip() -> str:
    ff = find_executable("ffmpeg")
    if not ff:
        pytest.skip("ffmpeg executable not available")
    return ff


def _make_video(
    ff: str,
    dest: Path,
    *,
    width: int = 320,
    height: int = 180,
    fps: int = 20,
    duration: float = 3.0,
    codec: str = "libx264",
    display_rotation: int | None = None,
) -> Path:
    raw_target = dest.with_name(f"_raw_{dest.name}") if display_rotation is not None else dest
    subprocess.run(
        [
            ff,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size={width}x{height}:rate={fps}",
            "-t",
            str(duration),
            "-c:v",
            codec,
            "-pix_fmt",
            "yuv420p",
            str(raw_target),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if display_rotation is not None:
        subprocess.run(
            [
                ff,
                "-y",
                "-display_rotation",
                str(display_rotation),
                "-i",
                str(raw_target),
                "-c",
                "copy",
                str(dest),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        raw_target.unlink(missing_ok=True)
    return dest


def test_recorded_ingestion_video_time_sampling_utc_conversion_and_speed_invariance(tmp_path: Path) -> None:
    ff = _ffmpeg_or_skip()
    mp4 = _make_video(ff, tmp_path / "ten_sec_10fps.mp4", width=1280, height=720, fps=10, duration=4.0)

    def _run_once(speed: float) -> tuple[list[dict], list[dict]]:
        emitted: list[dict] = []
        credits = {"n": 0}
        # Unlimited credits for pure reader test
        def poll(_wait: float) -> list[dict]:
            if credits["n"] < 200:
                credits["n"] += 50
                return [{"cmd": "credit", "n": 50}]
            return []

        run_recorded_ingestion(
            file_path=mp4,
            camera_id=10,
            camera_code="CAM-REC-01",
            source_type="CCTV",
            source_mode="RECORDED",
            session_id=f"s-{speed}",
            sample_fps=2.0,
            max_frame_side=640,
            playback_speed=speed,
            recording_started_at="2026-11-30T10:00:00+05:30",
            recording_time_unknown=False,
            initial_credits=50,
            poll_control=poll,
            emit=emitted.append,
        )
        frames = [e for e in emitted if e["event"] == "frame"]
        return frames, emitted

    frames_fast, events_fast = _run_once(0.0)
    frames_4x, events_4x = _run_once(4.0)

    assert any(e["event"] == "completed" for e in events_fast)
    assert any(e["event"] == "completed" for e in events_4x)
    # 4 seconds at 2.0 fps -> 8 frames cleanly (tolerate container end rounding 7..9)
    assert 7 <= len(frames_fast) <= 9
    assert len(frames_fast) == len(frames_4x)

    prev_pts = -1.0
    prev_iso = ""
    for ff_item, f4_item in zip(frames_fast, frames_4x, strict=True):
        assert ff_item["width"] == 640 and ff_item["height"] == 360
        assert ff_item["original_width"] == 1280 and ff_item["original_height"] == 720
        assert ff_item["timestamp_known"] is True
        assert ff_item["video_pts_ms"] > prev_pts
        prev_pts = ff_item["video_pts_ms"]
        assert abs(ff_item["video_pts_ms"] - f4_item["video_pts_ms"]) < 1e-3
        # +05:30 -> 04:30:00 UTC
        assert ff_item["captured_at_iso"].startswith("2026-11-30T04:30:")
        assert ff_item["captured_at_iso"] > prev_iso
        prev_iso = ff_item["captured_at_iso"]


def test_recorded_unknown_timestamp_and_portrait_orientation_and_hevc(tmp_path: Path) -> None:
    ff = _ffmpeg_or_skip()
    rot_mp4 = _make_video(
        ff,
        tmp_path / "portrait_rot.mp4",
        width=320,
        height=180,
        fps=10,
        duration=1.5,
        display_rotation=90,
    )
    emitted: list[dict] = []
    sess_start = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)
    run_recorded_ingestion(
        file_path=rot_mp4,
        camera_id=11,
        camera_code="CAM-MOB-REC",
        source_type="MOBILE",
        source_mode="RECORDED",
        session_id="s-rot",
        sample_fps=2.0,
        max_frame_side=960,
        playback_speed=0.0,
        recording_started_at=None,
        recording_time_unknown=True,
        session_started_at=sess_start,
        initial_credits=20,
        poll_control=lambda _w: [],
        emit=emitted.append,
    )
    frames = [e for e in emitted if e["event"] == "frame"]
    assert len(frames) >= 2
    assert frames[0]["timestamp_known"] is False
    # Rotated 90 deg -> portrait upright height > width (320 > 180)
    assert frames[0]["height"] > frames[0]["width"]
    assert frames[0]["captured_at_iso"].startswith("2026-11-30T12:00:")

    # Synthetic HEVC .mov verification
    hevc_mov = _make_video(
        ff,
        tmp_path / "synth_hevc.mov",
        width=320,
        height=180,
        fps=10,
        duration=1.5,
        codec="libx265",
        display_rotation=90,
    )
    emitted_hevc: list[dict] = []
    run_recorded_ingestion(
        file_path=hevc_mov,
        camera_id=12,
        camera_code="CAM-HEVC",
        source_type="MOBILE",
        source_mode="RECORDED",
        session_id="s-hevc",
        sample_fps=2.0,
        max_frame_side=960,
        playback_speed=0.0,
        recording_started_at=None,
        recording_time_unknown=True,
        session_started_at=sess_start,
        initial_credits=20,
        poll_control=lambda _w: [],
        emit=emitted_hevc.append,
    )
    hevc_frames = [e for e in emitted_hevc if e["event"] == "frame"]
    assert len(hevc_frames) >= 2
    assert hevc_frames[0]["height"] > hevc_frames[0]["width"]


def test_recorded_stream_manager_credit_backpressure_zero_drops(tmp_path: Path) -> None:
    ff = _ffmpeg_or_skip()
    mp4 = _make_video(ff, tmp_path / "credit_test.mp4", width=320, height=180, fps=10, duration=4.0)

    class SlowBlockConsumer(FrameConsumer):
        name = "slow_rec_block"
        policy = "block"
        queue_maxsize = 2

        def __init__(self) -> None:
            self.seqs: list[int] = []

        async def on_frame(self, packet: FramePacket) -> None:
            await asyncio.sleep(0.05)
            self.seqs.append(packet.seq)

    async def _run() -> None:
        bus = FrameBus()
        stats = StatsConsumer()
        slow = SlowBlockConsumer()
        bus.register_consumer(stats)
        bus.register_consumer(slow)
        await bus.start()

        terminal: list[dict] = []
        done = asyncio.Event()

        async def on_evt(ev) -> None:
            if ev.event in {"completed", "error", "stopped"}:
                terminal.append({"event": ev.event, "dropped": ev.frames_dropped, "sampled": ev.frames_sampled})
                done.set()

        sm = StreamManager(
            config=IngestConfig(recorded_credits=3, child_stop_timeout_seconds=3.0),
            frame_bus=bus,
            stats_consumer=stats,
            on_event=on_evt,
        )
        await sm.start_session(
            camera_id=55,
            camera_code="CAM-BP",
            source_type="CCTV",
            source_mode="RECORDED",
            session_id="rec-bp-1",
            started_by=1,
            started_at_utc=datetime.now(timezone.utc),
            sample_fps=3.0,
            max_frame_side=320,
            playback_speed=0.0,
            recording_time_unknown=True,
            file_path=str(mp4),
        )
        await asyncio.wait_for(done.wait(), timeout=15.0)
        await sm.stop_all()

        assert len(terminal) == 1 and terminal[0]["event"] == "completed"
        assert terminal[0]["dropped"] == 0
        expected_total = terminal[0]["sampled"]
        assert expected_total >= 10
        assert slow.seqs == list(range(1, expected_total + 1))

    asyncio.run(_run())


def test_live_rtsp_unreachable_times_out_boundedly_and_scrubs_credentials() -> None:
    events: list[dict] = []
    secret_pw = "SuperSecretRtspPass987!"
    t0 = time.monotonic()
    run_cctv_live_ingestion(
        protocol="RTSP",
        url="rtsp://127.0.0.1:19997/cam1",
        host=None,
        port=None,
        username="camadmin",
        password=secret_pw,
        camera_id=88,
        camera_code="CAM-DEAD",
        session_id="dead-1",
        sample_fps=2.0,
        max_frame_side=640,
        open_timeout_ms=600,
        read_timeout_ms=600,
        rtsp_transport="tcp",
        live_reconnect_max_seconds=1.2,
        poll_control=lambda w: time.sleep(w) or [],
        emit=events.append,
    )
    elapsed = time.monotonic() - t0
    assert elapsed < 8.0
    statuses = [e.get("status") for e in events if e.get("event") == "status"]
    errors = [e for e in events if e.get("event") == "error"]
    assert "reconnecting" in statuses
    assert len(errors) == 1
    serialized = str(events)
    assert secret_pw not in serialized
    assert "camadmin:" not in serialized


def test_live_capture_reconnect_recovery_with_fake_capture() -> None:
    events: list[dict] = []
    attempt = {"n": 0}
    stop_flag = {"stop": False}

    class _FakeCap:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.reads = 0

        def isOpened(self) -> bool:
            return True

        def read(self):
            self.reads += 1
            time.sleep(0.02)
            # First connection drops after 3 frames; second emits frames continuously until stopped
            if self.idx == 1 and self.reads > 3:
                return False, None
            if self.idx >= 2 and self.reads >= 4:
                stop_flag["stop"] = True
            return True, np.full((120, 160, 3), self.idx * 50, dtype=np.uint8)

        def release(self) -> None:
            pass

    def cap_factory(_url: str):
        attempt["n"] += 1
        return _FakeCap(attempt["n"])

    def poll_control(w: float) -> list[dict]:
        if stop_flag["stop"]:
            return [{"cmd": "stop"}]
        if w > 0:
            time.sleep(w)
        return [{"cmd": "stop"}] if stop_flag["stop"] else []

    run_cctv_live_ingestion(
        protocol="RTSP",
        url="rtsp://10.0.0.2/live",
        host=None,
        port=None,
        username=None,
        password=None,
        camera_id=90,
        camera_code="CAM-RECON",
        session_id="recon-1",
        sample_fps=5.0,
        max_frame_side=320,
        open_timeout_ms=500,
        read_timeout_ms=500,
        rtsp_transport="tcp",
        live_reconnect_max_seconds=5.0,
        poll_control=poll_control,
        emit=events.append,
        capture_factory=cap_factory,
    )

    statuses = [e.get("status") for e in events if e.get("event") == "status"]
    assert attempt["n"] >= 2
    assert statuses == ["running", "reconnecting", "running"]
    assert any(e.get("event") == "stopped" for e in events)


def test_recorded_non_monotonic_pts_tracks_anomalies_and_stays_monotonic(tmp_path: Path, monkeypatch) -> None:
    import cv2

    fake_file = tmp_path / "weird_pts.mp4"
    fake_file.write_bytes(b"placeholder")
    pts_seq = [0.0, 500.0, 200.0, 1500.0, 2000.0]
    frames = [np.zeros((120, 160, 3), dtype=np.uint8) for _ in pts_seq]

    class _FakeRecordedCap:
        def __init__(self) -> None:
            self.idx = -1

        def open(self, *_args, **_kwargs) -> bool:
            return True

        def set(self, *_args, **_kwargs) -> bool:
            return True

        def get(self, prop: int) -> float:
            if prop == cv2.CAP_PROP_FPS:
                return 2.0
            if prop == cv2.CAP_PROP_POS_MSEC:
                return pts_seq[self.idx]
            return 0.0

        def read(self):
            self.idx += 1
            if self.idx >= len(frames):
                return False, None
            return True, frames[self.idx]

        def release(self) -> None:
            pass

    monkeypatch.setattr(cv2, "VideoCapture", lambda *_a, **_kw: _FakeRecordedCap())
    events: list[dict] = []
    run_recorded_ingestion(
        file_path=fake_file,
        camera_id=19,
        camera_code="CAM-PTS",
        source_type="CCTV",
        source_mode="RECORDED",
        session_id="pts-1",
        sample_fps=2.0,
        max_frame_side=320,
        playback_speed=0.0,
        recording_started_at="2026-11-30T10:00:00Z",
        recording_time_unknown=False,
        initial_credits=20,
        poll_control=lambda _w: [],
        emit=events.append,
    )
    completed = next(e for e in events if e["event"] == "completed")
    assert completed["timestamp_anomalies"] == 1
    out_frames = [e for e in events if e["event"] == "frame"]
    pts_out = [f["video_pts_ms"] for f in out_frames]
    assert pts_out == sorted(pts_out)
    assert len(set(pts_out)) == len(pts_out)


def test_real_video_fixtures_1080p_portrait_rotation_and_paced_backpressure(tmp_path: Path) -> None:
    import json

    ff = _ffmpeg_or_skip()
    fp = find_executable("ffprobe")
    assert fp is not None

    real_1080 = VIDEO_FIXTURES_DIR / "cctv_like_1080p.mp4"
    real_portrait = VIDEO_FIXTURES_DIR / "phone_portrait.mp4"
    assert real_1080.is_file(), f"Missing video fixture: {real_1080}"
    assert real_portrait.is_file(), f"Missing video fixture: {real_portrait}"

    # 1) Real cctv_like_1080p.mp4 -> downscaled to 960x540 at 2 fps
    emitted_1080: list[dict] = []
    run_recorded_ingestion(
        file_path=real_1080,
        camera_id=101,
        camera_code="CAM-1080",
        source_type="CCTV",
        source_mode="RECORDED",
        session_id="fix-1080",
        sample_fps=2.0,
        max_frame_side=960,
        recording_time_unknown=True,
        initial_credits=100,
        poll_control=lambda _w: [],
        emit=emitted_1080.append,
    )
    f1080 = [e for e in emitted_1080 if e["event"] == "frame"]
    assert 19 <= len(f1080) <= 21
    assert f1080[0]["original_width"] == 1920 and f1080[0]["original_height"] == 1080
    assert f1080[0]["width"] == 960 and f1080[0]["height"] == 540

    # 2) Real phone_portrait.mp4 -> inspect ffprobe metadata & assert upright portrait emitted
    probe_portrait = json.loads(
        subprocess.run(
            [
                fp,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name,width,height:stream_side_data:stream_tags=rotate",
                "-of",
                "json",
                str(real_portrait),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    print(f"\nOBS real phone_portrait.mp4 ffprobe={probe_portrait}")
    emitted_port: list[dict] = []
    run_recorded_ingestion(
        file_path=real_portrait,
        camera_id=102,
        camera_code="CAM-PORTRAIT",
        source_type="MOBILE",
        source_mode="RECORDED",
        session_id="fix-port",
        sample_fps=2.0,
        max_frame_side=960,
        recording_time_unknown=True,
        initial_credits=100,
        poll_control=lambda _w: [],
        emit=emitted_port.append,
    )
    fport = [e for e in emitted_port if e["event"] == "frame"]
    assert len(fport) >= 25
    assert fport[0]["height"] > fport[0]["width"]
    print(
        f"OBS real phone_portrait.mp4 coded={probe_portrait['streams'][0]['width']}x{probe_portrait['streams'][0]['height']} "
        f"emitted={fport[0]['width']}x{fport[0]['height']}"
    )

    # 3) Synthetic rotated MP4 with explicit Display Matrix (-display_rotation 90 -c copy) proving OpenCV auto-rotates
    disp_rot = _make_video(
        ff,
        tmp_path / "disp_matrix_90.mp4",
        width=320,
        height=180,
        fps=10,
        duration=1.5,
        display_rotation=90,
    )
    probe_disp = json.loads(
        subprocess.run(
            [
                fp,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name,width,height:stream_side_data",
                "-of",
                "json",
                str(disp_rot),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    print(f"OBS synth display_rotation ffprobe={probe_disp}")
    emitted_disp: list[dict] = []
    run_recorded_ingestion(
        file_path=disp_rot,
        camera_id=103,
        camera_code="CAM-DISP90",
        source_type="MOBILE",
        source_mode="RECORDED",
        session_id="fix-disp90",
        sample_fps=2.0,
        max_frame_side=960,
        recording_time_unknown=True,
        initial_credits=20,
        poll_control=lambda _w: [],
        emit=emitted_disp.append,
    )
    fdisp = [e for e in emitted_disp if e["event"] == "frame"]
    assert fdisp[0]["height"] > fdisp[0]["width"]
    print(
        f"OBS synth disp_matrix_90.mp4 coded={probe_disp['streams'][0]['width']}x{probe_disp['streams'][0]['height']} "
        f"emitted={fdisp[0]['width']}x{fdisp[0]['height']}"
    )

    # 4) Playback speed pacing (2.0x) WITH credit backpressure still delivers 0 dropped frames cleanly
    paced_clip = _make_video(ff, tmp_path / "paced_bp.mp4", width=320, height=180, fps=10, duration=3.0)

    class _SlowBlockConsumer2(FrameConsumer):
        name = "slow_paced_block"
        policy = "block"
        queue_maxsize = 2

        def __init__(self) -> None:
            self.seqs: list[int] = []

        async def on_frame(self, packet: FramePacket) -> None:
            await asyncio.sleep(0.05)
            self.seqs.append(packet.seq)

    async def _run_paced() -> None:
        bus = FrameBus()
        stats = StatsConsumer()
        slow = _SlowBlockConsumer2()
        bus.register_consumer(stats)
        bus.register_consumer(slow)
        await bus.start()
        term: list[dict] = []
        done = asyncio.Event()

        async def on_evt(ev) -> None:
            if ev.event in {"completed", "error"}:
                term.append({"event": ev.event, "dropped": ev.frames_dropped, "sampled": ev.frames_sampled})
                done.set()

        sm = StreamManager(
            config=IngestConfig(recorded_credits=3, child_stop_timeout_seconds=3.0),
            frame_bus=bus,
            stats_consumer=stats,
            on_event=on_evt,
        )
        t0 = time.monotonic()
        await sm.start_session(
            camera_id=104,
            camera_code="CAM-PACED",
            source_type="CCTV",
            source_mode="RECORDED",
            session_id="rec-paced-1",
            started_by=1,
            started_at_utc=datetime.now(timezone.utc),
            sample_fps=3.0,
            max_frame_side=320,
            playback_speed=2.0,
            recording_time_unknown=True,
            file_path=str(paced_clip),
        )
        await asyncio.wait_for(done.wait(), timeout=15.0)
        elapsed = time.monotonic() - t0
        await sm.stop_all()
        assert term[0]["event"] == "completed"
        assert term[0]["dropped"] == 0
        # 3s video at 2.0x takes roughly >= 1.2s paced (plus credit backpressure)
        assert elapsed >= 1.1
        assert slow.seqs == list(range(1, term[0]["sampled"] + 1))

    asyncio.run(_run_paced())


def test_recorded_truncated_file_completes_with_errors_truncated_or_corrupt(tmp_path: Path) -> None:
    ff = _ffmpeg_or_skip()
    full_mp4 = tmp_path / "faststart_full.mp4"
    subprocess.run(
        [
            ff,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x180:rate=15",
            "-t",
            "4.0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(full_mp4),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    trunc_mp4 = tmp_path / "faststart_trunc.mp4"
    raw = full_mp4.read_bytes()
    trunc_mp4.write_bytes(raw[: len(raw) // 2])

    async def _run() -> None:
        bus = FrameBus()
        stats = StatsConsumer()
        bus.register_consumer(stats)
        await bus.start()
        term: list[dict] = []
        done = asyncio.Event()

        async def on_evt(ev) -> None:
            if ev.event in {"completed", "completed_with_errors", "error", "stopped"}:
                term.append({"event": ev.event, "status": ev.status, "reason": ev.reason, "sampled": ev.frames_sampled})
                done.set()

        sm = StreamManager(frame_bus=bus, stats_consumer=stats, on_event=on_evt)
        await sm.start_session(
            camera_id=201,
            camera_code="CAM-TRUNC",
            source_type="CCTV",
            source_mode="RECORDED",
            session_id="rec-trunc-1",
            started_by=1,
            started_at_utc=datetime.now(timezone.utc),
            sample_fps=2.0,
            max_frame_side=320,
            playback_speed=0.0,
            recording_time_unknown=True,
            file_path=str(trunc_mp4),
        )
        await asyncio.wait_for(done.wait(), timeout=12.0)
        await sm.stop_all()
        assert len(term) == 1
        assert term[0]["event"] == "completed_with_errors"
        assert term[0]["status"] == "completed_with_errors"
        assert term[0]["reason"] == "TRUNCATED_OR_CORRUPT"
        assert term[0]["sampled"] >= 1

    asyncio.run(_run())


def test_recorded_garbage_bytes_renamed_mp4_fails_corrupt_video(tmp_path: Path) -> None:
    garbage_mp4 = tmp_path / "garbage.mp4"
    garbage_mp4.write_bytes(b"NOT_A_REAL_VIDEO_CONTAINER_0123456789" * 64)

    async def _run() -> None:
        bus = FrameBus()
        stats = StatsConsumer()
        bus.register_consumer(stats)
        await bus.start()
        term: list[dict] = []
        done = asyncio.Event()

        async def on_evt(ev) -> None:
            if ev.event in {"completed", "completed_with_errors", "error", "stopped"}:
                term.append({"event": ev.event, "status": ev.status, "reason": ev.reason})
                done.set()

        sm = StreamManager(frame_bus=bus, stats_consumer=stats, on_event=on_evt)
        await sm.start_session(
            camera_id=202,
            camera_code="CAM-GARB",
            source_type="CCTV",
            source_mode="RECORDED",
            session_id="rec-garb-1",
            started_by=1,
            started_at_utc=datetime.now(timezone.utc),
            sample_fps=2.0,
            max_frame_side=320,
            playback_speed=0.0,
            recording_time_unknown=True,
            file_path=str(garbage_mp4),
        )
        await asyncio.wait_for(done.wait(), timeout=12.0)
        await sm.stop_all()
        assert term[0]["status"] == "failed"
        assert term[0]["reason"] == "CORRUPT_VIDEO"

    asyncio.run(_run())


def test_recorded_unsupported_codec_reports_reencode_advice(tmp_path: Path) -> None:
    ff = _ffmpeg_or_skip()
    png_mov = tmp_path / "unsupported_png.mov"
    subprocess.run(
        [ff, "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=5", "-t", "0.8", "-c:v", "png", str(png_mov)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    events: list[dict] = []
    run_recorded_ingestion(
        file_path=png_mov,
        camera_id=203,
        camera_code="CAM-UNSUP",
        source_type="MOBILE",
        source_mode="RECORDED",
        session_id="rec-unsup-1",
        sample_fps=2.0,
        max_frame_side=320,
        recording_time_unknown=True,
        poll_control=lambda _w: [],
        emit=events.append,
    )
    err = next(e for e in events if e["event"] == "error")
    assert err["code"] == "UNSUPPORTED_CODEC"
    assert "re-encode" in err["message"].lower()
    assert "libx264" in err["message"].lower()


def test_recorded_missing_video_file_fails_video_file_missing(tmp_path: Path) -> None:
    events: list[dict] = []
    run_recorded_ingestion(
        file_path=tmp_path / "does_not_exist.mp4",
        camera_id=204,
        camera_code="CAM-MISS",
        source_type="CCTV",
        source_mode="RECORDED",
        session_id="rec-miss-1",
        sample_fps=2.0,
        max_frame_side=320,
        recording_time_unknown=True,
        poll_control=lambda _w: [],
        emit=events.append,
    )
    err = next(e for e in events if e["event"] == "error")
    assert err["code"] == "VIDEO_FILE_MISSING"


def test_recorded_zero_missing_fps_metadata_still_processes(tmp_path: Path, monkeypatch) -> None:
    import cv2

    fake_file = tmp_path / "zero_fps.mp4"
    fake_file.write_bytes(b"fake")
    frames = [np.full((120, 160, 3), i * 30, dtype=np.uint8) for i in range(6)]

    class _ZeroFpsCap:
        def __init__(self) -> None:
            self.idx = -1

        def open(self, *_a, **_kw) -> bool:
            return True

        def set(self, *_a, **_kw) -> bool:
            return True

        def get(self, prop: int) -> float:
            if prop == cv2.CAP_PROP_FPS:
                return 0.0
            if prop == cv2.CAP_PROP_POS_MSEC:
                return float(max(0, self.idx) * 200)
            return 0.0

        def read(self):
            self.idx += 1
            if self.idx >= len(frames):
                return False, None
            return True, frames[self.idx]

        def release(self) -> None:
            pass

    monkeypatch.setattr(cv2, "VideoCapture", lambda *_a, **_kw: _ZeroFpsCap())
    events: list[dict] = []
    run_recorded_ingestion(
        file_path=fake_file,
        camera_id=205,
        camera_code="CAM-ZFPS",
        source_type="CCTV",
        source_mode="RECORDED",
        session_id="rec-zfps-1",
        sample_fps=2.0,
        max_frame_side=320,
        playback_speed=0.0,
        recording_time_unknown=True,
        initial_credits=20,
        poll_control=lambda _w: [],
        emit=events.append,
    )
    assert any(e["event"] == "completed" for e in events)
    assert len([e for e in events if e["event"] == "frame"]) >= 2


def test_recorded_thirty_consecutive_decode_errors_fails_corrupt_video(tmp_path: Path, monkeypatch) -> None:
    import cv2

    fake_file = tmp_path / "corrupt30.mp4"
    fake_file.write_bytes(b"fake")

    class _Corrupt30Cap:
        def __init__(self) -> None:
            self.step = 0

        def open(self, *_a, **_kw) -> bool:
            return True

        def set(self, *_a, **_kw) -> bool:
            return True

        def get(self, prop: int) -> float:
            if prop == cv2.CAP_PROP_FPS:
                return 10.0
            if prop == cv2.CAP_PROP_FRAME_COUNT:
                return 100.0
            if prop == cv2.CAP_PROP_POS_FRAMES:
                return float(self.step)
            if prop == cv2.CAP_PROP_POS_MSEC:
                return float(self.step * 100)
            return 0.0

        def read(self):
            self.step += 1
            if self.step <= 2:
                return True, np.full((120, 160, 3), self.step * 40, dtype=np.uint8)
            return False, None

        def release(self) -> None:
            pass

    monkeypatch.setattr(cv2, "VideoCapture", lambda *_a, **_kw: _Corrupt30Cap())
    events: list[dict] = []
    run_recorded_ingestion(
        file_path=fake_file,
        camera_id=206,
        camera_code="CAM-COR30",
        source_type="CCTV",
        source_mode="RECORDED",
        session_id="rec-cor30-1",
        sample_fps=5.0,
        max_frame_side=320,
        playback_speed=0.0,
        recording_time_unknown=True,
        initial_credits=20,
        poll_control=lambda _w: [],
        emit=events.append,
    )
    err = next(e for e in events if e["event"] == "error")
    assert err["code"] == "CORRUPT_VIDEO"


def test_live_reconnect_gives_up_after_max_seconds() -> None:
    async def _run() -> None:
        bus = FrameBus()
        stats = StatsConsumer()
        bus.register_consumer(stats)
        await bus.start()
        seen: list[tuple[str, str, str | None]] = []
        done = asyncio.Event()

        async def on_evt(ev) -> None:
            seen.append((ev.event, ev.status, ev.camera_status))
            if ev.event in {"error", "completed", "stopped"}:
                done.set()

        sm = StreamManager(
            config=IngestConfig(
                live_reconnect_max_seconds=0.9,
                rtsp_open_timeout_ms=400,
                rtsp_read_timeout_ms=400,
                child_stop_timeout_seconds=2.0,
            ),
            frame_bus=bus,
            stats_consumer=stats,
            on_event=on_evt,
        )
        t0 = time.monotonic()
        await sm.start_session(
            camera_id=207,
            camera_code="CAM-GIVEUP",
            source_type="CCTV",
            source_mode="LIVE",
            session_id="live-giveup-1",
            started_by=1,
            started_at_utc=datetime.now(timezone.utc),
            sample_fps=2.0,
            max_frame_side=320,
            protocol="RTSP",
            url="rtsp://127.0.0.1:19992/dead",
        )
        await asyncio.wait_for(done.wait(), timeout=7.0)
        elapsed = time.monotonic() - t0
        await sm.stop_all()
        assert elapsed < 5.0
        assert ("error", "failed", "offline") in seen

    asyncio.run(_run())


