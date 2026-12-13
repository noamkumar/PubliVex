from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
import hashlib
import logging
import math
from pathlib import Path
import threading
import time
from typing import Any, Callable
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, sessionmaker

from app.config import Settings
from app.database.backend import short_sqlite_busy_timeout, write_with_retry as run_with_sqlite_retry
from app.database.base import ensure_utc, to_utc_iso, utc_now
from app.models.biometric import Person
from app.models.camera import Camera, MediaObject
from app.models.detection import Detection, DetectionSample, Track, TrackEvent
from app.models.facility import Facility, Location
from app.models.processing import ProcessingSession
from app.services.background_worker import OwnedDaemonExecutor, WorkerStoppedError, stop_cooperative_worker
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.facility_service import build_location_path
from app.services.source_labels import derive_detection_source
from app.storage import MediaStore, build_media_store

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class CandidateWriteTask:
    session_id: str
    camera_id: int
    person_id: int
    case_ref: str
    event_time: datetime | None
    first_seen_at: datetime | None
    last_seen_at: datetime | None
    video_pts_ms: float | None
    timestamp_source: str
    ingested_at: datetime
    similarity_score: float
    threshold_used: float
    second_best_score: float | None
    ambiguous: bool
    uncertain: bool
    ambiguity_margin: float
    uncertain_margin: float
    dedup_window_seconds: float
    model_name: str
    model_version: str
    detector_version: str
    alignment_spec: str
    face_px: float
    det_score: float
    bbox_json: dict[str, Any]
    evidence_jpeg: bytes
    seen_mono: float
    source_mode: str = "LIVE"
    time_meta_json: dict[str, Any] | None = None
    local_track_id: int | None = None
    track_started_at: datetime | None = None
    track_last_seen_at: datetime | None = None
    track_first_pts_ms: float | None = None
    track_last_pts_ms: float | None = None
    track_frame_count: int = 1
    track_event_max_seconds: float | None = None


@dataclass(slots=True)
class FrameSampleItem:
    kind: str
    bbox_norm: dict[str, Any] | list[float] | tuple[float, ...]
    score: float | None = None
    person_id: int | None = None
    ambiguous: bool = False
    uncertain: bool = False
    detection_id: int | None = None


@dataclass(slots=True)
class FrameSamplesWriteTask:
    session_id: str
    camera_id: int
    video_time_ms: float
    frame_index: int
    samples: list[FrameSampleItem]


def _extract_bbox_coords(
    raw_bbox: dict[str, Any] | list[float] | tuple[float, ...] | None,
) -> tuple[float, float, float, float] | None:
    """Parse and validate normalized bbox coordinates as (x1, y1, x2, y2) in [0.0, 1.0].

    Supports {x1, y1, x2, y2}, {x, y, w, h} (detector output), and 4-element sequences.
    Returns None for invalid types, non-finite values, out-of-range pixel values, or zero/negative area.
    """
    if isinstance(raw_bbox, dict):
        if all(raw_bbox.get(k) is not None for k in ("x1", "y1", "x2", "y2")):
            try:
                coords = (
                    float(raw_bbox["x1"]),
                    float(raw_bbox["y1"]),
                    float(raw_bbox["x2"]),
                    float(raw_bbox["y2"]),
                )
            except (TypeError, ValueError):
                return None
        elif all(raw_bbox.get(k) is not None for k in ("x", "y", "w", "h")):
            try:
                x = float(raw_bbox["x"])
                y = float(raw_bbox["y"])
                w = float(raw_bbox["w"])
                h = float(raw_bbox["h"])
            except (TypeError, ValueError):
                return None
            if w <= 0.0 or h <= 0.0:
                return None
            coords = (x, y, x + w, y + h)
        else:
            return None
    elif isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) >= 4:
        try:
            coords = (
                float(raw_bbox[0]),
                float(raw_bbox[1]),
                float(raw_bbox[2]),
                float(raw_bbox[3]),
            )
        except (TypeError, ValueError):
            return None
    else:
        return None

    if not all(math.isfinite(v) for v in coords):
        return None

    # Allow tiny boundary rounding tolerance around [0, 1] while rejecting pixel-scale coordinates.
    if min(coords) < -0.05 or max(coords) > 1.05:
        return None

    x1 = max(0.0, min(1.0, coords[0]))
    y1 = max(0.0, min(1.0, coords[1]))
    x2 = max(0.0, min(1.0, coords[2]))
    y2 = max(0.0, min(1.0, coords[3]))
    if x2 <= x1 + 1e-6 or y2 <= y1 + 1e-6:
        return None
    return round(x1, 6), round(y1, 6), round(x2, 6), round(y2, 6)


@dataclass(slots=True)
class _DedupEntry:
    detection_id: int
    media_id: int
    session_id: str
    local_track_id: int | None
    first_event_time: datetime | None
    first_pts_ms: float | None
    first_seen_mono: float
    last_event_time: datetime | None
    last_pts_ms: float | None
    last_seen_mono: float
    best_score: float
    best_face_px: float
    evidence_replacements: int


class EventWriter:
    """Bounded async writer persisting encrypted face evidence and detection candidates atomically."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        clock: Callable[[], float] = time.monotonic,
        before_commit_hook: Callable[[Session, Detection, Path], None] | None = None,
        before_alert_hook: Callable[[Session, Detection], None] | None = None,
        on_candidate_persisted: Callable[[dict[str, Any]], Any] | None = None,
        media_store: MediaStore | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._clock = clock
        self._before_commit_hook = before_commit_hook
        self._before_alert_hook = before_alert_hook
        self._on_candidate_persisted = on_candidate_persisted
        self._store: MediaStore = media_store or build_media_store(settings)

        maxsize = max(1, int(settings.EVENT_WRITE_QUEUE_MAX))
        self._queue: asyncio.Queue[CandidateWriteTask | FrameSamplesWriteTask | None] = asyncio.Queue(
            maxsize=maxsize
        )
        self._worker_task: asyncio.Task[Any] | None = None
        self._dedup: dict[tuple[Any, ...], _DedupEntry] = {}
        self._session_tracks_with_events: dict[str, set[tuple[int, int]]] = {}
        self._session_person_detections: dict[tuple[str, int], int] = {}
        self._evicted_persons: set[int] = set()
        self._started = False
        self._stop_event = threading.Event()
        self._executor: OwnedDaemonExecutor | None = None
        self.writes_completed = 0
        self.write_errors = 0

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    def _ensure_executor(self) -> OwnedDaemonExecutor:
        if self._executor is None or self._executor.is_shutdown:
            self._executor = OwnedDaemonExecutor(
                max_workers=1,
                thread_name_prefix="publivex-event-writer",
            )
        return self._executor

    def tracks_with_events_count(self, session_id: str) -> int:
        return len(self._session_tracks_with_events.get(session_id) or ())

    def clear_session_tracking_state(self, session_id: str) -> None:
        self._session_tracks_with_events.pop(session_id, None)
        for key in list(self._session_person_detections.keys()):
            if key[0] == session_id:
                self._session_person_detections.pop(key, None)
        for key in list(self._dedup.keys()):
            if len(key) >= 3 and key[2] == session_id:
                self._dedup.pop(key, None)

    def queue_depth(self) -> int:
        return self._queue.qsize()

    def start(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._stop_event.clear()
            self._ensure_executor()
            self._started = True
            self._worker_task = asyncio.create_task(self._run_loop(), name="publivex-event-writer")

    async def enqueue(self, task: CandidateWriteTask) -> None:
        """Enqueue write task with backpressure when full (never silently drops events)."""
        if not self._started:
            self.start()
        await self._queue.put(task)

    async def enqueue_samples(self, task: FrameSamplesWriteTask) -> None:
        """Enqueue per-frame overlay sample batch after any candidate writes on that frame."""
        if not task.samples:
            return
        if not self._started:
            self.start()
        await self._queue.put(task)

    async def drain(self, *, timeout: float = 15.0) -> None:
        if not self._started:
            return
        try:
            await asyncio.wait_for(self._queue.join(), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("Timed out waiting for EventWriter queue drain (remaining=%s)", self._queue.qsize())

    async def stop(self, *, drain_timeout: float = 0.75) -> None:
        if not self._started:
            return
        await self.drain(timeout=max(0.05, float(drain_timeout)))
        self._started = False
        self._stop_event.set()
        if self._worker_task is not None and not self._worker_task.done():
            try:
                self._queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
        await stop_cooperative_worker(
            stop_event=self._stop_event,
            task=self._worker_task,
            executor=self._executor,
            grace_seconds=0.4,
            cancel_timeout=0.35,
        )
        self._worker_task = None
        self._executor = None
        self._dedup.clear()
        self._session_person_detections.clear()

    def clear_dedup_for_camera(self, camera_id: int) -> None:
        for key in list(self._dedup.keys()):
            if key[0] == camera_id:
                self._dedup.pop(key, None)

    def evict_person(self, person_id: int) -> None:
        """Remove dedup/track cache state for an erased or removed person."""
        pid = int(person_id)
        self._evicted_persons.add(pid)
        for key in list(self._dedup.keys()):
            if key[1] == pid:
                self._dedup.pop(key, None)
        for key in list(self._session_person_detections.keys()):
            if key[1] == pid:
                self._session_person_detections.pop(key, None)

    def allow_person(self, person_id: int) -> None:
        """Re-allow persistence for a person after re-enrollment or reactivation."""
        self._evicted_persons.discard(int(person_id))

    async def _run_loop(self) -> None:
        while True:
            task = await self._queue.get()
            try:
                if task is None:
                    break
                if self._stop_event.is_set():
                    break
                executor = self._ensure_executor()
                if isinstance(task, FrameSamplesWriteTask):
                    await executor.run(self._write_frame_samples_sync, task)
                    continue
                summary = await executor.run(self._write_one_sync, task)
                self.writes_completed += 1
                if summary is not None and self._on_candidate_persisted is not None:
                    try:
                        res = self._on_candidate_persisted(summary)
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception:
                        logger.exception("on_candidate_persisted hook failed")
            except WorkerStoppedError:
                break
            except asyncio.CancelledError:
                raise
            except Exception:
                self.write_errors += 1
                logger.exception("EventWriter failed writing detection candidate.")
            finally:
                self._queue.task_done()

    def _is_within_dedup_window(self, existing: _DedupEntry, task: CandidateWriteTask) -> bool:
        window_s = float(task.dedup_window_seconds)
        if window_s <= 0.0:
            return False
        if task.event_time is not None and existing.last_event_time is not None:
            delta_s = abs((task.event_time - existing.last_event_time).total_seconds())
            return delta_s <= window_s
        if task.video_pts_ms is not None and existing.last_pts_ms is not None:
            delta_s = abs(task.video_pts_ms - existing.last_pts_ms) / 1000.0
            return delta_s <= window_s
        return (task.seen_mono - existing.last_seen_mono) <= window_s

    def _write_encrypted_evidence_file(self, jpeg_bytes: bytes) -> tuple[Path, str, str, int]:
        enc_bytes = encrypt_biometric_bytes(jpeg_bytes, self._settings)
        stored = self._store.put_bytes("detection_evidence", enc_bytes, ext="bin")
        target_path = self._store.resolve_path("detection_evidence", stored.storage_key)
        return target_path, stored.storage_key, stored.checksum, stored.size_bytes

    def _write_frame_samples_sync(self, task: FrameSamplesWriteTask) -> int:
        def _do_insert_samples(db: Session) -> int:
            sess_exists = db.scalar(
                select(ProcessingSession.id).where(ProcessingSession.id == task.session_id)
            )
            if sess_exists is None:
                return 0
            now = utc_now()
            created = 0
            for item in task.samples:
                coords = _extract_bbox_coords(item.bbox_norm)
                if coords is None:
                    logger.warning(
                        "Skipping DetectionSample with invalid or zero-area bbox session_id=%s frame_index=%s",
                        task.session_id,
                        task.frame_index,
                    )
                    continue
                x1, y1, x2, y2 = coords
                det_id = item.detection_id
                if det_id is None and item.person_id is not None:
                    det_id = self._session_person_detections.get((task.session_id, int(item.person_id)))
                row = DetectionSample(
                    processing_session_id=task.session_id,
                    camera_id=int(task.camera_id),
                    person_id=int(item.person_id) if item.person_id is not None else None,
                    detection_id=int(det_id) if det_id is not None else None,
                    video_time_ms=max(0.0, float(task.video_time_ms)),
                    frame_index=max(0, int(task.frame_index)),
                    kind=str(item.kind),
                    score=float(item.score) if item.score is not None else None,
                    ambiguous=bool(item.ambiguous),
                    uncertain=bool(item.uncertain),
                    bbox_x1=x1,
                    bbox_y1=y1,
                    bbox_x2=x2,
                    bbox_y2=y2,
                    created_at=now,
                )
                db.add(row)
                created += 1
            db.flush()
            return created

        with self._session_factory() as db:
            with short_sqlite_busy_timeout(db, 500):
                return int(
                    run_with_sqlite_retry(
                        db,
                        _do_insert_samples,
                        immediate=True,
                        stop_event=self._stop_event,
                    )
                    or 0
                )

    def _should_fold_dedup(self, existing: _DedupEntry, task: CandidateWriteTask) -> bool:
        """Priority: (1) same (cam, person, track) up to TRACK_EVENT_MAX_SECONDS; (2) fallback DEDUP_WINDOW_SECONDS (session-scoped when RECORDED)."""
        if task.source_mode == "RECORDED" and existing.session_id != task.session_id:
            return False
        if (
            task.local_track_id is not None
            and existing.session_id == task.session_id
            and existing.local_track_id == task.local_track_id
        ):
            max_s = float(
                task.track_event_max_seconds
                if task.track_event_max_seconds is not None
                else self._settings.TRACK_EVENT_MAX_SECONDS
            )
            if max_s <= 0.0:
                return False
            if task.event_time is not None and existing.first_event_time is not None:
                return abs((task.event_time - existing.first_event_time).total_seconds()) <= max_s
            if task.video_pts_ms is not None and existing.first_pts_ms is not None:
                return abs(task.video_pts_ms - existing.first_pts_ms) / 1000.0 <= max_s
            return (task.seen_mono - existing.first_seen_mono) <= max_s

        return self._is_within_dedup_window(existing, task)

    def _upsert_track_and_link_sync(
        self,
        db: Session,
        task: CandidateWriteTask,
        detection: Detection,
    ) -> bool:
        if task.local_track_id is None:
            return bool(detection.track_conflict)

        now = utc_now()
        track_row = db.scalar(
            select(Track).where(
                Track.processing_session_id == task.session_id,
                Track.camera_id == task.camera_id,
                Track.local_track_id == int(task.local_track_id),
            )
        )
        if track_row is None:
            track_row = Track(
                processing_session_id=task.session_id,
                camera_id=task.camera_id,
                local_track_id=int(task.local_track_id),
                started_at=task.track_started_at or task.first_seen_at or task.event_time,
                ended_at=task.track_last_seen_at or task.last_seen_at or task.event_time,
                first_pts_ms=task.track_first_pts_ms if task.track_first_pts_ms is not None else task.video_pts_ms,
                last_pts_ms=task.track_last_pts_ms if task.track_last_pts_ms is not None else task.video_pts_ms,
                frame_count=max(1, int(task.track_frame_count)),
                had_candidate=True,
                created_at=now,
                updated_at=now,
            )
            db.add(track_row)
            db.flush()
        else:
            if task.track_started_at is not None and track_row.started_at is None:
                track_row.started_at = task.track_started_at
            end_ts = task.track_last_seen_at or task.last_seen_at or task.event_time
            if end_ts is not None:
                track_row.ended_at = end_ts
            last_pts = task.track_last_pts_ms if task.track_last_pts_ms is not None else task.video_pts_ms
            if last_pts is not None:
                track_row.last_pts_ms = last_pts
            track_row.frame_count = max(int(track_row.frame_count), int(task.track_frame_count))
            track_row.had_candidate = True
            track_row.updated_at = now

        self._session_tracks_with_events.setdefault(task.session_id, set()).add(
            (task.camera_id, int(task.local_track_id))
        )

        existing_link = db.scalar(
            select(TrackEvent).where(
                TrackEvent.track_id == track_row.id,
                TrackEvent.detection_id == detection.id,
            )
        )
        if existing_link is None:
            db.add(TrackEvent(track_id=track_row.id, detection_id=detection.id, created_at=now))
            db.flush()

        other_dets = list(
            db.scalars(
                select(Detection)
                .join(TrackEvent, TrackEvent.detection_id == Detection.id)
                .where(
                    TrackEvent.track_id == track_row.id,
                    Detection.id != detection.id,
                )
            ).all()
        )
        conflicting = [
            d for d in other_dets if d.person_id is not None and d.person_id != detection.person_id
        ]
        if conflicting:
            detection.track_conflict = True
            for other in conflicting:
                other.track_conflict = True
                other.updated_at = now
        return bool(detection.track_conflict)

    def _find_db_dedup_candidate_sync(self, task: CandidateWriteTask) -> _DedupEntry | None:
        """Reload latest non-rejected DB candidate for dedup after process restart or cache miss."""
        window_s = float(task.dedup_window_seconds)
        track_max_s = float(
            task.track_event_max_seconds
            if task.track_event_max_seconds is not None
            else self._settings.TRACK_EVENT_MAX_SECONDS
        )
        if window_s <= 0.0 and (task.local_track_id is None or track_max_s <= 0.0):
            return None

        with self._session_factory() as db:
            # 1) Same active session track first
            row: Detection | None = None
            if task.local_track_id is not None and track_max_s > 0.0:
                row = db.scalar(
                    select(Detection)
                    .join(TrackEvent, TrackEvent.detection_id == Detection.id)
                    .join(Track, Track.id == TrackEvent.track_id)
                    .where(
                        Track.processing_session_id == task.session_id,
                        Track.camera_id == task.camera_id,
                        Track.local_track_id == int(task.local_track_id),
                        Detection.person_id == task.person_id,
                        Detection.review_status != "rejected",
                    )
                    .order_by(Detection.id.desc())
                    .limit(1)
                )
                if row is not None:
                    first_ev = ensure_utc(row.first_seen_at or row.event_time)
                    ev_time = ensure_utc(task.event_time)
                    within_track = False
                    if ev_time is not None and first_ev is not None:
                        within_track = abs((ev_time - first_ev).total_seconds()) <= track_max_s
                    elif task.video_pts_ms is not None and row.video_pts_ms_first is not None:
                        within_track = abs(task.video_pts_ms - row.video_pts_ms_first) / 1000.0 <= track_max_s
                    if not within_track:
                        row = None

            # 2) Fallback: latest non-rejected event on same (camera_id, person_id) within DEDUP_WINDOW_SECONDS
            #    Recorded mode NEVER merges across distinct processing sessions.
            if row is None and window_s > 0.0:
                q_fallback = select(Detection).where(
                    Detection.camera_id == task.camera_id,
                    Detection.person_id == task.person_id,
                    Detection.review_status != "rejected",
                )
                if task.source_mode == "RECORDED":
                    q_fallback = q_fallback.where(Detection.processing_session_id == task.session_id)
                candidate = db.scalar(q_fallback.order_by(Detection.id.desc()).limit(1))
                if candidate is not None:
                    ref_ev = ensure_utc(candidate.last_seen_at or candidate.event_time)
                    ev_time = ensure_utc(task.event_time)
                    if ev_time is not None and ref_ev is not None:
                        if abs((ev_time - ref_ev).total_seconds()) <= window_s:
                            row = candidate
                    elif (
                        candidate.processing_session_id == task.session_id
                        and task.video_pts_ms is not None
                        and candidate.video_pts_ms_last is not None
                        and abs(task.video_pts_ms - candidate.video_pts_ms_last) / 1000.0 <= window_s
                    ):
                        row = candidate

            if row is None or row.media_id is None:
                return None

            row_track_id: int | None = None
            first_link = db.scalar(
                select(Track.local_track_id)
                .join(TrackEvent, TrackEvent.track_id == Track.id)
                .where(
                    TrackEvent.detection_id == row.id,
                    Track.processing_session_id == row.processing_session_id,
                )
                .order_by(TrackEvent.id.asc())
                .limit(1)
            )
            if first_link is not None:
                row_track_id = int(first_link)

            return _DedupEntry(
                detection_id=row.id,
                media_id=row.media_id,
                session_id=row.processing_session_id,
                local_track_id=row_track_id,
                first_event_time=ensure_utc(row.first_seen_at or row.event_time),
                first_pts_ms=row.video_pts_ms_first,
                first_seen_mono=task.seen_mono,
                last_event_time=ensure_utc(row.last_seen_at or row.event_time),
                last_pts_ms=row.video_pts_ms_last,
                last_seen_mono=task.seen_mono,
                best_score=float(row.similarity_score),
                best_face_px=float(row.face_px),
                evidence_replacements=int(row.evidence_replacements),
            )

    def _dedup_key_for(self, task: CandidateWriteTask) -> tuple[Any, ...]:
        if task.source_mode == "RECORDED":
            return (task.camera_id, task.person_id, task.session_id)
        return (task.camera_id, task.person_id)

    def _write_one_sync(self, task: CandidateWriteTask) -> dict[str, Any] | None:
        if int(task.person_id) in self._evicted_persons:
            return None
        dedup_key = self._dedup_key_for(task)
        existing_mem = self._dedup.get(dedup_key)
        if existing_mem is None:
            reloaded = self._find_db_dedup_candidate_sync(task)
            if reloaded is not None:
                self._dedup[dedup_key] = reloaded
                existing_mem = reloaded

        if existing_mem is not None and self._should_fold_dedup(existing_mem, task):
            # Verify existing row is still valid and pending (never suppress by merging into rejected!)
            updated = self._try_dedup_update_sync(dedup_key, existing_mem, task)
            if updated is not None:
                self._session_person_detections[(task.session_id, int(task.person_id))] = int(
                    updated["detection_id"]
                )
                return updated

        created = self._create_new_detection_sync(dedup_key, task)
        if created is not None:
            self._session_person_detections[(task.session_id, int(task.person_id))] = int(
                created["detection_id"]
            )
        return created

    def _try_dedup_update_sync(
        self,
        dedup_key: tuple[Any, ...],
        existing_mem: _DedupEntry,
        task: CandidateWriteTask,
    ) -> dict[str, Any] | None:
        new_file_path: Path | None = None
        should_replace_evidence = (
            task.similarity_score >= (existing_mem.best_score + float(self._settings.EVIDENCE_REPLACE_MIN_GAIN))
            and float(task.face_px) > float(existing_mem.best_face_px)
            and existing_mem.evidence_replacements < int(self._settings.MAX_EVIDENCE_REPLACEMENTS)
        )

        new_media_info: tuple[Path, str, str, int] | None = None
        if should_replace_evidence:
            new_media_info = self._write_encrypted_evidence_file(task.evidence_jpeg)
            new_file_path = new_media_info[0]

        def _do_update(db: Session) -> dict[str, Any] | None:
            person_row = db.scalar(select(Person).where(Person.id == task.person_id))
            if person_row is None or person_row.status != "active":
                return None

            row = db.scalar(select(Detection).where(Detection.id == existing_mem.detection_id))
            if row is None or row.review_status == "rejected":
                return None

            now = utc_now()
            row.sighting_count = int(row.sighting_count) + 1
            if task.last_seen_at is not None:
                row.last_seen_at = task.last_seen_at
            if task.video_pts_ms is not None:
                row.video_pts_ms_last = task.video_pts_ms

            if new_media_info is not None:
                _, storage_key, checksum, size_bytes = new_media_info
                old_media = db.scalar(select(MediaObject).where(MediaObject.id == row.media_id))
                if old_media is not None:
                    old_media.is_active = False
                    old_media.delete_state = "pending"
                    old_media.deleted_at = now
                    old_media.purge_reason = "superseded_evidence"

                new_media = MediaObject(
                    storage_key=storage_key,
                    media_type="detection_evidence",
                    mime_type="image/jpeg",
                    size_bytes=size_bytes,
                    checksum=checksum,
                    original_filename=None,
                    duration_seconds=None,
                    is_encrypted=True,
                    is_active=True,
                    created_at=now,
                )
                db.add(new_media)
                db.flush()

                row.media_id = new_media.id
                row.similarity_score = float(task.similarity_score)
                row.second_best_score = task.second_best_score
                row.ambiguous = bool(task.ambiguous)
                row.uncertain = bool(task.uncertain)
                row.face_px = float(task.face_px)
                row.det_score = float(task.det_score)
                row.bbox_json = dict(task.bbox_json)
                row.evidence_replacements = int(row.evidence_replacements) + 1
            else:
                recomputed_ambig = bool(
                    row.second_best_score is not None
                    and (row.similarity_score - row.second_best_score) <= float(task.ambiguity_margin)
                )
                row.ambiguous = bool(row.ambiguous or task.ambiguous or recomputed_ambig)
                row.uncertain = bool(
                    row.ambiguous
                    or row.similarity_score < (float(row.threshold_used) + float(task.uncertain_margin))
                )

            row.updated_at = now
            self._upsert_track_and_link_sync(db, task, row)
            if self._before_commit_hook is not None and new_file_path is not None:
                self._before_commit_hook(db, row, new_file_path)
            db.flush()

            existing_mem.media_id = row.media_id
            if task.local_track_id is not None:
                existing_mem.local_track_id = task.local_track_id
            existing_mem.last_event_time = task.event_time or existing_mem.last_event_time
            existing_mem.last_pts_ms = task.video_pts_ms if task.video_pts_ms is not None else existing_mem.last_pts_ms
            existing_mem.last_seen_mono = task.seen_mono
            existing_mem.best_score = float(row.similarity_score)
            existing_mem.best_face_px = float(row.face_px)
            existing_mem.evidence_replacements = int(row.evidence_replacements)
            ev_replaced = new_media_info is not None
            payload: dict[str, Any] = {
                "detection_id": row.id,
                "camera_id": row.camera_id,
                "person_id": row.person_id,
                "case_ref_snapshot": row.case_ref_snapshot,
                "similarity_score": row.similarity_score,
                "sighting_count": row.sighting_count,
                "evidence_replacements": int(row.evidence_replacements),
                "evidence_replaced": ev_replaced,
                "local_track_id": task.local_track_id,
                "track_conflict": bool(row.track_conflict),
                "dedup_updated": True,
            }
            if ev_replaced:
                payload["detection_ws_payload"] = {
                    "type": "detection_updated",
                    "detection_id": int(row.id),
                    "detection_ref": f"DET-{int(row.id):06d}",
                    "camera_id": int(row.camera_id),
                    "sighting_count": int(row.sighting_count),
                    "evidence_replacements": int(row.evidence_replacements),
                    "updated_at": to_utc_iso(row.updated_at),
                }
            return payload

        try:
            with self._session_factory() as db:
                with short_sqlite_busy_timeout(db, 500):
                    result = run_with_sqlite_retry(
                        db,
                        _do_update,
                        immediate=True,
                        stop_event=self._stop_event,
                    )
            if result is None and new_media_info is not None:
                self._store.delete("detection_evidence", new_media_info[1])
            elif result is not None and result.get("evidence_replaced"):
                from app.services import analytics_service  # noqa: PLC0415

                analytics_service.invalidate_dashboard_cache()
            return result
        except Exception:
            if new_media_info is not None:
                try:
                    self._store.delete("detection_evidence", new_media_info[1])
                except OSError:
                    pass
            raise

    def _create_new_detection_sync(
        self,
        dedup_key: tuple[Any, ...],
        task: CandidateWriteTask,
    ) -> dict[str, Any]:
        # Step 1: Resolve immutable snapshots first & abort cleanly if person erased/inactive
        with self._session_factory() as db_read:
            cam = db_read.scalar(
                select(Camera)
                .options(joinedload(Camera.location))
                .where(Camera.id == task.camera_id)
            )
            person = db_read.scalar(select(Person).where(Person.id == task.person_id))
            if person is None or person.status != "active":
                return None

            cam_code = cam.camera_code if cam is not None else f"CAM-{task.camera_id}"
            cam_name = cam.name if cam is not None else cam_code
            loc = cam.location if cam is not None else None
            loc_id = loc.id if loc is not None else None
            if loc is not None:
                fac = db_read.scalar(select(Facility).where(Facility.id == loc.facility_id))
                facility_name = fac.name if fac is not None else "Unknown facility"
                fac_locs = list(db_read.scalars(select(Location).where(Location.facility_id == loc.facility_id)).all())
                loc_map = {item.id: item for item in fac_locs}
                loc_path = build_location_path(loc, loc_map, facility_name)
            else:
                facility_name = "Unknown facility"
                loc_path = "Unknown location"
            cam_src_type = cam.source_type if cam is not None else None
            cam_src_mode = cam.source_mode if cam is not None else None
            sess_row = db_read.scalar(select(ProcessingSession).where(ProcessingSession.id == task.session_id))
            eff_src_type = (sess_row.source_type if sess_row is not None else None) or cam_src_type
            eff_src_mode = (sess_row.source_mode if sess_row is not None else None) or cam_src_mode or task.source_mode
            case_ref_snap = person.case_ref

        # Step 2: Encrypt evidence crop and write binary file BEFORE DB insert
        file_path, storage_key, checksum, size_bytes = self._write_encrypted_evidence_file(task.evidence_jpeg)

        # Step 3: Insert media_object + detection inside write transaction; verify person still active
        def _do_insert(db: Session) -> dict[str, Any] | None:
            person_fresh = db.scalar(select(Person).where(Person.id == task.person_id))
            if person_fresh is None or person_fresh.status != "active":
                return None

            now = utc_now()
            media = MediaObject(
                storage_key=storage_key,
                media_type="detection_evidence",
                mime_type="image/jpeg",
                size_bytes=size_bytes,
                checksum=checksum,
                original_filename=None,
                duration_seconds=None,
                is_encrypted=True,
                is_active=True,
                created_at=now,
            )
            db.add(media)
            db.flush()

            det = Detection(
                person_id=task.person_id,
                case_ref_snapshot=case_ref_snap,
                camera_id=task.camera_id,
                location_id=loc_id,
                camera_code_snapshot=cam_code,
                camera_name_snapshot=cam_name,
                facility_snapshot=facility_name,
                location_path_snapshot=loc_path,
                processing_session_id=task.session_id,
                media_id=media.id,
                event_time=task.event_time,
                first_seen_at=task.first_seen_at,
                last_seen_at=task.last_seen_at,
                video_pts_ms_first=task.video_pts_ms,
                video_pts_ms_last=task.video_pts_ms,
                timestamp_source=task.timestamp_source,
                time_meta_json=dict(task.time_meta_json) if isinstance(task.time_meta_json, dict) else None,
                ingested_at=task.ingested_at,
                similarity_score=float(task.similarity_score),
                threshold_used=float(task.threshold_used),
                second_best_score=task.second_best_score,
                ambiguous=bool(task.ambiguous),
                uncertain=bool(task.uncertain),
                model_name=task.model_name,
                model_version=task.model_version,
                detector_version=task.detector_version,
                alignment_spec=task.alignment_spec,
                face_px=float(task.face_px),
                det_score=float(task.det_score),
                bbox_json=dict(task.bbox_json),
                sighting_count=1,
                evidence_replacements=0,
                review_status="pending",
                created_at=now,
                updated_at=now,
            )
            db.add(det)
            db.flush()
            self._upsert_track_and_link_sync(db, task, det)
            if self._before_commit_hook is not None:
                self._before_commit_hook(db, det, file_path)
            db.flush()
            result = {
                "detection_id": det.id,
                "media_id": media.id,
                "camera_id": det.camera_id,
                "camera_code_snapshot": det.camera_code_snapshot,
                "camera_name_snapshot": det.camera_name_snapshot,
                "location_path_snapshot": det.location_path_snapshot,
                "source_type": eff_src_type,
                "source_mode": eff_src_mode,
                "event_time": det.event_time,
                "uncertain": bool(det.uncertain),
                "ambiguous": bool(det.ambiguous),
                "person_id": det.person_id,
                "case_ref_snapshot": det.case_ref_snapshot,
                "similarity_score": det.similarity_score,
                "sighting_count": 1,
                "local_track_id": task.local_track_id,
                "track_conflict": bool(det.track_conflict),
                "dedup_updated": False,
            }

            # Same transaction via SQLite SAVEPOINT: suppressed cleanly when review_policy == 'off'
            try:
                from app.services import alert_service
                from app.services.analysis.settings_store import get_effective_review_policy  # noqa: PLC0415

                eff_review_policy = get_effective_review_policy(db, self._settings)
                should_create_alert = eff_review_policy in {"required", "optional"} or (
                    eff_review_policy == "uncertain_only"
                    and bool(det.uncertain or det.ambiguous or det.track_conflict)
                )
                if should_create_alert:
                    with db.begin_nested():
                        if self._before_alert_hook is not None:
                            self._before_alert_hook(db, det)
                        al_action, al_obj = alert_service._upsert_potential_match_alert_in_session(  # noqa: SLF001
                            db,
                            det=det,
                            settings=self._settings,
                        )
                    cams, facs, locs = alert_service._build_camera_meta_maps(db)  # noqa: SLF001
                    al_ctx = alert_service._camera_context(det.camera_id, cams, facs, locs, det)  # noqa: SLF001
                    result["alert_action"] = al_action
                    result["alert_id"] = al_obj.id
                    if al_action in {"created", "updated"}:
                        result["alert_ws_payload"] = {
                            "type": "alert_created" if al_action == "created" else "alert_updated",
                            "alert": alert_service.build_ws_notification_alert_payload(
                                al_obj, camera_ctx=al_ctx
                            ),
                        }
            except Exception:
                logger.exception(
                    "potential_match alert SAVEPOINT failed for detection_id=%s; committing detection without alert",
                    det.id,
                )
            return result

        try:
            with self._session_factory() as db:
                with short_sqlite_busy_timeout(db, 500):
                    result = run_with_sqlite_retry(
                        db,
                        _do_insert,
                        immediate=True,
                        stop_event=self._stop_event,
                    )
            if result is None:
                self._store.delete("detection_evidence", storage_key)
                return None

            self._dedup[dedup_key] = _DedupEntry(
                detection_id=result["detection_id"],
                media_id=result.pop("media_id"),
                session_id=task.session_id,
                local_track_id=task.local_track_id,
                first_event_time=task.event_time,
                first_pts_ms=task.video_pts_ms,
                first_seen_mono=task.seen_mono,
                last_event_time=task.event_time,
                last_pts_ms=task.video_pts_ms,
                last_seen_mono=task.seen_mono,
                best_score=float(result["similarity_score"]),
                best_face_px=float(task.face_px),
                evidence_replacements=0,
            )

            cam_code = str(result.pop("camera_code_snapshot", ""))
            cam_name = str(result.pop("camera_name_snapshot", ""))
            loc_path = str(result.pop("location_path_snapshot", ""))
            src_type_out = result.pop("source_type", None)
            src_mode_out = result.pop("source_mode", None) or task.source_mode
            _, src_label_out = derive_detection_source(src_type_out, src_mode_out)
            ev_dt = result.pop("event_time", None)
            is_elev = bool(
                result.pop("uncertain", False) or result.pop("ambiguous", False) or result["track_conflict"]
            )
            result["detection_ws_payload"] = {
                "type": "detection_created",
                "detection_id": int(result["detection_id"]),
                "detection_ref": f"DET-{int(result['detection_id']):06d}",
                "camera_id": int(result["camera_id"]),
                "camera_code": cam_code,
                "camera_name": cam_name,
                "location_path": loc_path,
                "source_type": src_type_out,
                "source_mode": src_mode_out,
                "source_label": src_label_out,
                "suppress_live_toast": bool(str(src_mode_out or "").upper() == "RECORDED"),
                "event_time": ev_dt.isoformat().replace("+00:00", "Z") if ev_dt is not None else None,
                "priority": "elevated" if is_elev else "normal",
            }
            from app.services import analytics_service  # noqa: PLC0415

            analytics_service.invalidate_dashboard_cache()
            return result
        except Exception:
            try:
                self._store.delete("detection_evidence", storage_key)
            except OSError:
                pass
            raise
