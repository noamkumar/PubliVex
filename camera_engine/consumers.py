from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import time
from typing import Any, Awaitable, Callable

from camera_engine.daemon_executor import OwnedDaemonExecutor
from camera_engine.frame_bus import BackpressurePolicy, FrameConsumer
from camera_engine.frame_packet import FramePacket
from camera_engine.frame_processor import encode_bgr_to_jpeg


@dataclass(slots=True)
class SessionFrameStats:
    session_id: str
    camera_id: int
    camera_code: str
    frames_sampled: int = 0
    last_seq: int = 0
    last_captured_at: datetime | None = None
    last_video_pts_ms: float | None = None
    width: int | None = None
    height: int | None = None
    original_width: int | None = None
    original_height: int | None = None
    timestamp_known: bool = True
    window_times: deque[float] = field(default_factory=deque)
    latency_samples_ms: deque[float] = field(default_factory=lambda: deque(maxlen=250))

    def actual_fps(self, now: float | None = None, *, window_seconds: float = 5.0) -> float:
        cur = now if now is not None else time.monotonic()
        cutoff = cur - window_seconds
        while self.window_times and self.window_times[0] < cutoff:
            self.window_times.popleft()
        count = len(self.window_times)
        if count == 0:
            return 0.0
        if count == 1:
            return round(1.0 / max(1.0, window_seconds), 2)
        span = max(0.05, self.window_times[-1] - self.window_times[0])
        return round((count - 1) / span, 2)

    def latency_quantiles_ms(self) -> tuple[float | None, float | None]:
        if not self.latency_samples_ms:
            return None, None
        vals = sorted(self.latency_samples_ms)
        n = len(vals)
        p50 = vals[int(0.50 * (n - 1))]
        p95 = vals[int(0.95 * (n - 1))]
        return round(p50, 2), round(p95, 2)


class StatsConsumer(FrameConsumer):
    """Lightweight in-memory consumer computing per-session sampled FPS & frame metadata."""

    name: str = "stats"
    policy: BackpressurePolicy = "drop_oldest"
    queue_maxsize: int = 32

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._sessions: dict[str, SessionFrameStats] = {}

    async def on_frame(self, packet: FramePacket) -> None:
        st = self._sessions.get(packet.session_id)
        if st is None:
            st = SessionFrameStats(
                session_id=packet.session_id,
                camera_id=packet.camera_id,
                camera_code=packet.camera_code,
            )
            self._sessions[packet.session_id] = st

        now = self._clock()
        st.frames_sampled += 1
        st.last_seq = packet.seq
        st.last_captured_at = packet.captured_at
        st.last_video_pts_ms = packet.video_pts_ms
        st.width = packet.width
        st.height = packet.height
        st.original_width = packet.original_width
        st.original_height = packet.original_height
        st.timestamp_known = packet.timestamp_known
        if packet.read_at is not None and packet.received_at is not None:
            lat_ms = max(0.0, (packet.received_at - packet.read_at).total_seconds() * 1000.0)
            st.latency_samples_ms.append(lat_ms)
        st.window_times.append(now)
        cutoff = now - 5.0
        while st.window_times and st.window_times[0] < cutoff:
            st.window_times.popleft()

    async def on_session_ended(self, session_id: str, camera_id: int, reason: str) -> None:
        self._sessions.pop(session_id, None)

    def get_session_stats(self, session_id: str) -> dict[str, Any]:
        st = self._sessions.get(session_id)
        if st is None:
            return {
                "frames_sampled": 0,
                "actual_fps": 0.0,
                "last_seq": 0,
                "last_captured_at": None,
                "last_video_pts_ms": None,
                "width": None,
                "height": None,
                "original_width": None,
                "original_height": None,
                "latency_p50_ms": None,
                "latency_p95_ms": None,
            }
        p50, p95 = st.latency_quantiles_ms()
        return {
            "frames_sampled": st.frames_sampled,
            "actual_fps": st.actual_fps(self._clock()),
            "last_seq": st.last_seq,
            "last_captured_at": st.last_captured_at.isoformat() if st.last_captured_at else None,
            "last_video_pts_ms": st.last_video_pts_ms,
            "width": st.width,
            "height": st.height,
            "original_width": st.original_width,
            "original_height": st.original_height,
            "latency_p50_ms": p50,
            "latency_p95_ms": p95,
        }


class PreviewConsumer(FrameConsumer):
    """In-memory JPEG preview encoder serving paired JSON metadata + binary JPEG over /ws/frames/{camera_id}."""

    name: str = "preview"
    policy: BackpressurePolicy = "drop_oldest"
    queue_maxsize: int = 2

    def __init__(
        self,
        *,
        has_subscribers: Callable[[int], bool],
        on_preview_frame: Callable[[int, dict[str, Any], bytes], Awaitable[None]],
        jpeg_quality: int = 80,
        should_encode_packet: Callable[[int], bool] | None = None,
    ) -> None:
        self._has_subscribers = has_subscribers
        self._on_preview_frame = on_preview_frame
        self._jpeg_quality = jpeg_quality
        self._should_encode_packet = should_encode_packet
        self._executor: OwnedDaemonExecutor | None = None
        self.encoded_count: int = 0

    def _ensure_executor(self) -> OwnedDaemonExecutor:
        if self._executor is None or self._executor.is_shutdown:
            self._executor = OwnedDaemonExecutor(
                max_workers=2,
                thread_name_prefix="publivex-preview-jpeg",
            )
        return self._executor

    def close(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    async def on_frame(self, packet: FramePacket) -> None:
        if not self._has_subscribers(packet.camera_id):
            return
        if self._should_encode_packet is not None and not self._should_encode_packet(packet.camera_id):
            return

        jpeg_bytes = await self._ensure_executor().run(
            encode_bgr_to_jpeg,
            packet.frame_bgr,
            quality=self._jpeg_quality,
        )
        self.encoded_count += 1
        meta = {
            "type": "frame_meta",
            "camera_id": packet.camera_id,
            "camera_code": packet.camera_code,
            "source_type": packet.source_type,
            "source_mode": packet.source_mode,
            "session_id": packet.session_id,
            "seq": packet.seq,
            "captured_at": packet.captured_at.isoformat(),
            "timestamp_source": packet.timestamp_source,
            "video_pts_ms": packet.video_pts_ms,
            "width": packet.width,
            "height": packet.height,
            "original_width": packet.original_width,
            "original_height": packet.original_height,
            "timestamp_known": packet.timestamp_known,
        }
        await self._on_preview_frame(packet.camera_id, meta, jpeg_bytes)
