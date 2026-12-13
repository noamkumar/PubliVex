"""Phase 2 tests: aspect-preserving rectangular SCRFD detection, multi-scale tiling, and small-face recall."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from ai_engine.face_detection.detector import (
    DetectedFace,
    SCRFDDetectorWrapper,
    compute_rectangular_det_size,
    merge_tile_detections,
)
from ai_engine.feature_extraction.pipeline import run_frame_analysis
from ai_engine.worker import FaceEngineClient, FaceEngineConfig

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = REPO_ROOT / "backend" / "models"
FACES_DIR = REPO_ROOT / "backend" / "tests" / "fixtures" / "faces"


def test_compute_rectangular_det_size_preserves_aspect_and_stride32() -> None:
    assert compute_rectangular_det_size(1920, 1080, 640) == (640, 384)
    assert compute_rectangular_det_size(1280, 720, 640) == (640, 384)
    assert compute_rectangular_det_size(1920, 1080, 960) == (960, 544)
    assert compute_rectangular_det_size(720, 1280, 640) == (384, 640)
    assert compute_rectangular_det_size(640, 480, 640) == (640, 480)
    for w, h in ((1920, 1080), (1080, 1920), (854, 480), (640, 360), (426, 240)):
        rw, rh = compute_rectangular_det_size(w, h, 640)
        assert rw % 32 == 0 and rh % 32 == 0
        assert max(rw, rh) == 640


def test_merge_tile_detections_nms_and_tile_coordinate_mapping() -> None:
    class _FakeDetModel:
        def detect(self, img: np.ndarray, *, input_size: tuple[int, int] | None = None, max_num: int = 0, metric: str = "default", det_thresh: float | None = None):
            h, w = img.shape[:2]
            if w > 1200:
                # Full frame sees left large face slightly lower confidence, misses right tiny distant face
                b = np.array([[100.0, 100.0, 220.0, 220.0, 0.72]], dtype=np.float32)
                k = np.array([[[130.0, 140.0], [180.0, 140.0], [155.0, 165.0], [135.0, 190.0], [175.0, 190.0]]], dtype=np.float32)
                return b, k
            # Only the right overlapping tile (which covers marker column x=1600) sees the tiny distant face
            if bool(np.any(img[:, :, 0] == 77)):
                b = np.array([[700.0, 200.0, 728.0, 228.0, 0.81]], dtype=np.float32)
                k = np.array([[[708.0, 210.0], [720.0, 210.0], [714.0, 216.0], [709.0, 222.0], [719.0, 222.0]]], dtype=np.float32)
                return b, k
            return np.empty((0, 5), dtype=np.float32), np.empty((0, 5, 2), dtype=np.float32)

    wrap = SCRFDDetectorWrapper(_FakeDetModel(), pack_name="test")
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[210, 1600, 0] = 77  # inside right tile (x >= 845), outside left tile (x < 1075)
    out = wrap.detect_multiscale(frame, input_size=(640, 384), det_thresh=0.18, tile_mode="full", max_faces=10)
    assert len(out) == 2
    small = min(out, key=lambda d: d.face_px)
    # Verify exact global tile x offset mapping (int(round(1920 * 0.44)) == 845 -> 845 + 700 = 1545)
    x_off = int(round(1920 * 0.44))
    assert abs(small.bbox[0] - (x_off + 700.0)) < 1.0
    assert abs(small.landmarks[0][0] - (x_off + 708.0)) < 1.0

    # NMS keeps higher-score duplicate
    d_low = DetectedFace(bbox=(10.0, 10.0, 50.0, 50.0), det_score=0.60, landmarks=[(20.0, 20.0)] * 5, face_px=40.0, area=1600.0)
    d_high = DetectedFace(bbox=(12.0, 11.0, 52.0, 51.0), det_score=0.88, landmarks=[(22.0, 21.0)] * 5, face_px=40.0, area=1600.0)
    merged = merge_tile_detections([d_low], [d_high], iou_thresh=0.45)
    assert len(merged) == 1
    assert merged[0].det_score == pytest.approx(0.88)


def test_run_frame_analysis_passes_rectangular_size_and_supports_non_640() -> None:
    seen_inputs: list[tuple[int, int] | None] = []

    class _RecordingDetector:
        def detect(self, _img: np.ndarray, *, input_size: tuple[int, int] | None = None, det_thresh: float | None = None) -> list[DetectedFace]:
            _ = det_thresh
            seen_inputs.append(input_size)
            return []

    class _DummyRec:
        def align_and_extract(self, *_a: Any, **_k: Any):
            return None, None, None

    meta = {"model_name": "m", "model_version": "v", "dimension": 512, "detector_name": "d", "detector_version": "dv"}
    img_16_9 = np.zeros((1080, 1920, 3), dtype=np.uint8)
    run_frame_analysis(bgr_image=img_16_9, detector=_RecordingDetector(), recognizer=_DummyRec(), model_meta=meta, det_size=960)
    run_frame_analysis(bgr_image=img_16_9, detector=_RecordingDetector(), recognizer=_DummyRec(), model_meta=meta, det_size=480)
    assert seen_inputs == [(960, 544), (480, 288)]


@pytest.mark.model
def test_phase2_real_model_small_face_recall_and_empty_frame_false_positives() -> None:
    if not (MODEL_DIR / "models" / "buffalo_l" / "det_10g.onnx").is_file():
        pytest.skip("Missing buffalo_l model pack")
    for fn in ("person_a_front.jpg", "no_face.jpg"):
        if not (FACES_DIR / fn).is_file():
            pytest.skip(f"Missing fixture {fn}")

    img_a = cv2.imread(str(FACES_DIR / "person_a_front.jpg"))
    bg = cv2.resize(cv2.imread(str(FACES_DIR / "no_face.jpg")), (1920, 1080))
    h, w = img_a.shape[:2]
    s = min(h, w)
    face_sq = img_a[(h - s) // 2 : (h - s) // 2 + s, (w - s) // 2 : (w - s) // 2 + s]

    dev = os.environ.get("FACE_DEVICE", "auto")
    client = FaceEngineClient(
        FaceEngineConfig(
            model_name="buffalo_l",
            model_dir=str(MODEL_DIR),
            device=dev,
            det_size=640,
            min_det_score=0.18,
            workers=1,
        )
    )
    try:
        client.warmup()
        # False positives on empty 1080p background stay zero even with multiscale enabled
        fp_res = client.analyze_frame(bg, det_size=640, det_thresh=0.18, max_faces=20, multi_scale=True, multi_scale_mode="full")
        assert int(fp_res["faces_detected"]) == 0

        # Calibrate native crop ratio once
        probe = client.analyze_frame(cv2.resize(face_sq, (256, 256)), det_size=320, det_thresh=0.25, max_faces=1)
        assert probe["faces_detected"] >= 1
        frac = float(probe["faces"][0]["face_px"]) / 256.0

        # Evaluate real 16, 24, 32, 48, 64, 96 px recall in 1080p with rectangular + multi-scale enabled
        recalled: dict[int, float] = {}
        for target_px in (16, 24, 32, 48, 64, 96):
            tile_px = max(14, int(round(target_px / frac)))
            patch = cv2.resize(face_sq, (tile_px, tile_px), interpolation=cv2.INTER_AREA)
            scene = bg.copy()
            y0, x0 = 320, 860
            scene[y0 : y0 + tile_px, x0 : x0 + tile_px] = patch
            res = client.analyze_frame(
                scene,
                det_size=640,
                det_thresh=0.18,
                max_faces=10,
                multi_scale=True,
                multi_scale_mode="empty_or_small",
            )
            assert res["faces_detected"] >= 1, f"Missed {target_px}px face in 1080p"
            recalled[target_px] = float(res["faces"][0]["det_score"])
        # Multi-scale boosts distant tiny faces cleanly (16px and 24px clearly detected)
        assert recalled[16] >= 0.40
        assert recalled[24] >= 0.65
        assert recalled[96] >= 0.80
    finally:
        client.close()
