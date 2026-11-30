from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
import secrets
import time
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class WsTicketRecord:
    user_id: int
    username: str
    purpose: str  # "status" | "mobile"
    session_id: str | None
    expires_at: float


@dataclass(slots=True)
class _StatusSubscriber:
    subscriber_id: str
    user_id: int
    websocket: WebSocket
    queue: asyncio.Queue[dict[str, Any]]
    sender_task: asyncio.Task[Any] | None = None


@dataclass(slots=True)
class _MobileControlSubscriber:
    socket_id: str
    user_id: int
    websocket: WebSocket


class StatusHub:
    """In-memory WebSocket broadcaster and single-use ticket store for Phase 3.

    Enforces bounded per-subscriber queues and disconnects slow consumers rather than
    buffering telemetry unboundedly. Coalesces high-frequency stats samples per camera.
    """

    def __init__(
        self,
        *,
        ticket_ttl_seconds: int = 30,
        stats_coalesce_seconds: float = 2.0,
        queue_maxsize: int = 64,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ticket_ttl_seconds = ticket_ttl_seconds
        self.stats_coalesce_seconds = stats_coalesce_seconds
        self.queue_maxsize = queue_maxsize
        self._clock = clock

        self._tickets: dict[str, WsTicketRecord] = {}
        self._status_subscribers: dict[str, _StatusSubscriber] = {}
        self._mobile_sockets: dict[str, list[_MobileControlSubscriber]] = {}
        self._last_stats_sent: dict[int, float] = {}

    def issue_ticket(
        self,
        *,
        user_id: int,
        username: str,
        purpose: str,
        session_id: str | None = None,
    ) -> str:
        """Issue a single-use, short-TTL WebSocket ticket. Never log ticket strings."""
        now = self._clock()
        self._prune_expired_tickets(now)
        token = secrets.token_urlsafe(32)
        self._tickets[token] = WsTicketRecord(
            user_id=user_id,
            username=username,
            purpose=purpose,
            session_id=session_id,
            expires_at=now + self.ticket_ttl_seconds,
        )
        return token

    def consume_ticket(
        self,
        ticket: str | None,
        *,
        expected_purpose: str,
        expected_session_id: str | None = None,
    ) -> WsTicketRecord | None:
        """Atomically consume a WebSocket ticket once if valid, unexpired, and matching scope."""
        now = self._clock()
        self._prune_expired_tickets(now)
        if not ticket:
            return None
        record = self._tickets.pop(ticket, None)
        if record is None:
            return None
        if record.expires_at < now:
            return None
        if record.purpose != expected_purpose:
            return None
        if expected_purpose == "mobile" and expected_session_id is not None:
            if record.session_id != expected_session_id:
                return None
        return record

    def _prune_expired_tickets(self, now: float) -> None:
        expired = [tok for tok, rec in self._tickets.items() if rec.expires_at < now]
        for tok in expired:
            self._tickets.pop(tok, None)

    def register_status_subscriber(self, websocket: WebSocket, *, user_id: int) -> _StatusSubscriber:
        sub_id = secrets.token_hex(8)
        sub = _StatusSubscriber(
            subscriber_id=sub_id,
            user_id=user_id,
            websocket=websocket,
            queue=asyncio.Queue(maxsize=self.queue_maxsize),
        )
        sub.sender_task = asyncio.create_task(self._status_writer_loop(sub))
        self._status_subscribers[sub_id] = sub
        return sub

    def unregister_status_subscriber(self, subscriber_id: str) -> None:
        sub = self._status_subscribers.pop(subscriber_id, None)
        if sub is not None and sub.sender_task is not None and sub.sender_task is not asyncio.current_task():
            sub.sender_task.cancel()

    async def _status_writer_loop(self, sub: _StatusSubscriber) -> None:
        try:
            while True:
                payload = await sub.queue.get()
                await sub.websocket.send_json(payload)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._status_subscribers.pop(sub.subscriber_id, None)
            try:
                await sub.websocket.close(code=1001)
            except Exception:
                pass

    async def broadcast_status(self, payload: dict[str, Any]) -> None:
        """Push payload to all /ws/status subscribers; disconnect any client whose bounded queue fills."""
        slow_ids: list[str] = []
        for sub_id, sub in list(self._status_subscribers.items()):
            try:
                sub.queue.put_nowait(payload)
            except asyncio.QueueFull:
                slow_ids.append(sub_id)

        for sub_id in slow_ids:
            sub = self._status_subscribers.pop(sub_id, None)
            if sub is not None:
                logger.warning("Disconnecting slow /ws/status subscriber user_id=%s", sub.user_id)
                if sub.sender_task is not None:
                    sub.sender_task.cancel()
                try:
                    await sub.websocket.close(code=1008)
                except Exception:
                    pass

    async def maybe_broadcast_stats(self, camera_id: int, camera_payload: dict[str, Any]) -> bool:
        """Broadcast coalesced stream stats at most once every stats_coalesce_seconds per camera."""
        now = self._clock()
        last = self._last_stats_sent.get(camera_id)
        if last is not None and (now - last) < self.stats_coalesce_seconds:
            return False
        self._last_stats_sent[camera_id] = now
        await self.broadcast_status(camera_payload)
        return True

    def register_mobile_socket(self, session_id: str, websocket: WebSocket, *, user_id: int) -> str:
        socket_id = secrets.token_hex(8)
        entry = _MobileControlSubscriber(socket_id=socket_id, user_id=user_id, websocket=websocket)
        self._mobile_sockets.setdefault(session_id, []).append(entry)
        return socket_id

    def unregister_mobile_socket(self, session_id: str, socket_id: str) -> None:
        entries = self._mobile_sockets.get(session_id)
        if not entries:
            return
        remaining = [item for item in entries if item.socket_id != socket_id]
        if remaining:
            self._mobile_sockets[session_id] = remaining
        else:
            self._mobile_sockets.pop(session_id, None)

    async def notify_mobile_session(self, session_id: str, payload: dict[str, Any], *, close_socket: bool = False) -> None:
        entries = list(self._mobile_sockets.get(session_id, []))
        for entry in entries:
            try:
                await entry.websocket.send_json(payload)
            except Exception:
                self.unregister_mobile_socket(session_id, entry.socket_id)
                continue
            if close_socket:
                self.unregister_mobile_socket(session_id, entry.socket_id)
                try:
                    await entry.websocket.close(code=1000)
                except Exception:
                    pass

    async def close_all(self) -> None:
        for sub_id in list(self._status_subscribers.keys()):
            sub = self._status_subscribers.pop(sub_id, None)
            if sub is not None:
                if sub.sender_task is not None:
                    sub.sender_task.cancel()
                try:
                    await sub.websocket.close(code=1001)
                except Exception:
                    pass

        for session_id in list(self._mobile_sockets.keys()):
            for entry in self._mobile_sockets.pop(session_id, []):
                try:
                    await entry.websocket.close(code=1001)
                except Exception:
                    pass
