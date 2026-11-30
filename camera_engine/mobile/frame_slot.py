from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class FrameSnapshot:
    """Latest decoded video frame plus server reception timestamps."""

    frame: Any
    captured_at_utc: datetime
    captured_monotonic: float
    sequence: int
    width: int | None
    height: int | None


class LatestFrameSlot:
    """Bounded size-1 slot holding only the newest decoded frame for a camera."""

    def __init__(self) -> None:
        self._latest: FrameSnapshot | None = None
        self._sequence: int = 0

    def put(
        self,
        frame: Any,
        *,
        captured_at_utc: datetime,
        captured_monotonic: float,
    ) -> FrameSnapshot:
        """Overwrite any previous frame with the newest frame."""
        self._sequence += 1
        width = getattr(frame, "width", None)
        height = getattr(frame, "height", None)
        snapshot = FrameSnapshot(
            frame=frame,
            captured_at_utc=captured_at_utc,
            captured_monotonic=captured_monotonic,
            sequence=self._sequence,
            width=int(width) if width is not None else None,
            height=int(height) if height is not None else None,
        )
        self._latest = snapshot
        return snapshot

    def get_latest(self) -> FrameSnapshot | None:
        """Return the latest frame snapshot without popping or buffering."""
        return self._latest

    @property
    def sequence(self) -> int:
        return self._sequence

    def clear(self) -> None:
        """Drop any retained frame reference."""
        self._latest = None
