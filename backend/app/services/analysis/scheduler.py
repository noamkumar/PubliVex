from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
import threading
import time
from typing import TYPE_CHECKING, Any, Awaitable, Callable

import numpy as np
from sqlalchemy.orm import Session, sessionmaker

from ai_engine.face_matching.similarity import IncompatibleEmbeddingError
from ai_engine.worker import FaceEngineClient, FaceEngineError
from app.config import Settings
from app.database.base import to_utc_iso, utc_now
from app.services.analysis.event_writer import (
    CandidateWriteTask,
    EventWriter,
    FrameSampleItem,
    FrameSamplesWriteTask,
)
from app.services.analysis.gallery_cache import GalleryCache
from app.services.analysis.matcher import (
    classify_probe_quality,
    crop_face_context_jpeg,
    match_probe_against_gallery,
)
from app.services.analysis.settings_store import (
    MatchingSettingsManager,
    resolve_match_profile_spec,
)
from app.services.analysis.tracker import TrackerConfig, WithinCameraTracker
from app.services.background_worker import OwnedDaemonExecutor, WorkerStoppedError, stop_cooperative_worker
from camera_engine.frame_bus import BackpressurePolicy, FrameBus, FrameConsumer
from camera_engine.frame_packet import FramePacket

if TYPE_CHECKING:
    from camera_engine.stream_manager import StreamManager

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _AnalysisSession:
    session_id: str
    camera_id: int
    camera_code: str
    source_mode: str
    mailbox: asyncio.Queue[FramePacket]
    session_mode: str = "batch"
    is_live_class: bool = False
    weight: int = 1
    current_weight: int = 0
    match_profile: str | None = None
    ocr_enabled: bool = False
    ocr_roi_norm: dict[str, Any] | None = None
    ocr_date_format: str = "auto"
    ocr_timezone: str = "UTC"
    ocr_verdict: str | None = None
    ocr_base_utc: datetime | None = None
    clock_offset_seconds: int = 0
    state: str = "starting"
    frames_enqueued: int = 0
    frames_analyzed: int = 0
    frames_gated: int = 0
    reid_cache_hits: int = 0
    frames_skipped_busy: int = 0
    last_gate_gray: np.ndarray | None = None
    last_gate_time_s: float | None = None
    faces_detected: int = 0
    faces_evaluated: int = 0
    faces_low_quality: int = 0
    faces_skipped_cap: int = 0
    no_match: int = 0
    candidates_created: int = 0
    engine_errors: int = 0
    gallery_size: int = 0
    gallery_excluded_incompatible: int = 0
    gallery_excluded_inactive: int = 0
    last_error: str | None = None
    inflight: int = 0
    stopping: bool = False
    idle_event: asyncio.Event = field(default_factory=asyncio.Event)
    engine_latencies_ms: deque[float] = field(default_factory=lambda: deque(maxlen=250))
    e2e_latencies_ms: deque[float] = field(default_factory=lambda: deque(maxlen=250))
    window_times: deque[float] = field(default_factory=deque)
    sampled_window_times: deque[float] = field(default_factory=lambda: deque(maxlen=4096))
    analyzed_sample_times: deque[float] = field(default_factory=lambda: deque(maxlen=4096))
    final_frames_sampled: int | None = None
    final_dropped_before: int | None = None
    final_sample_times: deque[float] | None = None
    final_tracker_stats: dict[str, int] | None = None
    final_tracks_with_events: int | None = None

    def __post_init__(self) -> None:
        self.idle_event.set()


def _quantile_pair(samples: deque[float]) -> tuple[float | None, float | None]:
    if not samples:
        return None, None
    vals = sorted(samples)
    n = len(vals)
    return round(vals[int(0.50 * (n - 1))], 2), round(vals[int(0.95 * (n - 1))], 2)


def _window_fps(times: deque[float], now: float, window_s: float = 5.0) -> float:
    cutoff = now - window_s
    while times and times[0] < cutoff:
        times.popleft()
    cnt = len(times)
    if cnt == 0:
        return 0.0
    if cnt == 1:
        return round(1.0 / max(1.0, window_s), 2)
    span = max(0.05, times[-1] - times[0])
    return round((cnt - 1) / span, 2)


def _idle_analysis_summary(*, coverage_warn: float = 0.5) -> dict[str, Any]:
    return {
        "enabled": False,
        "state": "off",
        "counters": {
            "frames_sampled": 0,
            "frames_analyzed": 0,
            "frames_gated": 0,
            "reid_cache_hits": 0,
            "frames_dropped_before_analysis": 0,
            "frames_skipped_busy": 0,
            "faces_detected": 0,
            "faces_evaluated": 0,
            "faces_low_quality": 0,
            "faces_skipped_cap": 0,
            "no_match": 0,
            "candidates_created": 0,
            "engine_errors": 0,
            "tracks_created": 0,
            "tracks_with_events": 0,
            "tracker_resets": 0,
        },
        "tracking": {
            "enabled": False,
            "tracks_created": 0,
            "tracks_with_events": 0,
            "tracker_resets": 0,
            "active_tracks": 0,
        },
        "coverage": {
            "analyzed": 0,
            "sampled": 0,
            "ratio": 0.0,
            "rolling_60s_analyzed": 0,
            "rolling_60s_sampled": 0,
            "rolling_60s_ratio": 0.0,
            "warn_threshold": round(float(coverage_warn), 4),
            "low_coverage_warning": False,
        },
        "latencies": {
            "engine_p50_ms": None,
            "engine_p95_ms": None,
            "end_to_end_p50_ms": None,
            "end_to_end_p95_ms": None,
        },
        "analysis_fps": 0.0,
        "gallery_size": 0,
        "gallery_excluded_incompatible": 0,
        "gallery_excluded_inactive": 0,
        "last_error": None,
    }


class FaceMatchConsumer(FrameConsumer):
    """FrameBus consumer forwarding sampled frames cleanly into per-source mailboxes."""

    name: str = "face_match"
    policy: BackpressurePolicy = "block"
    queue_maxsize: int = 4

    def __init__(self, scheduler: "AnalysisScheduler") -> None:
        self._scheduler = scheduler

    async def on_frame(self, packet: FramePacket) -> None:
        await self._scheduler.enqueue_packet(packet)

    async def on_session_ended(self, session_id: str, camera_id: int, reason: str) -> None:
        _ = reason
        await self._scheduler.on_session_ended(session_id, camera_id, reason)


class AnalysisScheduler:
    """Round-robin scheduler serving per-source face analysis mailboxes without starvation."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        face_engine: FaceEngineClient,
        gallery_cache: GalleryCache,
        settings_manager: MatchingSettingsManager,
        event_writer: EventWriter,
        frame_bus: FrameBus | None = None,
        stream_manager: StreamManager | None = None,
        tracker: WithinCameraTracker | None = None,
        on_analysis_result: Callable[[int, dict[str, Any]], Awaitable[None] | None] | None = None,
        on_state_change: Callable[[int, dict[str, Any]], Awaitable[None] | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._face_engine = face_engine
        self._gallery_cache = gallery_cache
        self._settings_mgr = settings_manager
        self._writer = event_writer
        self._frame_bus = frame_bus
        self._stream_manager = stream_manager
        self._tracker = tracker or WithinCameraTracker(
            TrackerConfig(
                enabled=bool(settings.TRACKING_ENABLED),
                high_score=float(settings.TRACK_HIGH_SCORE),
                low_score=float(settings.TRACK_LOW_SCORE),
                match_iou=float(settings.TRACK_MATCH_IOU),
                lost_seconds=float(settings.TRACK_LOST_SECONDS),
                reset_gap_seconds=float(settings.TRACK_RESET_GAP_SECONDS),
                min_consecutive=int(settings.TRACK_MIN_CONSECUTIVE),
                max_active_per_camera=int(settings.TRACK_MAX_ACTIVE_PER_CAMERA),
                track_agg_max_frames=int(settings.TRACK_AGG_MAX_FRAMES),
            )
        )
        self._on_analysis_result = on_analysis_result
        self._on_state_change = on_state_change
        self._clock = clock

        self._sessions: dict[str, _AnalysisSession] = {}
        self._ended_summaries: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._camera_to_session: dict[int, str] = {}
        self._rr_order: list[str] = []
        self._rr_cursor: int = 0
        self._wake_event = asyncio.Event()
        self._stop_event = threading.Event()
        self._worker_tasks: list[asyncio.Task[Any]] = []
        self._executor: OwnedDaemonExecutor | None = None
        self._evicted_person_versions: dict[int, int] = {}
        self._started = False

    def evict_person(self, person_id: int) -> None:
        """Immediately evict cached tracking & dedup identity for a removed/erased person."""
        pid = int(person_id)
        try:
            ver = int(self._gallery_cache.current_invalidation_seq())
        except Exception:
            ver = 0
        self._evicted_person_versions[pid] = ver
        try:
            self._tracker.evict_person(pid)
        except Exception:
            pass
        try:
            self._writer.evict_person(pid)
        except Exception:
            pass

    def allow_person(self, person_id: int) -> None:
        """Clear prior eviction state after re-enrollment or reactivation."""
        pid = int(person_id)
        self._evicted_person_versions.pop(pid, None)
        try:
            self._writer.allow_person(pid)
        except Exception:
            pass

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    def _ensure_executor(self) -> OwnedDaemonExecutor:
        if self._executor is None or self._executor.is_shutdown:
            worker_count = max(1, int(self._settings.FACE_WORKERS))
            self._executor = OwnedDaemonExecutor(
                max_workers=worker_count,
                thread_name_prefix="publivex-analysis",
            )
        return self._executor

    def attach_pipeline(
        self,
        *,
        stream_manager: StreamManager | None = None,
        frame_bus: FrameBus | None = None,
    ) -> None:
        if stream_manager is not None:
            self._stream_manager = stream_manager
        if frame_bus is not None:
            self._frame_bus = frame_bus

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._stop_event.clear()
        self._ensure_executor()
        self._writer.start()
        worker_count = max(1, int(self._settings.FACE_WORKERS))
        self._worker_tasks = [asyncio.create_task(self._worker_loop(), name=f"publivex-analysis-{i}") for i in range(worker_count)]

    async def stop(self) -> None:
        self._started = False
        await stop_cooperative_worker(
            stop_event=self._stop_event,
            async_stop_event=self._wake_event,
            tasks=self._worker_tasks,
            executor=self._executor,
            grace_seconds=0.4,
            cancel_timeout=0.35,
        )
        self._worker_tasks.clear()
        self._executor = None
        await self._writer.stop()
        self._sessions.clear()
        self._camera_to_session.clear()
        self._rr_order.clear()

    def register_session(
        self,
        *,
        session_id: str,
        camera_id: int,
        camera_code: str,
        source_mode: str,
        initial_state: str = "starting",
        session_mode: str = "batch",
        match_profile: str | None = None,
        ocr_enabled: bool = False,
        ocr_roi_norm: dict[str, Any] | None = None,
        ocr_date_format: str = "auto",
        ocr_timezone: str = "UTC",
        ocr_verdict: str | None = None,
        ocr_base_utc: datetime | None = None,
        clock_offset_seconds: int = 0,
    ) -> None:
        if not self._started:
            self.start()
        eff_mode = "live_paced" if (source_mode == "LIVE" or str(session_mode).lower() == "live_paced") else "batch"
        is_live_cls = (source_mode == "LIVE" or eff_mode == "live_paced")
        cap = 1 if is_live_cls else max(1, int(self._settings.ANALYSIS_MAILBOX_RECORDED))
        g_metrics = self._gallery_cache.current_metrics()
        sess = _AnalysisSession(
            session_id=session_id,
            camera_id=camera_id,
            camera_code=camera_code,
            source_mode=source_mode,
            mailbox=asyncio.Queue(maxsize=cap),
            session_mode=eff_mode,
            is_live_class=is_live_cls,
            weight=3 if is_live_cls else 1,
            match_profile=match_profile,
            ocr_enabled=bool(ocr_enabled),
            ocr_roi_norm=ocr_roi_norm,
            ocr_date_format=str(ocr_date_format or "auto"),
            ocr_timezone=str(ocr_timezone or "UTC"),
            ocr_verdict=ocr_verdict,
            ocr_base_utc=ocr_base_utc,
            clock_offset_seconds=int(clock_offset_seconds or 0),
            state=initial_state,
            gallery_size=int(g_metrics["gallery_size"]),
            gallery_excluded_incompatible=int(g_metrics["gallery_excluded_incompatible"]),
            gallery_excluded_inactive=int(g_metrics["gallery_excluded_inactive"]),
        )
        self._sessions[session_id] = sess
        existing_cam_sid = self._camera_to_session.get(camera_id)
        existing_cam_sess = self._sessions.get(existing_cam_sid) if existing_cam_sid else None
        if existing_cam_sess is None or not existing_cam_sess.is_live_class or is_live_cls:
            self._camera_to_session[camera_id] = session_id
        self._rr_order.append(session_id)
        self._tracker.register_session(session_id=session_id, camera_id=camera_id)
        self._wake_event.set()

    def is_session_registered(self, session_id: str) -> bool:
        return session_id in self._sessions

    def active_analysis_session_count(self) -> int:
        return sum(1 for s in self._sessions.values() if not s.stopping)

    def scheduler_queue_depths(self) -> dict[str, Any]:
        return {
            "sessions": {
                s.camera_code: s.mailbox.qsize() for s in self._sessions.values()
            },
            "writer_queue_depth": self._writer.queue_depth(),
        }

    def _snapshot_external_counts(self, sess: _AnalysisSession) -> tuple[int, int, deque[float]]:
        if sess.final_frames_sampled is not None and sess.final_dropped_before is not None:
            return (
                sess.final_frames_sampled,
                sess.final_dropped_before,
                sess.final_sample_times if sess.final_sample_times is not None else sess.sampled_window_times,
            )

        ingest = (
            self._stream_manager.get_session_ingestion_counts(sess.session_id)
            if self._stream_manager is not None
            else None
        )
        bus_pub = (
            self._frame_bus.get_session_published(sess.session_id)
            if self._frame_bus is not None
            else 0
        )
        bus_drops = (
            self._frame_bus.get_consumer_session_drops("face_match", sess.session_id)
            if self._frame_bus is not None
            else 0
        )

        if ingest is not None and (int(ingest["frames_sampled"]) > 0 or int(ingest["pre_bus_drops"]) > 0):
            frames_sampled = max(int(ingest["frames_sampled"]), int(bus_pub), sess.frames_enqueued)
            dropped_before = int(ingest["pre_bus_drops"]) + int(bus_drops)
            sample_times = ingest["sample_times_mono"]
            return frames_sampled, dropped_before, sample_times

        if self._frame_bus is not None and (bus_pub > 0 or bus_drops > 0):
            frames_sampled = max(int(bus_pub), sess.frames_enqueued)
            sample_times = self._frame_bus.get_session_sample_times(sess.session_id)
            return frames_sampled, int(bus_drops), sample_times

        return sess.frames_enqueued, 0, sess.sampled_window_times

    def get_camera_analysis_summary(self, camera_id: int) -> dict[str, Any]:
        sid = self._camera_to_session.get(camera_id)
        if sid is None:
            return _idle_analysis_summary(coverage_warn=self._settings.COVERAGE_WARN)
        return self.get_session_analysis_summary(sid)

    def get_session_analysis_summary(self, session_id: str) -> dict[str, Any]:
        sess = self._sessions.get(session_id)
        if sess is None:
            ended = self._ended_summaries.get(session_id)
            if ended is not None:
                return ended
            return _idle_analysis_summary(coverage_warn=self._settings.COVERAGE_WARN)
        eng_p50, eng_p95 = _quantile_pair(sess.engine_latencies_ms)
        e2e_p50, e2e_p95 = _quantile_pair(sess.e2e_latencies_ms)
        frames_sampled, dropped_before, sample_times = self._snapshot_external_counts(sess)
        ratio = round(sess.frames_analyzed / frames_sampled, 4) if frames_sampled > 0 else 0.0
        now_mono = self._clock()
        if sample_times:
            now_mono = max(now_mono, float(sample_times[-1]))
        cutoff = now_mono - 60.0
        r60_smp = sum(1 for ts in sample_times if ts >= cutoff)
        r60_anl = sum(1 for ts in sess.analyzed_sample_times if ts >= cutoff)
        r60_ratio = round(r60_anl / r60_smp, 4) if r60_smp > 0 else 0.0
        warn_thr = round(float(self._settings.COVERAGE_WARN), 4)
        low_cov_warn = bool(
            r60_smp > 0
            and r60_ratio < warn_thr
            and (
                sess.state in {"running", "error"}
                or (sess.state == "starting" and sess.gallery_size > 0 and r60_smp >= 3)
            )
        )
        g_metrics = self._gallery_cache.current_metrics()
        tr_stats = (
            sess.final_tracker_stats
            if sess.final_tracker_stats is not None
            else self._tracker.get_session_stats(session_id)
        )
        tracks_with_events = (
            sess.final_tracks_with_events
            if sess.final_tracks_with_events is not None
            else self._writer.tracks_with_events_count(session_id)
        )
        return {
            "enabled": True,
            "session_id": sess.session_id,
            "session_mode": sess.session_mode,
            "state": sess.state,
            "counters": {
                "frames_sampled": frames_sampled,
                "frames_analyzed": sess.frames_analyzed,
                "frames_gated": sess.frames_gated,
                "reid_cache_hits": sess.reid_cache_hits,
                "frames_dropped_before_analysis": dropped_before,
                "frames_skipped_busy": sess.frames_skipped_busy,
                "faces_detected": sess.faces_detected,
                "faces_evaluated": sess.faces_evaluated,
                "faces_low_quality": sess.faces_low_quality,
                "faces_skipped_cap": sess.faces_skipped_cap,
                "no_match": sess.no_match,
                "candidates_created": sess.candidates_created,
                "engine_errors": sess.engine_errors,
                "tracks_created": int(tr_stats.get("tracks_created") or 0),
                "tracks_with_events": int(tracks_with_events),
                "tracker_resets": int(tr_stats.get("tracker_resets") or 0),
            },
            "tracking": {
                "enabled": bool(self._tracker.config.enabled),
                "tracks_created": int(tr_stats.get("tracks_created") or 0),
                "tracks_with_events": int(tracks_with_events),
                "tracker_resets": int(tr_stats.get("tracker_resets") or 0),
                "active_tracks": int(tr_stats.get("active_tracks") or 0),
            },
            "coverage": {
                "analyzed": sess.frames_analyzed,
                "sampled": frames_sampled,
                "ratio": ratio,
                "rolling_60s_analyzed": r60_anl,
                "rolling_60s_sampled": r60_smp,
                "rolling_60s_ratio": r60_ratio,
                "warn_threshold": warn_thr,
                "low_coverage_warning": low_cov_warn,
            },
            "latencies": {
                "engine_p50_ms": eng_p50,
                "engine_p95_ms": eng_p95,
                "end_to_end_p50_ms": e2e_p50,
                "end_to_end_p95_ms": e2e_p95,
            },
            "analysis_fps": _window_fps(sess.window_times, self._clock()),
            "gallery_size": sess.gallery_size if sess.frames_analyzed > 0 else int(g_metrics["gallery_size"]),
            "gallery_excluded_incompatible": (
                sess.gallery_excluded_incompatible
                if sess.frames_analyzed > 0
                else int(g_metrics["gallery_excluded_incompatible"])
            ),
            "gallery_excluded_inactive": (
                sess.gallery_excluded_inactive
                if sess.frames_analyzed > 0
                else int(g_metrics["gallery_excluded_inactive"])
            ),
            "last_error": sess.last_error,
        }

    async def enqueue_packet(self, packet: FramePacket) -> None:
        sess = self._sessions.get(packet.session_id)
        if sess is None or sess.stopping:
            return
        sample_ts = float(packet.sampled_mono if packet.sampled_mono is not None else self._clock())
        if packet.sampled_mono is None:
            object.__setattr__(packet, "sampled_mono", sample_ts)
        sess.frames_enqueued += 1
        sess.sampled_window_times.append(sample_ts)

        is_live_cls = sess.is_live_class or (packet.source_mode == "LIVE")
        if is_live_cls:
            if sess.mailbox.full():
                try:
                    sess.mailbox.get_nowait()
                    sess.mailbox.task_done()
                    sess.frames_skipped_busy += 1
                except asyncio.QueueEmpty:
                    pass
            try:
                sess.mailbox.put_nowait(packet)
            except asyncio.QueueFull:
                sess.frames_skipped_busy += 1
        else:
            await sess.mailbox.put(packet)

        self._wake_event.set()

    async def drain_session(self, session_id: str, *, timeout: float = 30.0) -> None:
        sess = self._sessions.get(session_id)
        if sess is None:
            return
        deadline = self._clock() + timeout
        try:
            rem = max(0.5, deadline - self._clock())
            await asyncio.wait_for(sess.mailbox.join(), timeout=rem)
            rem = max(0.5, deadline - self._clock())
            await asyncio.wait_for(sess.idle_event.wait(), timeout=rem)
        except asyncio.TimeoutError:
            logger.warning("Timed out draining analysis mailbox for session_id=%s", session_id)
        await self._writer.drain(timeout=15.0)

    def finalize_session_summary(self, session_id: str, camera_id: int) -> dict[str, Any] | None:
        if session_id not in self._sessions:
            return self._ended_summaries.get(session_id)
        sess = self._sessions[session_id]
        sess.stopping = True
        while not sess.mailbox.empty():
            try:
                sess.mailbox.get_nowait()
                sess.mailbox.task_done()
                sess.frames_skipped_busy += 1
            except asyncio.QueueEmpty:
                break
        summary = self.get_session_analysis_summary(session_id)
        self._sessions.pop(session_id, None)
        self._ended_summaries[session_id] = summary
        while len(self._ended_summaries) > 128:
            self._ended_summaries.popitem(last=False)
        if self._camera_to_session.get(camera_id) == session_id:
            self._camera_to_session.pop(camera_id, None)
            # Fall back to any remaining active session on the same camera
            for rem_sid, rem_sess in self._sessions.items():
                if rem_sess.camera_id == camera_id and not rem_sess.stopping:
                    self._camera_to_session[camera_id] = rem_sid
                    if rem_sess.is_live_class:
                        break
        if session_id in self._rr_order:
            self._rr_order.remove(session_id)
            self._rr_cursor = self._rr_cursor % max(1, len(self._rr_order))
        # Clear dedup/tracking state only when no other active session remains on that camera
        if camera_id not in self._camera_to_session:
            self._writer.clear_dedup_for_camera(camera_id)
        self._writer.clear_session_tracking_state(session_id)
        self._tracker.close_session(session_id)
        return summary

    async def on_session_ended(self, session_id: str, camera_id: int, reason: str) -> None:
        sess = self._sessions.get(session_id)
        if sess is None:
            return
        if reason in {"eof", "TRUNCATED_OR_CORRUPT"}:
            await self.drain_session(session_id, timeout=30.0)
        else:
            sess.stopping = True
            while not sess.mailbox.empty():
                try:
                    sess.mailbox.get_nowait()
                    sess.mailbox.task_done()
                    sess.frames_skipped_busy += 1
                except asyncio.QueueEmpty:
                    break
            await self._writer.drain(timeout=5.0)
        ext_smp, ext_drp, ext_times = self._snapshot_external_counts(sess)
        sess.final_frames_sampled = ext_smp
        sess.final_dropped_before = ext_drp
        sess.final_sample_times = deque(ext_times, maxlen=4096)
        sess.final_tracker_stats = self._tracker.close_session(session_id)
        sess.final_tracks_with_events = self._writer.tracks_with_events_count(session_id)

    async def _worker_loop(self) -> None:
        try:
            while self._started:
                picked: tuple[_AnalysisSession, FramePacket] | None = None
                ready_sessions: list[_AnalysisSession] = []
                for sid in self._rr_order:
                    sess = self._sessions.get(sid)
                    if sess is not None and not sess.stopping and sess.inflight == 0 and not sess.mailbox.empty():
                        ready_sessions.append(sess)

                if ready_sessions:
                    total_weight = sum(max(1, s.weight) for s in ready_sessions)
                    for s in ready_sessions:
                        s.current_weight += max(1, s.weight)
                    chosen = max(ready_sessions, key=lambda s: s.current_weight)
                    chosen.current_weight -= total_weight
                    try:
                        pkt = chosen.mailbox.get_nowait()
                        picked = (chosen, pkt)
                    except asyncio.QueueEmpty:
                        picked = None

                if picked is None:
                    self._wake_event.clear()
                    has_work = any(
                        not s.stopping and s.inflight == 0 and not s.mailbox.empty()
                        for sid in self._rr_order
                        if (s := self._sessions.get(sid)) is not None
                    )
                    if has_work:
                        self._wake_event.set()
                        continue
                    await self._wake_event.wait()
                    continue

                sess, pkt = picked
                sess.inflight += 1
                sess.idle_event.clear()
                try:
                    await self._process_packet(sess, pkt)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    sess.engine_errors += 1
                    logger.exception("Analysis worker error camera_id=%s seq=%s", pkt.camera_id, pkt.seq)
                finally:
                    sess.mailbox.task_done()
                    sess.inflight -= 1
                    if sess.inflight <= 0 and sess.mailbox.empty():
                        sess.idle_event.set()
                    if self._started:
                        self._wake_event.set()
        except asyncio.CancelledError:
            raise

    async def _notify_state_if_changed(self, sess: _AnalysisSession, prev_state: str) -> None:
        if sess.state != prev_state and self._on_state_change is not None:
            try:
                res = self._on_state_change(sess.camera_id, self.get_session_analysis_summary(sess.session_id))
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                logger.exception("Analysis state change notification failed")

    async def _process_packet(self, sess: _AnalysisSession, pkt: FramePacket) -> None:
        if self._stop_event.is_set():
            return
        executor = self._ensure_executor()
        cfg = self._settings_mgr.ensure_loaded(self._session_factory)
        eff_match_threshold = cfg.match_threshold
        eff_ambiguity_margin = cfg.ambiguity_margin
        eff_uncertain_margin = cfg.uncertain_margin
        eff_min_det_score = cfg.probe_min_det_score
        eff_min_face_px = cfg.probe_min_face_px
        eff_det_size = int(getattr(cfg, "det_size", None) or self._settings.ANALYSIS_DET_SIZE)
        if sess.match_profile:
            prof = resolve_match_profile_spec(sess.match_profile)
            if prof is not None:
                eff_match_threshold = float(prof.match_threshold)
                eff_ambiguity_margin = float(prof.ambiguity_margin)
                eff_uncertain_margin = float(prof.uncertain_margin)
                eff_min_det_score = float(prof.probe_min_det_score)
                eff_min_face_px = int(prof.probe_min_face_px)
                eff_det_size = int(prof.det_size)
        elif str(getattr(self._settings, "DETECTOR_PROFILE", "balanced")).lower() == "balanced" and sess.session_mode == "live_paced":
            eff_det_size = min(eff_det_size, 480)

        engine_meta = self._face_engine.status()
        if not engine_meta.get("model_version"):
            try:
                engine_meta = await executor.run(self._face_engine.warmup)
            except FaceEngineError as exc:
                prev_state = sess.state
                sess.engine_errors += 1
                sess.state = "error"
                sess.last_error = exc.message
                await self._notify_state_if_changed(sess, prev_state)
                return

        if self._stop_event.is_set():
            return
        try:
            gallery = await executor.run(
                self._gallery_cache.get_snapshot,
                self._session_factory,
                engine_meta=engine_meta,
                stop_event=self._stop_event,
            )
        except WorkerStoppedError:
            return
        sess.gallery_size = gallery.size
        sess.gallery_excluded_incompatible = gallery.excluded_incompatible
        sess.gallery_excluded_inactive = gallery.excluded_inactive

        if gallery.size == 0:
            prev_state = sess.state
            sess.state = "idle_no_enrolled_faces"
            sess.last_error = None
            await self._notify_state_if_changed(sess, prev_state)
            return

        if self._stop_event.is_set():
            return

        pkt_time_s = (
            float(pkt.video_pts_ms) / 1000.0
            if (pkt.source_mode == "RECORDED" and pkt.video_pts_ms is not None)
            else float(pkt.sampled_mono if pkt.sampled_mono is not None else self._clock())
        )
        # OpenCV motion gate: skip static idle background frames (< GATE_MAX_IDLE_SECONDS) only when no tracks active
        import cv2

        gray_small = cv2.resize(
            cv2.cvtColor(pkt.frame_bgr, cv2.COLOR_BGR2GRAY),
            (64, 36),
            interpolation=cv2.INTER_AREA,
        )
        if bool(getattr(self._settings, "FRAME_GATE_ENABLED", False)) and pkt.source_mode == "LIVE" and not self._tracker.has_active_tracks(pkt.session_id):
            if sess.last_gate_gray is not None and sess.last_gate_time_s is not None:
                dt_gate = pkt_time_s - float(sess.last_gate_time_s)
                if 0.0 <= dt_gate < float(getattr(self._settings, "GATE_MAX_IDLE_SECONDS", 1.0)):
                    diff_val = float(np.mean(cv2.absdiff(gray_small, sess.last_gate_gray))) / 255.0
                    if diff_val < float(getattr(self._settings, "GATE_MOTION_THRESHOLD", 0.015)):
                        sess.frames_gated += 1
                        return
        sess.last_gate_gray = gray_small
        sess.last_gate_time_s = pkt_time_s

        reid_enabled = bool(getattr(self._settings, "REID_CACHE_ENABLED", False))
        reid_interval = float(getattr(self._settings, "REID_INTERVAL_SECONDS", 2.0))
        reid_skip_boxes = (
            self._tracker.collect_reid_skip_candidates(
                pkt.session_id,
                frame_time_s=pkt_time_s,
                gallery_seq=getattr(gallery, "invalidation_seq", 0),
                reid_interval_s=reid_interval,
            )
            if reid_enabled
            else []
        )

        prev_state = sess.state
        try:
            res = await executor.run(
                self._face_engine.analyze_frame,
                pkt.frame_bgr,
                det_size=eff_det_size,
                max_faces=self._settings.MAX_FACES_PER_FRAME,
                reid_skip_boxes=reid_skip_boxes or None,
            )
        except FaceEngineError as exc:
            sess.engine_errors += 1
            sess.state = "error"
            sess.last_error = exc.message
            await self._notify_state_if_changed(sess, prev_state)
            return

        sess.state = "running"
        sess.last_error = None
        await self._notify_state_if_changed(sess, prev_state)

        sess.frames_analyzed += 1
        sess.window_times.append(self._clock())
        if pkt.sampled_mono is not None:
            sess.analyzed_sample_times.append(float(pkt.sampled_mono))
        eng_ms = float((res.get("timings_ms") or {}).get("total") or 0.0)
        sess.engine_latencies_ms.append(eng_ms)
        sess.faces_detected += int(res.get("faces_detected") or 0)
        sess.faces_skipped_cap += int(res.get("faces_skipped_cap") or 0)

        engine_info = res.get("engine") or {}
        ws_faces: list[dict[str, Any]] = []
        frame_sample_items: list[FrameSampleItem] = []
        now_utc = utc_now()
        detected_faces = list(res.get("faces") or [])
        frame_time_s = (
            float(pkt.video_pts_ms) / 1000.0
            if (pkt.source_mode == "RECORDED" and pkt.video_pts_ms is not None)
            else float(pkt.sampled_mono if pkt.sampled_mono is not None else self._clock())
        )
        track_assignments = self._tracker.update_frame(
            session_id=pkt.session_id,
            camera_id=pkt.camera_id,
            seq=pkt.seq,
            frame_time_s=frame_time_s,
            captured_at=pkt.captured_at if pkt.timestamp_known else None,
            pts_ms=pkt.video_pts_ms,
            faces=detected_faces,
        )

        for idx, face in enumerate(detected_faces):
            tr_info = track_assignments[idx]
            det_score = float(face.get("det_score") or 0.0)
            face_px = float(face.get("face_px") or 0.0)
            bbox_norm = face.get("bbox_norm") or {}
            landmarks_norm = face.get("landmarks_norm") or []

            if not classify_probe_quality(
                det_score,
                face_px,
                min_det_score=eff_min_det_score,
                min_face_px=eff_min_face_px,
            ):
                sess.faces_low_quality += 1
                ws_faces.append(
                    {
                        "bbox_norm": bbox_norm,
                        "landmarks_norm": landmarks_norm,
                        "kind": "low_quality",
                        "score": round(det_score, 4),
                        "label": None,
                        "person_ref": None,
                        "uncertain": False,
                        "ambiguous": False,
                        "local_track_id": tr_info.local_track_id,
                    }
                )
                frame_sample_items.append(
                    FrameSampleItem(
                        kind="low_quality",
                        bbox_norm=bbox_norm,
                        score=round(det_score, 4),
                    )
                )
                continue

            emb_bytes = face.get("embedding_bytes")
            skipped_reid = bool(face.get("embedding_skipped_reid"))
            cached_reid_hit: tuple[Any, bytes | None] | None = None
            if skipped_reid and not emb_bytes and reid_enabled and not getattr(tr_info, "track_conflict", False):
                cached_reid_hit = self._tracker.get_cached_reid_outcome(
                    pkt.session_id,
                    tr_info.local_track_id,
                    gallery_seq=getattr(gallery, "invalidation_seq", 0),
                    frame_time_s=pkt_time_s,
                    reid_interval_s=reid_interval,
                )
            if skipped_reid and not emb_bytes and cached_reid_hit is None:
                # Track crossed/conflicted or invalidated after detect: force fresh single-frame extract cleanly
                try:
                    fresh_res = await executor.run(
                        self._face_engine.analyze_frame,
                        pkt.frame_bgr,
                        det_size=eff_det_size,
                        max_faces=self._settings.MAX_FACES_PER_FRAME,
                        reid_skip_boxes=None,
                    )
                    best_f = None
                    fx1, fy1, fx2, fy2 = face.get("bbox", [0, 0, 0, 0])
                    fcx, fcy = (fx1 + fx2) * 0.5, (fy1 + fy2) * 0.5
                    best_d = 1e9
                    for ff in fresh_res.get("faces") or []:
                        bx1, by1, bx2, by2 = ff.get("bbox", [0, 0, 0, 0])
                        d = ((bx1 + bx2) * 0.5 - fcx) ** 2 + ((by1 + by2) * 0.5 - fcy) ** 2
                        if d < best_d and ff.get("embedding_bytes"):
                            best_d = d
                            best_f = ff
                    if best_f is not None:
                        emb_bytes = best_f.get("embedding_bytes")
                except Exception:
                    emb_bytes = None

            if cached_reid_hit is None and (face.get("embedding_error") or not emb_bytes):
                sess.engine_errors += 1
                ws_faces.append(
                    {
                        "bbox_norm": bbox_norm,
                        "landmarks_norm": landmarks_norm,
                        "kind": "no_match",
                        "score": None,
                        "label": None,
                        "person_ref": None,
                        "uncertain": False,
                        "ambiguous": False,
                        "local_track_id": tr_info.local_track_id,
                    }
                )
                frame_sample_items.append(
                    FrameSampleItem(
                        kind="no_match",
                        bbox_norm=bbox_norm,
                        score=None,
                    )
                )
                continue

            try:
                if cached_reid_hit is not None:
                    outcome, cached_emb = cached_reid_hit
                    if cached_emb is not None:
                        emb_bytes = cached_emb
                    sess.reid_cache_hits += 1
                else:
                    assert emb_bytes is not None
                    agg_emb_bytes, _agg_frames = self._tracker.record_track_embedding(
                        pkt.session_id,
                        tr_info.local_track_id,
                        emb_bytes=emb_bytes,
                        det_score=det_score,
                        face_px=face_px,
                    )
                    outcome = match_probe_against_gallery(
                        probe_vec=emb_bytes,
                        probe_meta=engine_info,
                        gallery=gallery,
                        match_threshold=eff_match_threshold,
                        ambiguity_margin=eff_ambiguity_margin,
                        uncertain_margin=eff_uncertain_margin,
                    )
                    if agg_emb_bytes is not None:
                        agg_outcome = match_probe_against_gallery(
                            probe_vec=agg_emb_bytes,
                            probe_meta=engine_info,
                            gallery=gallery,
                            match_threshold=eff_match_threshold,
                            ambiguity_margin=eff_ambiguity_margin,
                            uncertain_margin=eff_uncertain_margin,
                        )
                        if (agg_outcome.kind == "candidate" and outcome.kind != "candidate") or (
                            agg_outcome.kind == "candidate"
                            and outcome.kind == "candidate"
                            and (agg_outcome.similarity_score or -1.0) > (outcome.similarity_score or -1.0)
                        ):
                            outcome = agg_outcome
                    if reid_enabled and (outcome.kind == "no_match" or (outcome.kind == "candidate" and not outcome.uncertain and not outcome.ambiguous)):
                        self._tracker.set_cached_reid_outcome(
                            pkt.session_id,
                            tr_info.local_track_id,
                            outcome=outcome,
                            emb_bytes=emb_bytes,
                            gallery_seq=gallery.invalidation_seq,
                            frame_time_s=pkt_time_s,
                        )
            except (IncompatibleEmbeddingError, ValueError) as exc:
                logger.warning("Refused incompatible/invalid probe vector: %s", exc)
                sess.engine_errors += 1
                ws_faces.append(
                    {
                        "bbox_norm": bbox_norm,
                        "landmarks_norm": landmarks_norm,
                        "kind": "no_match",
                        "score": None,
                        "label": None,
                        "person_ref": None,
                        "uncertain": False,
                        "ambiguous": False,
                        "local_track_id": tr_info.local_track_id,
                    }
                )
                frame_sample_items.append(
                    FrameSampleItem(
                        kind="no_match",
                        bbox_norm=bbox_norm,
                        score=None,
                    )
                )
                continue

            sess.faces_evaluated += 1
            if outcome.kind != "candidate":
                sess.no_match += 1
                score_val = (
                    round(float(outcome.similarity_score), 4)
                    if outcome.similarity_score is not None
                    else None
                )
                ws_faces.append(
                    {
                        "bbox_norm": bbox_norm,
                        "landmarks_norm": landmarks_norm,
                        "kind": "no_match",
                        "score": score_val,
                        "label": None,
                        "person_ref": None,
                        "uncertain": False,
                        "ambiguous": False,
                        "local_track_id": tr_info.local_track_id,
                    }
                )
                frame_sample_items.append(
                    FrameSampleItem(
                        kind="no_match",
                        bbox_norm=bbox_norm,
                        score=score_val,
                    )
                )
                continue

            assert outcome.best_person_id is not None and outcome.similarity_score is not None
            sess.candidates_created += 1
            score_val = round(float(outcome.similarity_score), 4)
            is_uncertain = bool(outcome.uncertain or outcome.ambiguous)
            ws_kind = "uncertain" if is_uncertain else "candidate"
            face_overlay: dict[str, Any] = {
                "bbox_norm": bbox_norm,
                "landmarks_norm": landmarks_norm,
                "kind": ws_kind,
                "score": score_val,
                "person_id": int(outcome.best_person_id),
                "label": None,
                "person_ref": None,
                "uncertain": bool(outcome.uncertain),
                "ambiguous": bool(outcome.ambiguous),
                "local_track_id": tr_info.local_track_id,
            }
            face_overlay["_candidate_display_name"] = outcome.best_display_name
            face_overlay["_candidate_person_ref"] = outcome.best_case_ref
            face_overlay["_candidate_case_type"] = outcome.best_case_type
            ws_faces.append(face_overlay)

            frame_sample_items.append(
                FrameSampleItem(
                    kind=ws_kind,
                    bbox_norm=bbox_norm,
                    score=score_val,
                    person_id=int(outcome.best_person_id),
                    ambiguous=bool(outcome.ambiguous),
                    uncertain=bool(outcome.uncertain),
                )
            )

            if self._stop_event.is_set():
                return
            ev_jpeg, crop_meta = await self._ensure_executor().run(
                crop_face_context_jpeg,
                pkt.frame_bgr,
                face["bbox"],
                margin=float(self._settings.EVIDENCE_CONTEXT_MARGIN),
                max_side=min(480, int(self._settings.EVIDENCE_MAX_SIDE)),
                jpeg_quality=int(self._settings.EVIDENCE_JPEG_QUALITY),
            )
            ev_time = pkt.captured_at if pkt.timestamp_known else None
            ts_source = pkt.timestamp_source
            time_meta: dict[str, Any] | None = None
            if pkt.source_mode == "RECORDED" and sess.ocr_enabled:
                if sess.ocr_verdict in {None, "verified"}:
                    ocr_res: dict[str, Any] = {}
                    try:
                        ocr_res = await executor.run(
                            self._face_engine.ocr_region,
                            pkt.frame_bgr,
                            roi_norm=sess.ocr_roi_norm,
                            date_format=sess.ocr_date_format,
                            timezone_name=sess.ocr_timezone,
                        )
                    except Exception:
                        ocr_res = {}
                    if ocr_res.get("found") and ocr_res.get("parsed_utc"):
                        raw_utc = datetime.fromisoformat(
                            str(ocr_res["parsed_utc"]).replace("Z", "+00:00")
                        ).astimezone(timezone.utc)
                        ev_time = raw_utc + timedelta(seconds=int(sess.clock_offset_seconds or 0))
                        ts_source = "video_overlay_ocr"
                        time_meta = {
                            "source": "direct",
                            "raw_text": ocr_res.get("raw_text"),
                            "confidence": ocr_res.get("confidence"),
                            "clock_offset_seconds": int(sess.clock_offset_seconds or 0),
                            "roi_norm": sess.ocr_roi_norm,
                            "timezone": sess.ocr_timezone,
                        }
                    elif sess.ocr_base_utc is not None and pkt.video_pts_ms is not None:
                        raw_utc = sess.ocr_base_utc + timedelta(milliseconds=float(pkt.video_pts_ms))
                        ev_time = raw_utc + timedelta(seconds=int(sess.clock_offset_seconds or 0))
                        ts_source = "video_overlay_ocr"
                        time_meta = {
                            "source": "interpolated",
                            "clock_offset_seconds": int(sess.clock_offset_seconds or 0),
                            "timezone": sess.ocr_timezone,
                        }
                    else:
                        ev_time = None
                        ts_source = "unknown_clock"
                        time_meta = {"source": "unreadable_fallback"}
                else:
                    ev_time = None
                    ts_source = "unknown_clock"
                    time_meta = {"source": "ocr_unverified_fallback", "verdict": sess.ocr_verdict}

            write_task = CandidateWriteTask(
                session_id=pkt.session_id,
                camera_id=pkt.camera_id,
                person_id=outcome.best_person_id,
                case_ref=outcome.best_case_ref or "",
                event_time=ev_time,
                first_seen_at=ev_time,
                last_seen_at=ev_time,
                video_pts_ms=pkt.video_pts_ms,
                timestamp_source=ts_source,
                time_meta_json=time_meta,
                ingested_at=now_utc,
                similarity_score=outcome.similarity_score,
                threshold_used=eff_match_threshold,
                second_best_score=outcome.second_best_score,
                ambiguous=outcome.ambiguous,
                uncertain=outcome.uncertain,
                ambiguity_margin=eff_ambiguity_margin,
                uncertain_margin=eff_uncertain_margin,
                dedup_window_seconds=cfg.dedup_window_seconds,
                model_name=str(engine_info.get("model_name") or gallery.model_meta["model_name"]),
                model_version=str(engine_info.get("model_version") or gallery.model_meta["model_version"]),
                detector_version=str(engine_info.get("detector_version") or ""),
                alignment_spec=str(engine_info.get("alignment_spec") or gallery.model_meta["alignment_spec"]),
                face_px=face_px,
                det_score=det_score,
                bbox_json={
                    "bbox_px": face.get("bbox"),
                    "bbox_norm": bbox_norm,
                    "landmarks_norm": landmarks_norm,
                    **crop_meta,
                },
                evidence_jpeg=ev_jpeg,
                seen_mono=self._clock(),
                source_mode=pkt.source_mode,
                local_track_id=tr_info.local_track_id,
                track_started_at=tr_info.track_started_at,
                track_last_seen_at=ev_time,
                track_first_pts_ms=tr_info.track_first_pts_ms,
                track_last_pts_ms=pkt.video_pts_ms,
                track_frame_count=tr_info.track_frame_count,
                track_event_max_seconds=self._settings.TRACK_EVENT_MAX_SECONDS,
            )
            evict_seq = self._evicted_person_versions.get(int(outcome.best_person_id))
            if evict_seq is None or gallery.invalidation_seq > evict_seq:
                await self._writer.enqueue(write_task)

        if pkt.video_pts_ms is not None and frame_sample_items:
            filtered_samples = [
                smp
                for smp in frame_sample_items
                if smp.person_id is None
                or self._evicted_person_versions.get(int(smp.person_id)) is None
                or gallery.invalidation_seq > self._evicted_person_versions[int(smp.person_id)]
            ]
            if filtered_samples:
                await self._writer.enqueue_samples(
                    FrameSamplesWriteTask(
                        session_id=pkt.session_id,
                        camera_id=pkt.camera_id,
                        video_time_ms=round(float(pkt.video_pts_ms), 3),
                        frame_index=int(sess.frames_analyzed),
                        samples=filtered_samples,
                    )
                )

        done_utc = utc_now()
        lag_ms = (
            round(max(0.0, (done_utc - pkt.read_at).total_seconds() * 1000.0), 2)
            if pkt.read_at is not None
            else round(eng_ms, 2)
        )
        sess.e2e_latencies_ms.append(lag_ms)

        if self._on_analysis_result is not None:
            sanitized_faces: list[dict[str, Any]] = []
            for f_item in ws_faces:
                f_pid = f_item.get("person_id")
                cand = f_item.get("candidate") if isinstance(f_item.get("candidate"), dict) else None
                cand_pid = cand.get("person_id") if cand else None
                target_pid = f_pid if f_pid is not None else cand_pid
                if target_pid is not None:
                    ev_seq = self._evicted_person_versions.get(int(target_pid))
                    if ev_seq is not None and gallery.invalidation_seq <= ev_seq:
                        cleaned = dict(f_item)
                        cleaned["kind"] = "no_match"
                        cleaned["status"] = "no_match"
                        cleaned["person_id"] = None
                        cleaned["person_ref"] = None
                        cleaned["case_ref"] = None
                        cleaned["label"] = None
                        cleaned["display_name"] = None
                        cleaned["case_type"] = None
                        cleaned["score"] = None
                        cleaned["similarity"] = None
                        cleaned["uncertain"] = False
                        cleaned["ambiguous"] = False
                        cleaned["candidate"] = None
                        cleaned.pop("_candidate_display_name", None)
                        cleaned.pop("_candidate_person_ref", None)
                        cleaned.pop("_candidate_case_type", None)
                        cleaned.pop("_candidate_person_id", None)
                        sanitized_faces.append(cleaned)
                        continue
                sanitized_faces.append(f_item)

            frame_h, frame_w = pkt.frame_bgr.shape[:2]
            msg = {
                "type": "analysis_result",
                "camera_id": pkt.camera_id,
                "session_id": pkt.session_id,
                "seq": pkt.seq,
                "frame_index": sess.frames_analyzed,
                "video_time_ms": round(float(pkt.video_pts_ms), 3) if pkt.video_pts_ms is not None else None,
                "captured_at": to_utc_iso(pkt.captured_at) if pkt.timestamp_known else None,
                "analyzed_at": to_utc_iso(done_utc),
                "lag_ms": lag_ms,
                "frame_width": int(frame_w),
                "frame_height": int(frame_h),
                "faces": sanitized_faces,
            }
            try:
                cb_res = self._on_analysis_result(pkt.camera_id, msg)
                if asyncio.iscoroutine(cb_res):
                    await cb_res
            except Exception:
                logger.exception("on_analysis_result broadcast failed camera_id=%s", pkt.camera_id)
