from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

import numpy as np


@dataclass(frozen=True, slots=True)
class FramePacket:
    """Normalized sampled video frame emitted by all Phase 5 ingestion sources."""

    camera_id: int
    camera_code: str
    source_type: Literal["CCTV", "MOBILE"]
    source_mode: Literal["LIVE", "RECORDED"]
    session_id: str
    seq: int
    captured_at: datetime
    video_pts_ms: float | None
    frame_bgr: np.ndarray
    width: int
    height: int
    original_width: int
    original_height: int
    timestamp_known: bool
    timestamp_source: str = "server_receive"
    read_at: datetime | None = None
    received_at: datetime | None = None
    sampled_mono: float | None = None
    session_mode: Literal["batch", "live_paced"] = "batch"

    def __post_init__(self) -> None:
        if self.captured_at.tzinfo is None:
            raise ValueError("FramePacket.captured_at must be timezone-aware.")
        object.__setattr__(self, "captured_at", self.captured_at.astimezone(timezone.utc))
        if self.read_at is not None:
            if self.read_at.tzinfo is None:
                raise ValueError("FramePacket.read_at must be timezone-aware.")
            object.__setattr__(self, "read_at", self.read_at.astimezone(timezone.utc))
        if self.received_at is not None:
            if self.received_at.tzinfo is None:
                raise ValueError("FramePacket.received_at must be timezone-aware.")
            object.__setattr__(self, "received_at", self.received_at.astimezone(timezone.utc))

        if self.seq < 1:
            raise ValueError("FramePacket.seq must be >= 1.")
        if not isinstance(self.frame_bgr, np.ndarray):
            raise TypeError("FramePacket.frame_bgr must be a numpy ndarray.")
        if self.frame_bgr.ndim != 3 or self.frame_bgr.shape[2] != 3 or self.frame_bgr.dtype != np.uint8:
            raise ValueError(
                f"FramePacket.frame_bgr must have shape (H, W, 3) and dtype uint8, got {self.frame_bgr.shape} {self.frame_bgr.dtype}."
            )
        if self.frame_bgr.shape[1] != self.width or self.frame_bgr.shape[0] != self.height:
            raise ValueError("FramePacket width/height must match frame_bgr shape.")
