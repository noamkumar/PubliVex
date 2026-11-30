from __future__ import annotations

from collections import deque
from datetime import datetime
import time
from typing import Callable


class SlidingWindowStats:
    """Tracks cumulative frame count, resolution, and sliding-window FPS."""

    def __init__(
        self,
        *,
        window_seconds: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.window_seconds = float(window_seconds)
        self._clock = clock
        self._samples: deque[float] = deque()
        self.frames_received: int = 0
        self.width: int | None = None
        self.height: int | None = None
        self.first_frame_at_mono: float | None = None
        self.last_frame_at_mono: float | None = None
        self.last_frame_at_utc: datetime | None = None

    def record_frame(
        self,
        *,
        width: int | None,
        height: int | None,
        captured_monotonic: float,
        captured_at_utc: datetime,
    ) -> None:
        """Record arrival of one decoded frame and prune stale samples."""
        self.frames_received += 1
        if width is not None:
            self.width = int(width)
        if height is not None:
            self.height = int(height)
        if self.first_frame_at_mono is None:
            self.first_frame_at_mono = captured_monotonic
        self.last_frame_at_mono = captured_monotonic
        self.last_frame_at_utc = captured_at_utc
        self._samples.append(captured_monotonic)
        self._prune(captured_monotonic)

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._samples and self._samples[0] < cutoff:
            self._samples.popleft()

    def fps(self, now: float | None = None) -> float:
        """Compute frames per second over the sliding window."""
        current = self._clock() if now is None else now
        self._prune(current)
        if len(self._samples) < 2 or self.first_frame_at_mono is None:
            return 0.0
        elapsed_since_first = max(current - self.first_frame_at_mono, 0.2)
        divisor = min(self.window_seconds, elapsed_since_first)
        return round(len(self._samples) / divisor, 2)
