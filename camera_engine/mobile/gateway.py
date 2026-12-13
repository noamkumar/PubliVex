from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import inspect
import logging
import re
import threading
import time
from typing import Any, Awaitable, Callable
from uuid import uuid4

from camera_engine.daemon_executor import sleep_with_stop_event, stop_cooperative_worker
from camera_engine.mobile.frame_slot import LatestFrameSlot
from camera_engine.mobile.sdp_validation import (
    SdpValidationError,
    count_ice_candidate_families,
    count_ice_candidates,
    validate_sdp_offer,
)
from camera_engine.mobile.stats import SlidingWindowStats

logger = logging.getLogger(__name__)


def sanitize_webrtc_error(exc: BaseException) -> str:
    """Return a concise single-line error description free of host filesystem paths."""
    raw = str(exc) if str(exc) else type(exc).__name__
    first_line = raw.splitlines()[0].strip() if raw.splitlines() else type(exc).__name__
    first_line = re.sub(r"[A-Za-z]:\\[^\s'\"<>]+", "<path>", first_line)
    first_line = re.sub(r"/[^\s'\"<>]+", "<path>", first_line)
    return f"{type(exc).__name__}: {first_line}"[:200]


def check_webrtc_available() -> tuple[bool, str | None]:
    """Lazily verify whether av and aiortc can be imported without crashing app startup."""
    try:
        import av  # noqa: F401
        import aiortc  # noqa: F401
        from aiortc import (  # noqa: F401
            RTCConfiguration,
            RTCIceServer,
            RTCPeerConnection,
            RTCSessionDescription,
            VideoStreamTrack,
        )
        from aiortc.contrib.media import MediaRelay  # noqa: F401
        from aiortc.mediastreams import MediaStreamError  # noqa: F401

        _ = av, aiortc
        return True, None
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        return False, sanitize_webrtc_error(exc)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


class GatewayError(Exception):
    """Domain error raised by MobileStreamManager for signaling/capacity/state failures."""

    def __init__(self, code: str, message: str, http_status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


@dataclass(frozen=True, slots=True)
class MobileGatewayConfig:
    max_width: int = 1280
    max_height: int = 720
    max_fps: int = 30
    hd_max_width: int = 1920
    hd_max_height: int = 1080
    hd_max_bitrate_bps: int = 4_000_000
    ice_stun_urls: tuple[str, ...] = ()
    frame_stall_seconds: float = 5.0
    connect_timeout_seconds: float = 20.0
    reconnect_grace_seconds: float = 30.0
    max_viewer_connections: int = 8
    max_sdp_bytes: int = 65536
    stats_window_seconds: float = 5.0
    ice_gather_timeout_seconds: float = 1.5


@dataclass(frozen=True, slots=True)
class StreamEvent:
    event_type: str  # session_started | state_changed | session_ended | viewer_changed | resumed
    camera_id: int
    session_id: str
    user_id: int
    username: str
    state: str
    previous_state: str | None
    reason: str | None
    summary: dict[str, Any]
    final_camera_status: str | None = None


_RELAY_TRACK_CLS: type[Any] | None = None


def create_relay_source_track() -> Any:
    """Lazily construct a LatestFrameRelaySourceTrack inheriting from aiortc.VideoStreamTrack."""
    global _RELAY_TRACK_CLS
    if _RELAY_TRACK_CLS is None:
        from aiortc import VideoStreamTrack
        from aiortc.mediastreams import MediaStreamError

        class _LatestFrameRelaySourceTrack(VideoStreamTrack):
            kind = "video"

            def __init__(self) -> None:
                super().__init__()
                self._frame: Any = None
                self._latest_seq: int = 0
                self._emitted_seq: int = 0
                self._closed: bool = False
                self._event: asyncio.Event = asyncio.Event()

            def push(self, frame: Any, sequence: int) -> None:
                if self._closed:
                    return
                self._frame = frame
                self._latest_seq = sequence
                self._event.set()

            def stop(self) -> None:
                if not self._closed:
                    self._closed = True
                    self._frame = None
                    self._event.set()
                try:
                    super().stop()
                except Exception:
                    pass

            async def recv(self) -> Any:
                while not self._closed:
                    if self._frame is not None and self._latest_seq > self._emitted_seq:
                        self._emitted_seq = self._latest_seq
                        return self._frame
                    self._event.clear()
                    if not self._closed and self._frame is not None and self._latest_seq > self._emitted_seq:
                        continue
                    await self._event.wait()
                raise MediaStreamError("Relay source track stopped")

        _RELAY_TRACK_CLS = _LatestFrameRelaySourceTrack
    return _RELAY_TRACK_CLS()


def _create_media_relay() -> Any:
    from aiortc.contrib.media import MediaRelay

    return MediaRelay()


def _make_rtc_session_description(sdp: str, sdp_type: str) -> Any:
    from aiortc import RTCSessionDescription

    return RTCSessionDescription(sdp=sdp, type=sdp_type)


@dataclass(slots=True)
class _ViewerHandle:
    viewer_id: str
    user_id: int
    pc: Any
    track: Any
    created_at_utc: datetime


@dataclass(slots=True)
class _ActiveStreamSession:
    session_id: str
    camera_id: int
    user_id: int
    username: str
    facing_mode: str | None
    user_agent: str | None
    state: str  # connecting | connected | reconnecting | ended
    started_at_utc: datetime
    connect_started_mono: float
    stats: SlidingWindowStats
    frame_slot: LatestFrameSlot
    relay: Any
    relay_source: Any
    connected_at_utc: datetime | None = None
    reconnecting_since_mono: float | None = None
    reconnect_count: int = 0
    generation: int = 1
    publisher_pc: Any = None
    consumer_task: asyncio.Task[Any] | None = None
    viewers: dict[str, _ViewerHandle] = field(default_factory=dict)
    ended_at_utc: datetime | None = None
    end_reason: str | None = None
    last_forwarded_pts: int | None = None


def default_pc_factory(ice_servers: list[dict[str, Any]]) -> Any:
    from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection

    rtc_servers = [RTCIceServer(urls=item["urls"]) for item in ice_servers if item.get("urls")]
    return RTCPeerConnection(configuration=RTCConfiguration(iceServers=rtc_servers))


class MobileStreamManager:
    """In-memory WebRTC media gateway managing active mobile publishers and desktop viewers.

    Pure Python/asyncio module (no FastAPI or database dependencies). Must run in
    a single server worker process because active peer connections live in memory.
    """

    def __init__(
        self,
        config: MobileGatewayConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        utc_clock: Callable[[], datetime] = _utc_now,
        pc_factory: Callable[[list[dict[str, Any]]], Any] = default_pc_factory,
        on_event: Callable[[StreamEvent], Awaitable[None] | None] | None = None,
        on_stats_sample: Callable[[int, dict[str, Any]], Awaitable[None] | None] | None = None,
    ) -> None:
        self.config = config or MobileGatewayConfig()
        self._clock = clock
        self._utc_clock = utc_clock
        self._pc_factory = pc_factory
        self._on_event = on_event
        self._on_stats_sample = on_stats_sample

        self._sessions: dict[int, _ActiveStreamSession] = {}
        self._camera_locks: dict[int, asyncio.Lock] = {}
        self._watchdog_task: asyncio.Task[Any] | None = None
        self._running: bool = False
        self._stop_event = threading.Event()
        self._async_stop_event = asyncio.Event()

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    def _lock_for(self, camera_id: int) -> asyncio.Lock:
        lock = self._camera_locks.get(camera_id)
        if lock is None:
            lock = asyncio.Lock()
            self._camera_locks[camera_id] = lock
        return lock

    def ice_servers_config(self) -> list[dict[str, Any]]:
        if not self.config.ice_stun_urls:
            return []
        return [{"urls": list(self.config.ice_stun_urls)}]

    async def start(self) -> None:
        if self._running and self._watchdog_task is not None and not self._watchdog_task.done():
            return
        self._running = True
        self._stop_event.clear()
        self._async_stop_event.clear()
        interval = min(
            1.0,
            max(0.2, self.config.frame_stall_seconds / 4.0),
            max(0.2, self.config.connect_timeout_seconds / 4.0),
        )
        self._watchdog_task = asyncio.create_task(self._watchdog_loop(interval), name="mobile-gateway-watchdog")

    async def stop(self, *, reason: str = "server_shutdown") -> None:
        self._running = False
        await stop_cooperative_worker(
            stop_event=self._stop_event,
            async_stop_event=self._async_stop_event,
            task=self._watchdog_task,
            executor=None,
            grace_seconds=0.5,
            cancel_timeout=0.4,
        )
        self._watchdog_task = None
        try:
            await asyncio.wait_for(self.close_all(reason=reason), timeout=1.0)
        except asyncio.TimeoutError:
            logger.warning("MobileStreamManager.close_all timed out after 1.0s during shutdown.")

    async def _watchdog_loop(self, interval: float) -> None:
        try:
            while self._running and not self._stop_event.is_set():
                if await sleep_with_stop_event(self._async_stop_event, self._stop_event, interval):
                    break
                if self._stop_event.is_set():
                    break
                try:
                    await self.tick()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Mobile stream watchdog iteration failed")
        except asyncio.CancelledError:
            raise

    async def _emit_event(self, event: StreamEvent) -> None:
        if self._on_event is None:
            return
        try:
            result = self._on_event(event)
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.exception("Error inside MobileStreamManager event callback")

    async def _emit_stats_sample(self, camera_id: int, summary: dict[str, Any]) -> None:
        if self._on_stats_sample is None:
            return
        try:
            result = self._on_stats_sample(camera_id, summary)
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.exception("Error inside MobileStreamManager stats callback")

    async def accept_publisher_offer(
        self,
        *,
        camera_id: int,
        user_id: int,
        username: str,
        sdp: str,
        sdp_type: str,
        facing_mode: str | None = None,
        session_id: str | None = None,
        user_agent: str | None = None,
    ) -> dict[str, Any]:
        """Validate a phone's WebRTC offer, enforce single-publisher rule, and return SDP answer."""
        webrtc_ok, webrtc_err = check_webrtc_available()
        if not webrtc_ok:
            raise GatewayError(
                "WEBRTC_UNAVAILABLE",
                f"Mobile WebRTC streaming is unavailable on this server ({webrtc_err}).",
                http_status=503,
            )
        try:
            sdp_info = validate_sdp_offer(
                sdp,
                sdp_type,
                role="publisher",
                max_sdp_bytes=self.config.max_sdp_bytes,
            )
        except SdpValidationError as exc:
            raise GatewayError(exc.code, exc.message, http_status=exc.http_status) from exc

        ice_servers = self.ice_servers_config()

        async with self._lock_for(camera_id):
            existing = self._sessions.get(camera_id)
            resumed = False

            if existing is not None and existing.state != "ended":
                if existing.user_id != user_id:
                    raise GatewayError(
                        "CAMERA_IN_USE",
                        "Camera is already in use by another operator.",
                        http_status=409,
                    )
                if existing.state in {"connecting", "connected"}:
                    raise GatewayError(
                        "CAMERA_IN_USE",
                        "Your account already has an active stream on this camera.",
                        http_status=409,
                    )
                if existing.state == "reconnecting":
                    if session_id is not None and session_id != existing.session_id:
                        raise GatewayError(
                            "CAMERA_IN_USE",
                            "Another session is currently reconnecting on this camera.",
                            http_status=409,
                        )
                    resumed = True

            now_mono = self._clock()
            now_utc = self._utc_clock()

            if resumed and existing is not None:
                session = existing
                previous_state = session.state
                session.generation += 1
                session.reconnect_count += 1
                session.facing_mode = facing_mode or session.facing_mode
                session.user_agent = user_agent or session.user_agent
                session.state = "connecting"
                session.connect_started_mono = now_mono
                session.reconnecting_since_mono = None
                await self._dispose_publisher_transport(session)
            else:
                if existing is not None:
                    self._sessions.pop(camera_id, None)
                session = _ActiveStreamSession(
                    session_id=str(uuid4()),
                    camera_id=camera_id,
                    user_id=user_id,
                    username=username,
                    facing_mode=facing_mode,
                    user_agent=user_agent,
                    state="connecting",
                    started_at_utc=now_utc,
                    connect_started_mono=now_mono,
                    stats=SlidingWindowStats(
                        window_seconds=self.config.stats_window_seconds,
                        clock=self._clock,
                    ),
                    frame_slot=LatestFrameSlot(),
                    relay=_create_media_relay(),
                    relay_source=create_relay_source_track(),
                )
                previous_state = "idle"
                self._sessions[camera_id] = session

            pc = self._pc_factory(ice_servers)
            session.publisher_pc = pc
            gen = session.generation
            self._wire_publisher_callbacks(session, pc, gen)

            try:
                await pc.setRemoteDescription(_make_rtc_session_description(sdp=sdp, sdp_type="offer"))
                answer = await pc.createAnswer()
                await pc.setLocalDescription(answer)
                await self._gather_ice_complete(pc, self.config.ice_gather_timeout_seconds)
            except Exception as exc:
                await self._rollback_failed_offer(session, pc, resumed=resumed, previous_state=previous_state)
                if isinstance(exc, GatewayError):
                    raise
                raise GatewayError(
                    "INVALID_SDP",
                    "Failed to negotiate WebRTC publisher peer connection.",
                    http_status=400,
                ) from exc

            local_desc = pc.localDescription
            answer_sdp = local_desc.sdp
            local_candidates = count_ice_candidates(answer_sdp)
            local_families = count_ice_candidate_families(answer_sdp)
            remote_families = count_ice_candidate_families(sdp)
            logger.debug(
                "Publisher negotiated camera_id=%s session_id=%s resumed=%s remote_ice=%s remote_fam=%s local_ice=%s local_fam=%s",
                camera_id,
                session.session_id,
                resumed,
                sdp_info.ice_candidate_counts,
                remote_families,
                local_candidates,
                local_families,
            )

            await self._emit_event(
                StreamEvent(
                    event_type="resumed" if resumed else "session_started",
                    camera_id=camera_id,
                    session_id=session.session_id,
                    user_id=session.user_id,
                    username=session.username,
                    state=session.state,
                    previous_state=previous_state,
                    reason="operator_resume" if resumed else None,
                    summary=self._serialize_session(session, now_mono),
                    final_camera_status="connecting",
                )
            )

            return {
                "session_id": session.session_id,
                "camera_id": camera_id,
                "sdp": answer_sdp,
                "type": local_desc.type,
                "ice_servers": ice_servers,
                "resumed": resumed,
                "reconnect_count": session.reconnect_count,
            }

    async def _rollback_failed_offer(
        self,
        session: _ActiveStreamSession,
        pc: Any,
        *,
        resumed: bool,
        previous_state: str,
    ) -> None:
        if session.publisher_pc is pc:
            session.publisher_pc = None
        await self._safe_close_pc(pc)
        if resumed:
            session.state = previous_state
            session.reconnecting_since_mono = self._clock()
        else:
            session.relay_source.stop()
            session.frame_slot.clear()
            session.state = "ended"
            if self._sessions.get(session.camera_id) is session:
                self._sessions.pop(session.camera_id, None)

    def _wire_publisher_callbacks(
        self,
        session: _ActiveStreamSession,
        pc: Any,
        generation: int,
    ) -> None:
        if not hasattr(pc, "on"):
            return

        def _on_track(track: Any) -> None:
            if session.generation != generation or session.state == "ended":
                try:
                    track.stop()
                except Exception:
                    pass
                return
            if getattr(track, "kind", "video") != "video":
                try:
                    track.stop()
                except Exception:
                    pass
                return
            if session.consumer_task is not None:
                session.consumer_task.cancel()
            session.consumer_task = asyncio.create_task(
                self._consume_publisher_track(session, track, generation)
            )

        def _on_ice_state() -> None:
            if session.generation != generation or session.state == "ended":
                return
            ice_state = getattr(pc, "iceConnectionState", "")
            conn_state = getattr(pc, "connectionState", "")
            logger.debug(
                "Publisher ICE change camera_id=%s session_id=%s ice=%s conn=%s",
                session.camera_id,
                session.session_id,
                ice_state,
                conn_state,
            )
            if ice_state in {"failed", "closed", "disconnected"} or conn_state in {"failed", "closed", "disconnected"}:
                asyncio.create_task(
                    self._handle_transport_drop(
                        session.camera_id,
                        generation=generation,
                        ice_state=ice_state,
                        conn_state=conn_state,
                    )
                )

        pc.on("track", _on_track)
        pc.on("iceconnectionstatechange", _on_ice_state)
        pc.on("connectionstatechange", _on_ice_state)

    async def _handle_transport_drop(
        self,
        camera_id: int,
        *,
        generation: int,
        ice_state: str,
        conn_state: str,
    ) -> None:
        async with self._lock_for(camera_id):
            session = self._sessions.get(camera_id)
            if session is None or session.generation != generation or session.state == "ended":
                return

            if session.state == "connecting" and (ice_state == "failed" or conn_state == "failed"):
                logger.warning(
                    "Mobile WebRTC ICE connection failed before media flowed camera_id=%s session_id=%s ice=%s conn=%s; verify LAN reachability, host firewall, or IPv6/NAT routing",
                    camera_id,
                    session.session_id,
                    ice_state,
                    conn_state,
                )
                await self._end_session_locked(session, reason="ice_failed", final_camera_status="offline")
                return

            if session.state in {"connecting", "connected"} and (
                ice_state in {"failed", "closed", "disconnected"}
                or conn_state in {"failed", "closed", "disconnected"}
            ):
                if session.state == "connected" or conn_state in {"failed", "closed"} or ice_state in {"failed", "closed"}:
                    previous = session.state
                    session.state = "reconnecting"
                    session.reconnecting_since_mono = self._clock()
                    await self._emit_event(
                        StreamEvent(
                            event_type="state_changed",
                            camera_id=camera_id,
                            session_id=session.session_id,
                            user_id=session.user_id,
                            username=session.username,
                            state="reconnecting",
                            previous_state=previous,
                            reason=f"transport_{conn_state or ice_state}",
                            summary=self._serialize_session(session),
                            final_camera_status="reconnecting",
                        )
                    )

    async def _consume_publisher_track(
        self,
        session: _ActiveStreamSession,
        track: Any,
        generation: int,
    ) -> None:
        from aiortc.mediastreams import MediaStreamError

        try:
            while session.state != "ended" and session.generation == generation:
                frame = await track.recv()
                if session.state == "ended" or session.generation != generation:
                    break
                await self._process_incoming_frame(session, frame, generation)
        except asyncio.CancelledError:
            raise
        except MediaStreamError:
            await self._on_track_ended(session.camera_id, generation=generation)
        except Exception:
            logger.exception(
                "Publisher frame loop stopped unexpectedly camera_id=%s session_id=%s",
                session.camera_id,
                session.session_id,
            )
            await self._on_track_ended(session.camera_id, generation=generation)

    async def _process_incoming_frame(
        self,
        session: _ActiveStreamSession,
        frame: Any,
        generation: int,
    ) -> None:
        if session.generation != generation or session.state == "ended":
            return

        now_mono = self._clock()
        now_utc = self._utc_clock()

        # Keep forwarded PTS monotonic if publisher resumed with a fresh peer connection
        raw_pts = getattr(frame, "pts", None)
        if raw_pts is not None:
            if session.last_forwarded_pts is not None and raw_pts <= session.last_forwarded_pts:
                try:
                    frame.pts = session.last_forwarded_pts + 3000
                except Exception:
                    pass
            session.last_forwarded_pts = getattr(frame, "pts", raw_pts)

        snapshot = session.frame_slot.put(
            frame,
            captured_at_utc=now_utc,
            captured_monotonic=now_mono,
        )
        session.stats.record_frame(
            width=snapshot.width,
            height=snapshot.height,
            captured_monotonic=now_mono,
            captured_at_utc=now_utc,
        )
        session.relay_source.push(frame, snapshot.sequence)

        if session.state in {"connecting", "reconnecting"}:
            async with self._lock_for(session.camera_id):
                if (
                    self._sessions.get(session.camera_id) is session
                    and session.generation == generation
                    and session.state in {"connecting", "reconnecting"}
                ):
                    previous = session.state
                    session.state = "connected"
                    session.reconnecting_since_mono = None
                    if session.connected_at_utc is None:
                        session.connected_at_utc = now_utc
                    await self._emit_event(
                        StreamEvent(
                            event_type="state_changed",
                            camera_id=session.camera_id,
                            session_id=session.session_id,
                            user_id=session.user_id,
                            username=session.username,
                            state="connected",
                            previous_state=previous,
                            reason="frames_arriving",
                            summary=self._serialize_session(session, now_mono),
                            final_camera_status="online",
                        )
                    )

    async def _on_track_ended(self, camera_id: int, *, generation: int) -> None:
        async with self._lock_for(camera_id):
            session = self._sessions.get(camera_id)
            if session is None or session.generation != generation or session.state == "ended":
                return
            if session.state != "reconnecting":
                previous = session.state
                session.state = "reconnecting"
                session.reconnecting_since_mono = self._clock()
                await self._dispose_publisher_transport(session, cancel_current_task=False)
                await self._emit_event(
                    StreamEvent(
                        event_type="state_changed",
                        camera_id=camera_id,
                        session_id=session.session_id,
                        user_id=session.user_id,
                        username=session.username,
                        state="reconnecting",
                        previous_state=previous,
                        reason="track_ended",
                        summary=self._serialize_session(session),
                        final_camera_status="reconnecting",
                    )
                )

    async def ingest_frame(self, camera_id: int, frame: Any) -> bool:
        """Direct frame ingestion hook for deterministic unit tests and fakes."""
        session = self._sessions.get(camera_id)
        if session is None or session.state == "ended":
            return False
        await self._process_incoming_frame(session, frame, session.generation)
        return True

    async def accept_viewer_offer(
        self,
        *,
        camera_id: int,
        viewer_user_id: int,
        sdp: str,
        sdp_type: str,
    ) -> dict[str, Any]:
        """Validate a desktop viewer's recvonly SDP offer and attach an unbuffered relay track."""
        webrtc_ok, webrtc_err = check_webrtc_available()
        if not webrtc_ok:
            raise GatewayError(
                "WEBRTC_UNAVAILABLE",
                f"Mobile WebRTC streaming is unavailable on this server ({webrtc_err}).",
                http_status=503,
            )
        try:
            sdp_info = validate_sdp_offer(
                sdp,
                sdp_type,
                role="viewer",
                max_sdp_bytes=self.config.max_sdp_bytes,
            )
        except SdpValidationError as exc:
            raise GatewayError(exc.code, exc.message, http_status=exc.http_status) from exc

        ice_servers = self.ice_servers_config()

        async with self._lock_for(camera_id):
            session = self._sessions.get(camera_id)
            if session is None or session.state != "connected":
                raise GatewayError(
                    "STREAM_NOT_ACTIVE",
                    "Camera does not currently have a live video stream.",
                    http_status=409,
                )

            if self.total_viewers() >= self.config.max_viewer_connections:
                raise GatewayError(
                    "TOO_MANY_VIEWERS",
                    f"Maximum concurrent viewer connections ({self.config.max_viewer_connections}) reached.",
                    http_status=429,
                )

            viewer_id = str(uuid4())
            viewer_track = session.relay.subscribe(session.relay_source, buffered=False)
            pc = self._pc_factory(ice_servers)
            pc.addTrack(viewer_track)

            handle = _ViewerHandle(
                viewer_id=viewer_id,
                user_id=viewer_user_id,
                pc=pc,
                track=viewer_track,
                created_at_utc=self._utc_clock(),
            )
            session.viewers[viewer_id] = handle
            self._wire_viewer_callbacks(camera_id, session.session_id, viewer_id, pc)

            try:
                await pc.setRemoteDescription(_make_rtc_session_description(sdp=sdp, sdp_type="offer"))
                answer = await pc.createAnswer()
                await pc.setLocalDescription(answer)
                await self._gather_ice_complete(pc, self.config.ice_gather_timeout_seconds)
            except Exception as exc:
                session.viewers.pop(viewer_id, None)
                try:
                    viewer_track.stop()
                except Exception:
                    pass
                await self._safe_close_pc(pc)
                raise GatewayError(
                    "INVALID_SDP",
                    "Failed to negotiate WebRTC viewer peer connection.",
                    http_status=400,
                ) from exc

            local_desc = pc.localDescription
            answer_sdp = local_desc.sdp
            logger.debug(
                "Viewer attached camera_id=%s viewer_id=%s remote_ice=%s",
                camera_id,
                viewer_id,
                sdp_info.ice_candidate_counts,
            )

            await self._emit_event(
                StreamEvent(
                    event_type="viewer_changed",
                    camera_id=camera_id,
                    session_id=session.session_id,
                    user_id=session.user_id,
                    username=session.username,
                    state=session.state,
                    previous_state=session.state,
                    reason="viewer_joined",
                    summary=self._serialize_session(session),
                    final_camera_status="online" if session.state == "connected" else None,
                )
            )

            return {
                "viewer_id": viewer_id,
                "camera_id": camera_id,
                "session_id": session.session_id,
                "sdp": answer_sdp,
                "type": local_desc.type,
                "ice_servers": ice_servers,
            }

    def _wire_viewer_callbacks(
        self,
        camera_id: int,
        session_id: str,
        viewer_id: str,
        pc: Any,
    ) -> None:
        if not hasattr(pc, "on"):
            return

        def _on_viewer_state() -> None:
            conn_state = getattr(pc, "connectionState", "")
            ice_state = getattr(pc, "iceConnectionState", "")
            if conn_state in {"failed", "closed"} or ice_state in {"failed", "closed"}:
                asyncio.create_task(self.stop_viewer(camera_id, viewer_id, expected_session_id=session_id))

        pc.on("connectionstatechange", _on_viewer_state)
        pc.on("iceconnectionstatechange", _on_viewer_state)

    async def stop_viewer(
        self,
        camera_id: int,
        viewer_id: str,
        *,
        expected_session_id: str | None = None,
    ) -> bool:
        async with self._lock_for(camera_id):
            session = self._sessions.get(camera_id)
            if session is None:
                return False
            if expected_session_id is not None and session.session_id != expected_session_id:
                return False
            handle = session.viewers.pop(viewer_id, None)
            if handle is None:
                return False
            try:
                handle.track.stop()
            except Exception:
                pass
            await self._safe_close_pc(handle.pc)
            if session.state != "ended":
                await self._emit_event(
                    StreamEvent(
                        event_type="viewer_changed",
                        camera_id=camera_id,
                        session_id=session.session_id,
                        user_id=session.user_id,
                        username=session.username,
                        state=session.state,
                        previous_state=session.state,
                        reason="viewer_left",
                        summary=self._serialize_session(session),
                        final_camera_status="online" if session.state == "connected" else None,
                    )
                )
            return True

    async def stop_publisher(
        self,
        camera_id: int,
        *,
        user_id: int,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Explicit operator stop request: ends active session if owned by user_id."""
        async with self._lock_for(camera_id):
            session = self._sessions.get(camera_id)
            if session is None or session.state == "ended":
                return {"stopped": False, "session_id": None}
            if session.user_id != user_id:
                raise GatewayError(
                    "FORBIDDEN",
                    "Only the active publisher can stop this mobile session.",
                    http_status=403,
                )
            if session_id is not None and session.session_id != session_id:
                return {"stopped": False, "session_id": None}
            ended_id = session.session_id
            await self._end_session_locked(session, reason="operator_stop", final_camera_status="offline")
            return {"stopped": True, "session_id": ended_id}

    async def end_session(
        self,
        camera_id: int,
        *,
        reason: str,
        final_camera_status: str = "offline",
        expected_session_id: str | None = None,
    ) -> str | None:
        """End any active stream session for camera_id, returning ended session_id or None."""
        async with self._lock_for(camera_id):
            session = self._sessions.get(camera_id)
            if session is None or session.state == "ended":
                return None
            if expected_session_id is not None and session.session_id != expected_session_id:
                return None
            ended_id = session.session_id
            await self._end_session_locked(
                session,
                reason=reason,
                final_camera_status=final_camera_status,
            )
            return ended_id

    async def _end_session_locked(
        self,
        session: _ActiveStreamSession,
        *,
        reason: str,
        final_camera_status: str,
    ) -> None:
        if session.state == "ended":
            return
        previous = session.state
        session.state = "ended"
        session.generation += 1
        session.ended_at_utc = self._utc_clock()
        session.end_reason = reason
        if self._sessions.get(session.camera_id) is session:
            self._sessions.pop(session.camera_id, None)

        await self._disconnect_viewers_locked(session)
        await self._dispose_publisher_transport(session)
        session.relay_source.stop()
        session.frame_slot.clear()

        summary = self._serialize_session(session)
        summary["state"] = "idle"

        await self._emit_event(
            StreamEvent(
                event_type="session_ended",
                camera_id=session.camera_id,
                session_id=session.session_id,
                user_id=session.user_id,
                username=session.username,
                state="ended",
                previous_state=previous,
                reason=reason,
                summary=summary,
                final_camera_status=final_camera_status,
            )
        )

    async def _disconnect_viewers_locked(self, session: _ActiveStreamSession) -> None:
        handles = list(session.viewers.values())
        session.viewers.clear()
        for handle in handles:
            try:
                handle.track.stop()
            except Exception:
                pass
            await self._safe_close_pc(handle.pc)

    async def _dispose_publisher_transport(
        self,
        session: _ActiveStreamSession,
        *,
        cancel_current_task: bool = True,
    ) -> None:
        task = session.consumer_task
        session.consumer_task = None
        if cancel_current_task and task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        pc = session.publisher_pc
        session.publisher_pc = None
        await self._safe_close_pc(pc)

    async def _safe_close_pc(self, pc: Any) -> None:
        if pc is None:
            return
        try:
            close_fn = getattr(pc, "close", None)
            if close_fn is not None:
                res = close_fn()
                if inspect.isawaitable(res):
                    await res
        except Exception:
            logger.debug("Ignored exception while closing PeerConnection", exc_info=True)

    async def _gather_ice_complete(self, pc: Any, timeout_seconds: float) -> None:
        if getattr(pc, "iceGatheringState", "complete") == "complete":
            return
        done = asyncio.Event()

        def _on_ice_gathering() -> None:
            if getattr(pc, "iceGatheringState", None) == "complete":
                done.set()

        if hasattr(pc, "on"):
            pc.on("icegatheringstatechange", _on_ice_gathering)
        if getattr(pc, "iceGatheringState", "complete") == "complete":
            return
        try:
            await asyncio.wait_for(done.wait(), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            logger.debug("ICE gathering wait reached %.1fs timeout; returning current SDP", timeout_seconds)

    async def tick(self, now: float | None = None) -> None:
        """Evaluate connect timeouts, frame stalls, reconnect grace periods, and viewer cleanup."""
        current = self._clock() if now is None else now
        camera_ids = list(self._sessions.keys())

        for camera_id in camera_ids:
            async with self._lock_for(camera_id):
                session = self._sessions.get(camera_id)
                if session is None or session.state == "ended":
                    continue

                # Prune any dead viewer connections
                dead_viewers = [
                    vid
                    for vid, handle in session.viewers.items()
                    if getattr(handle.pc, "connectionState", "") in {"failed", "closed"}
                    or getattr(handle.pc, "iceConnectionState", "") in {"failed", "closed"}
                ]
                for vid in dead_viewers:
                    handle = session.viewers.pop(vid, None)
                    if handle is not None:
                        try:
                            handle.track.stop()
                        except Exception:
                            pass
                        await self._safe_close_pc(handle.pc)
                if dead_viewers:
                    await self._emit_event(
                        StreamEvent(
                            event_type="viewer_changed",
                            camera_id=camera_id,
                            session_id=session.session_id,
                            user_id=session.user_id,
                            username=session.username,
                            state=session.state,
                            previous_state=session.state,
                            reason="viewer_disconnected",
                            summary=self._serialize_session(session, current),
                            final_camera_status="online" if session.state == "connected" else None,
                        )
                    )

                if session.state == "connecting":
                    if (current - session.connect_started_mono) >= self.config.connect_timeout_seconds:
                        await self._end_session_locked(
                            session,
                            reason="connect_timeout",
                            final_camera_status="offline",
                        )
                    continue

                if session.state == "connected":
                    last_frame = session.stats.last_frame_at_mono
                    if last_frame is not None and (current - last_frame) >= self.config.frame_stall_seconds:
                        session.state = "reconnecting"
                        session.reconnecting_since_mono = current
                        await self._emit_event(
                            StreamEvent(
                                event_type="state_changed",
                                camera_id=camera_id,
                                session_id=session.session_id,
                                user_id=session.user_id,
                                username=session.username,
                                state="reconnecting",
                                previous_state="connected",
                                reason="frame_stall",
                                summary=self._serialize_session(session, current),
                                final_camera_status="reconnecting",
                            )
                        )
                        continue
                    await self._emit_stats_sample(camera_id, self._serialize_session(session, current))
                    continue

                if session.state == "reconnecting":
                    since = session.reconnecting_since_mono
                    if since is not None and (current - since) >= self.config.reconnect_grace_seconds:
                        await self._end_session_locked(
                            session,
                            reason="reconnect_timeout",
                            final_camera_status="offline",
                        )

    async def close_all(self, *, reason: str = "server_shutdown") -> None:
        for camera_id in list(self._sessions.keys()):
            await self.end_session(camera_id, reason=reason, final_camera_status="offline")

    def total_viewers(self) -> int:
        return sum(len(s.viewers) for s in self._sessions.values() if s.state != "ended")

    def get_frame_slot(self, camera_id: int) -> LatestFrameSlot | None:
        session = self._sessions.get(camera_id)
        if session is None or session.state == "ended":
            return None
        return session.frame_slot

    def get_session_info(self, camera_id: int) -> dict[str, Any] | None:
        session = self._sessions.get(camera_id)
        if session is None or session.state == "ended":
            return None
        return self._serialize_session(session)

    def get_camera_summary(self, camera_id: int) -> dict[str, Any]:
        session = self._sessions.get(camera_id)
        if session is None or session.state == "ended":
            return {
                "state": "idle",
                "session_id": None,
                "operator_id": None,
                "operator_username": None,
                "started_at": None,
                "connected_at": None,
                "last_frame_at": None,
                "fps": 0.0,
                "frames_received": 0,
                "width": None,
                "height": None,
                "viewer_count": 0,
                "facing_mode": None,
                "reconnect_count": 0,
            }
        return self._serialize_session(session)

    def _serialize_session(self, session: _ActiveStreamSession, now: float | None = None) -> dict[str, Any]:
        fps = session.stats.fps(now) if session.state == "connected" else 0.0
        return {
            "state": session.state,
            "session_id": session.session_id,
            "operator_id": session.user_id,
            "operator_username": session.username,
            "started_at": _to_iso(session.started_at_utc),
            "connected_at": _to_iso(session.connected_at_utc),
            "last_frame_at": _to_iso(session.stats.last_frame_at_utc),
            "fps": fps,
            "frames_received": session.stats.frames_received,
            "width": session.stats.width,
            "height": session.stats.height,
            "viewer_count": len(session.viewers),
            "facing_mode": session.facing_mode,
            "reconnect_count": session.reconnect_count,
        }

    def health_snapshot(self) -> dict[str, Any]:
        active = [s for s in self._sessions.values() if s.state != "ended"]
        webrtc_ok, webrtc_err = check_webrtc_available()
        return {
            "aiortc_importable": webrtc_ok,
            "error": webrtc_err,
            "active_publishers": len(active),
            "connected_streams": sum(1 for s in active if s.state == "connected"),
            "connecting_streams": sum(1 for s in active if s.state == "connecting"),
            "reconnecting_streams": sum(1 for s in active if s.state == "reconnecting"),
            "total_viewers": sum(len(s.viewers) for s in active),
            "max_viewer_connections": self.config.max_viewer_connections,
        }
