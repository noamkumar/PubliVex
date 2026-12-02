from __future__ import annotations

import io
from pathlib import Path
import time

import cv2
import numpy as np
from PIL import Image, ImageEnhance
import pytest

from ai_engine.face_matching.similarity import cosine_similarity, validate_normalized_vector
from ai_engine.worker import FaceEngineClient, FaceEngineConfig
from app.config import Settings, get_settings
from app.services import person_service
from app.services.image_intake import normalize_and_reencode_image

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FACE_FIXTURES = BACKEND_ROOT / "tests" / "fixtures" / "faces"
EVAL_FIXTURE_DIR = BACKEND_ROOT / "tests" / "fixtures" / "eval"
VIDEO_FIXTURES = BACKEND_ROOT / "tests" / "fixtures" / "video"


def _require_real_model() -> tuple[Settings, FaceEngineClient]:
    base_settings = get_settings()
    model_pack_dir = base_settings.face_model_dir_path / "models" / base_settings.FACE_MODEL_NAME
    if not model_pack_dir.is_dir() or not list(model_pack_dir.glob("*.onnx")):
        pytest.skip(f"Real {base_settings.FACE_MODEL_NAME} ONNX weights not found in {model_pack_dir}")
    cfg = FaceEngineConfig(
        model_name=base_settings.FACE_MODEL_NAME,
        model_dir=str(base_settings.face_model_dir_path),
        device=base_settings.FACE_DEVICE,
        det_size=640,
        min_det_score=0.40,
        job_timeout_seconds=max(60.0, float(base_settings.FACE_JOB_TIMEOUT_SECONDS)),
        max_pending_jobs=2,
        preload=False,
    )
    settings = Settings(
        FACE_MODEL_NAME=base_settings.FACE_MODEL_NAME,
        FACE_MODEL_DIR=str(base_settings.face_model_dir_path),
        FACE_DEVICE=base_settings.FACE_DEVICE,
        FACE_DET_SIZE=640,
    )
    return settings, FaceEngineClient(cfg)


@pytest.fixture(scope="module")
def real_model_ctx():
    settings, client = _require_real_model()
    try:
        meta = client.warmup()
        yield settings, client, meta
    finally:
        client.close()


@pytest.mark.model
def test_real_face_size_sensitivity_curve(real_model_ctx) -> None:
    """Measure real SCRFD+ArcFace detection and similarity on a 1280x720 canvas across face sizes 160..40 px."""
    ref_path = FACE_FIXTURES / "person_a_front.jpg"
    if not ref_path.is_file():
        pytest.skip("person_a_front.jpg missing")

    settings, client, meta = real_model_ctx
    proc_ref = normalize_and_reencode_image(ref_path.read_bytes(), settings)
    ref_bgr = cv2.cvtColor(proc_ref.rgb_array, cv2.COLOR_RGB2BGR)
    ref_res = client.analyze_frame(ref_bgr, det_size=640, max_faces=20)
    assert ref_res["faces_detected"] >= 1
    pf = ref_res["faces"][0]
    ref_vec = validate_normalized_vector(pf["embedding_bytes"], expected_dim=meta["dimension"], name="ref")

    x1, y1, x2, y2 = [int(round(v)) for v in pf["bbox"]]
    ih, iw = ref_bgr.shape[:2]
    # Generous portrait crop context so head/shoulders remain natural on 1280x720 canvas
    bw, bh = x2 - x1, y2 - y1
    cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
    half_side = int(max(bw, bh) * 1.2)
    rx1, ry1 = max(0, cx - half_side), max(0, cy - half_side)
    rx2, ry2 = min(iw, cx + half_side), min(ih, cy + half_side)
    head_crop = ref_bgr[ry1:ry2, rx1:rx2]
    face_ratio_in_crop = float(min(bw, bh)) / float(max(1, head_crop.shape[0]))

    print("\nOBS face_size_sensitivity_header: target_face_px | detected | det_score | face_px | cosine_sim")
    sims_by_target: dict[int, float | None] = {}
    for target_px in (160, 120, 90, 70, 50, 40):
        canvas = np.full((720, 1280, 3), 90, dtype=np.uint8)
        patch_side = max(16, int(round(target_px / face_ratio_in_crop)))
        patch = cv2.resize(head_crop, (patch_side, patch_side), interpolation=cv2.INTER_AREA)
        px1 = (1280 - patch_side) // 2
        py1 = (720 - patch_side) // 2
        canvas[py1 : py1 + patch_side, px1 : px1 + patch_side] = patch

        res = client.analyze_frame(canvas, det_size=640, max_faces=20)
        faces = res["faces"]
        if not faces:
            sims_by_target[target_px] = None
            print(f"OBS face_size_sensitivity: target={target_px} | detected=0 | det_score=None | face_px=None | cosine_sim=None")
        else:
            f0 = faces[0]
            vec = validate_normalized_vector(f0["embedding_bytes"], expected_dim=meta["dimension"], name="probe")
            sim = cosine_similarity(ref_vec, vec)
            sims_by_target[target_px] = sim
            print(
                f"OBS face_size_sensitivity: target={target_px} | detected={res['faces_detected']} "
                f"| det_score={f0['det_score']:.4f} | face_px={f0['face_px']:.1f} | cosine_sim={sim:.4f}"
            )

    assert sims_by_target[160] is not None and sims_by_target[160] >= 0.85
    assert sims_by_target[120] is not None and sims_by_target[120] >= 0.80
    assert sims_by_target[90] is not None and sims_by_target[90] >= 0.70


@pytest.mark.model
def test_real_perturbation_and_occlusion_curve(real_model_ctx) -> None:
    """Measure real similarity degradation under brightness, blur, JPEG q=20, rotation, flip, scaling, eyes/mouth occlusion."""
    ref_path = FACE_FIXTURES / "person_a_front.jpg"
    if not ref_path.is_file():
        pytest.skip("person_a_front.jpg missing")

    settings, client, meta = real_model_ctx
    proc_ref = normalize_and_reencode_image(ref_path.read_bytes(), settings)
    base_rgb = proc_ref.rgb_array
    base_bgr = cv2.cvtColor(base_rgb, cv2.COLOR_RGB2BGR)
    ref_res = client.analyze_frame(base_bgr, det_size=640, max_faces=20)
    assert ref_res["faces_detected"] >= 1
    pf = ref_res["faces"][0]
    ref_vec = validate_normalized_vector(pf["embedding_bytes"], expected_dim=meta["dimension"], name="ref")

    h, w = base_bgr.shape[:2]
    x1, y1, x2, y2 = [float(v) for v in pf["bbox"]]
    lms = pf["landmarks"]  # [left_eye, right_eye, nose, left_mouth, right_mouth]

    def _brightness(factor: float) -> np.ndarray:
        pil = Image.fromarray(base_rgb)
        adj = np.array(ImageEnhance.Brightness(pil).enhance(factor))
        return cv2.cvtColor(adj, cv2.COLOR_RGB2BGR)

    def _jpeg_q20() -> np.ndarray:
        buf = io.BytesIO()
        Image.fromarray(base_rgb).save(buf, format="JPEG", quality=20)
        arr = np.array(Image.open(io.BytesIO(buf.getvalue())).convert("RGB"))
        return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)

    def _rotate(deg: float) -> np.ndarray:
        mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), deg, 1.0)
        return cv2.warpAffine(base_bgr, mat, (w, h), borderValue=(90, 90, 90))

    def _down_up() -> np.ndarray:
        small = cv2.resize(base_bgr, (max(32, w // 4), max(32, h // 4)), interpolation=cv2.INTER_AREA)
        return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)

    def _occlude_eyes() -> np.ndarray:
        out = base_bgr.copy()
        eye_y = int(round((lms[0][1] + lms[1][1]) / 2.0))
        band = max(12, int(round((y2 - y1) * 0.14)))
        cv2.rectangle(out, (int(x1), max(0, eye_y - band)), (int(x2), min(h, eye_y + band)), (15, 15, 15), -1)
        return out

    def _occlude_lower_face() -> np.ndarray:
        out = base_bgr.copy()
        nose_y = int(round(lms[2][1]))
        cv2.rectangle(out, (int(x1), nose_y), (int(x2), int(min(h, y2))), (30, 30, 30), -1)
        return out

    variants: list[tuple[str, np.ndarray]] = [
        ("identical_baseline", base_bgr.copy()),
        ("brightness_dark_0.4x", _brightness(0.4)),
        ("brightness_bright_1.6x", _brightness(1.6)),
        ("blur_gaussian_21x21", cv2.GaussianBlur(base_bgr, (21, 21), 5.0)),
        ("jpeg_quality_20", _jpeg_q20()),
        ("rotate_plus15_deg", _rotate(15.0)),
        ("rotate_minus15_deg", _rotate(-15.0)),
        ("horizontal_flip", cv2.flip(base_bgr, 1)),
        ("downscale_0.25x_upscale", _down_up()),
        ("occlusion_sunglasses_eyes", _occlude_eyes()),
        ("occlusion_mask_lower_face", _occlude_lower_face()),
    ]

    print("\nOBS perturbation_curve_header: condition | detected | det_score | face_px | cosine_sim")
    results: dict[str, float | None] = {}
    for label, var_bgr in variants:
        out = client.analyze_frame(var_bgr, det_size=640, max_faces=20)
        if not out["faces"] or not out["faces"][0].get("embedding_bytes"):
            results[label] = None
            print(f"OBS perturbation_curve: condition={label} | detected=0 | det_score=None | face_px=None | cosine_sim=None")
        else:
            f0 = out["faces"][0]
            vec = validate_normalized_vector(f0["embedding_bytes"], expected_dim=meta["dimension"], name="var")
            sim = cosine_similarity(ref_vec, vec)
            results[label] = sim
            print(
                f"OBS perturbation_curve: condition={label} | detected={out['faces_detected']} "
                f"| det_score={f0['det_score']:.4f} | face_px={f0['face_px']:.1f} | cosine_sim={sim:.4f}"
            )

    assert results["identical_baseline"] is not None and results["identical_baseline"] >= 0.99
    if results["blur_gaussian_21x21"] is not None:
        assert results["blur_gaussian_21x21"] < results["identical_baseline"]


@pytest.mark.model
def test_real_genuine_pair_separation(real_model_ctx) -> None:
    """Measure genuine pair similarity; block cleanly if person_a_front_2.jpg is a near-duplicate (>0.99)."""
    paths = [FACE_FIXTURES / "person_a_front.jpg", FACE_FIXTURES / "person_a_front_2.jpg", FACE_FIXTURES / "person_b_front.jpg"]
    if not all(p.is_file() for p in paths):
        pytest.skip("BLOCKED: required genuine/impostor fixtures missing under backend/tests/fixtures/faces/")

    settings, client, meta = real_model_ctx
    q = person_service.build_quality_thresholds(settings)
    r_a1 = client.analyze_rgb(normalize_and_reencode_image(paths[0].read_bytes(), settings).rgb_array, q)
    r_a2 = client.analyze_rgb(normalize_and_reencode_image(paths[1].read_bytes(), settings).rgb_array, q)
    r_b1 = client.analyze_rgb(normalize_and_reencode_image(paths[2].read_bytes(), settings).rgb_array, q)
    v_a1 = validate_normalized_vector(r_a1["embedding_bytes"], expected_dim=meta["dimension"], name="a1")
    v_a2 = validate_normalized_vector(r_a2["embedding_bytes"], expected_dim=meta["dimension"], name="a2")
    v_b1 = validate_normalized_vector(r_b1["embedding_bytes"], expected_dim=meta["dimension"], name="b1")
    sim_same = cosine_similarity(v_a1, v_a2)
    sim_imp = cosine_similarity(v_a1, v_b1)
    print(f"\nOBS genuine_pair_check: sim_same={sim_same:.6f} sim_impostor={sim_imp:.6f}")
    if sim_same > 0.99:
        pytest.skip(
            f"BLOCKED: person_a_front_2.jpg is a near-duplicate of person_a_front.jpg "
            f"(cosine={sim_same:.6f} > 0.99); independent genuine pair comparison cannot be calibrated."
        )
    assert sim_same > sim_imp


@pytest.mark.model
@pytest.mark.skip(
    reason=(
        "BLOCKED: backend/tests/fixtures/eval/ directory does not exist in workspace; "
        "no multi-person real enroll/probe/unknown evaluation set is present."
    )
)
def test_face_eval_on_real_eval_fixture_directory() -> None:
    pass


@pytest.mark.model
@pytest.mark.skip(
    reason=(
        "BLOCKED: backend/tests/fixtures/video/known_person_a_walk.mp4 and unknown_people.mp4 are missing "
        "(only cctv_like_1080p.mp4 and phone_portrait.mp4 exist)."
    )
)
def test_real_e2e_video_clips_known_and_unknown() -> None:
    pass
