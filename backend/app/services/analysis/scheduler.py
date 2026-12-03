from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass, field
import logging
import time
from typing import TYPE_CHECKING, Any, Awaitable, Callable

import numpy as np
from sqlalchemy.orm import Session, sessionmaker

from ai_engine.face_matching.similarity import IncompatibleEmbeddingError
from ai_engine.worker import FaceEngineClient, FaceEngineError
from app.config import Settings
from app.database.base import to_utc_iso, utc_now
from app.services.analysis.event_writer import CandidateWriteTask, EventWriter
from app.services.analysis.gallery_cache import GalleryCache
from app.services.analysis.matcher import (
    classify_probe_quality,
    crop_face_evidence_jpeg,
    match_probe_against_gallery,
)
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.analysis.tracker import TrackerConfig, WithinCameraTracker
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
    state: str = "starting"
    frames_enqueued: int = 0
    frames_analyzed: int = 0
    frames_skipped_busy: int = 0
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
        self._worker_tasks: list[asyncio.Task[Any]] = []
        self._started = False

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
        self._writer.start()
        worker_count = max(1, int(self._settings.FACE_WORKERS))
        self._worker_tasks = [asyncio.create_task(self._worker_loop()) for _ in range(worker_count)]

    async def stop(self) -> None:
        self._started = False
        for task in self._worker_tasks:
            task.cancel()
        if self._worker_tasks:
            await asyncio.gather(*self._worker_tasks, return_exceptions=True)
        self._worker_tasks.clear()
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
    ) -> None:
        if not self._started:
            self.start()
        cap = 1 if source_mode == "LIVE" else max(1, int(self._settings.ANALYSIS_MAILBOX_RECORDED))
        g_metrics = self._gallery_cache.current_metrics()
        sess = _AnalysisSession(
            session_id=session_id,
            camera_id=camera_id,
            camera_code=camera_code,
            source_mode=source_mode,
            mailbox=asyncio.Queue(maxsize=cap),
            state=initial_state,
            gallery_size=int(g_metrics["gallery_size"]),
            gallery_excluded_incompatible=int(g_metrics["gallery_excluded_incompatible"]),
            gallery_excluded_inactive=int(g_metrics["gallery_excluded_inactive"]),
        )
        self._sessions[session_id] = sess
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
            "state": sess.state,
            "counters": {
                "frames_sampled": frames_sampled,
                "frames_analyzed": sess.frames_analyzed,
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

        if packet.source_mode == "LIVE":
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
        if session_id in self._rr_order:
            self._rr_order.remove(session_id)
            self._rr_cursor = self._rr_cursor % max(1, len(self._rr_order))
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
                order_len = len(self._rr_order)
                for offset in range(order_len):
                    idx = (self._rr_cursor + offset) % order_len
                    sid = self._rr_order[idx]
                    sess = self._sessions.get(sid)
                    if sess is None or sess.mailbox.empty():
                        continue
                    pkt = sess.mailbox.get_nowait()
                    self._rr_cursor = (idx + 1) % max(1, len(self._rr_order))
                    picked = (sess, pkt)
                    break

                if picked is None:
                    self._wake_event.clear()
                    has_work = any(
                        not s.mailbox.empty()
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
        cfg = self._settings_mgr.ensure_loaded(self._session_factory)
        engine_meta = self._face_engine.status()
        if not engine_meta.get("model_version"):
            try:
                engine_meta = await asyncio.to_thread(self._face_engine.warmup)
            except FaceEngineError as exc:
                prev_state = sess.state
                sess.engine_errors += 1
                sess.state = "error"
                sess.last_error = exc.message
                await self._notify_state_if_changed(sess, prev_state)
                return

        gallery = await asyncio.to_thread(
            self._gallery_cache.get_snapshot,
            self._session_factory,
            engine_meta=engine_meta,
        )
        sess.gallery_size = gallery.size
        sess.gallery_excluded_incompatible = gallery.excluded_incompatible
        sess.gallery_excluded_inactive = gallery.excluded_inactive

        if gallery.size == 0:
            prev_state = sess.state
            sess.state = "idle_no_enrolled_faces"
            sess.last_error = None
            await self._notify_state_if_changed(sess, prev_state)
            return

        prev_state = sess.state
        try:
            res = await asyncio.to_thread(
                self._face_engine.analyze_frame,
                pkt.frame_bgr,
                det_size=self._settings.ANALYSIS_DET_SIZE,
                max_faces=self._settings.MAX_FACES_PER_FRAME,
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
                min_det_score=cfg.probe_min_det_score,
                min_face_px=cfg.probe_min_face_px,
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
                        "local_track_id": tr_info.local_track_id,
                    }
                )
                continue

            emb_bytes = face.get("embedding_bytes")
            if face.get("embedding_error") or not emb_bytes:
                sess.engine_errors += 1
                ws_faces.append(
                    {
                        "bbox_norm": bbox_norm,
                        "landmarks_norm": landmarks_norm,
                        "kind": "no_match",
                        "score": None,
                        "label": None,
                        "person_ref": None,
                        "local_track_id": tr_info.local_track_id,
                    }
                )
                continue

            try:
                outcome = match_probe_against_gallery(
                    probe_vec=emb_bytes,
                    probe_meta=engine_info,
                    gallery=gallery,
                    match_threshold=cfg.match_threshold,
                    ambiguity_margin=cfg.ambiguity_margin,
                    uncertain_margin=cfg.uncertain_margin,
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
                        "local_track_id": tr_info.local_track_id,
                    }
                )
                continue

            sess.faces_evaluated += 1
            if outcome.kind != "candidate":
                sess.no_match += 1
                ws_faces.append(
                    {
                        "bbox_norm": bbox_norm,
                        "landmarks_norm": landmarks_norm,
                        "kind": "no_match",
                        "score": round(float(outcome.similarity_score), 4)
                        if outcome.similarity_score is not None
                        else None,
                        "label": None,
                        "person_ref": None,
                        "local_track_id": tr_info.local_track_id,
                    }
                )
                continue

            assert outcome.best_person_id is not None and outcome.similarity_score is not None
            sess.candidates_created += 1
            ws_faces.append(
                {
                    "bbox_norm": bbox_norm,
                    "landmarks_norm": landmarks_norm,
                    "kind": "candidate",
                    "score": round(float(outcome.similarity_score), 4),
                    "local_track_id": tr_info.local_track_id,
                    "_candidate_display_name": outcome.best_display_name,
                    "_candidate_person_ref": outcome.best_case_ref,
                }
            )

            ev_jpeg = await asyncio.to_thread(
                crop_face_evidence_jpeg,
                pkt.frame_bgr,
                face["bbox"],
                margin=self._settings.EVIDENCE_CROP_MARGIN,
                max_side=self._settings.EVIDENCE_MAX_SIDE,
                jpeg_quality=self._settings.EVIDENCE_JPEG_QUALITY,
            )
            ev_time = pkt.captured_at if pkt.timestamp_known else None
            write_task = CandidateWriteTask(
                session_id=pkt.session_id,
                camera_id=pkt.camera_id,
                person_id=outcome.best_person_id,
                case_ref=outcome.best_case_ref or "",
                event_time=ev_time,
                first_seen_at=ev_time,
                last_seen_at=ev_time,
                video_pts_ms=pkt.video_pts_ms,
                timestamp_source=pkt.timestamp_source,
                ingested_at=now_utc,
                similarity_score=outcome.similarity_score,
                threshold_used=cfg.match_threshold,
                second_best_score=outcome.second_best_score,
                ambiguous=outcome.ambiguous,
                uncertain=outcome.uncertain,
                ambiguity_margin=cfg.ambiguity_margin,
                uncertain_margin=cfg.uncertain_margin,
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
                },
                evidence_jpeg=ev_jpeg,
                seen_mono=self._clock(),
                local_track_id=tr_info.local_track_id,
                track_started_at=tr_info.track_started_at,
                track_last_seen_at=ev_time,
                track_first_pts_ms=tr_info.track_first_pts_ms,
                track_last_pts_ms=pkt.video_pts_ms,
                track_frame_count=tr_info.track_frame_count,
                track_event_max_seconds=self._settings.TRACK_EVENT_MAX_SECONDS,
            )
            await self._writer.enqueue(write_task)

        done_utc = utc_now()
        lag_ms = (
            round(max(0.0, (done_utc - pkt.read_at).total_seconds() * 1000.0), 2)
            if pkt.read_at is not None
            else round(eng_ms, 2)
        )
        sess.e2e_latencies_ms.append(lag_ms)

        if self._on_analysis_result is not None:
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
                "faces": ws_faces,
            }
            try:
                cb_res = self._on_analysis_result(pkt.camera_id, msg)
                if asyncio.iscoroutine(cb_res):
                    await cb_res
            except Exception:
                logger.exception("on_analysis_result broadcast failed camera_id=%s", pkt.camera_id)
