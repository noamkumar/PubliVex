from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import inspect
import logging
import multiprocessing
from multiprocessing.connection import Connection
import threading
import time
from typing import Any, Awaitable, Callable

import numpy as np

from camera_engine.consumers import StatsConsumer
from camera_engine.frame_bus import FrameBus
from camera_engine.frame_packet import FramePacket
from camera_engine.frame_processor import scrub_sensitive_text, utc_now
from camera_engine.ingest_worker import ingest_worker_main
from camera_engine.mobile.gateway import MobileStreamManager
from camera_engine.mobile.sampler import MobileSlotSampler

logger = logging.getLogger(__name__)


class StreamManagerError(Exception):
    def __init__(self, code: str, message: str, *, http_status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


@dataclass(frozen=True, slots=True)
class IngestConfig:
    max_concurrent: int = 4
    default_sample_fps: float = 2.0
    max_frame_side: int = 960
    jpeg_quality: int = 80
    live_reconnect_max_seconds: float = 30.0
    rtsp_open_timeout_ms: int = 5000
    rtsp_read_timeout_ms: int = 5000
    rtsp_transport: str = "tcp"
    recorded_credits: int = 8
    child_stop_timeout_seconds: float = 5.0


@dataclass(slots=True)
class IngestStatusEvent:
    event: str  # status | completed | stopped | error | stats
    camera_id: int
    camera_code: str
    session_id: str
    source_type: str
    source_mode: str
    status: str  # starting | running | reconnecting | stopping | completed | stopped | error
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
    state: str = "starting"
    frames_decoded: int = 0
    frames_sampled: int = 0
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
    mobile_sampler: MobileSlotSampler | None = None
    stop_evt: threading.Event = field(default_factory=threading.Event)
    terminal_sent: bool = False
    stop_reason: str | None = None
    last_stats_emit_mono: float = 0.0


def _enqueue_live_from_thread(q: asyncio.Queue[dict[str, Any] | None], msg: dict[str, Any] | None) -> None:
    if msg is None:
        while q.full():
            try:
                q.get_nowait()
                q.task_done()
            except asyncio.QueueEmpty:
                break
        q.put_nowait(None)
        return

    if msg.get("event") == "frame" and q.full():
        try:
            q.get_nowait()
            q.task_done()
        except asyncio.QueueEmpty:
            pass
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            pass
        return

    if q.full():
        # Evict oldest frame if queue is full with frames so control messages never get dropped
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
        worker_target: Callable[[Connection], None] = ingest_worker_main,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config or IngestConfig()
        self.frame_bus = frame_bus
        self.stats_consumer = stats_consumer
        self.mobile_gateway = mobile_gateway
        self._on_event = on_event
        self._worker_target = worker_target
        self._clock = clock

        self._ctx = multiprocessing.get_context("spawn")
        self._sessions: dict[int, _ActiveIngestSession] = {}
        self._camera_locks: dict[int, asyncio.Lock] = {}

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

    def active_camera_ids(self) -> list[int]:
        return list(self._sessions.keys())

    def active_count(self) -> int:
        return len(self._sessions)

    def get_camera_processing_summary(self, camera_id: int) -> dict[str, Any]:
        sess = self._sessions.get(camera_id)
        if sess is None:
            return {
                "state": "idle",
                "session_id": None,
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
                "last_frame_at": None,
                "width": None,
                "height": None,
                "error_message": None,
            }
        stats = self.stats_consumer.get_session_stats(sess.session_id)
        return {
            "state": sess.state,
            "session_id": sess.session_id,
            "worker_pid": sess.worker_pid,
            "sample_fps": sess.sample_fps,
            "max_frame_side": sess.max_frame_side,
            "playback_speed": sess.playback_speed,
            "frames_decoded": sess.frames_decoded,
            "frames_sampled": sess.frames_sampled,
            "frames_dropped": self.frame_bus.get_session_drops(sess.session_id),
            "timestamp_anomalies": sess.timestamp_anomalies,
            "reconnect_count": sess.reconnect_count,
            "actual_fps": stats["actual_fps"],
            "latency_p50_ms": stats.get("latency_p50_ms"),
            "latency_p95_ms": stats.get("latency_p95_ms"),
            "last_frame_at": stats["last_captured_at"]
            or (sess.last_frame_at_utc.isoformat() if sess.last_frame_at_utc else None),
            "width": stats["width"] or sess.width,
            "height": stats["height"] or sess.height,
            "error_message": sess.last_error,
        }

    def get_session_owner(self, camera_id: int) -> tuple[str, int] | None:
        sess = self._sessions.get(camera_id)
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
    ) -> dict[str, Any]:
        async with self._lock_for(camera_id):
            if camera_id in self._sessions:
                raise StreamManagerError(
                    "ALREADY_PROCESSING",
                    "A processing session is already running for this camera.",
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
                playback_speed=playback_speed if source_mode == "RECORDED" else None,
                started_by=started_by,
                started_at_utc=started_at_utc,
            )

            if source_type == "MOBILE" and source_mode == "LIVE":
                if self.mobile_gateway is None:
                    raise StreamManagerError(
                        "MOBILE_GATEWAY_UNAVAILABLE",
                        "Mobile WebRTC gateway is unavailable.",
                        http_status=503,
                    )
                gw_info = self.mobile_gateway.get_session_info(camera_id)
                if gw_info is None or gw_info.get("state") not in {"connected", "reconnecting"}:
                    raise StreamManagerError(
                        "MOBILE_STREAM_OFFLINE",
                        "Cannot start processing: mobile camera is not actively streaming frames.",
                        http_status=409,
                    )

                async def _on_mobile_status(msg: dict[str, Any]) -> None:
                    await self._handle_session_control_msg(sess, msg)

                sampler = MobileSlotSampler(
                    camera_id=camera_id,
                    camera_code=camera_code,
                    session_id=session_id,
                    sample_fps=sample_fps,
                    max_frame_side=max_frame_side,
                    gateway=self.mobile_gateway,
                    frame_bus=self.frame_bus,
                    on_status=_on_mobile_status,
                )
                sess.mobile_sampler = sampler
                self._sessions[camera_id] = sess
                sampler.start()
                return self.get_camera_processing_summary(camera_id)

            # Child worker path (CCTV_LIVE, CCTV_RECORDED, MOBILE_RECORDED)
            q_maxsize = 2 if source_mode == "RECORDED" else 8
            msg_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=q_maxsize)
            parent_conn, child_conn = self._ctx.Pipe(duplex=True)
            proc = self._ctx.Process(
                target=self._worker_target,
                args=(child_conn,),
                name=f"publivex-ingest-{camera_id}",
                daemon=True,
            )
            proc.start()
            child_conn.close()

            start_payload: dict[str, Any] = {
                "cmd": "start",
                "camera_id": camera_id,
                "camera_code": camera_code,
                "source_type": source_type,
                "source_mode": source_mode,
                "session_id": session_id,
                "sample_fps": float(sample_fps),
                "max_frame_side": int(max_frame_side),
                "open_timeout_ms": self.config.rtsp_open_timeout_ms,
                "read_timeout_ms": self.config.rtsp_read_timeout_ms,
                "rtsp_transport": self.config.rtsp_transport,
                "live_reconnect_max_seconds": self.config.live_reconnect_max_seconds,
                "initial_credits": self.config.recorded_credits,
                "protocol": protocol,
                "url": url,
                "host": host,
                "port": port,
                "username": username,
                "password": password,
                "file_path": file_path,
                "playback_speed": 1.0 if playback_speed is None else float(playback_speed),
                "recording_started_at": recording_started_at,
                "recording_time_unknown": recording_time_unknown,
                "session_started_at": started_at_utc.isoformat(),
            }
            try:
                parent_conn.send(start_payload)
            except Exception as exc:
                try:
                    proc.terminate()
                    proc.join(timeout=1.0)
                except Exception:
                    pass
                parent_conn.close()
                raise StreamManagerError(
                    "WORKER_LAUNCH_FAILED",
                    f"Failed to send configuration to ingestion worker: {scrub_sensitive_text(str(exc), raw_url=url, username=username, password=password)}",
                    http_status=500,
                ) from exc

            sess.proc = proc
            sess.worker_pid = proc.pid
            sess.parent_conn = parent_conn
            sess.msg_queue = msg_queue
            loop = asyncio.get_running_loop()

            reader = threading.Thread(
                target=self._pipe_reader_loop,
                args=(sess, loop),
                name=f"ingest-reader-{camera_id}",
                daemon=True,
            )
            sess.reader_thread = reader
            self._sessions[camera_id] = sess
            sess.pump_task = asyncio.create_task(self._session_pump(sess))
            reader.start()
            return self.get_camera_processing_summary(camera_id)

    def _pipe_reader_loop(self, sess: _ActiveIngestSession, loop: asyncio.AbstractEventLoop) -> None:
        conn = sess.parent_conn
        q = sess.msg_queue
        if conn is None or q is None:
            return
        try:
            while not sess.stop_evt.is_set():
                try:
                    msg = conn.recv()
                except (EOFError, OSError):
                    break

                if sess.source_mode == "LIVE":
                    if loop.is_closed():
                        break
                    loop.call_soon_threadsafe(_enqueue_live_from_thread, q, msg)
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
                    if sess.source_mode == "LIVE":
                        loop.call_soon_threadsafe(_enqueue_live_from_thread, q, None)
                    else:
                        asyncio.run_coroutine_threadsafe(q.put(None), loop).result(timeout=1.0)
                except Exception:
                    pass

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
                        break
                    ev = msg.get("event")
                    if ev == "frame":
                        arr = np.frombuffer(msg["bgr_bytes"], dtype=np.uint8).reshape(msg["shape"]).copy()
                        captured_at = datetime.fromisoformat(msg["captured_at_iso"]).astimezone(timezone.utc)
                        read_at_raw = msg.get("read_at_iso")
                        read_at_dt = (
                            datetime.fromisoformat(read_at_raw).astimezone(timezone.utc)
                            if read_at_raw
                            else captured_at
                        )
                        received_at_dt = utc_now()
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
                        )
                        sess.frames_decoded = int(msg.get("frames_decoded") or sess.frames_decoded)
                        sess.frames_sampled = int(msg.get("frames_sampled") or pkt.seq)
                        sess.timestamp_anomalies = int(msg.get("timestamp_anomalies") or sess.timestamp_anomalies)
                        sess.last_frame_at_utc = captured_at
                        sess.width = pkt.width
                        sess.height = pkt.height

                        await self.frame_bus.publish(pkt)

                        if sess.source_mode == "RECORDED" and not sess.stop_evt.is_set():
                            self._send_child_cmd(sess, {"cmd": "credit", "n": 1})

                        now_mono = self._clock()
                        if (now_mono - sess.last_stats_emit_mono) >= 1.5:
                            sess.last_stats_emit_mono = now_mono
                            await self._emit(self._build_event(sess, event="stats", status=sess.state))
                    else:
                        await self._handle_session_control_msg(sess, msg)
                        if ev in {"completed", "stopped", "error"}:
                            break
                finally:
                    q.task_done()
        except asyncio.CancelledError:
            raise
        finally:
            await self._cleanup_child_resources(sess)
            if not sess.terminal_sent and not sess.stop_evt.is_set():
                # Unexpected pipe EOF (e.g., child crashed/killed)
                exitcode = sess.proc.exitcode if sess.proc is not None else None
                sess.state = "error"
                sess.last_error = (
                    f"Ingestion worker process exited unexpectedly (code={exitcode})."
                    if exitcode is not None and exitcode != 0
                    else "Ingestion worker ended unexpectedly."
                )
                sess.terminal_sent = True
                await self.frame_bus.notify_session_ended(
                    sess.session_id, sess.camera_id, "worker_crashed", clear_queued=True
                )
                self._sessions.pop(sess.camera_id, None)
                await self._emit(
                    self._build_event(
                        sess,
                        event="error",
                        status="error",
                        reason="worker_crashed",
                        error_message=sess.last_error,
                    )
                )

    async def _handle_session_control_msg(self, sess: _ActiveIngestSession, msg: dict[str, Any]) -> None:
        ev = msg.get("event")
        if msg.get("reconnect_count") is not None:
            sess.reconnect_count = max(sess.reconnect_count, int(msg["reconnect_count"]))
        cam_status = msg.get("camera_status")

        if ev == "status":
            next_state = str(msg.get("status") or sess.state)
            sess.state = next_state
            if next_state == "running":
                sess.last_error = None
            elif next_state == "reconnecting":
                sess.last_error = msg.get("message")
            await self._emit(
                self._build_event(
                    sess,
                    event="status",
                    status=next_state,
                    camera_status=cam_status,
                    reason=msg.get("message"),
                    error_message=sess.last_error,
                )
            )
            return

        if ev == "completed":
            sess.frames_decoded = int(msg.get("frames_decoded") or sess.frames_decoded)
            sess.frames_sampled = int(msg.get("frames_sampled") or sess.frames_sampled)
            sess.timestamp_anomalies = int(msg.get("timestamp_anomalies") or sess.timestamp_anomalies)
            await self.frame_bus.drain_session(sess.session_id, timeout=10.0)
            drops = self.frame_bus.get_session_drops(sess.session_id)
            sess.state = "completed"
            sess.terminal_sent = True
            await self.frame_bus.notify_session_ended(
                sess.session_id, sess.camera_id, "eof", clear_queued=False
            )
            self._sessions.pop(sess.camera_id, None)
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

        if ev == "stopped":
            sess.frames_decoded = int(msg.get("frames_decoded") or sess.frames_decoded)
            sess.frames_sampled = int(msg.get("frames_sampled") or sess.frames_sampled)
            sess.timestamp_anomalies = int(msg.get("timestamp_anomalies") or sess.timestamp_anomalies)
            drops = self.frame_bus.get_session_drops(sess.session_id)
            reason = sess.stop_reason or str(msg.get("reason") or "user_stopped")
            sess.state = "stopped"
            sess.terminal_sent = True
            await self.frame_bus.notify_session_ended(
                sess.session_id, sess.camera_id, reason, clear_queued=True
            )
            self._sessions.pop(sess.camera_id, None)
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

        if ev == "error":
            drops = self.frame_bus.get_session_drops(sess.session_id)
            sess.state = "error"
            sess.last_error = str(msg.get("message") or "Ingestion error")
            sess.terminal_sent = True
            await self.frame_bus.notify_session_ended(
                sess.session_id, sess.camera_id, "error", clear_queued=True
            )
            self._sessions.pop(sess.camera_id, None)
            await self._emit(
                self._build_event(
                    sess,
                    event="error",
                    status="error",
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
        sess.proc = None
        sess.parent_conn = None

        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if sess.reader_thread is not None:
            await asyncio.to_thread(sess.reader_thread.join, 1.5)
            sess.reader_thread = None
        if proc is not None:
            await asyncio.to_thread(self._reap_process, proc, self.config.child_stop_timeout_seconds)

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

    async def stop_session(
        self,
        camera_id: int,
        *,
        reason: str = "user_stopped",
    ) -> dict[str, Any] | None:
        async with self._lock_for(camera_id):
            sess = self._sessions.get(camera_id)
            if sess is None:
                return None

            sess.state = "stopping"
            sess.stop_reason = reason

            if sess.mobile_sampler is not None:
                await sess.mobile_sampler.stop(reason=reason)
                self._sessions.pop(camera_id, None)
                return {
                    "session_id": sess.session_id,
                    "frames_decoded": sess.frames_decoded,
                    "frames_sampled": sess.frames_sampled,
                    "frames_dropped": 0,
                    "timestamp_anomalies": 0,
                }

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

            proc = sess.proc
            if proc is not None:
                await asyncio.to_thread(self._reap_process, proc, self.config.child_stop_timeout_seconds)
                sess.proc = None

            if sess.pump_task is not None:
                sess.pump_task.cancel()
                try:
                    await sess.pump_task
                except asyncio.CancelledError:
                    pass
                sess.pump_task = None

            await self._cleanup_child_resources(sess)
            self._sessions.pop(camera_id, None)

            if not sess.terminal_sent:
                drops = self.frame_bus.get_session_drops(sess.session_id)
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
                        frames_dropped_override=drops,
                    )
                )

            return {
                "session_id": sess.session_id,
                "frames_decoded": sess.frames_decoded,
                "frames_sampled": sess.frames_sampled,
                "frames_dropped": self.frame_bus.get_session_drops(sess.session_id),
                "timestamp_anomalies": sess.timestamp_anomalies,
                "reconnect_count": sess.reconnect_count,
            }

    async def stop_all(self, *, reason: str = "server_shutdown") -> None:
        for cam_id in list(self._sessions.keys()):
            await self.stop_session(cam_id, reason=reason)
        await self.frame_bus.stop()

    def health_snapshot(self) -> dict[str, Any]:
        active = list(self._sessions.values())
        return {
            "active_sessions": len(active),
            "max_concurrent_processing": self.config.max_concurrent,
            "running_sessions": sum(1 for s in active if s.state == "running"),
            "starting_sessions": sum(1 for s in active if s.state == "starting"),
            "reconnecting_sessions": sum(1 for s in active if s.state == "reconnecting"),
            "frame_bus": self.frame_bus.health_snapshot(),
        }
