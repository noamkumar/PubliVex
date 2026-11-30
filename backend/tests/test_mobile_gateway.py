from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from camera_engine.mobile.frame_slot import LatestFrameSlot
from camera_engine.mobile.gateway import GatewayError, MobileGatewayConfig, MobileStreamManager
from camera_engine.mobile.sdp_validation import SdpValidationError, validate_sdp_offer
from camera_engine.mobile.stats import SlidingWindowStats


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.utc = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)

    def monotonic(self) -> float:
        return self.now

    def utc_now(self) -> datetime:
        return self.utc

    def advance(self, seconds: float) -> float:
        self.now += seconds
        self.utc = self.utc + timedelta(seconds=seconds)
        return self.now


@dataclass
class FakeFrame:
    width: int = 640
    height: int = 480
    pts: int = 0


class FakeSessionDescription:
    def __init__(self, sdp: str, type: str) -> None:
        self.sdp = sdp
        self.type = type


class FakePeerConnection:
    def __init__(self, _ice_servers: list[dict[str, Any]]) -> None:
        self.iceGatheringState = "complete"
        self.iceConnectionState = "new"
        self.connectionState = "new"
        self.localDescription: FakeSessionDescription | None = None
        self.remoteDescription: Any = None
        self.added_tracks: list[Any] = []
        self.closed = False
        self._callbacks: dict[str, list[Any]] = {}

    def on(self, event: str, fn: Any) -> None:
        self._callbacks.setdefault(event, []).append(fn)

    def emit(self, event: str, *args: Any) -> None:
        for fn in list(self._callbacks.get(event, [])):
            fn(*args)

    def addTrack(self, track: Any) -> None:
        self.added_tracks.append(track)

    async def setRemoteDescription(self, desc: Any) -> None:
        self.remoteDescription = desc

    async def createAnswer(self) -> FakeSessionDescription:
        return FakeSessionDescription(
            sdp="v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=ice-ufrag:u\r\na=ice-pwd:p\r\na=sendonly\r\n",
            type="answer",
        )

    async def setLocalDescription(self, desc: FakeSessionDescription) -> None:
        self.localDescription = desc

    async def close(self) -> None:
        self.closed = True
        self.connectionState = "closed"
        self.iceConnectionState = "closed"
        self.emit("connectionstatechange")


def _sample_offer(*, direction: str = "sendonly", extra_media: str = "") -> str:
    return (
        "v=0\r\n"
        "o=- 12345 2 IN IP4 127.0.0.1\r\n"
        "s=-\r\n"
        "t=0 0\r\n"
        "m=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
        "c=IN IP4 0.0.0.0\r\n"
        "a=ice-ufrag:testufrag\r\n"
        "a=ice-pwd:testpassword123456\r\n"
        "a=candidate:1 1 udp 2122260223 192.168.1.20 50000 typ host\r\n"
        f"a={direction}\r\n"
        + extra_media
    )


def test_latest_frame_slot_overwrites_previous_and_clears() -> None:
    slot = LatestFrameSlot()
    t0 = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)
    f1 = FakeFrame(width=320, height=240)
    f2 = FakeFrame(width=640, height=480)

    s1 = slot.put(f1, captured_at_utc=t0, captured_monotonic=10.0)
    assert s1.sequence == 1
    assert s1.width == 320

    s2 = slot.put(f2, captured_at_utc=t0 + timedelta(seconds=1), captured_monotonic=11.0)
    assert s2.sequence == 2
    latest = slot.get_latest()
    assert latest is not None
    assert latest.frame is f2
    assert latest.width == 640 and latest.height == 480

    slot.clear()
    assert slot.get_latest() is None


def test_sliding_window_stats_computes_fps_and_prunes_old_samples() -> None:
    clock = FakeClock(100.0)
    stats = SlidingWindowStats(window_seconds=5.0, clock=clock.monotonic)
    for i in range(50):
        t = clock.advance(0.1)  # 10 fps for 5s
        stats.record_frame(width=640, height=480, captured_monotonic=t, captured_at_utc=clock.utc_now())

    assert stats.frames_received == 50
    assert stats.width == 640
    assert stats.height == 480
    assert 9.5 <= stats.fps() <= 10.5

    # After 6 seconds without frames, window empties and FPS drops to 0.0
    clock.advance(6.0)
    assert stats.fps() == 0.0


def test_sdp_validation_rules() -> None:
    info = validate_sdp_offer(_sample_offer(direction="sendonly"), "offer", role="publisher")
    assert info.direction == "sendonly"
    assert info.ice_candidate_counts == {"host": 1}

    v_info = validate_sdp_offer(_sample_offer(direction="recvonly"), "offer", role="viewer")
    assert v_info.direction == "recvonly"

    with pytest.raises(SdpValidationError) as audio_err:
        validate_sdp_offer(
            _sample_offer(extra_media="m=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=sendonly\r\n"),
            "offer",
            role="publisher",
        )
    assert audio_err.value.code == "AUDIO_NOT_ALLOWED"
    assert "testpassword" not in audio_err.value.message

    with pytest.raises(SdpValidationError) as dc_err:
        validate_sdp_offer(
            _sample_offer(extra_media="m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n"),
            "offer",
            role="publisher",
        )
    assert dc_err.value.code == "INVALID_SDP"

    with pytest.raises(SdpValidationError):
        validate_sdp_offer(_sample_offer(direction="recvonly"), "offer", role="publisher")

    with pytest.raises(SdpValidationError):
        validate_sdp_offer(_sample_offer(direction="sendonly"), "offer", role="viewer")

    with pytest.raises(SdpValidationError):
        validate_sdp_offer(_sample_offer(), "offer", role="publisher", max_sdp_bytes=32)


def test_gateway_state_machine_timeouts_resume_and_viewers() -> None:
    async def scenario() -> None:
        clock = FakeClock()
        events = []
        created_pcs: list[FakePeerConnection] = []

        def factory(ice_servers: list[dict[str, Any]]) -> FakePeerConnection:
            pc = FakePeerConnection(ice_servers)
            created_pcs.append(pc)
            return pc

        cfg = MobileGatewayConfig(
            connect_timeout_seconds=10.0,
            frame_stall_seconds=4.0,
            reconnect_grace_seconds=8.0,
            max_viewer_connections=2,
        )
        gw = MobileStreamManager(
            cfg,
            clock=clock.monotonic,
            utc_clock=clock.utc_now,
            pc_factory=factory,
            on_event=events.append,
        )

        # 1. Connect timeout if no frames arrive
        res = await gw.accept_publisher_offer(
            camera_id=1,
            user_id=2,
            username="operator",
            sdp=_sample_offer(),
            sdp_type="offer",
        )
        sid = res["session_id"]
        assert gw.get_camera_summary(1)["state"] == "connecting"
        clock.advance(11.0)
        await gw.tick()
        assert gw.get_camera_summary(1)["state"] == "idle"
        assert events[-1].reason == "connect_timeout"
        assert created_pcs[0].closed is True

        # 2. Frames arrive -> connected, enforce single active publisher, attach max 2 viewers
        res2 = await gw.accept_publisher_offer(
            camera_id=1,
            user_id=2,
            username="operator",
            sdp=_sample_offer(),
            sdp_type="offer",
        )
        sid2 = res2["session_id"]
        await gw.ingest_frame(1, FakeFrame(pts=100))
        clock.advance(0.1)
        await gw.ingest_frame(1, FakeFrame(pts=3100))
        summary = gw.get_camera_summary(1)
        assert summary["state"] == "connected"
        assert summary["frames_received"] == 2

        with pytest.raises(GatewayError) as in_use:
            await gw.accept_publisher_offer(
                camera_id=1,
                user_id=9,
                username="other",
                sdp=_sample_offer(),
                sdp_type="offer",
            )
        assert in_use.value.code == "CAMERA_IN_USE"
        assert in_use.value.http_status == 409

        v1 = await gw.accept_viewer_offer(
            camera_id=1,
            viewer_user_id=1,
            sdp=_sample_offer(direction="recvonly"),
            sdp_type="offer",
        )
        v2 = await gw.accept_viewer_offer(
            camera_id=1,
            viewer_user_id=2,
            sdp=_sample_offer(direction="recvonly"),
            sdp_type="offer",
        )
        assert gw.total_viewers() == 2

        with pytest.raises(GatewayError) as cap_err:
            await gw.accept_viewer_offer(
                camera_id=1,
                viewer_user_id=3,
                sdp=_sample_offer(direction="recvonly"),
                sdp_type="offer",
            )
        assert cap_err.value.code == "TOO_MANY_VIEWERS"
        assert cap_err.value.http_status == 429

        # 3. Frame stall -> reconnecting -> same-user resume preserves session_id
        clock.advance(5.0)
        await gw.tick()
        assert gw.get_camera_summary(1)["state"] == "reconnecting"

        resumed = await gw.accept_publisher_offer(
            camera_id=1,
            user_id=2,
            username="operator",
            sdp=_sample_offer(),
            sdp_type="offer",
            session_id=sid2,
        )
        assert resumed["resumed"] is True
        assert resumed["session_id"] == sid2
        assert resumed["reconnect_count"] == 1

        await gw.ingest_frame(1, FakeFrame(pts=0))
        assert gw.get_camera_summary(1)["state"] == "connected"

        # 4. Stall again and exceed reconnect grace -> session ends and viewers close
        clock.advance(5.0)
        await gw.tick()
        assert gw.get_camera_summary(1)["state"] == "reconnecting"
        clock.advance(9.0)
        await gw.tick()
        assert gw.get_camera_summary(1)["state"] == "idle"
        assert gw.total_viewers() == 0
        assert events[-1].reason == "reconnect_timeout"
        assert sid2 != sid
        assert v1["viewer_id"] != v2["viewer_id"]

    asyncio.run(scenario())
