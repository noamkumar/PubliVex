from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any, Awaitable, Callable

from camera_engine.daemon_executor import OwnedDaemonExecutor, sleep_with_stop_event, stop_cooperative_worker
from camera_engine.frame_bus import FrameBus
from camera_engine.frame_packet import FramePacket
from camera_engine.frame_processor import MotionOnsetDetector, av_frame_to_bgr, normalize_bgr_frame, utc_now
from camera_engine.mobile.gateway import MobileStreamManager

logger = logging.getLogger(__name__)


def _decode_and_normalize_av_frame(frame: Any, max_frame_side: int) -> tuple[Any, int, int, int, int]:
    orig_w_hint = int(getattr(frame, "width", 0) or 0)
    orig_h_hint = int(getattr(frame, "height", 0) or 0)
    has_reformat = callable(getattr(frame, "reformat", None))
    bgr_raw = av_frame_to_bgr(frame, max_side=max_frame_side) if has_reformat else av_frame_to_bgr(frame)
    out, w, h, orig_w, orig_h = normalize_bgr_frame(bgr_raw, max_side=max_frame_side)
    if has_reformat and orig_w_hint > 0 and orig_h_hint > 0 and max(orig_w_hint, orig_h_hint) > int(max_frame_side):
        orig_w, orig_h = orig_w_hint, orig_h_hint
    return out, w, h, orig_w, orig_h


class MobileSlotSampler:
    """In-process sampler reading Phase 3 LatestFrameSlot for MOBILE+LIVE cameras.

    Runs in the parent FastAPI process (deliberate Phase 5 exception vs child worker) because
    aiortc holds active peer-connection frames in parent memory; converts/resizes frames in
    asyncio.to_thread and pushes normalized FramePackets into the shared FrameBus.
    """

    def __init__(
        self,
        *,
        camera_id: int,
        camera_code: str,
        session_id: str,
        sample_fps: float,
        max_frame_side: int,
        gateway: MobileStreamManager,
        frame_bus: FrameBus,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        on_frame_sampled: Callable[[int, float], None] | None = None,
    ) -> None:
        self.camera_id = camera_id
        self.camera_code = camera_code
        self.session_id = session_id
        self.sample_fps = float(sample_fps)
        self.max_frame_side = int(max_frame_side)
        self._gateway = gateway
        self._frame_bus = frame_bus
        self._on_status = on_status
        self._on_frame_sampled = on_frame_sampled

        self._stop_event = asyncio.Event()
        self._thread_stop_event = threading.Event()
        self._executor: OwnedDaemonExecutor | None = None
        self._task: asyncio.Task[Any] | None = None
        self.frames_decoded: int = 0
        self.frames_sampled: int = 0
        self._end_reason: str = "user_stopped"

    @property
    def stop_event(self) -> threading.Event:
        return self._thread_stop_event

    def _ensure_executor(self) -> OwnedDaemonExecutor:
        if self._executor is None or self._executor.is_shutdown:
            self._executor = OwnedDaemonExecutor(
                max_workers=1,
                thread_name_prefix=f"mobile-sampler-{self.camera_id}",
            )
        return self._executor

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._thread_stop_event.clear()
            self._ensure_executor()
            self._task = asyncio.create_task(self._run_loop(), name=f"mobile-sampler-{self.camera_id}")

    async def stop(self, *, reason: str = "user_stopped") -> None:
        self._end_reason = reason
        await stop_cooperative_worker(
            stop_event=self._thread_stop_event,
            async_stop_event=self._stop_event,
            task=self._task,
            executor=self._executor,
            grace_seconds=0.5,
            cancel_timeout=0.4,
        )
        self._task = None
        self._executor = None

    async def _run_loop(self) -> None:
        interval = 1.0 / max(0.2, self.sample_fps)
        poll_wait = min(0.015, max(0.005, interval * 0.1))
        motion_onset = MotionOnsetDetector(sample_fps=self.sample_fps)
        next_due = time.monotonic()
        last_slot_obj: Any = None
        last_slot_seq = 0
        last_reported_state: str | None = None

        try:
            while not self._stop_event.is_set():
                sampled_now = False
                sess_info = self._gateway.get_session_info(self.camera_id)
                slot = self._gateway.get_frame_slot(self.camera_id)

                if sess_info is None or slot is None:
                    last_slot_obj = None
                    last_slot_seq = 0
                    if last_reported_state != "waiting_for_source":
                        last_reported_state = "waiting_for_source"
                        await self._on_status(
                            {
                                "event": "status",
                                "camera_id": self.camera_id,
                                "session_id": self.session_id,
                                "status": "waiting_for_source",
                                "message": "Waiting for mobile camera publisher...",
                            }
                        )
                    await sleep_with_stop_event(self._stop_event, self._thread_stop_event, min(0.2, interval))
                    continue

                if slot is not last_slot_obj:
                    last_slot_obj = slot
                    last_slot_seq = 0
                    motion_onset.reset()

                gw_state = sess_info.get("state")
                self.frames_decoded = int(sess_info.get("frames_received") or self.frames_decoded)

                if gw_state == "reconnecting":
                    if last_reported_state != "reconnecting":
                        last_reported_state = "reconnecting"
                        await self._on_status(
                            {
                                "event": "status",
                                "camera_id": self.camera_id,
                                "session_id": self.session_id,
                                "status": "reconnecting",
                                "camera_status": "offline",
                                "message": "Reconnecting",
                            }
                        )
                elif gw_state == "connecting":
                    if last_reported_state != "waiting_for_source":
                        last_reported_state = "waiting_for_source"
                        await self._on_status(
                            {
                                "event": "status",
                                "camera_id": self.camera_id,
                                "session_id": self.session_id,
                                "status": "waiting_for_source",
                                "message": "Waiting for mobile camera frames...",
                            }
                        )
                elif gw_state == "connected":
                    if last_reported_state != "running":
                        last_reported_state = "running"
                        await self._on_status(
                            {
                                "event": "status",
                                "camera_id": self.camera_id,
                                "session_id": self.session_id,
                                "status": "running",
                                "message": "Mobile live stream active",
                            }
                        )

                snap = slot.get_latest()
                now_mono = time.monotonic()
                due_timer = (
                    snap is not None
                    and snap.sequence > last_slot_seq
                    and gw_state == "connected"
                    and now_mono >= next_due
                )
                due_burst = (
                    not due_timer
                    and snap is not None
                    and snap.sequence > last_slot_seq
                    and gw_state == "connected"
                    and motion_onset.should_burst(snap.frame, now_mono)
                )
                if due_timer or due_burst:
                    last_slot_seq = snap.sequence
                    sampled_now = True
                    executor = self._ensure_executor()
                    norm_bgr, w, h, orig_w, orig_h = await executor.run(
                        _decode_and_normalize_av_frame, snap.frame, self.max_frame_side
                    )
                    if self._thread_stop_event.is_set():
                        break
                    self.frames_sampled += 1
                    sample_mono = time.monotonic()
                    motion_onset.record_emitted(norm_bgr, sample_mono)
                    if self._on_frame_sampled is not None:
                        self._on_frame_sampled(self.frames_sampled, sample_mono)
                    pkt = FramePacket(
                        camera_id=self.camera_id,
                        camera_code=self.camera_code,
                        source_type="MOBILE",
                        source_mode="LIVE",
                        session_id=self.session_id,
                        seq=self.frames_sampled,
                        captured_at=snap.captured_at_utc,
                        video_pts_ms=None,
                        frame_bgr=norm_bgr,
                        width=w,
                        height=h,
                        original_width=orig_w,
                        original_height=orig_h,
                        timestamp_known=True,
                        timestamp_source="server_receive",
                        read_at=snap.captured_at_utc,
                        received_at=utc_now(),
                        sampled_mono=sample_mono,
                    )
                    await self._frame_bus.publish(pkt)
                    next_due = (sample_mono + interval) if due_burst else max(sample_mono, next_due + interval)

                now_after = time.monotonic()
                if sampled_now:
                    sleep_time = min(0.035, max(0.005, next_due - now_after))
                elif now_after < next_due:
                    sleep_time = min(0.035, max(0.005, next_due - now_after))
                else:
                    sleep_time = poll_wait
                await sleep_with_stop_event(self._stop_event, self._thread_stop_event, sleep_time)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("MobileSlotSampler error camera_id=%s", self.camera_id)
            await self._on_status(
                {
                    "event": "error",
                    "camera_id": self.camera_id,
                    "session_id": self.session_id,
                    "code": "MOBILE_SAMPLER_ERROR",
                    "message": str(exc)[:300] or "Mobile stream sampler failed.",
                }
            )
            return

        await self._on_status(
            {
                "event": "stopped",
                "camera_id": self.camera_id,
                "session_id": self.session_id,
                "reason": self._end_reason,
                "frames_decoded": self.frames_decoded,
                "frames_sampled": self.frames_sampled,
                "timestamp_anomalies": 0,
            }
        )
