"""Phase 4 tests: selective low-quality embedding bypass, side-angle mirror fusion, and multi-pose recognition."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from ai_engine.face_detection.detector import DetectedFace
from ai_engine.feature_extraction.pipeline import QualityThresholds, run_frame_analysis
from ai_engine.worker import FaceEngineClient, FaceEngineConfig
from app.services.analysis.gallery_cache import GallerySnapshot
from app.services.analysis.matcher import match_probe_against_gallery

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = REPO_ROOT / "backend" / "models"
FACES_DIR = REPO_ROOT / "backend" / "tests" / "fixtures" / "faces"


def test_selective_embedding_skips_unusable_tiny_and_blurry_flip_crops() -> None:
    embed_calls: list[int] = []

    class _MockDetector:
        def detect(self, _img: np.ndarray, *, input_size: Any = None, det_thresh: Any = None) -> list[DetectedFace]:
            _ = (input_size, det_thresh)
            return [
                # Usable sharp side-turned face (100px, yaw >= 0.22) -> 2 crops (orig + flip)
                DetectedFace(bbox=(100, 100, 200, 200), det_score=0.92, landmarks=[(125, 130), (165, 130), (158, 155), (132, 175), (162, 175)], face_px=100.0, area=10000.0),
                # Too small (18px) -> detected & tracked, embedding skipped!
                DetectedFace(bbox=(400, 100, 418, 118), det_score=0.88, landmarks=[(405, 105), (413, 105), (409, 109), (406, 113), (412, 113)], face_px=18.0, area=324.0),
                # Low det_score (0.32 < 0.60) -> embedding skipped!
                DetectedFace(bbox=(500, 100, 580, 180), det_score=0.32, landmarks=[(520, 125), (560, 125), (540, 145), (525, 165), (555, 165)], face_px=80.0, area=6400.0),
            ]

    class _MockRecognizer:
        def align_face(self, img: np.ndarray, lms: Any) -> np.ndarray:
            _ = (img, lms)
            rng = np.random.default_rng(1)
            return rng.integers(0, 255, size=(112, 112, 3), dtype=np.uint8)

        def extract_aligned_batch(self, crops: list[np.ndarray]) -> list[tuple[np.ndarray, None]]:
            embed_calls.append(len(crops))
            v = np.zeros(512, dtype=np.float32)
            v[0] = 1.0
            return [(v, None) for _ in crops]

    meta = {"model_name": "m", "model_version": "v", "dimension": 512, "detector_name": "d", "detector_version": "dv"}
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    out = run_frame_analysis(
        bgr_image=img,
        detector=_MockDetector(),
        recognizer=_MockRecognizer(),
        model_meta=meta,
        embed_min_det_score=0.60,
        embed_min_face_px=50,
    )
    assert out["faces_detected"] == 3
    # Only the 1 usable face ran ResNet50 (orig + flip = 2 crops; 0 crops for tiny/low-conf faces!)
    assert embed_calls == [2]
    assert out["faces"][0]["embedding_bytes"] is not None
    assert out["faces"][0]["flip_embedding_bytes"] is not None
    assert out["faces"][0]["embedding_skipped_quality"] is False
    assert out["faces"][1]["embedding_bytes"] is None and out["faces"][1]["embedding_skipped_quality"] is True
    assert out["faces"][2]["embedding_bytes"] is None and out["faces"][2]["embedding_skipped_quality"] is True


def test_blurry_side_face_skips_redundant_second_flip_crop() -> None:
    embed_calls: list[int] = []

    class _SideDet:
        def detect(self, _img: np.ndarray, *, input_size: Any = None, det_thresh: Any = None) -> list[DetectedFace]:
            _ = (input_size, det_thresh)
            return [
                DetectedFace(bbox=(100, 100, 200, 200), det_score=0.90, landmarks=[(125, 130), (165, 130), (158, 155), (132, 175), (162, 175)], face_px=100.0, area=10000.0),
            ]

    class _FlatRec:
        def align_face(self, *_a: Any, **_k: Any) -> np.ndarray:
            # Uniform flat image -> blur_laplacian = 0.0 (< 28.0)
            return np.full((112, 112, 3), 120, dtype=np.uint8)

        def extract_aligned_batch(self, crops: list[np.ndarray]) -> list[tuple[np.ndarray, None]]:
            embed_calls.append(len(crops))
            v = np.zeros(512, dtype=np.float32)
            v[0] = 1.0
            return [(v, None) for _ in crops]

    meta = {"model_name": "m", "model_version": "v", "dimension": 512, "detector_name": "d", "detector_version": "dv"}
    out = run_frame_analysis(
        bgr_image=np.zeros((720, 1280, 3), dtype=np.uint8),
        detector=_SideDet(),
        recognizer=_FlatRec(),
        model_meta=meta,
        embed_min_det_score=0.60,
        embed_min_face_px=50,
    )
    assert embed_calls == [1]  # Skipped redundant mirror-flip ResNet pass on blurred crop
    assert out["faces"][0]["embedding_bytes"] is not None
    assert out["faces"][0]["flip_embedding_bytes"] is None


@pytest.mark.model
def test_phase4_real_model_multi_angle_frontal_left_right_three_quarter_and_unknown_rejection() -> None:
    for fn in ("person_a_front_enroll.jpg", "person_a_front.jpg", "person_a_side.jpg", "person_b_front.JPG"):
        if not (FACES_DIR / fn).is_file():
            pytest.skip(f"Missing fixture {fn}")
    if not (MODEL_DIR / "models" / "buffalo_l" / "w600k_r50.onnx").is_file():
        pytest.skip("Missing buffalo_l models")

    dev = os.environ.get("FACE_DEVICE", "auto")
    client = FaceEngineClient(
        FaceEngineConfig(model_name="buffalo_l", model_dir=str(MODEL_DIR), device=dev, det_size=640, min_det_score=0.18, workers=1)
    )
    try:
        meta = client.warmup()
        enroll_img = cv2.imread(str(FACES_DIR / "person_a_front_enroll.jpg"))
        enr = client.analyze_rgb(cv2.cvtColor(enroll_img, cv2.COLOR_BGR2RGB), QualityThresholds())
        assert enr["embedding_bytes"] is not None
        enr_vec = np.asarray(np.frombuffer(enr["embedding_bytes"], dtype=np.float32).reshape(1, -1), dtype=np.float32)
        gallery = GallerySnapshot(
            version=1,
            invalidation_seq=1,
            size=1,
            dimension=int(meta["dimension"]),
            model_meta=meta,
            matrix=enr_vec,
            person_ids=(1,),
            case_refs=("A-1",),
            display_names=("Person A",),
            case_types=("other",),
            fingerprint=(),
            excluded_incompatible=0,
            excluded_inactive=0,
        )

        img_front = cv2.imread(str(FACES_DIR / "person_a_front.jpg"))
        img_side = cv2.imread(str(FACES_DIR / "person_a_side.jpg"))
        img_unk = cv2.imread(str(FACES_DIR / "person_b_front.JPG"))

        # Test frontal, left/right side views, and mirrored unknown control
        views = [
            ("frontal", img_front),
            ("left_side", img_side),
            ("right_side_flipped", np.ascontiguousarray(img_side[:, ::-1, :])),
            ("three_quarter_synthetic", cv2.warpAffine(img_front, cv2.getRotationMatrix2D((img_front.shape[1] / 2, img_front.shape[0] / 2), 14.0, 0.9), (img_front.shape[1], img_front.shape[0]))),
        ]
        for lbl, frame in views:
            res = client.analyze_frame(frame, det_size=640, det_thresh=0.18, max_faces=5, embed_min_det_score=0.60, embed_min_face_px=50)
            assert res["faces_detected"] >= 1, f"Failed detection for {lbl}"
            f0 = res["faces"][0]
            assert f0["embedding_bytes"] is not None, f"Failed embedding for {lbl}"
            outcome = match_probe_against_gallery(
                probe_vec=f0["embedding_bytes"],
                probe_meta=res["engine"],
                gallery=gallery,
                match_threshold=0.55,
                ambiguity_margin=0.05,
                uncertain_margin=0.05,
                flip_probe_vec=f0.get("flip_embedding_bytes"),
            )
            assert outcome.kind == "candidate" and outcome.best_person_id == 1, f"Failed match on {lbl}: {outcome}"

        # Unknown Person B across frontal and flipped angle must remain strictly rejected
        for u_lbl, u_frame in [("unk_front", img_unk), ("unk_flipped", np.ascontiguousarray(img_unk[:, ::-1, :]))]:
            ures = client.analyze_frame(u_frame, det_size=640, det_thresh=0.18, max_faces=5)
            uf0 = ures["faces"][0]
            u_out = match_probe_against_gallery(
                probe_vec=uf0["embedding_bytes"],
                probe_meta=ures["engine"],
                gallery=gallery,
                match_threshold=0.55,
                ambiguity_margin=0.05,
                uncertain_margin=0.05,
                flip_probe_vec=uf0.get("flip_embedding_bytes"),
            )
            assert u_out.kind == "no_match", f"False match on {u_lbl}: {u_out}"
    finally:
        client.close()
