from __future__ import annotations

from camera_engine.daemon_executor import (
    OwnedDaemonExecutor,
    sleep_with_stop_event,
    stop_cooperative_worker,
)


class WorkerStoppedError(RuntimeError):
    """Raised internally to unwind a cooperative background tick on shutdown."""


__all__ = [
    "OwnedDaemonExecutor",
    "WorkerStoppedError",
    "sleep_with_stop_event",
    "stop_cooperative_worker",
]
