from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass, field
import logging
import threading
import time
from typing import Any, Awaitable, Callable, Literal

from camera_engine.daemon_executor import stop_cooperative_worker
from camera_engine.frame_packet import FramePacket

logger = logging.getLogger(__name__)

BackpressurePolicy = Literal["drop_oldest", "block"]


class FrameConsumer(ABC):
    """Downstream async sink plugged into FrameBus (preview, stats, future detection in Phase 6)."""

    name: str
    policy: BackpressurePolicy = "drop_oldest"
    queue_maxsize: int = 4

    @abstractmethod
    async def on_frame(self, packet: FramePacket) -> None:
        """Process one normalized FramePacket."""

    async def on_session_ended(self, session_id: str, camera_id: int, reason: str) -> None:
        """Optional hook called when a source session finishes or stops."""


@dataclass(slots=True)
class _ConsumerRegistration:
    consumer: FrameConsumer
    queues: dict[str, asyncio.Queue[FramePacket]] = field(default_factory=dict)
    queue_order: list[str] = field(default_factory=list)
    cursor: int = 0
    wake_event: asyncio.Event | None = None
    worker_task: asyncio.Task[Any] | None = None
    drops_total: int = 0
    processed_total: int = 0
    errors_total: int = 0


class FrameBus:
    """Async per-consumer, per-session bounded queue router.

    Rules:
    - LIVE packets NEVER block waiting on slow consumers: oldest unread item in that
      session's queue for that consumer is dropped (drop_oldest) and counted.
    - RECORDED packets apply backpressure on consumers configured with policy='block':
      publish() awaits space in the bounded queue and never silently drops frames.
    - Consumers with policy='drop_oldest' (e.g., UI PreviewConsumer) never stall recorded or live sources.
    """

    def __init__(
        self,
        *,
        on_drop: Callable[[str, int, str], Awaitable[None] | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._consumers: dict[str, _ConsumerRegistration] = {}
        self._session_drops: dict[str, int] = {}
        self._consumer_session_drops: dict[tuple[str, str], int] = {}
        self._session_published: dict[str, int] = {}
        self._session_sample_times: dict[str, deque[float]] = {}
        self._ended_consumer_session_drops: OrderedDict[tuple[str, str], int] = OrderedDict()
        self._ended_session_published: OrderedDict[str, int] = OrderedDict()
        self._ended_session_sample_times: OrderedDict[str, deque[float]] = OrderedDict()
        self._on_drop = on_drop
        self._clock = clock
        self._started: bool = False
        self._stop_event = threading.Event()

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    def register_consumer(self, consumer: FrameConsumer) -> None:
        if consumer.name in self._consumers:
            raise ValueError(f"FrameConsumer '{consumer.name}' is already registered.")
        reg = _ConsumerRegistration(consumer=consumer)
        if self._started:
            self._start_consumer_task(reg)
        self._consumers[consumer.name] = reg

    def unregister_consumer(self, name: str) -> None:
        reg = self._consumers.pop(name, None)
        if reg is not None and reg.worker_task is not None:
            reg.worker_task.cancel()
            reg.worker_task = None

    def get_consumer(self, name: str) -> FrameConsumer | None:
        reg = self._consumers.get(name)
        return reg.consumer if reg else None

    def _start_consumer_task(self, reg: _ConsumerRegistration) -> None:
        if reg.wake_event is None:
            reg.wake_event = asyncio.Event()
        if reg.worker_task is None or reg.worker_task.done():
            reg.worker_task = asyncio.create_task(self._consumer_loop(reg))

    async def start(self) -> None:
        self._stop_event.clear()
        self._started = True
        for reg in self._consumers.values():
            self._start_consumer_task(reg)

    async def stop(self) -> None:
        self._started = False
        tasks: list[asyncio.Task[Any]] = []
        wake_events: list[asyncio.Event] = []
        for reg in self._consumers.values():
            if reg.wake_event is not None:
                wake_events.append(reg.wake_event)
            if reg.worker_task is not None:
                tasks.append(reg.worker_task)
                reg.worker_task = None
            reg.queues.clear()
            reg.queue_order.clear()
        for ev in wake_events:
            ev.set()
        await stop_cooperative_worker(
            stop_event=self._stop_event,
            tasks=tasks,
            executor=None,
            grace_seconds=0.35,
            cancel_timeout=0.35,
        )
        for reg in self._consumers.values():
            close_fn = getattr(reg.consumer, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    def _ensure_session_queue(self, reg: _ConsumerRegistration, session_id: str) -> asyncio.Queue[FramePacket]:
        q = reg.queues.get(session_id)
        if q is None:
            maxsize = max(1, int(getattr(reg.consumer, "queue_maxsize", 4) or 4))
            q = asyncio.Queue(maxsize=maxsize)
            reg.queues[session_id] = q
            reg.queue_order.append(session_id)
        return q

    async def _consumer_loop(self, reg: _ConsumerRegistration) -> None:
        assert reg.wake_event is not None
        try:
            while True:
                dispatched = False
                order_len = len(reg.queue_order)
                for offset in range(order_len):
                    idx = (reg.cursor + offset) % order_len
                    sid = reg.queue_order[idx]
                    q = reg.queues.get(sid)
                    if q is None or q.empty():
                        continue
                    pkt = q.get_nowait()
                    dispatched = True
                    reg.cursor = (idx + 1) % max(1, len(reg.queue_order))
                    try:
                        await reg.consumer.on_frame(pkt)
                        reg.processed_total += 1
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        reg.errors_total += 1
                        logger.exception(
                            "FrameConsumer '%s' failed handling frame camera_id=%s seq=%s",
                            reg.consumer.name,
                            pkt.camera_id,
                            pkt.seq,
                        )
                    finally:
                        q.task_done()
                    break

                if not dispatched:
                    reg.wake_event.clear()
                    # Double check before awaiting in case publish() ran just before clear()
                    if any(not q.empty() for q in reg.queues.values()):
                        reg.wake_event.set()
                        continue
                    await reg.wake_event.wait()
        except asyncio.CancelledError:
            raise

    async def publish(self, packet: FramePacket) -> dict[str, int]:
        """Deliver packet to all registered consumers according to source_mode + consumer policy."""
        if not self._started:
            await self.start()

        now_mono = self._clock()
        if packet.sampled_mono is None:
            object.__setattr__(packet, "sampled_mono", now_mono)
        self._session_published[packet.session_id] = self._session_published.get(packet.session_id, 0) + 1
        stimes = self._session_sample_times.get(packet.session_id)
        if stimes is None:
            stimes = deque(maxlen=4096)
            self._session_sample_times[packet.session_id] = stimes
        stimes.append(float(packet.sampled_mono))

        drops_this_call = 0
        for reg in list(self._consumers.values()):
            self._start_consumer_task(reg)
            q = self._ensure_session_queue(reg, packet.session_id)

            # Live and live-paced sources NEVER queue up latency or block: drop_oldest and count drops.
            effective_policy: BackpressurePolicy = (
                "drop_oldest"
                if (packet.source_mode == "LIVE" or packet.session_mode == "live_paced")
                else reg.consumer.policy
            )

            if effective_policy == "drop_oldest":
                if q.full():
                    try:
                        q.get_nowait()
                        q.task_done()
                        reg.drops_total += 1
                        self._session_drops[packet.session_id] = self._session_drops.get(packet.session_id, 0) + 1
                        ck = (reg.consumer.name, packet.session_id)
                        self._consumer_session_drops[ck] = self._consumer_session_drops.get(ck, 0) + 1
                        drops_this_call += 1
                    except asyncio.QueueEmpty:
                        pass
                q.put_nowait(packet)
            else:
                await q.put(packet)

            if reg.wake_event is not None:
                reg.wake_event.set()

        if drops_this_call and self._on_drop is not None:
            try:
                res = self._on_drop(packet.session_id, drops_this_call, packet.source_mode)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                logger.exception("FrameBus on_drop callback failed")

        return {
            "consumers": len(self._consumers),
            "dropped": drops_this_call,
            "session_dropped_total": self._session_drops.get(packet.session_id, 0),
        }

    async def drain_session(self, session_id: str, *, timeout: float = 5.0) -> None:
        """Wait until all queued packets for session_id are handled by consumers."""
        pending = []
        for reg in list(self._consumers.values()):
            q = reg.queues.get(session_id)
            if q is not None:
                pending.append(q.join())
        if not pending:
            return
        try:
            await asyncio.wait_for(asyncio.gather(*pending), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("Timed out draining FrameBus queues for session_id=%s", session_id)

    async def notify_session_ended(self, session_id: str, camera_id: int, reason: str, *, clear_queued: bool = False) -> None:
        if clear_queued:
            for reg in self._consumers.values():
                q = reg.queues.get(session_id)
                if q is not None:
                    while not q.empty():
                        try:
                            q.get_nowait()
                            q.task_done()
                            ck = (reg.consumer.name, session_id)
                            self._consumer_session_drops[ck] = self._consumer_session_drops.get(ck, 0) + 1
                            reg.drops_total += 1
                        except asyncio.QueueEmpty:
                            break
        # Persist ended counters before consumer teardown / dict cleanup
        if session_id in self._session_published:
            self._ended_session_published[session_id] = self._session_published[session_id]
            while len(self._ended_session_published) > 256:
                self._ended_session_published.popitem(last=False)
        if session_id in self._session_sample_times:
            self._ended_session_sample_times[session_id] = deque(self._session_sample_times[session_id], maxlen=4096)
            while len(self._ended_session_sample_times) > 256:
                self._ended_session_sample_times.popitem(last=False)
        for ck, dcount in list(self._consumer_session_drops.items()):
            if ck[1] == session_id:
                self._ended_consumer_session_drops[ck] = dcount
                while len(self._ended_consumer_session_drops) > 512:
                    self._ended_consumer_session_drops.popitem(last=False)

        for reg in list(self._consumers.values()):
            reg.queues.pop(session_id, None)
            if session_id in reg.queue_order:
                reg.queue_order.remove(session_id)
                reg.cursor = reg.cursor % max(1, len(reg.queue_order))
            try:
                await reg.consumer.on_session_ended(session_id, camera_id, reason)
            except Exception:
                logger.exception("Consumer '%s' on_session_ended failed", reg.consumer.name)

        self._session_drops.pop(session_id, None)
        self._session_published.pop(session_id, None)
        self._session_sample_times.pop(session_id, None)
        for ck in [k for k in self._consumer_session_drops if k[1] == session_id]:
            self._consumer_session_drops.pop(ck, None)

    def get_session_drops(self, session_id: str) -> int:
        return self._session_drops.get(session_id, 0)

    def get_consumer_session_drops(self, consumer_name: str, session_id: str) -> int:
        ck = (consumer_name, session_id)
        if ck in self._consumer_session_drops:
            return self._consumer_session_drops[ck]
        return self._ended_consumer_session_drops.get(ck, 0)

    def get_session_published(self, session_id: str) -> int:
        if session_id in self._session_published:
            return self._session_published[session_id]
        return self._ended_session_published.get(session_id, 0)

    def get_session_sample_times(self, session_id: str) -> deque[float]:
        if session_id in self._session_sample_times:
            return self._session_sample_times[session_id]
        return self._ended_session_sample_times.get(session_id, deque())

    def health_snapshot(self) -> dict[str, Any]:
        consumers_info: dict[str, Any] = {}
        for name, reg in self._consumers.items():
            consumers_info[name] = {
                "policy": reg.consumer.policy,
                "queue_maxsize": reg.consumer.queue_maxsize,
                "active_queues": len(reg.queues),
                "queued_frames": sum(q.qsize() for q in reg.queues.values()),
                "processed_total": reg.processed_total,
                "drops_total": reg.drops_total,
                "errors_total": reg.errors_total,
            }
        return {
            "consumer_count": len(self._consumers),
            "consumers": consumers_info,
        }
