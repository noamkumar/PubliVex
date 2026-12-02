from __future__ import annotations

import asyncio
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


class FramePreviewHub:
    """In-memory bounded WS hub for /ws/frames/{camera_id} with separate frame drop-oldest & lossless control queues."""

    def __init__(
        self,
        *,
        ticket_ttl_seconds: int = 30,
        queue_maxsize: int = 2,
        ctrl_queue_maxsize: int = 64,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ticket_ttl_seconds = ticket_ttl_seconds
        self.queue_maxsize = queue_maxsize
        self.ctrl_queue_maxsize = ctrl_queue_maxsize
        self._clock = clock
        self._tickets: dict[str, FrameTicketRecord] = {}
        self._subscribers: dict[int, dict[str, _FrameSubscriber]] = {}

    def issue_ticket(self, *, user_id: int, username: str, camera_id: int) -> tuple[str, int]:
        now = self._clock()
        self._prune_expired_tickets(now)
        token = secrets.token_urlsafe(32)
        self._tickets[token] = FrameTicketRecord(
            user_id=user_id,
            username=username,
            camera_id=int(camera_id),
            expires_at=now + self.ticket_ttl_seconds,
        )
        return token, self.ticket_ttl_seconds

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

    def total_subscribers(self) -> int:
        return sum(len(subs) for subs in self._subscribers.values())

    def register_subscriber(
        self, camera_id: int, websocket: WebSocket, *, user_id: int
    ) -> _FrameSubscriber:
        cam_id = int(camera_id)
        sub_id = secrets.token_hex(8)
        sub = _FrameSubscriber(
            subscriber_id=sub_id,
            camera_id=cam_id,
            user_id=user_id,
            websocket=websocket,
            frame_queue=asyncio.Queue(maxsize=self.queue_maxsize),
            ctrl_queue=asyncio.Queue(maxsize=self.ctrl_queue_maxsize),
            wake_event=asyncio.Event(),
        )
        sub.sender_task = asyncio.create_task(self._writer_loop(sub))
        self._subscribers.setdefault(cam_id, {})[sub_id] = sub
        return sub

    def unregister_subscriber(self, camera_id: int, subscriber_id: str) -> None:
        cam_subs = self._subscribers.get(int(camera_id))
        if not cam_subs:
            return
        sub = cam_subs.pop(subscriber_id, None)
        if not cam_subs:
            self._subscribers.pop(int(camera_id), None)
        if sub is not None and sub.sender_task is not None and sub.sender_task is not asyncio.current_task():
            sub.sender_task.cancel()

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

    async def broadcast_analysis_result(self, camera_id: int, payload: dict[str, Any]) -> None:
        """Broadcast Phase 6 frame overlay metadata (analysis_result) to /ws/frames subscribers."""
        await self.broadcast_status(camera_id, payload)

    async def close_all(self) -> None:
        for cam_id in list(self._subscribers.keys()):
            subs = self._subscribers.pop(cam_id, {})
            for sub in subs.values():
                if sub.sender_task is not None:
                    sub.sender_task.cancel()
                try:
                    await sub.websocket.close(code=1001)
                except Exception:
                    pass
