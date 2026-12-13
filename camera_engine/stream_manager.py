from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import inspect
import logging
import multiprocessing
from multiprocessing.connection import Connection
import os
from pathlib import Path
import pickle
import queue
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Awaitable, Callable

import numpy as np

from camera_engine.consumers import StatsConsumer
from camera_engine.daemon_executor import OwnedDaemonExecutor
from camera_engine.frame_bus import FrameBus
from camera_engine.frame_packet import FramePacket
from camera_engine.frame_processor import scrub_sensitive_text, utc_now
from camera_engine.ingest_worker import ingest_worker_main
from camera_engine.mobile.gateway import MobileStreamManager
from camera_engine.mobile.sampler import MobileSlotSampler

logger = logging.getLogger(__name__)
_REPO_ROOT = str(Path(__file__).resolve().parents[1])
_IPC_EOF = object()


def _read_exact_stream(stream: Any, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError("Child IPC stdout closed")
        buf.extend(chunk)
    return bytes(buf)


class _PopenPipeConn:
    """Connection-compatible parent wrapper over subprocess.Popen stdin/stdout binary frames."""

    def __init__(self, popen: subprocess.Popen[bytes]) -> None:
        self._popen = popen
        self._tx = popen.stdin
        self._rx = popen.stdout
        self._tx_lock = threading.Lock()
        self._rx_queue: queue.Queue[Any] = queue.Queue()
        self._closed = False
        self._reader = threading.Thread(target=self._rx_loop, name=f"popen-rx-{popen.pid}", daemon=True)
        self._reader.start()

    def _rx_loop(self) -> None:
        try:
            assert self._rx is not None
            while not self._closed:
                hdr = _read_exact_stream(self._rx, 4)
                (size,) = struct.unpack(">I", hdr)
                raw = _read_exact_stream(self._rx, size)
                self._rx_queue.put(pickle.loads(raw))
        except Exception:
            self._rx_queue.put(_IPC_EOF)

    def poll(self, timeout: float = 0.0) -> bool:
        if not self._rx_queue.empty():
            return True
        if timeout <= 0.0:
            return False
        try:
            item = self._rx_queue.get(timeout=float(timeout))
        except queue.Empty:
            return False
        self._rx_queue.put(item)
        return True

    def recv(self) -> Any:
        item = self._rx_queue.get()
        if item is _IPC_EOF:
            self._rx_queue.put(_IPC_EOF)
            raise EOFError("Ingestion subprocess closed stdout")
        return item

    def send(self, payload: Any) -> None:
        if self._closed or self._tx is None:
            raise BrokenPipeError("Subprocess stdin closed")
        data = pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL)
        frame = struct.pack(">I", len(data)) + data
        with self._tx_lock:
            self._tx.write(frame)
            self._tx.flush()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for stream in (self._tx, self._rx):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass


class _PopenProcessAdapter:
    """Process-like adapter over subprocess.Popen matching multiprocessing.Process methods."""

    def __init__(self, popen: subprocess.Popen[bytes]) -> None:
        self._popen = popen

    @property
    def pid(self) -> int:
        return int(self._popen.pid)

    @property
    def exitcode(self) -> int | None:
        return self._popen.poll()

    def is_alive(self) -> bool:
        return self._popen.poll() is None

    def terminate(self) -> None:
        self._popen.terminate()

    def kill(self) -> None:
        self._popen.kill()

    def join(self, timeout: float | None = None) -> None:
        try:
            self._popen.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass

    def close(self) -> None:
        for stream in (self._popen.stdin, self._popen.stdout, self._popen.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass


class StreamManagerError(Exception):
    def __init__(self, code: str, message: str, *, http_status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


@dataclass(frozen=True, slots=True)
class IngestConfig:
    max_concurrent: int = 12
    max_live_panel_sessions: int = 8
    max_batch_video_sessions: int = 4
    default_sample_fps: float = 2.0
    max_frame_side: int = 960
    jpeg_quality: int = 80
    live_reconnect_max_seconds: float = 30.0
    rtsp_open_timeout_ms: int = 5000
    rtsp_read_timeout_ms: int = 5000
    rtsp_transport: str = "tcp"
    recorded_credits: int = 8
    child_stop_timeout_seconds: float = 5.0
    child_silence_timeout_seconds: float = 15.0
    preview_fps: float = 25.0
    preview_max_side: int = 1920
    preview_jpeg_quality: int = 78


@dataclass(slots=True)
class IngestStatusEvent:
    event: str  # status | completed | completed_with_errors | stopped | error | stats
    camera_id: int
    camera_code: str
    session_id: str
    source_type: str
    source_mode: str
    status: str  # starting | running | reconnecting | waiting_for_source | stopping | completed | completed_with_errors | stopped | failed
    camera_status: str | None = None
    reason: str | None = None
    error_message: str | None = None
    frames_decoded: int = 0
    frames_sampled: int = 0
    frames_dropped: int = 0
    timestamp_anomalies: int = 0
    reconnect_count: int = 0
    worker_pid: int | None = None
    sample_fps: float = 2.0
    max_frame_side: int = 960
    summary: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class _ActiveIngestSession:
    camera_id: int
    camera_code: str
    session_id: str
    source_type: str
    source_mode: str
    sample_fps: float
    max_frame_side: int
    playback_speed: float | None
    started_by: int
    started_at_utc: datetime
    session_mode: str = "batch"
    upload_media_id: int | None = None
    state: str = "starting"
    frames_decoded: int = 0
    frames_sampled: int = 0
    pre_bus_drops: int = 0
    timestamp_anomalies: int = 0
    reconnect_count: int = 0
    worker_pid: int | None = None
    last_error: str | None = None
    last_frame_at_utc: datetime | None = None
    width: int | None = None
    height: int | None = None
    proc: Any = None
    parent_conn: Connection | None = None
    conn_lock: threading.Lock = field(default_factory=threading.Lock)
    msg_queue: asyncio.Queue[dict[str, Any] | None] | None = None
    reader_thread: threading.Thread | None = None
    pump_task: asyncio.Task[Any] | None = None
    watchdog_task: asyncio.Task[Any] | None = None
    mobile_sampler: MobileSlotSampler | None = None
    start_payload: dict[str, Any] = field(default_factory=dict)
    last_child_msg_mono: float = 0.0
    reconnect_started_mono: float | None = None
    stop_evt: threading.Event = field(default_factory=threading.Event)
    terminal_sent: bool = False
    stop_reason: str | None = None
    last_stats_emit_mono: float = 0.0
    sample_times_mono: deque[float] = field(default_factory=lambda: deque(maxlen=4096))
    preview_enabled: bool = False
    preview_frames_emitted: int = 0
    preview_drops: int = 0
    preview_times_mono: deque[float] = field(default_factory=lambda: deque(maxlen=256))
    preview_queue: asyncio.Queue[tuple[dict[str, Any], bytes] | None] | None = None
    preview_task: asyncio.Task[Any] | None = None


def _enqueue_live_from_thread(
    q: asyncio.Queue[dict[str, Any] | None],
    msg: dict[str, Any] | None,
    sess: _ActiveIngestSession | None = None,
    sample_mono: float | None = None,
) -> None:
    if msg is None:
        while q.full():
            try:
                popped = q.get_nowait()
                q.task_done()
                if popped is not None and popped.get("event") == "frame" and sess is not None:
                    sess.pre_bus_drops += 1
            except asyncio.QueueEmpty:
                break
        q.put_nowait(None)
        return

    if msg.get("event") == "frame":
        ts_mono = float(sample_mono if sample_mono is not None else time.monotonic())
        msg["sampled_mono"] = ts_mono
        if sess is not None:
            seq_val = int(msg.get("frames_sampled") or msg.get("seq") or (sess.frames_sampled + 1))
            sess.frames_sampled = max(sess.frames_sampled, seq_val)
            sess.sample_times_mono.append(ts_mono)
        if q.full():
            temp: list[dict[str, Any] | None] = []
            evicted_frame = False
            while not q.empty():
                item = q.get_nowait()
                q.task_done()
                if not evicted_frame and item is not None and item.get("event") == "frame":
                    evicted_frame = True
                    continue
                temp.append(item)
            for item in temp:
                if not q.full():
                    q.put_nowait(item)
            if not evicted_frame:
                if sess is not None:
                    sess.pre_bus_drops += 1
                return
            if sess is not None:
                sess.pre_bus_drops += 1
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            if sess is not None:
                sess.pre_bus_drops += 1
        return

    if q.full():
        # Evict oldest frame if queue is full with frames so control messages never get dropped
        temp = []
        evicted_frame = False
        while not q.empty():
            item = q.get_nowait()
            q.task_done()
            if not evicted_frame and item is not None and item.get("event") == "frame":
                evicted_frame = True
                continue
            temp.append(item)
        for item in temp:
            if not q.full():
                q.put_nowait(item)
        if evicted_frame and sess is not None:
            sess.pre_bus_drops += 1
    try:
        q.put_nowait(msg)
    except asyncio.QueueFull:
        pass


class StreamManager:
    """Unified Phase 5 coordinator for CCTV Live, CCTV Recorded, Mobile Live, and Mobile Recorded ingestion."""

    def __init__(
        self,
        *,
        config: IngestConfig | None = None,
        frame_bus: FrameBus,
        stats_consumer: StatsConsumer,
        mobile_gateway: MobileStreamManager | None = None,
        on_event: Callable[[IngestStatusEvent], Awaitable[None] | None] | None = None,
        on_preview_frame: Callable[[int, dict[str, Any], bytes], Awaitable[None] | None] | None = None,
        has_preview_subscribers: Callable[[int], bool] | None = None,
        worker_target: Callable[[Connection], None] = ingest_worker_main,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config or IngestConfig()
        self.frame_bus = frame_bus
        self.stats_consumer = stats_consumer
        self.mobile_gateway = mobile_gateway
        self._on_event = on_event
        self._on_preview_frame = on_preview_frame
        self._has_preview_subscribers = has_preview_subscribers
        self._worker_target = worker_target
        self._clock = clock

        self._ctx = multiprocessing.get_context("spawn")
        self._sessions: dict[str, _ActiveIngestSession] = {}
        self._pump_tasks: set[asyncio.Task[Any]] = set()
        self._camera_locks: dict[int, asyncio.Lock] = {}
        self._ended_ingest_counts: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._stop_event = threading.Event()
        self._executor: OwnedDaemonExecutor | None = None

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    def _ensure_executor(self) -> OwnedDaemonExecutor:
        if self._executor is None or self._executor.is_shutdown:
            self._executor = OwnedDaemonExecutor(
                max_workers=max(2, int(self.config.max_concurrent)),
                thread_name_prefix="stream-reaper",
            )
        return self._executor

    def _archive_ingestion_counts(self, sess: _ActiveIngestSession) -> None:
        mob_sampled = sess.mobile_sampler.frames_sampled if sess.mobile_sampler else 0
        self._ended_ingest_counts[sess.session_id] = {
            "frames_sampled": max(sess.frames_sampled, mob_sampled),
            "pre_bus_drops": sess.pre_bus_drops,
            "sample_times_mono": deque(sess.sample_times_mono, maxlen=4096),
        }
        while len(self._ended_ingest_counts) > 256:
            self._ended_ingest_counts.popitem(last=False)

    def get_session_ingestion_counts(self, session_id: str) -> dict[str, Any] | None:
        sess = self._sessions.get(session_id)
        if sess is not None:
            mob_sampled = sess.mobile_sampler.frames_sampled if sess.mobile_sampler else 0
            return {
                "frames_sampled": max(sess.frames_sampled, mob_sampled),
                "pre_bus_drops": sess.pre_bus_drops,
                "sample_times_mono": sess.sample_times_mono,
            }
        return self._ended_ingest_counts.get(session_id)

    def _lock_for(self, camera_id: int) -> asyncio.Lock:
        lock = self._camera_locks.get(camera_id)
        if lock is None:
            lock = asyncio.Lock()
            self._camera_locks[camera_id] = lock
        return lock

    async def _emit(self, evt: IngestStatusEvent) -> None:
        if self._on_event is None:
            return
        try:
            res = self._on_event(evt)
            if inspect.isawaitable(res):
                await res
        except Exception:
            logger.exception("StreamManager on_event callback failed camera_id=%s", evt.camera_id)

    def _sessions_for_camera(self, camera_id: int) -> list[_ActiveIngestSession]:
        cid = int(camera_id)
        return [s for s in self._sessions.values() if s.camera_id == cid]

    def _preferred_session_for_camera(self, camera_id: int) -> _ActiveIngestSession | None:
        matches = self._sessions_for_camera(camera_id)
        if not matches:
            return None
        for s in matches:
            if s.source_mode == "LIVE" or s.session_mode == "live_paced":
                return s
        return matches[-1]

    def active_counts_by_class(self) -> tuple[int, int]:
        live_cls = sum(
            1 for s in self._sessions.values() if (s.source_mode == "LIVE" or s.session_mode == "live_paced")
        )
        batch_cls = sum(
            1 for s in self._sessions.values() if not (s.source_mode == "LIVE" or s.session_mode == "live_paced")
        )
        return live_cls, batch_cls

    def active_camera_ids(self) -> list[int]:
        return sorted({s.camera_id for s in self._sessions.values()})

    def active_count(self) -> int:
        return len(self._sessions)

    def _summary_for_sess(self, sess: _ActiveIngestSession | None) -> dict[str, Any]:
        if sess is None:
            return {
                "state": "idle",
                "session_id": None,
                "session_mode": None,
                "worker_pid": None,
                "sample_fps": None,
                "max_frame_side": None,
                "playback_speed": None,
                "frames_decoded": 0,
                "frames_sampled": 0,
                "frames_dropped": 0,
                "timestamp_anomalies": 0,
                "reconnect_count": 0,
                "actual_fps": 0.0,
                "latency_p50_ms": None,
                "latency_p95_ms": None,
                "last_video_pts_ms": None,
                "last_frame_at": None,
                "width": None,
                "height": None,
                "error_message": None,
            }
        stats = self.stats_consumer.get_session_stats(sess.session_id)
        mob_sampled = sess.mobile_sampler.frames_sampled if sess.mobile_sampler else 0
        mob_decoded = sess.mobile_sampler.frames_decoded if sess.mobile_sampler else 0
        return {
            "state": sess.state,
            "session_id": sess.session_id,
            "session_mode": sess.session_mode,
            "worker_pid": sess.worker_pid,
            "sample_fps": sess.sample_fps,
            "max_frame_side": sess.max_frame_side,
            "playback_speed": sess.playback_speed,
            "frames_decoded": max(sess.frames_decoded, mob_decoded),
            "frames_sampled": max(sess.frames_sampled, mob_sampled),
            "frames_dropped": sess.pre_bus_drops + self.frame_bus.get_session_drops(sess.session_id),
            "timestamp_anomalies": sess.timestamp_anomalies,
            "reconnect_count": sess.reconnect_count,
            "actual_fps": stats["actual_fps"],
            "latency_p50_ms": stats.get("latency_p50_ms"),
            "latency_p95_ms": stats.get("latency_p95_ms"),
            "last_video_pts_ms": stats.get("last_video_pts_ms"),
            "last_frame_at": stats["last_captured_at"]
            or (sess.last_frame_at_utc.isoformat() if sess.last_frame_at_utc else None),
            "width": stats["width"] or sess.width,
            "height": stats["height"] or sess.height,
            "preview_fps": self._calc_preview_fps(sess),
            "preview_frames_emitted": sess.preview_frames_emitted,
            "preview_drops": sess.preview_drops,
            "error_message": sess.last_error,
        }

    def _calc_preview_fps(self, sess: _ActiveIngestSession) -> float:
        times = sess.preview_times_mono
        if not times:
            return 0.0
        now = self._clock()
        cutoff = now - 5.0
        while times and times[0] < cutoff:
            times.popleft()
        if len(times) < 2:
            return 0.0
        span = max(0.05, times[-1] - times[0])
        return round((len(times) - 1) / span, 2)

    def has_direct_preview(self, camera_id: int) -> bool:
        """True when an active CCTV LIVE session streams direct high-FPS preview_jpeg frames."""
        cid = int(camera_id)
        return any(
            s.camera_id == cid and s.source_type == "CCTV" and s.source_mode == "LIVE" and s.preview_enabled
            for s in self._sessions.values()
        )

    def set_preview_enabled(self, camera_id: int, enabled: bool) -> None:
        """Toggle high-FPS direct preview in active CCTV LIVE ingest workers when WS viewers attach/detach."""
        cid = int(camera_id)
        eff_side = self._effective_preview_max_side()
        for sess in self._sessions_for_camera(cid):
            if sess.source_type == "CCTV" and sess.source_mode == "LIVE":
                sess.preview_enabled = bool(enabled)
                self._send_child_cmd(
                    sess,
                    {
                        "cmd": "preview",
                        "enabled": bool(enabled),
                        "fps": float(self.config.preview_fps),
                        "max_side": eff_side,
                        "quality": int(self.config.preview_jpeg_quality),
                    },
                )

    def _effective_preview_max_side(self) -> int:
        # Adapt preview max side slightly when 3+ live CCTV streams run concurrently to keep 25-30 FPS smooth.
        live_cctv = sum(1 for s in self._sessions.values() if s.source_type == "CCTV" and s.source_mode == "LIVE")
        base = int(getattr(self.config, "preview_max_side", 1920) or 1920)
        return min(base, 1280) if live_cctv >= 3 else base

    def get_session_processing_summary(self, session_id: str) -> dict[str, Any]:
        return self._summary_for_sess(self._sessions.get(session_id))

    def get_camera_processing_summary(self, camera_id: int) -> dict[str, Any]:
        return self._summary_for_sess(self._preferred_session_for_camera(camera_id))

    def list_active_sessions(self) -> list[dict[str, Any]]:
        return [
            {
                **self._summary_for_sess(s),
                "camera_id": s.camera_id,
                "camera_code": s.camera_code,
                "source_type": s.source_type,
                "source_mode": s.source_mode,
                "upload_media_id": s.upload_media_id,
                "started_by": s.started_by,
            }
            for s in self._sessions.values()
        ]

    def get_session_owner(self, camera_id: int) -> tuple[str, int] | None:
        sess = self._preferred_session_for_camera(camera_id)
        if sess is None:
            return None
        return sess.session_id, sess.started_by

    async def start_session(
        self,
        *,
        camera_id: int,
        camera_code: str,
        source_type: str,
        source_mode: str,
        session_id: str,
        started_by: int,
        started_at_utc: datetime,
        sample_fps: float,
        max_frame_side: int,
        playback_speed: float | None = 1.0,
        recording_started_at: str | None = None,
        recording_time_unknown: bool = False,
        file_path: str | None = None,
        protocol: str | None = None,
        url: str | None = None,
        host: str | None = None,
        port: int | None = None,
        username: str | None = None,
        password: str | None = None,
        allow_waiting_for_mobile: bool = False,
        session_mode: str = "batch",
        upload_media_id: int | None = None,
    ) -> dict[str, Any]:
        eff_session_mode = (
            "live_paced"
            if (source_mode == "LIVE" or str(session_mode or "batch").strip().lower() == "live_paced")
            else "batch"
        )
        is_live_class = source_mode == "LIVE" or eff_session_mode == "live_paced"
        async with self._lock_for(camera_id):
            existing_cam_sessions = self._sessions_for_camera(camera_id)
            if source_mode == "LIVE" and any(s.source_mode == "LIVE" for s in existing_cam_sessions):
                raise StreamManagerError(
                    "ALREADY_PROCESSING",
                    "A live processing session is already running for this camera.",
                    http_status=409,
                )
            if (
                source_mode == "RECORDED"
                and upload_media_id is not None
                and any(s.upload_media_id == upload_media_id for s in existing_cam_sessions)
            ):
                raise StreamManagerError(
                    "ALREADY_PROCESSING",
                    "This video is already being processed on this camera.",
                    http_status=409,
                )
            live_cnt, batch_cnt = self.active_counts_by_class()
            if is_live_class and live_cnt >= self.config.max_live_panel_sessions:
                raise StreamManagerError(
                    "PANEL_LIMIT_REACHED",
                    f"Maximum of {self.config.max_live_panel_sessions} live dashboard sessions reached.",
                    http_status=409,
                )
            if not is_live_class and batch_cnt >= self.config.max_batch_video_sessions:
                raise StreamManagerError(
                    "BATCH_LIMIT_REACHED",
                    f"Maximum of {self.config.max_batch_video_sessions} batch video sessions reached.",
                    http_status=409,
                )
            if len(self._sessions) >= self.config.max_concurrent:
                raise StreamManagerError(
                    "PROCESSING_LIMIT_REACHED",
                    f"Maximum of {self.config.max_concurrent} concurrent processing sessions reached.",
                    http_status=409,
                )

            await self.frame_bus.start()

            sess = _ActiveIngestSession(
                camera_id=camera_id,
                camera_code=camera_code,
                session_id=session_id,
                source_type=source_type,
                source_mode=source_mode,
                sample_fps=float(sample_fps),
                max_frame_side=int(max_frame_side),
                playback_speed=(1.0 if eff_session_mode == "live_paced" else playback_speed) if source_mode == "RECORDED" else None,
                started_by=started_by,
                started_at_utc=started_at_utc,
                session_mode=eff_session_mode,
                upload_media_id=upload_media_id,
            )

            if source_type == "MOBILE" and source_mode == "LIVE":
                if self.mobile_gateway is None:
                    raise StreamManagerError(
                        "MOBILE_GATEWAY_UNAVAILABLE",
                        "Mobile WebRTC gateway is unavailable.",
                        http_status=503,
                    )
                gw_info = self.mobile_gateway.get_session_info(camera_id)
                gw_active = gw_info is not None and gw_info.get("state") in {"connected", "reconnecting"}
                if not gw_active and not allow_waiting_for_mobile:
                    raise StreamManagerError(
                        "MOBILE_STREAM_OFFLINE",
                        "Cannot start processing: mobile camera is not actively streaming frames.",
                        http_status=409,
                    )
                if not gw_active:
                    sess.state = "waiting_for_source"

                async def _on_mobile_status(msg: dict[str, Any]) -> None:
                    await self._handle_session_control_msg(sess, msg)

                def _on_mobile_sampled(count: int, ts_mono: float) -> None:
                    sess.frames_sampled = max(sess.frames_sampled, count)
                    sess.sample_times_mono.append(ts_mono)

                sampler = MobileSlotSampler(
                    camera_id=camera_id,
                    camera_code=camera_code,
                    session_id=session_id,
                    sample_fps=sample_fps,
                    max_frame_side=max_frame_side,
                    gateway=self.mobile_gateway,
                    frame_bus=self.frame_bus,
                    on_status=_on_mobile_status,
                    on_frame_sampled=_on_mobile_sampled,
                )
                sess.mobile_sampler = sampler
                self._sessions[session_id] = sess
                sampler.start()
                return self.get_session_processing_summary(session_id)

            # Child worker path (CCTV_LIVE, CCTV_RECORDED, MOBILE_RECORDED)
            q_maxsize = 8 if is_live_class else 2
            sess.msg_queue = asyncio.Queue(maxsize=q_maxsize)
            want_direct_preview = bool(
                source_type == "CCTV"
                and source_mode == "LIVE"
                and self._on_preview_frame is not None
                and (self._has_preview_subscribers is not None and self._has_preview_subscribers(camera_id))
            )
            sess.preview_enabled = want_direct_preview
            if source_type == "CCTV" and source_mode == "LIVE" and self._on_preview_frame is not None:
                sess.preview_queue = asyncio.Queue(maxsize=1)
            eff_prev_side = self._effective_preview_max_side()
            sess.start_payload = {
                "cmd": "start",
                "camera_id": camera_id,
                "camera_code": camera_code,
                "source_type": source_type,
                "source_mode": source_mode,
                "session_mode": eff_session_mode,
                "session_id": session_id,
                "sample_fps": float(sample_fps),
                "max_frame_side": int(max_frame_side),
                "open_timeout_ms": self.config.rtsp_open_timeout_ms,
                "read_timeout_ms": self.config.rtsp_read_timeout_ms,
                "rtsp_transport": self.config.rtsp_transport,
                "live_reconnect_max_seconds": self.config.live_reconnect_max_seconds,
                "initial_credits": self.config.recorded_credits,
                "preview_enabled": want_direct_preview,
                "preview_fps": float(self.config.preview_fps),
                "preview_max_side": eff_prev_side,
                "preview_jpeg_quality": int(self.config.preview_jpeg_quality),
                "protocol": protocol,
                "url": url,
                "host": host,
                "port": port,
                "username": username,
                "password": password,
                "file_path": file_path,
                "playback_speed": 1.0 if eff_session_mode == "live_paced" else (1.0 if playback_speed is None else float(playback_speed)),
                "recording_started_at": recording_started_at,
                "recording_time_unknown": recording_time_unknown,
                "session_started_at": started_at_utc.isoformat(),
            }
            sess.last_child_msg_mono = self._clock()
            await self._spawn_worker_for_session(sess)
            self._sessions[session_id] = sess
            if sess.preview_queue is not None and (sess.preview_task is None or sess.preview_task.done()):
                sess.preview_task = asyncio.create_task(self._preview_pump(sess))
            sess.pump_task = asyncio.create_task(self._session_pump(sess))
            self._pump_tasks.add(sess.pump_task)
            sess.pump_task.add_done_callback(self._pump_tasks.discard)
            sess.watchdog_task = asyncio.create_task(self._watchdog_loop(sess))
            return self.get_session_processing_summary(session_id)

    async def _spawn_worker_for_session(self, sess: _ActiveIngestSession) -> None:
        proc: Any
        parent_conn: Any
        if self._worker_target is ingest_worker_main:
            # Launch lightweight isolated subprocess directly (avoids Windows spawn re-importing pytest/FastAPI __main__)
            child_env = os.environ.copy()
            if sess.source_mode == "RECORDED":
                child_env.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)
            existing_pp = child_env.get("PYTHONPATH", "")
            child_env["PYTHONPATH"] = (
                f"{_REPO_ROOT}{os.pathsep}{existing_pp}" if existing_pp else _REPO_ROOT
            )
            popen = subprocess.Popen(
                [sys.executable, "-m", "camera_engine.ingest_worker", "--stdio-ipc"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=_REPO_ROOT,
                env=child_env,
            )
            parent_conn = _PopenPipeConn(popen)
            proc = _PopenProcessAdapter(popen)
        else:
            parent_conn, child_conn = self._ctx.Pipe(duplex=True)
            proc = self._ctx.Process(
                target=self._worker_target,
                args=(child_conn,),
                name=f"publivex-ingest-{sess.camera_id}",
                daemon=True,
            )
            proc.start()
            child_conn.close()

        payload = sess.start_payload
        try:
            parent_conn.send(payload)
        except Exception as exc:
            try:
                proc.terminate()
                proc.join(timeout=1.0)
            except Exception:
                pass
            parent_conn.close()
            raise StreamManagerError(
                "WORKER_LAUNCH_FAILED",
                f"Failed to send configuration to ingestion worker: {scrub_sensitive_text(str(exc), raw_url=payload.get('url'), username=payload.get('username'), password=payload.get('password'))}",
                http_status=500,
            ) from exc

        sess.proc = proc
        sess.worker_pid = proc.pid
        sess.parent_conn = parent_conn
        sess.last_child_msg_mono = self._clock()
        loop = asyncio.get_running_loop()
        reader = threading.Thread(
            target=self._pipe_reader_loop,
            args=(sess, loop),
            name=f"ingest-reader-{sess.camera_id}",
            daemon=True,
        )
        sess.reader_thread = reader
        reader.start()

    async def _watchdog_loop(self, sess: _ActiveIngestSession) -> None:
        timeout_s = float(self.config.child_silence_timeout_seconds)
        poll_s = min(0.25, max(0.05, timeout_s / 4.0))
        try:
            while not sess.stop_evt.is_set() and not sess.terminal_sent:
                await asyncio.sleep(poll_s)
                if sess.stop_evt.is_set() or sess.terminal_sent:
                    break
                proc = sess.proc
                if proc is None or not proc.is_alive():
                    continue
                if (self._clock() - sess.last_child_msg_mono) >= timeout_s:
                    logger.warning(
                        "Ingestion worker silent for >=%.2fs; terminating camera_id=%s pid=%s",
                        timeout_s,
                        sess.camera_id,
                        sess.worker_pid,
                    )
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    sess.last_child_msg_mono = self._clock()
        except asyncio.CancelledError:
            raise

    def _pipe_reader_loop(self, sess: _ActiveIngestSession, loop: asyncio.AbstractEventLoop) -> None:
        conn = sess.parent_conn
        proc = sess.proc
        q = sess.msg_queue
        if conn is None or q is None:
            return
        try:
            while not sess.stop_evt.is_set():
                try:
                    ready = conn.poll(0.1)
                except (EOFError, OSError, ValueError):
                    break

                if not ready:
                    # On Windows, TerminateProcess/proc.kill() does not always wake a blocking
                    # ReadFile immediately if pipe handles overlap; poll process liveness explicitly.
                    if proc is not None and not proc.is_alive():
                        try:
                            if not conn.poll(0.05):
                                break
                        except (EOFError, OSError, ValueError):
                            break
                    else:
                        continue

                try:
                    msg = conn.recv()
                except (EOFError, OSError, ValueError):
                    break

                if msg.get("event") == "preview_jpeg" and sess.preview_queue is not None:
                    if not loop.is_closed():
                        loop.call_soon_threadsafe(
                            self._enqueue_preview_from_thread, sess, msg, self._clock()
                        )
                    continue

                is_live_like = sess.source_mode == "LIVE" or sess.session_mode == "live_paced"
                if is_live_like:
                    if loop.is_closed():
                        break
                    loop.call_soon_threadsafe(_enqueue_live_from_thread, q, msg, sess, self._clock())
                else:
                    if loop.is_closed():
                        break
                    fut = asyncio.run_coroutine_threadsafe(q.put(msg), loop)
                    while not sess.stop_evt.is_set():
                        try:
                            fut.result(timeout=0.1)
                            break
                        except Exception as exc:
                            if exc.__class__.__name__ == "TimeoutError":
                                continue
                            return
        finally:
            if not loop.is_closed():
                try:
                    if sess.source_mode == "LIVE" or sess.session_mode == "live_paced":
                        loop.call_soon_threadsafe(_enqueue_live_from_thread, q, None, sess, None)
                    else:
                        asyncio.run_coroutine_threadsafe(q.put(None), loop).result(timeout=1.0)
                except Exception:
                    pass

    def _enqueue_preview_from_thread(
        self,
        sess: _ActiveIngestSession,
        msg: dict[str, Any],
        recv_mono: float,
    ) -> None:
        pq = sess.preview_queue
        if pq is None:
            return
        sess.last_child_msg_mono = recv_mono
        if msg.get("frames_decoded") is not None:
            sess.frames_decoded = max(sess.frames_decoded, int(msg["frames_decoded"]))
        if pq.full():
            try:
                pq.get_nowait()
                pq.task_done()
                sess.preview_drops += 1
            except asyncio.QueueEmpty:
                pass
        meta = {
            "type": "frame_meta",
            "preview_only": True,
            "camera_id": sess.camera_id,
            "camera_code": sess.camera_code,
            "source_type": sess.source_type,
            "source_mode": sess.source_mode,
            "session_id": sess.session_id,
            "seq": int(msg.get("seq") or 1),
            "preview_seq": int(msg.get("preview_seq") or 0),
            "captured_at": str(msg.get("captured_at_iso") or ""),
            "timestamp_source": str(msg.get("timestamp_source") or "server_receive"),
            "video_pts_ms": None,
            "width": int(msg.get("width") or 0),
            "height": int(msg.get("height") or 0),
            "original_width": int(msg.get("original_width") or 0),
            "original_height": int(msg.get("original_height") or 0),
            "timestamp_known": bool(msg.get("timestamp_known", True)),
        }
        try:
            pq.put_nowait((meta, bytes(msg["jpeg_bytes"])))
        except asyncio.QueueFull:
            sess.preview_drops += 1

    async def _preview_pump(self, sess: _ActiveIngestSession) -> None:
        pq = sess.preview_queue
        if pq is None:
            return
        try:
            while not sess.stop_evt.is_set():
                item = await pq.get()
                try:
                    if item is None:
                        break
                    meta, jpeg_bytes = item
                    sess.preview_frames_emitted += 1
                    sess.preview_times_mono.append(self._clock())
                    if meta.get("width"):
                        sess.width = int(meta["width"])
                    if meta.get("height"):
                        sess.height = int(meta["height"])
                    if self._on_preview_frame is not None:
                        res = self._on_preview_frame(sess.camera_id, meta, jpeg_bytes)
                        if inspect.isawaitable(res):
                            await res
                finally:
                    pq.task_done()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Preview pump failed camera_id=%s", sess.camera_id)

    def _send_child_cmd(self, sess: _ActiveIngestSession, payload: dict[str, Any]) -> None:
        conn = sess.parent_conn
        if conn is None:
            return
        with sess.conn_lock:
            try:
                conn.send(payload)
            except (EOFError, OSError, BrokenPipeError):
                pass

    async def _session_pump(self, sess: _ActiveIngestSession) -> None:
        q = sess.msg_queue
        assert q is not None
        try:
            while True:
                msg = await q.get()
                try:
                    if msg is None:
                        proc_ref = sess.proc
                        await self._cleanup_child_resources(sess)
                        exitcode = proc_ref.exitcode if proc_ref is not None else None
                        if not sess.terminal_sent and not sess.stop_evt.is_set():
                            if sess.source_mode == "LIVE":
                                now_m = self._clock()
                                if sess.reconnect_started_mono is None:
                                    sess.reconnect_started_mono = now_m
                                if (now_m - sess.reconnect_started_mono) < float(self.config.live_reconnect_max_seconds):
                                    sess.reconnect_count += 1
                                    sess.state = "reconnecting"
                                    sess.last_error = "Reconnecting"
                                    await self._emit(
                                        self._build_event(
                                            sess,
                                            event="status",
                                            status="reconnecting",
                                            camera_status="offline",
                                            reason="worker_respawning",
                                            error_message="Reconnecting",
                                        )
                                    )
                                    await asyncio.sleep(min(0.25, float(self.config.live_reconnect_max_seconds) / 4.0))
                                    if not sess.stop_evt.is_set():
                                        try:
                                            await self._spawn_worker_for_session(sess)
                                            continue
                                        except Exception as spawn_exc:
                                            logger.warning("Failed respawning live worker: %s", spawn_exc)
                            # Recorded child crash or live reconnect budget exhausted
                            sess.state = "failed"
                            term_reason = (
                                "child_crashed"
                                if (sess.source_mode == "RECORDED" or (exitcode is not None and exitcode != 0))
                                else "RTSP_UNREACHABLE"
                            )
                            sess.last_error = (
                                f"Ingestion worker process exited unexpectedly (code={exitcode})."
                                if exitcode is not None and exitcode != 0
                                else "Ingestion worker ended unexpectedly."
                            )
                            self._archive_ingestion_counts(sess)
                            sess.terminal_sent = True
                            await self.frame_bus.notify_session_ended(
                                sess.session_id, sess.camera_id, term_reason, clear_queued=True
                            )
                            self._sessions.pop(sess.session_id, None)
                            await self._emit(
                                self._build_event(
                                    sess,
                                    event="error",
                                    status="failed",
                                    camera_status=("offline" if sess.source_mode == "LIVE" else None),
                                    reason=term_reason,
                                    error_message=sess.last_error,
                                )
                            )
                        break

                    sess.last_child_msg_mono = self._clock()
                    ev = msg.get("event")
                    if ev == "heartbeat":
                        continue
                    if ev == "frame":
                        sess.reconnect_started_mono = None
                        arr = np.frombuffer(msg["bgr_bytes"], dtype=np.uint8).reshape(msg["shape"]).copy()
                        captured_at = datetime.fromisoformat(msg["captured_at_iso"]).astimezone(timezone.utc)
                        read_at_raw = msg.get("read_at_iso")
                        read_at_dt = (
                            datetime.fromisoformat(read_at_raw).astimezone(timezone.utc)
                            if read_at_raw
                            else captured_at
                        )
                        received_at_dt = utc_now()
                        sample_mono = msg.get("sampled_mono")
                        if sample_mono is None:
                            sample_mono = self._clock()
                            sess.sample_times_mono.append(float(sample_mono))
                        pkt = FramePacket(
                            camera_id=sess.camera_id,
                            camera_code=sess.camera_code,
                            source_type=sess.source_type,  # type: ignore[arg-type]
                            source_mode=sess.source_mode,  # type: ignore[arg-type]
                            session_id=sess.session_id,
                            seq=int(msg["seq"]),
                            captured_at=captured_at,
                            video_pts_ms=msg.get("video_pts_ms"),
                            frame_bgr=arr,
                            width=int(msg["width"]),
                            height=int(msg["height"]),
                            original_width=int(msg["original_width"]),
                            original_height=int(msg["original_height"]),
                            timestamp_known=bool(msg["timestamp_known"]),
                            timestamp_source=str(msg.get("timestamp_source") or "server_receive"),
                            read_at=read_at_dt,
                            received_at=received_at_dt,
                            sampled_mono=float(sample_mono),
                            session_mode=("live_paced" if sess.session_mode == "live_paced" else "batch"),
                        )
                        sess.frames_decoded = int(msg.get("frames_decoded") or sess.frames_decoded)
                        sess.frames_sampled = max(sess.frames_sampled, int(msg.get("frames_sampled") or pkt.seq))
                        sess.timestamp_anomalies = int(msg.get("timestamp_anomalies") or sess.timestamp_anomalies)
                        sess.last_frame_at_utc = captured_at
                        sess.width = pkt.width
                        sess.height = pkt.height

                        await self.frame_bus.publish(pkt)

                        if sess.source_mode == "RECORDED" and sess.session_mode != "live_paced" and not sess.stop_evt.is_set():
                            self._send_child_cmd(sess, {"cmd": "credit", "n": 1})

                        now_mono = self._clock()
                        if (now_mono - sess.last_stats_emit_mono) >= 1.5:
                            sess.last_stats_emit_mono = now_mono
                            await self._emit(self._build_event(sess, event="stats", status=sess.state))
                    else:
                        await self._handle_session_control_msg(sess, msg)
                        if ev in {"completed", "completed_with_errors", "stopped", "error", "failed"}:
                            break
                finally:
                    q.task_done()
        except asyncio.CancelledError:
            raise
        finally:
            if sess.watchdog_task is not None and sess.watchdog_task is not asyncio.current_task():
                sess.watchdog_task.cancel()
                sess.watchdog_task = None
            await self._cleanup_child_resources(sess)

    async def _handle_session_control_msg(self, sess: _ActiveIngestSession, msg: dict[str, Any]) -> None:
        ev = msg.get("event")
        cam_status = msg.get("camera_status")

        if ev == "status":
            next_state = str(msg.get("status") or sess.state)
            next_reconnect_count = (
                max(sess.reconnect_count, int(msg["reconnect_count"]))
                if msg.get("reconnect_count") is not None
                else sess.reconnect_count
            )
            if next_state == "running":
                next_last_error = None
            elif next_state == "reconnecting":
                next_last_error = msg.get("message")
            else:
                next_last_error = sess.last_error

            ev_obj = self._build_event(
                sess,
                event="status",
                status=next_state,
                camera_status=cam_status,
                reason=msg.get("message"),
                error_message=next_last_error,
            )
            ev_obj.reconnect_count = next_reconnect_count
            ev_obj.summary["reconnect_count"] = next_reconnect_count
            # Emit (persisting Camera.status to SQLite) before updating in-memory
            # sess.state/reconnect_count so API polls do not read stale camera_status.
            await self._emit(ev_obj)
            if not sess.terminal_sent and self._sessions.get(sess.session_id) is sess:
                sess.reconnect_count = next_reconnect_count
                sess.state = next_state
                sess.last_error = next_last_error
            return

        if msg.get("reconnect_count") is not None:
            sess.reconnect_count = max(sess.reconnect_count, int(msg["reconnect_count"]))

        if ev == "completed":
            sess.frames_decoded = int(msg.get("frames_decoded") or sess.frames_decoded)
            sess.frames_sampled = max(sess.frames_sampled, int(msg.get("frames_sampled") or sess.frames_sampled))
            sess.timestamp_anomalies = int(msg.get("timestamp_anomalies") or sess.timestamp_anomalies)
            await self.frame_bus.drain_session(sess.session_id, timeout=10.0)
            self._archive_ingestion_counts(sess)
            drops = sess.pre_bus_drops + self.frame_bus.get_session_drops(sess.session_id)
            sess.state = "completed"
            sess.terminal_sent = True
            await self.frame_bus.notify_session_ended(
                sess.session_id, sess.camera_id, "eof", clear_queued=False
            )
            self._sessions.pop(sess.session_id, None)
            await self._emit(
                self._build_event(
                    sess,
                    event="completed",
                    status="completed",
                    camera_status=cam_status,
                    reason="eof",
                    frames_dropped_override=drops,
                )
            )
            return

        if ev == "completed_with_errors":
            sess.frames_decoded = int(msg.get("frames_decoded") or sess.frames_decoded)
            sess.frames_sampled = max(sess.frames_sampled, int(msg.get("frames_sampled") or sess.frames_sampled))
            sess.timestamp_anomalies = int(msg.get("timestamp_anomalies") or sess.timestamp_anomalies)
            await self.frame_bus.drain_session(sess.session_id, timeout=10.0)
            self._archive_ingestion_counts(sess)
            drops = sess.pre_bus_drops + self.frame_bus.get_session_drops(sess.session_id)
            sess.state = "completed_with_errors"
            warn_code = str(msg.get("warning") or msg.get("reason") or "TRUNCATED_OR_CORRUPT")
            sess.last_error = str(msg.get("message") or warn_code)
            sess.terminal_sent = True
            await self.frame_bus.notify_session_ended(
                sess.session_id, sess.camera_id, warn_code, clear_queued=False
            )
            self._sessions.pop(sess.session_id, None)
            await self._emit(
                self._build_event(
                    sess,
                    event="completed_with_errors",
                    status="completed_with_errors",
                    camera_status=cam_status,
                    reason=warn_code,
                    error_message=sess.last_error,
                    frames_dropped_override=drops,
                )
            )
            return

        if ev == "stopped":
            sess.frames_decoded = int(msg.get("frames_decoded") or sess.frames_decoded)
            sess.frames_sampled = max(sess.frames_sampled, int(msg.get("frames_sampled") or sess.frames_sampled))
            sess.timestamp_anomalies = int(msg.get("timestamp_anomalies") or sess.timestamp_anomalies)
            self._archive_ingestion_counts(sess)
            drops = sess.pre_bus_drops + self.frame_bus.get_session_drops(sess.session_id)
            reason = sess.stop_reason or str(msg.get("reason") or "user_stopped")
            sess.state = "stopped"
            sess.terminal_sent = True
            await self.frame_bus.notify_session_ended(
                sess.session_id, sess.camera_id, reason, clear_queued=True
            )
            self._sessions.pop(sess.session_id, None)
            await self._emit(
                self._build_event(
                    sess,
                    event="stopped",
                    status="stopped",
                    camera_status=cam_status,
                    reason=reason,
                    frames_dropped_override=drops,
                )
            )
            return

        if ev in {"error", "failed"}:
            self._archive_ingestion_counts(sess)
            drops = sess.pre_bus_drops + self.frame_bus.get_session_drops(sess.session_id)
            sess.state = "failed"
            sess.last_error = str(msg.get("message") or "Ingestion error")
            sess.terminal_sent = True
            await self.frame_bus.notify_session_ended(
                sess.session_id, sess.camera_id, "error", clear_queued=True
            )
            self._sessions.pop(sess.session_id, None)
            await self._emit(
                self._build_event(
                    sess,
                    event="error",
                    status="failed",
                    camera_status=cam_status,
                    reason=str(msg.get("code") or "RTSP_UNREACHABLE"),
                    error_message=sess.last_error,
                    frames_dropped_override=drops,
                )
            )

    def _build_event(
        self,
        sess: _ActiveIngestSession,
        *,
        event: str,
        status: str,
        camera_status: str | None = None,
        reason: str | None = None,
        error_message: str | None = None,
        frames_dropped_override: int | None = None,
    ) -> IngestStatusEvent:
        summary = self.get_camera_processing_summary(sess.camera_id)
        summary["state"] = status
        summary["session_id"] = sess.session_id
        summary["worker_pid"] = sess.worker_pid
        summary["frames_decoded"] = sess.frames_decoded
        summary["frames_sampled"] = sess.frames_sampled
        summary["timestamp_anomalies"] = sess.timestamp_anomalies
        summary["reconnect_count"] = sess.reconnect_count
        if frames_dropped_override is not None:
            summary["frames_dropped"] = frames_dropped_override
        summary["error_message"] = error_message
        return IngestStatusEvent(
            event=event,
            camera_id=sess.camera_id,
            camera_code=sess.camera_code,
            session_id=sess.session_id,
            source_type=sess.source_type,
            source_mode=sess.source_mode,
            status=status,
            camera_status=camera_status,
            reason=reason,
            error_message=error_message,
            frames_decoded=sess.frames_decoded,
            frames_sampled=sess.frames_sampled,
            frames_dropped=int(summary.get("frames_dropped") or 0),
            timestamp_anomalies=sess.timestamp_anomalies,
            reconnect_count=sess.reconnect_count,
            worker_pid=sess.worker_pid,
            sample_fps=sess.sample_fps,
            max_frame_side=sess.max_frame_side,
            summary=summary,
        )

    async def _cleanup_child_resources(self, sess: _ActiveIngestSession) -> None:
        proc = sess.proc
        conn = sess.parent_conn

        if proc is not None:
            try:
                reap_timeout = 0.4 if self._stop_event.is_set() else self.config.child_stop_timeout_seconds
                await asyncio.wait_for(
                    self._ensure_executor().run(self._reap_process, proc, reap_timeout),
                    timeout=1.0,
                )
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except Exception:
                    pass
            finally:
                if sess.proc is proc:
                    sess.proc = None
        if sess.reader_thread is not None:
            try:
                await asyncio.wait_for(
                    self._ensure_executor().run(sess.reader_thread.join, 0.35),
                    timeout=0.5,
                )
            except asyncio.TimeoutError:
                pass
            if sess.reader_thread.is_alive() and conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
                if sess.parent_conn is conn:
                    sess.parent_conn = None
                conn = None
                try:
                    await asyncio.wait_for(
                        self._ensure_executor().run(sess.reader_thread.join, 0.35),
                        timeout=0.5,
                    )
                except asyncio.TimeoutError:
                    pass
            sess.reader_thread = None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            if sess.parent_conn is conn:
                sess.parent_conn = None

    @staticmethod
    def _reap_process(proc: Any, stop_timeout: float) -> None:
        try:
            if proc.is_alive():
                proc.join(timeout=stop_timeout)
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=1.0)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=1.0)
        except Exception:
            pass

    async def stop_session_by_id(
        self,
        session_id: str,
        *,
        reason: str = "user_stopped",
    ) -> dict[str, Any] | None:
        sess = self._sessions.get(session_id)
        if sess is None:
            return None
        return await self.stop_session(sess.camera_id, session_id=session_id, reason=reason)

    async def stop_session(
        self,
        camera_id: int,
        *,
        session_id: str | None = None,
        reason: str = "user_stopped",
    ) -> dict[str, Any] | None:
        async with self._lock_for(camera_id):
            targets = (
                [s]
                if (session_id is not None and (s := self._sessions.get(session_id)) is not None and s.camera_id == int(camera_id))
                else ([] if session_id is not None else self._sessions_for_camera(camera_id))
            )
            if not targets:
                return None

            first_res: dict[str, Any] | None = None
            for sess in targets:
                sess.state = "stopping"
                sess.stop_reason = reason

                if sess.mobile_sampler is not None:
                    await sess.mobile_sampler.stop(reason=reason)
                    self._sessions.pop(sess.session_id, None)
                    res_item = {
                        "session_id": sess.session_id,
                        "frames_decoded": sess.frames_decoded,
                        "frames_sampled": sess.frames_sampled,
                        "frames_dropped": 0,
                        "timestamp_anomalies": 0,
                    }
                    if first_res is None:
                        first_res = res_item
                    continue

                proc_to_reap = sess.proc
                sess.stop_evt.set()
                self._send_child_cmd(sess, {"cmd": "stop"})

                # Drain bounded queue so reader thread unblocks if waiting on backpressure
                if sess.msg_queue is not None:
                    while not sess.msg_queue.empty():
                        try:
                            sess.msg_queue.get_nowait()
                            sess.msg_queue.task_done()
                        except asyncio.QueueEmpty:
                            break

                if sess.watchdog_task is not None:
                    sess.watchdog_task.cancel()
                    try:
                        await sess.watchdog_task
                    except asyncio.CancelledError:
                        pass
                    sess.watchdog_task = None

                if sess.preview_task is not None:
                    sess.preview_task.cancel()
                    try:
                        await sess.preview_task
                    except asyncio.CancelledError:
                        pass
                    sess.preview_task = None
                if sess.preview_queue is not None:
                    while not sess.preview_queue.empty():
                        try:
                            sess.preview_queue.get_nowait()
                            sess.preview_queue.task_done()
                        except asyncio.QueueEmpty:
                            break

                proc = sess.proc or proc_to_reap
                if proc is not None:
                    reap_timeout = 0.4 if self._stop_event.is_set() else self.config.child_stop_timeout_seconds
                    try:
                        await asyncio.wait_for(
                            self._ensure_executor().run(self._reap_process, proc, reap_timeout),
                            timeout=1.0,
                        )
                    except asyncio.TimeoutError:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    if sess.proc is proc:
                        sess.proc = None

                if sess.pump_task is not None:
                    sess.pump_task.cancel()
                    try:
                        await sess.pump_task
                    except asyncio.CancelledError:
                        pass
                    sess.pump_task = None

                if sess.msg_queue is not None:
                    while not sess.msg_queue.empty():
                        try:
                            rem = sess.msg_queue.get_nowait()
                            sess.msg_queue.task_done()
                            if rem is not None and rem.get("event") == "frame":
                                sess.pre_bus_drops += 1
                        except asyncio.QueueEmpty:
                            break

                await self._cleanup_child_resources(sess)
                if proc_to_reap is not None:
                    reap_timeout = 0.4 if self._stop_event.is_set() else self.config.child_stop_timeout_seconds
                    try:
                        await asyncio.wait_for(
                            self._ensure_executor().run(self._reap_process, proc_to_reap, reap_timeout),
                            timeout=1.0,
                        )
                    except asyncio.TimeoutError:
                        try:
                            proc_to_reap.kill()
                        except Exception:
                            pass
                    try:
                        proc_to_reap.close()
                    except Exception:
                        pass
                self._archive_ingestion_counts(sess)
                self._sessions.pop(sess.session_id, None)

                bus_and_pre_drops = sess.pre_bus_drops + self.frame_bus.get_session_drops(sess.session_id)
                if not sess.terminal_sent:
                    sess.state = "stopped"
                    sess.terminal_sent = True
                    await self.frame_bus.notify_session_ended(
                        sess.session_id, sess.camera_id, reason, clear_queued=True
                    )
                    await self._emit(
                        self._build_event(
                            sess,
                            event="stopped",
                            status="stopped",
                            reason=reason,
                            frames_dropped_override=bus_and_pre_drops,
                        )
                    )

                res_item = {
                    "session_id": sess.session_id,
                    "frames_decoded": max(sess.frames_decoded, sess.mobile_sampler.frames_decoded if sess.mobile_sampler else 0),
                    "frames_sampled": max(sess.frames_sampled, sess.mobile_sampler.frames_sampled if sess.mobile_sampler else 0),
                    "frames_dropped": bus_and_pre_drops,
                    "timestamp_anomalies": sess.timestamp_anomalies,
                    "reconnect_count": sess.reconnect_count,
                }
                if first_res is None:
                    first_res = res_item

            return first_res

    async def stop_all(self, *, reason: str = "server_shutdown") -> None:
        self._stop_event.set()
        try:
            async def _stop_all_inner() -> None:
                for sid in list(self._sessions.keys()):
                    await self.stop_session_by_id(sid, reason=reason)
                pending_pumps = [t for t in self._pump_tasks if not t.done()]
                if pending_pumps:
                    await asyncio.gather(*pending_pumps, return_exceptions=True)

            await asyncio.wait_for(_stop_all_inner(), timeout=1.1)
        except asyncio.TimeoutError:
            logger.warning("StreamManager.stop_all timed out waiting for sessions; force-detaching remaining sessions.")
            for sess in list(self._sessions.values()):
                sess.stop_evt.set()
                for t in (sess.watchdog_task, sess.pump_task):
                    if t is not None and not t.done():
                        t.cancel()
                if sess.proc is not None:
                    try:
                        sess.proc.kill()
                    except Exception:
                        pass
            self._sessions.clear()
        await self.frame_bus.stop()
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    def health_snapshot(self) -> dict[str, Any]:
        active = list(self._sessions.values())
        live_cnt, batch_cnt = self.active_counts_by_class()
        return {
            "active_sessions": len(active),
            "live_panel_sessions": live_cnt,
            "batch_video_sessions": batch_cnt,
            "max_concurrent_processing": self.config.max_concurrent,
            "max_live_panel_sessions": self.config.max_live_panel_sessions,
            "max_batch_video_sessions": self.config.max_batch_video_sessions,
            "running_sessions": sum(1 for s in active if s.state == "running"),
            "starting_sessions": sum(1 for s in active if s.state == "starting"),
            "reconnecting_sessions": sum(1 for s in active if s.state == "reconnecting"),
            "waiting_for_source_sessions": sum(1 for s in active if s.state == "waiting_for_source"),
            "frame_bus": self.frame_bus.health_snapshot(),
        }
