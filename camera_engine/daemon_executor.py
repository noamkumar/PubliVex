from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import Future
import queue
import threading
from typing import Any, TypeVar

_T = TypeVar("_T")


class OwnedDaemonExecutor:
    """Bounded worker pool using daemon threads excluded from Python's default atexit join.

    Unlike asyncio's default executor (concurrent.futures.ThreadPoolExecutor), worker
    threads created here are daemonized and never registered in _threads_queues, so an
    external C call or stuck sleep inside a background tick cannot freeze interpreter exit.
    """

    def __init__(
        self,
        *,
        max_workers: int = 1,
        thread_name_prefix: str = "publivex-worker",
    ) -> None:
        self._max_workers = max(1, int(max_workers))
        self._prefix = thread_name_prefix
        self._lock = threading.Lock()
        self._queue: queue.SimpleQueue[tuple[Future[Any], Callable[..., Any], tuple[Any, ...], dict[str, Any]] | None] = (
            queue.SimpleQueue()
        )
        self._threads: list[threading.Thread] = []
        self._shutdown = False
        self._thread_seq = 0

    @property
    def is_shutdown(self) -> bool:
        with self._lock:
            return self._shutdown

    @property
    def active_threads_count(self) -> int:
        with self._lock:
            return sum(1 for t in self._threads if t.is_alive())

    def _ensure_workers_locked(self) -> None:
        alive = [t for t in self._threads if t.is_alive()]
        self._threads = alive
        if len(alive) < self._max_workers:
            self._thread_seq += 1
            t = threading.Thread(
                target=self._worker_loop,
                name=f"{self._prefix}-{self._thread_seq}",
                daemon=True,
            )
            t.start()
            self._threads.append(t)

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            fut, fn, args, kwargs = item
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                res = fn(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001
                if not fut.done():
                    fut.set_exception(exc)
            else:
                if not fut.done():
                    fut.set_result(res)

    def submit(self, fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> Future[_T]:
        with self._lock:
            if self._shutdown:
                raise RuntimeError("OwnedDaemonExecutor has been shut down")
            fut: Future[_T] = Future()
            self._ensure_workers_locked()
            self._queue.put((fut, fn, args, kwargs))
            return fut

    async def run(self, fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
        fut = self.submit(fn, *args, **kwargs)
        return await asyncio.wrap_future(fut)

    def shutdown(self, wait: bool = False, *, cancel_futures: bool = True) -> None:
        with self._lock:
            self._shutdown = True
            if cancel_futures:
                while True:
                    try:
                        item = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    if item is not None:
                        item[0].cancel()
            threads = [t for t in self._threads if t.is_alive()]
            for _ in range(max(len(threads), self._max_workers)):
                self._queue.put(None)
        if wait:
            for t in threads:
                t.join()


async def sleep_with_stop_event(
    async_stop_event: asyncio.Event | None,
    thread_stop_event: threading.Event,
    seconds: float,
) -> bool:
    """Sleep up to ``seconds`` returning True early if stop was signaled."""
    if thread_stop_event.is_set():
        return True
    if async_stop_event is not None and async_stop_event.is_set():
        return True
    delay = max(0.0, float(seconds))
    if delay <= 0.0:
        return thread_stop_event.is_set()
    if async_stop_event is not None:
        try:
            await asyncio.wait_for(async_stop_event.wait(), timeout=delay)
            return True
        except asyncio.TimeoutError:
            return thread_stop_event.is_set()
    await asyncio.sleep(delay)
    return thread_stop_event.is_set()


async def stop_cooperative_worker(
    *,
    stop_event: threading.Event,
    task: asyncio.Task[Any] | None = None,
    tasks: list[asyncio.Task[Any]] | None = None,
    executor: OwnedDaemonExecutor | None = None,
    async_stop_event: asyncio.Event | None = None,
    grace_seconds: float = 0.75,
    cancel_timeout: float = 0.5,
) -> None:
    """Signal cooperative stop, wait briefly, cancel task(s) if stalled, and detach daemon executor."""
    stop_event.set()
    if async_stop_event is not None:
        async_stop_event.set()

    target_tasks: list[asyncio.Task[Any]] = []
    if task is not None:
        target_tasks.append(task)
    if tasks:
        target_tasks.extend(tasks)

    pending = [t for t in target_tasks if not t.done()]
    if pending and grace_seconds > 0.0:
        await asyncio.wait(pending, timeout=grace_seconds)
        pending = [t for t in target_tasks if not t.done()]

    if pending:
        for t in pending:
            t.cancel()
        await asyncio.wait(pending, timeout=max(0.1, cancel_timeout))

    for t in target_tasks:
        if t.done() and not t.cancelled():
            try:
                _ = t.exception()
            except Exception:
                pass

    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)
