"""Phase 5 tests: fast recorded frame stepping, CCTV preview/AI reuse, and PyAV single-pass scaling."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import threading
import time
from typing import Any

import av
import cv2
import numpy as np
import pytest

from camera_engine.cctv.live import run_cctv_live_ingestion
from camera_engine.frame_processor import av_frame_to_bgr
from camera_engine.mobile.sampler import _decode_and_normalize_av_frame
from camera_engine.recorded.reader import run_recorded_ingestion

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "video"


def test_phase5_recorded_fast_grab_parity_on_real_1080p_and_portrait_mp4() -> None:
    vid_1080 = FIXTURES / "cctv_like_1080p.mp4"
    vid_port = FIXTURES / "phone_portrait.mp4"
    if not vid_1080.is_file() or not vid_port.is_file():
        pytest.skip("Missing recorded video fixtures")

    for video_path, expected_orig in ((vid_1080, (1920, 1080)), (vid_port, (478, 850))):
        events: list[dict[str, Any]] = []
        t0 = time.perf_counter()
        run_recorded_ingestion(
            file_path=str(video_path),
            camera_id=101,
            camera_code="REC-P5",
            source_type="CCTV",
            source_mode="RECORDED",
            session_id=f"p5-{video_path.stem}",
            sample_fps=2.0,
            max_frame_side=960,
            playback_speed=0.0,
            recording_started_at=datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc).isoformat(),
            recording_time_unknown=False,
            session_started_at=datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc).isoformat(),
            session_mode="batch",
            initial_credits=1000,
            poll_control=lambda _w: [],
            emit=events.append,
        )
        elapsed = time.perf_counter() - t0
        frames = [e for e in events if e.get("event") == "frame"]
        completed = [e for e in events if e.get("event") == "completed"]
        assert len(completed) == 1, f"Expected completed, got tail={events[-1] if events else None}"
        assert len(frames) >= 15
        assert elapsed < 3.0
        pts_list = [f["video_pts_ms"] for f in frames]
        assert pts_list == sorted(pts_list) and len(set(pts_list)) == len(pts_list)
        assert (frames[0]["original_width"], frames[0]["original_height"]) == expected_orig
        assert max(frames[0]["width"], frames[0]["height"]) <= 960


def test_phase5_cctv_live_reuses_norm_bgr_and_suppresses_preview_when_disabled() -> None:
    class _FakeLiveCap:
        def __init__(self, frame: np.ndarray) -> None:
            self._frame = frame
            self._calls = 0

        def isOpened(self) -> bool:
            return True

        def read(self) -> tuple[bool, np.ndarray]:
            self._calls += 1
            time.sleep(0.015)
            return True, self._frame

        def release(self) -> None:
            return None

    frame_1080 = np.full((1080, 1920, 3), 90, dtype=np.uint8)
    cv2.rectangle(frame_1080, (400, 200), (1400, 880), (40, 180, 220), -1)

    # 1. With preview_enabled=False -> zero preview_jpeg emitted
    emitted_off: list[dict[str, Any]] = []
    cmds_off: list[list[dict[str, Any]]] = []
    stop_flag = threading.Event()
    t_off = threading.Timer(0.28, stop_flag.set)
    t_off.start()
    run_cctv_live_ingestion(
        protocol="RTSP",
        url="rtsp://127.0.0.1:8554/p5",
        host=None,
        port=None,
        username=None,
        password=None,
        camera_id=501,
        camera_code="CAM-NO-PREV",
        session_id="p5-no-prev",
        sample_fps=5.0,
        max_frame_side=960,
        open_timeout_ms=1000,
        read_timeout_ms=1000,
        rtsp_transport="tcp",
        live_reconnect_max_seconds=0.1,
        preview_enabled=False,
        poll_control=lambda w: (time.sleep(max(0.0, w)) or ([{"cmd": "stop"}] if stop_flag.is_set() else [])),
        emit=emitted_off.append,
        capture_factory=lambda _u: _FakeLiveCap(frame_1080),
    )
    t_off.join(timeout=1.0)
    assert any(e.get("event") == "frame" for e in emitted_off)
    assert not any(e.get("event") == "preview_jpeg" for e in emitted_off)

    # 2. With preview_enabled=True and matching max_side=960 -> reuses norm_bgr & keeps original_width=1920
    emitted_on: list[dict[str, Any]] = []
    stop_on = threading.Event()
    t_on = threading.Timer(0.28, stop_on.set)
    t_on.start()
    run_cctv_live_ingestion(
        protocol="RTSP",
        url="rtsp://127.0.0.1:8554/p5on",
        host=None,
        port=None,
        username=None,
        password=None,
        camera_id=502,
        camera_code="CAM-PREV",
        session_id="p5-prev",
        sample_fps=10.0,
        max_frame_side=960,
        open_timeout_ms=1000,
        read_timeout_ms=1000,
        rtsp_transport="tcp",
        live_reconnect_max_seconds=0.1,
        preview_enabled=True,
        preview_fps=25.0,
        preview_max_side=960,
        poll_control=lambda w: (time.sleep(max(0.0, w)) or ([{"cmd": "stop"}] if stop_on.is_set() else [])),
        emit=emitted_on.append,
        capture_factory=lambda _u: _FakeLiveCap(frame_1080),
    )
    t_on.join(timeout=1.0)
    previews = [e for e in emitted_on if e.get("event") == "preview_jpeg"]
    assert len(previews) >= 2
    p0 = previews[0]
    assert p0["width"] == 960 and p0["height"] == 540
    assert p0["original_width"] == 1920 and p0["original_height"] == 1080
    decoded_jpg = cv2.imdecode(np.frombuffer(p0["jpeg_bytes"], dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded_jpg is not None and decoded_jpg.shape == (540, 960, 3)


def test_phase5_mobile_pyav_single_pass_downscale_preserves_original_dims() -> None:
    raw = np.zeros((1080, 1920, 3), dtype=np.uint8)
    raw[:, :, 1] = 140
    raw[:, :, 2] = 200
    vf = av.VideoFrame.from_ndarray(raw, format="bgr24")

    bgr_scaled = av_frame_to_bgr(vf, max_side=960)
    assert bgr_scaled.shape == (540, 960, 3)

    norm, w, h, orig_w, orig_h = _decode_and_normalize_av_frame(vf, 960)
    assert norm.shape == (540, 960, 3)
    assert (w, h) == (960, 540)
    assert (orig_w, orig_h) == (1920, 1080)
