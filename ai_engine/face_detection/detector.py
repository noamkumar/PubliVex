from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Any

import numpy as np


@dataclass(frozen=True, slots=True)
class DetectedFace:
    bbox: tuple[float, float, float, float]
    det_score: float
    landmarks: list[tuple[float, float]]
    face_px: float
    area: float


def file_sha256_prefix(path: str | Path, length: int = 12) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:length]


class SCRFDDetectorWrapper:
    """Wraps the InsightFace detection module (SCRFD family)."""

    def __init__(self, det_model: Any, *, pack_name: str) -> None:
        self._det_model = det_model
        model_file = getattr(det_model, "model_file", None) or "scrfd"
        stem = Path(str(model_file)).stem
        self.detector_name = f"{pack_name}/{stem}"
        if model_file and Path(str(model_file)).is_file():
            self.detector_version = f"{pack_name}-{file_sha256_prefix(model_file)}"
        else:
            self.detector_version = f"{pack_name}-unknown"
        try:
            self.providers_in_use = list(det_model.session.get_providers())
        except Exception:
            self.providers_in_use = []

    def detect(
        self,
        bgr_image: np.ndarray,
        *,
        input_size: tuple[int, int] | None = None,
    ) -> list[DetectedFace]:
        if input_size is not None:
            bboxes, kpss = self._det_model.detect(
                bgr_image, input_size=input_size, max_num=0, metric="default"
            )
        else:
            bboxes, kpss = self._det_model.detect(bgr_image, max_num=0, metric="default")
        if bboxes is None or len(bboxes) == 0:
            return []

        results: list[DetectedFace] = []
        for idx in range(bboxes.shape[0]):
            x1, y1, x2, y2, score = (float(v) for v in bboxes[idx, :5])
            kps = kpss[idx] if kpss is not None else None
            if kps is None or len(kps) != 5:
                continue
            pts = [(float(p[0]), float(p[1])) for p in kps]
            w = max(0.0, x2 - x1)
            h = max(0.0, y2 - y1)
            results.append(
                DetectedFace(
                    bbox=(x1, y1, x2, y2),
                    det_score=score,
                    landmarks=pts,
                    face_px=min(w, h),
                    area=w * h,
                )
            )
        results.sort(key=lambda item: item.area, reverse=True)
        return results
