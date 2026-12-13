from __future__ import annotations

import asyncio
from collections import deque
import copy
from dataclasses import dataclass
import logging
import secrets
import time
from typing import Any, Callable

from fastapi import WebSocket

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class FrameTicketRecord:
    user_id: int
    username: str
    camera_id: int
    expires_at: float
    auth_session_id: str | None = None


@dataclass(slots=True)
class _FrameSubscriber:
    subscriber_id: str
    camera_id: int
    user_id: int
    websocket: WebSocket
    frame_queue: asyncio.Queue[tuple[dict[str, Any], bytes]]
    ctrl_queue: asyncio.Queue[dict[str, Any]]
    wake_event: asyncio.Event
    sender_task: asyncio.Task[Any] | None = None
    auth_session_id: str | None = None
    can_view_biometric: bool = False
    include_frames: bool = True


class FramePreviewHub:
    """In-memory bounded WS hub for /ws/frames/{camera_id} with separate frame drop-oldest & lossless control queues."""

    def __init__(
        self,
        *,
        ticket_ttl_seconds: int = 30,
        queue_maxsize: int = 2,
        ctrl_queue_maxsize: int = 64,
        clock: Callable[[], float] = time.monotonic,
        overlay_config_getter: Callable[[], dict[str, bool]] | None = None,
        is_operational: bool = False,
        on_frame_subscriber_change: Callable[[int, bool], None] | None = None,
    ) -> None:
        self.ticket_ttl_seconds = ticket_ttl_seconds
        self.queue_maxsize = queue_maxsize
        self.ctrl_queue_maxsize = ctrl_queue_maxsize
        self._clock = clock
        self._overlay_config_getter = overlay_config_getter
        self._on_frame_subscriber_change = on_frame_subscriber_change
        self._is_operational = bool(is_operational)
        self._tickets: dict[str, FrameTicketRecord] = {}
        self._subscribers: dict[int, dict[str, _FrameSubscriber]] = {}
        self._recorded_overlays: dict[int, tuple[str | None, deque[dict[str, Any]]]] = {}

    def clear_camera_overlays(self, camera_id: int) -> None:
        self._recorded_overlays.pop(int(camera_id), None)

    def evict_person(self, person_id: int) -> int:
        """Downgrade any cached recorded overlay entries for a removed/erased person immediately."""
        pid = int(person_id)
        changed = 0
        for _cam_id, (_sess_id, buf) in list(self._recorded_overlays.items()):
            for payload in list(buf):
                faces = payload.get("faces")
                if not isinstance(faces, list):
                    continue
                for idx, face in enumerate(faces):
                    if not isinstance(face, dict):
                        continue
                    face_pid = face.get("person_id")
                    raw_cand_pid = face.get("_candidate_person_id")
                    cand = face.get("candidate") if isinstance(face.get("candidate"), dict) else None
                    cand_pid = cand.get("person_id") if cand else None
                    matches_pid = False
                    for candidate_pid in (face_pid, raw_cand_pid, cand_pid):
                        if candidate_pid is not None:
                            try:
                                if int(candidate_pid) == pid:
                                    matches_pid = True
                                    break
                            except (TypeError, ValueError):
                                continue
                    if matches_pid:
                        cleaned = dict(face)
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
                        faces[idx] = cleaned
                        changed += 1
        return changed

    def get_recorded_overlays(
        self,
        camera_id: int,
        *,
        can_view_biometric: bool,
        session_id: str | None = None,
    ) -> list[dict[str, Any]]:
        entry = self._recorded_overlays.get(int(camera_id))
        if entry is None:
            return []
        stored_sess_id, buf = entry
        if session_id and stored_sess_id and session_id != stored_sess_id:
            return []
        overlay_cfg = self._get_overlay_config()
        return [
            self._personalize_analysis_payload(
                item,
                can_view_biometric=can_view_biometric,
                overlay_cfg=overlay_cfg,
                is_operational=self._is_operational,
            )
            for item in buf
        ]

    def attach_overlay_config_getter(self, getter: Callable[[], dict[str, Any]]) -> None:
        self._overlay_config_getter = getter

    def _get_overlay_config(self) -> dict[str, Any]:
        if self._overlay_config_getter is not None:
            try:
                cfg = self._overlay_config_getter()
                if isinstance(cfg, dict):
                    return cfg
            except Exception:
                pass
        return {
            "show_names": False,
            "uncertain_shows_name": False,
            "show_score": False,
            "show_no_match_label": False,
            "show_landmarks": False,
            "overlay_style": "reference",
            "name_bar_size": "standard",
            "show_unregistered_boxes": False,
            "show_case_type_tag": False,
            "snapshot_draw_box": False,
        }

    def issue_ticket(
        self,
        *,
        user_id: int,
        username: str,
        camera_id: int,
        auth_session_id: str | None = None,
    ) -> tuple[str, int]:
        now = self._clock()
        self._prune_expired_tickets(now)
        token = secrets.token_urlsafe(32)
        self._tickets[token] = FrameTicketRecord(
            user_id=user_id,
            username=username,
            camera_id=int(camera_id),
            expires_at=now + self.ticket_ttl_seconds,
            auth_session_id=auth_session_id,
        )
        return token, self.ticket_ttl_seconds

    def invalidate_tickets_for_sessions(self, auth_session_ids: list[str] | set[str]) -> int:
        if not auth_session_ids:
            return 0
        target = set(auth_session_ids)
        removed = 0
        for tok in list(self._tickets.keys()):
            rec = self._tickets.get(tok)
            if rec is not None and rec.auth_session_id in target:
                self._tickets.pop(tok, None)
                removed += 1
        return removed

    def active_subscriber_sessions(self) -> set[tuple[int, str]]:
        pairs: set[tuple[int, str]] = set()
        for subs in self._subscribers.values():
            for sub in subs.values():
                if sub.auth_session_id:
                    pairs.add((sub.user_id, sub.auth_session_id))
        return pairs

    async def revoke_session_jtis(self, auth_session_ids: list[str] | set[str]) -> int:
        if not auth_session_ids:
            return 0
        target = set(auth_session_ids)
        self.invalidate_tickets_for_sessions(target)
        closed = 0
        for cam_id in list(self._subscribers.keys()):
            subs = self._subscribers.get(cam_id, {})
            for sub_id, sub in list(subs.items()):
                if sub.auth_session_id in target:
                    closed += 1
                    self.unregister_subscriber(cam_id, sub_id)
                    try:
                        await sub.websocket.close(code=1008)
                    except Exception:
                        pass
        return closed

    def consume_ticket(self, token: str | None, *, expected_camera_id: int) -> FrameTicketRecord | None:
        if not token:
            return None
        now = self._clock()
        self._prune_expired_tickets(now)
        record = self._tickets.pop(token, None)
        if record is None:
            return None
        if record.expires_at < now:
            return None
        if record.camera_id != int(expected_camera_id):
            return None
        return record

    def _prune_expired_tickets(self, now: float) -> None:
        expired = [tok for tok, rec in self._tickets.items() if rec.expires_at < now]
        for tok in expired:
            self._tickets.pop(tok, None)

    def has_subscribers(self, camera_id: int) -> bool:
        subs = self._subscribers.get(int(camera_id))
        return bool(subs)

    def has_frame_subscribers(self, camera_id: int) -> bool:
        subs = self._subscribers.get(int(camera_id))
        return any(s.include_frames for s in subs.values()) if subs else False

    def total_subscribers(self) -> int:
        return sum(len(subs) for subs in self._subscribers.values())

    def register_subscriber(
        self,
        camera_id: int,
        websocket: WebSocket,
        *,
        user_id: int,
        auth_session_id: str | None = None,
        can_view_biometric: bool = False,
        include_frames: bool = True,
    ) -> _FrameSubscriber:
        cam_id = int(camera_id)
        had_frames = self.has_frame_subscribers(cam_id)
        sub_id = secrets.token_hex(8)
        sub = _FrameSubscriber(
            subscriber_id=sub_id,
            camera_id=cam_id,
            user_id=user_id,
            websocket=websocket,
            frame_queue=asyncio.Queue(maxsize=self.queue_maxsize),
            ctrl_queue=asyncio.Queue(maxsize=self.ctrl_queue_maxsize),
            wake_event=asyncio.Event(),
            auth_session_id=auth_session_id,
            can_view_biometric=bool(can_view_biometric),
            include_frames=bool(include_frames),
        )
        sub.sender_task = asyncio.create_task(self._writer_loop(sub))
        self._subscribers.setdefault(cam_id, {})[sub_id] = sub
        if bool(include_frames) and not had_frames and self._on_frame_subscriber_change is not None:
            try:
                self._on_frame_subscriber_change(cam_id, True)
            except Exception:
                pass
        return sub

    def unregister_subscriber(self, camera_id: int, subscriber_id: str) -> None:
        cam_id = int(camera_id)
        cam_subs = self._subscribers.get(cam_id)
        if not cam_subs:
            return
        sub = cam_subs.pop(subscriber_id, None)
        if not cam_subs:
            self._subscribers.pop(cam_id, None)
        if sub is not None and sub.sender_task is not None and sub.sender_task is not asyncio.current_task():
            sub.sender_task.cancel()
        if sub is not None and sub.include_frames and not self.has_frame_subscribers(cam_id) and self._on_frame_subscriber_change is not None:
            try:
                self._on_frame_subscriber_change(cam_id, False)
            except Exception:
                pass

    def attach_subscriber_change_callback(self, cb: Callable[[int, bool], None] | None) -> None:
        self._on_frame_subscriber_change = cb

    async def _writer_loop(self, sub: _FrameSubscriber) -> None:
        try:
            while True:
                sent_any = False
                if not sub.frame_queue.empty():
                    meta, jpeg_bytes = sub.frame_queue.get_nowait()
                    await sub.websocket.send_json(meta)
                    await sub.websocket.send_bytes(jpeg_bytes)
                    sent_any = True

                if not sub.ctrl_queue.empty():
                    # Delay terminal processing_status slightly if another sampled frame is still queued.
                    nxt = sub.ctrl_queue._queue[0]  # noqa: SLF001
                    is_terminal_status = (
                        nxt.get("type") == "processing_status"
                        and nxt.get("event") in {"completed", "completed_with_errors", "stopped", "error", "failed"}
                    )
                    if not (is_terminal_status and not sub.frame_queue.empty()):
                        ctrl_msg = sub.ctrl_queue.get_nowait()
                        await sub.websocket.send_json(ctrl_msg)
                        sent_any = True

                if sent_any:
                    continue

                sub.wake_event.clear()
                if not sub.frame_queue.empty() or not sub.ctrl_queue.empty():
                    sub.wake_event.set()
                    continue
                await sub.wake_event.wait()
        except asyncio.CancelledError:
            raise
        except Exception:
            self.unregister_subscriber(sub.camera_id, sub.subscriber_id)
            try:
                await sub.websocket.close(code=1001)
            except Exception:
                pass

    async def broadcast_frame(self, camera_id: int, meta: dict[str, Any], jpeg_bytes: bytes) -> None:
        """Broadcast paired metadata + binary JPEG with drop-oldest per slow subscriber."""
        cam_subs = self._subscribers.get(int(camera_id))
        if not cam_subs:
            return
        for sub in list(cam_subs.values()):
            if not sub.include_frames:
                continue
            if sub.frame_queue.full():
                try:
                    sub.frame_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                sub.frame_queue.put_nowait((meta, jpeg_bytes))
                sub.wake_event.set()
            except asyncio.QueueFull:
                pass

    async def broadcast_status(self, camera_id: int, payload: dict[str, Any]) -> None:
        cam_subs = self._subscribers.get(int(camera_id))
        if not cam_subs:
            return
        for sub in list(cam_subs.values()):
            if sub.ctrl_queue.full():
                try:
                    sub.ctrl_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                sub.ctrl_queue.put_nowait(payload)
                sub.wake_event.set()
            except asyncio.QueueFull:
                pass

    @staticmethod
    def _sanitize_case_type(raw_val: Any) -> str | None:
        if raw_val is None:
            return None
        txt = str(raw_val).strip().lower()
        if not txt or "suspect" in txt:
            return None
        if txt in {"missing_child", "criminal", "other"}:
            return txt
        return None

    @staticmethod
    def _personalize_analysis_payload(
        payload: dict[str, Any],
        *,
        can_view_biometric: bool,
        overlay_cfg: dict[str, Any],
        is_operational: bool = False,
    ) -> dict[str, Any]:
        show_names = bool(overlay_cfg.get("show_names", False))
        uncertain_shows_name = (False if is_operational else bool(overlay_cfg.get("uncertain_shows_name", False)))
        show_landmarks = bool(overlay_cfg.get("show_landmarks", False))
        show_case_type_tag = bool(overlay_cfg.get("show_case_type_tag", False))
        allow_identity = bool(can_view_biometric)
        allow_name_label = allow_identity and show_names

        faces_out: list[dict[str, Any]] = []
        for raw_face in payload.get("faces") or []:
            if not isinstance(raw_face, dict):
                continue
            kind = str(raw_face.get("kind") or "no_match")
            face_item: dict[str, Any] = {
                "bbox_norm": raw_face.get("bbox_norm"),
                "kind": kind,
                "person_id": None,
                "label": None,
                "person_ref": None,
                "score": raw_face.get("score"),
                "uncertain": bool(raw_face.get("uncertain", False)),
                "ambiguous": bool(raw_face.get("ambiguous", False)),
                "local_track_id": raw_face.get("local_track_id"),
            }
            is_unc = bool(kind == "uncertain" or face_item["uncertain"] or face_item["ambiguous"])
            if kind == "candidate" and not is_unc and allow_identity:
                raw_pid = raw_face.get("person_id")
                if raw_pid is None:
                    raw_pid = raw_face.get("_candidate_person_id")
                if raw_pid is None and isinstance(raw_face.get("candidate"), dict):
                    raw_pid = raw_face["candidate"].get("person_id")
                if raw_pid is not None:
                    try:
                        face_item["person_id"] = int(raw_pid)
                    except (TypeError, ValueError):
                        face_item["person_id"] = None
                if allow_name_label:
                    face_item["label"] = raw_face.get("_candidate_display_name") or raw_face.get("label")
                ref = raw_face.get("_candidate_person_ref") or raw_face.get("person_ref") or raw_face.get("case_ref")
                face_item["person_ref"] = ref
                face_item["case_ref"] = ref
                if show_case_type_tag:
                    ctype = FramePreviewHub._sanitize_case_type(
                        raw_face.get("_candidate_case_type") or raw_face.get("case_type")
                    )
                    if ctype:
                        face_item["case_type"] = ctype
            elif kind == "uncertain" and allow_identity and allow_name_label and uncertain_shows_name:
                face_item["label"] = raw_face.get("_candidate_display_name") or raw_face.get("label")
                ref = raw_face.get("_candidate_person_ref") or raw_face.get("person_ref") or raw_face.get("case_ref")
                face_item["person_ref"] = ref
                face_item["case_ref"] = ref
                if show_case_type_tag:
                    ctype = FramePreviewHub._sanitize_case_type(
                        raw_face.get("_candidate_case_type") or raw_face.get("case_type")
                    )
                    if ctype:
                        face_item["case_type"] = ctype
            if show_landmarks:
                lms = raw_face.get("landmarks_norm") or raw_face.get("landmarks")
                face_item["landmarks"] = lms
                face_item["landmarks_norm"] = lms
            faces_out.append(face_item)

        out = {
            k: v
            for k, v in payload.items()
            if k != "faces"
        }
        out["faces"] = faces_out
        return out

    async def broadcast_analysis_result(self, camera_id: int, payload: dict[str, Any]) -> None:
        """Broadcast Phase 10B per-client personalized analysis_result overlays to /ws/frames subscribers."""
        cam_id = int(camera_id)
        if payload.get("video_time_ms") is not None:
            sess_id = str(payload.get("session_id") or "") or None
            existing = self._recorded_overlays.get(cam_id)
            if existing is None or (sess_id is not None and existing[0] != sess_id):
                buf: deque[dict[str, Any]] = deque(maxlen=800)
                self._recorded_overlays[cam_id] = (sess_id, buf)
            else:
                buf = existing[1]
            buf.append(copy.deepcopy(payload))

        cam_subs = self._subscribers.get(cam_id)
        if not cam_subs:
            return
        overlay_cfg = self._get_overlay_config()
        for sub in list(cam_subs.values()):
            personalized = self._personalize_analysis_payload(
                payload,
                can_view_biometric=sub.can_view_biometric,
                overlay_cfg=overlay_cfg,
                is_operational=self._is_operational,
            )
            if sub.ctrl_queue.full():
                try:
                    sub.ctrl_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                sub.ctrl_queue.put_nowait(personalized)
                sub.wake_event.set()
            except asyncio.QueueFull:
                pass

    async def close_all(self) -> None:
        self._recorded_overlays.clear()
        for cam_id in list(self._subscribers.keys()):
            subs = self._subscribers.pop(cam_id, {})
            for sub in subs.values():
                if sub.sender_task is not None:
                    sub.sender_task.cancel()
                try:
                    await sub.websocket.close(code=1001)
                except Exception:
                    pass
