from __future__ import annotations

from dataclasses import dataclass
import hashlib
import inspect
import math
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


def compute_rectangular_det_size(width: int, height: int, target_size: int) -> tuple[int, int]:
    """Compute stride-32 aligned (W, H) input size preserving aspect ratio to eliminate black-bar CNN waste."""
    long_side = max(128, ((int(target_size) + 15) // 32) * 32)
    w = int(width)
    h = int(height)
    if w <= 0 or h <= 0:
        return (long_side, long_side)
    if w >= h:
        in_h = int(math.ceil((long_side * (h / float(w))) / 32.0)) * 32
        return (long_side, max(128, min(long_side, in_h)))
    in_w = int(math.ceil((long_side * (w / float(h))) / 32.0)) * 32
    return (max(128, min(long_side, in_w)), long_side)


def _bbox_iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    denom = area_a + area_b - inter
    return float(inter / denom) if denom > 0.0 else 0.0


def merge_tile_detections(
    primary: list[DetectedFace],
    extra: list[DetectedFace],
    *,
    iou_thresh: float = 0.45,
) -> list[DetectedFace]:
    """Deduplicate detections across multi-scale crops via confidence-ordered IoU NMS."""
    combined = list(primary) + list(extra)
    if len(combined) <= 1:
        return combined
    combined.sort(key=lambda f: float(f.det_score), reverse=True)
    kept: list[DetectedFace] = []
    for cand in combined:
        if any(_bbox_iou(cand.bbox, prev.bbox) >= iou_thresh for prev in kept):
            continue
        kept.append(cand)
    kept.sort(key=lambda item: item.area, reverse=True)
    return kept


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
        try:
            self._detect_params = set(inspect.signature(det_model.detect).parameters.keys())
        except (TypeError, ValueError):
            self._detect_params = set()

    def detect(
        self,
        bgr_image: np.ndarray,
        *,
        input_size: tuple[int, int] | None = None,
        det_thresh: float | None = None,
    ) -> list[DetectedFace]:
        kwargs: dict[str, Any] = {"max_num": 0, "metric": "default"}
        if input_size is not None and "input_size" in self._detect_params:
            kwargs["input_size"] = input_size
        if det_thresh is not None and "det_thresh" in self._detect_params:
            kwargs["det_thresh"] = float(det_thresh)
        bboxes, kpss = self._det_model.detect(bgr_image, **kwargs)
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

    def detect_multiscale(
        self,
        bgr_image: np.ndarray,
        *,
        input_size: tuple[int, int] | None = None,
        det_thresh: float | None = None,
        tile_mode: str = "empty_or_small",
        max_faces: int = 20,
    ) -> list[DetectedFace]:
        """Run rectangular primary detection plus conditional overlapping ROI zoom tiles for distant faces."""
        h, w = int(bgr_image.shape[0]), int(bgr_image.shape[1])
        eff_size = input_size if input_size is not None else compute_rectangular_det_size(w, h, 640)
        primary = self.detect(bgr_image, input_size=eff_size, det_thresh=det_thresh)
        mode = (tile_mode or "off").strip().lower()
        if mode == "off" or max(w, h) < 900:
            return primary
        should_tile = False
        if mode == "full":
            if max(eff_size) >= 896:
                should_tile = len(primary) == 0 or min(f.face_px for f in primary) < 48.0
            else:
                should_tile = len(primary) < max(1, int(max_faces))
        elif mode == "empty_or_small":
            should_tile = len(primary) == 0 or max(f.face_px for f in primary) < 64.0
        if not should_tile:
            return primary

        tile_thresh = max(float(det_thresh if det_thresh is not None else 0.18), 0.28)
        extra: list[DetectedFace] = []
        if w >= h:
            ty1 = max(1, int(round(h * 0.74)))
            tw_end_left = max(2, int(round(w * 0.56)))
            tw_start_right = max(0, int(round(w * 0.44)))
            crops = [
                (0, 0, tw_end_left, ty1),
                (tw_start_right, 0, w, ty1),
            ]
        else:
            th_end_top = max(2, int(round(h * 0.56)))
            th_start_bot = max(0, int(round(h * 0.44)))
            crops = [
                (0, 0, w, th_end_top),
                (0, th_start_bot, w, h),
            ]
        for x0, y0, x1, y1 in crops:
            cw, ch = x1 - x0, y1 - y0
            if cw < 64 or ch < 64:
                continue
            tile = bgr_image[y0:y1, x0:x1]
            tile_in = compute_rectangular_det_size(cw, ch, 640)
            for df in self.detect(tile, input_size=tile_in, det_thresh=tile_thresh):
                bx1 = max(0.0, min(float(w), df.bbox[0] + float(x0)))
                by1 = max(0.0, min(float(h), df.bbox[1] + float(y0)))
                bx2 = max(bx1, min(float(w), df.bbox[2] + float(x0)))
                by2 = max(by1, min(float(h), df.bbox[3] + float(y0)))
                bw, bh = max(0.0, bx2 - bx1), max(0.0, by2 - by1)
                if min(bw, bh) < 10.0:
                    continue
                pts = [
                    (
                        max(0.0, min(float(w), float(px) + float(x0))),
                        max(0.0, min(float(h), float(py) + float(y0))),
                    )
                    for px, py in df.landmarks
                ]
                extra.append(
                    DetectedFace(
                        bbox=(bx1, by1, bx2, by2),
                        det_score=df.det_score,
                        landmarks=pts,
                        face_px=min(bw, bh),
                        area=bw * bh,
                    )
                )
        if not extra:
            return primary
        return merge_tile_detections(primary, extra, iou_thresh=0.45)
