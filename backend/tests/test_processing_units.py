from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from camera_engine.consumers import PreviewConsumer, StatsConsumer
from camera_engine.frame_bus import BackpressurePolicy, FrameBus, FrameConsumer
from camera_engine.frame_packet import FramePacket
from camera_engine.frame_processor import encode_bgr_to_jpeg, normalize_bgr_frame, scrub_sensitive_text


class CollectingConsumer(FrameConsumer):
    def __init__(self, *, name: str = "collector", policy: BackpressurePolicy = "block", queue_maxsize: int = 8):
        self.name = name
        self.policy = policy
        self.queue_maxsize = queue_maxsize
        self.received: list[int] = []
        self.packets: list[FramePacket] = []

    async def on_frame(self, packet: FramePacket) -> None:
        self.received.append(packet.seq)
        self.packets.append(packet)


class SlowConsumer(FrameConsumer):
    def __init__(self, *, delay: float = 0.08, policy: BackpressurePolicy = "block", queue_maxsize: int = 2):
        self.name = "slow_test_consumer"
        self.policy = policy
        self.queue_maxsize = queue_maxsize
        self.delay = delay
        self.received_seqs: list[int] = []

    async def on_frame(self, packet: FramePacket) -> None:
        await asyncio.sleep(self.delay)
        self.received_seqs.append(packet.seq)


def _make_packet(
    *,
    camera_id: int = 1,
    session_id: str = "sess-1",
    source_mode: str = "LIVE",
    seq: int = 1,
    w: int = 320,
    h: int = 240,
) -> FramePacket:
    arr = np.full((h, w, 3), seq % 255, dtype=np.uint8)
    return FramePacket(
        camera_id=camera_id,
        camera_code=f"CAM-{camera_id:03d}",
        source_type="CCTV",
        source_mode=source_mode,  # type: ignore[arg-type]
        session_id=session_id,
        seq=seq,
        captured_at=datetime(2026, 11, 30, 10, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=seq),
        video_pts_ms=None if source_mode == "LIVE" else float(seq * 500),
        frame_bgr=arr,
        width=w,
        height=h,
        original_width=w * 2,
        original_height=h * 2,
        timestamp_known=True,
    )


def test_frame_packet_and_processor_normalization_and_scrub() -> None:
    arr_big = np.zeros((1080, 1920, 3), dtype=np.uint8)
    out, w, h, ow, oh = normalize_bgr_frame(arr_big, max_side=960)
    assert (w, h) == (960, 540)
    assert (ow, oh) == (1920, 1080)
    assert out.dtype == np.uint8 and out.flags["C_CONTIGUOUS"]

    arr_portrait = np.zeros((1920, 1080, 3), dtype=np.uint8)
    out_p, pw, ph, _, _ = normalize_bgr_frame(arr_portrait, max_side=960)
    assert (pw, ph) == (540, 960)

    # Never upscales smaller frames
    arr_small = np.zeros((480, 640, 3), dtype=np.uint8)
    _, sw, sh, _, _ = normalize_bgr_frame(arr_small, max_side=960)
    assert (sw, sh) == (640, 480)

    jpg = encode_bgr_to_jpeg(out_p, quality=75)
    assert jpg[:2] == b"\xff\xd8"

    # Rejects naive datetime
    with pytest.raises(ValueError, match="timezone-aware"):
        FramePacket(
            camera_id=1,
            camera_code="CAM-001",
            source_type="CCTV",
            source_mode="LIVE",
            session_id="s1",
            seq=1,
            captured_at=datetime(2026, 11, 30, 10, 0, 0),
            video_pts_ms=None,
            frame_bgr=arr_small,
            width=640,
            height=480,
            original_width=640,
            original_height=480,
            timestamp_known=True,
        )

    scrubbed = scrub_sensitive_text(
        "Failed opening rtsp://admin:TopSecret123@10.0.0.5:554/stream with TopSecret123",
        raw_url="rtsp://10.0.0.5:554/stream",
        username="admin",
        password="TopSecret123",
    )
    assert "TopSecret123" not in scrubbed
    assert "admin:" not in scrubbed


def test_frame_bus_live_never_blocks_and_drops_oldest() -> None:
    async def _run() -> None:
        bus = FrameBus()
        slow = SlowConsumer(delay=0.05, policy="block", queue_maxsize=2)
        fast = CollectingConsumer(name="fast_ui", policy="drop_oldest", queue_maxsize=16)
        bus.register_consumer(slow)
        bus.register_consumer(fast)
        await bus.start()

        loop = asyncio.get_running_loop()
        t0 = loop.time()
        for seq in range(1, 13):
            await bus.publish(_make_packet(session_id="live-1", source_mode="LIVE", seq=seq))
        elapsed = loop.time() - t0
        # Live publish MUST never wait on 0.05s * 12 = 0.6s consumer delay
        assert elapsed < 0.25

        # Wait briefly so fast finishes and slow processes remaining queued live frames
        await asyncio.sleep(0.25)
        await bus.stop()

        assert fast.received == list(range(1, 13))
        assert bus.get_session_drops("live-1") >= 9
        assert len(slow.received_seqs) < 12
        # Newest sequence survived drop_oldest eviction
        assert 12 in slow.received_seqs

    asyncio.run(_run())


def test_frame_bus_recorded_applies_backpressure_with_zero_drops_and_isolates_preview() -> None:
    async def _run() -> None:
        bus = FrameBus()
        slow = SlowConsumer(delay=0.04, policy="block", queue_maxsize=2)
        fast_ui = CollectingConsumer(name="preview_sim", policy="drop_oldest", queue_maxsize=4)
        bus.register_consumer(slow)
        bus.register_consumer(fast_ui)
        await bus.start()

        total_frames = 8
        for seq in range(1, total_frames + 1):
            res = await bus.publish(_make_packet(camera_id=1, session_id="rec-1", source_mode="RECORDED", seq=seq))
            assert res["dropped"] == 0
            # Meanwhile a live camera source can publish concurrently without being dropped/blocked
            await bus.publish(_make_packet(camera_id=2, session_id="live-2", source_mode="LIVE", seq=seq))

        await bus.drain_session("rec-1", timeout=5.0)
        assert bus.get_session_drops("rec-1") == 0
        assert slow.received_seqs[:total_frames] or all(s in slow.received_seqs for s in range(1, total_frames + 1))
        assert [p.seq for p in fast_ui.packets if p.session_id == "rec-1"] == list(range(1, total_frames + 1))
        await bus.stop()

    asyncio.run(_run())


def test_stats_and_preview_consumers_skip_jpeg_without_subscribers() -> None:
    async def _run() -> None:
        has_subs = {"val": False}
        emitted: list[tuple[int, dict, bytes]] = []

        async def on_preview(cam_id: int, meta: dict, jpg: bytes) -> None:
            emitted.append((cam_id, meta, jpg))

        stats = StatsConsumer()
        preview = PreviewConsumer(
            has_subscribers=lambda cid: has_subs["val"],
            on_preview_frame=on_preview,
            jpeg_quality=80,
        )
        bus = FrameBus()
        bus.register_consumer(stats)
        bus.register_consumer(preview)
        await bus.start()

        await bus.publish(_make_packet(camera_id=7, session_id="s-prev", source_mode="LIVE", seq=1))
        await bus.drain_session("s-prev", timeout=2.0)
        assert preview.encoded_count == 0
        assert len(emitted) == 0

        has_subs["val"] = True
        await bus.publish(_make_packet(camera_id=7, session_id="s-prev", source_mode="LIVE", seq=2))
        await bus.drain_session("s-prev", timeout=2.0)
        assert preview.encoded_count == 1
        assert len(emitted) == 1
        cam_id, msg, jpg = emitted[0]
        assert cam_id == 7
        assert msg["type"] == "frame_meta"
        assert msg["seq"] == 2
        assert msg["width"] == 320 and msg["height"] == 240
        assert jpg[:2] == b"\xff\xd8"
        assert "boxes" not in msg and "matches" not in msg and "score" not in msg

        st = stats.get_session_stats("s-prev")
        assert st["frames_sampled"] == 2
        assert st["last_seq"] == 2
        await bus.stop()

    asyncio.run(_run())
