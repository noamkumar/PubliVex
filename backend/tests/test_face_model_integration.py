from __future__ import annotations

import io
import os
from pathlib import Path
import time
from typing import Any

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image, ImageDraw, ImageFilter
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ai_engine.face_matching.similarity import cosine_similarity
from ai_engine.feature_extraction.pipeline import QualityThresholds
from ai_engine.worker import FaceEngineClient, FaceEngineConfig
from app.config import Settings, get_settings
from app.database.base import Base
from app.database.session import build_engine, get_db
from app.main import create_app
from app.models.biometric import FaceEmbedding
from app.services.image_intake import normalize_and_reencode_image
from app.services.person_service import build_quality_thresholds
from app.services.seed_service import seed_initial_data
from tests.conftest import auth_header

pytestmark = pytest.mark.model

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "faces"


def _require_real_model_client() -> tuple[FaceEngineClient, Settings]:
    settings = get_settings()
    model_pack_dir = settings.face_model_dir_path / "models" / settings.FACE_MODEL_NAME
    if not model_pack_dir.is_dir() or not list(model_pack_dir.glob("*.onnx")):
        pytest.skip(
            f"InsightFace model pack '{settings.FACE_MODEL_NAME}' is not installed in FACE_MODEL_DIR."
        )
    cfg = FaceEngineConfig(
        model_name=settings.FACE_MODEL_NAME,
        model_dir=str(settings.face_model_dir_path),
        device=settings.FACE_DEVICE,
        det_size=settings.FACE_DET_SIZE,
        min_det_score=settings.FACE_MIN_DET_SCORE,
        job_timeout_seconds=max(60.0, float(settings.FACE_JOB_TIMEOUT_SECONDS)),
        max_pending_jobs=settings.FACE_MAX_PENDING_JOBS,
        preload=False,
    )
    return FaceEngineClient(cfg), settings


def _require_fixtures(*names: str) -> dict[str, Path]:
    missing = [name for name in names if not (FIXTURES_DIR / name).is_file()]
    if missing:
        pytest.skip(
            f"Missing consenting-adult fixture file(s) in {FIXTURES_DIR}: {', '.join(missing)}."
        )
    return {name: FIXTURES_DIR / name for name in names}


def _check_map(res: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in (res.get("checks") or [])}


def _format_obs_line(label: str, res: dict[str, Any]) -> str:
    cmap = _check_map(res)
    pf = res.get("primary_face") or {}
    blur_val = cmap.get("blur_laplacian", {}).get("measured")
    bright_val = cmap.get("brightness", {}).get("measured")
    t = res.get("timings_ms") or {}
    return (
        f"OBS fixture={label} faces_found={res['faces_found']} "
        f"det_score={pf.get('det_score')} face_px={pf.get('face_px')} "
        f"laplacian={blur_val} brightness={bright_val} "
        f"detect_ms={t.get('detect')} embed_ms={t.get('embed')} can_enroll={res['can_enroll']}"
    )


def test_real_model_load_and_synthetic_non_faces():
    client, settings = _require_real_model_client()
    thresholds = build_quality_thresholds(settings)
    try:
        t0 = time.perf_counter()
        status = client.warmup()
        cold_ms = (time.perf_counter() - t0) * 1000.0
        assert status["state"] == "ready"
        assert isinstance(status["dimension"], int) and status["dimension"] > 0
        assert status["providers_in_use"]
        assert cold_ms > 0

        # 1) Solid grey image -> NO_FACE_DETECTED
        solid = np.full((320, 320, 3), 120, dtype=np.uint8)
        r_solid = client.analyze_rgb(solid, thresholds)
        assert r_solid["faces_found"] == 0
        assert r_solid["can_enroll"] is False
        assert r_solid["hard_failures"][0]["code"] == "NO_FACE_DETECTED"
        assert r_solid["embedding"]["extracted"] is False

        # 2) Uniform random noise -> NO_FACE_DETECTED
        rng = np.random.default_rng(42)
        noise = rng.integers(0, 256, size=(320, 320, 3), dtype=np.uint8)
        r_noise = client.analyze_rgb(noise, thresholds)
        assert r_noise["faces_found"] == 0
        assert r_noise["hard_failures"][0]["code"] == "NO_FACE_DETECTED"

        # 3) Geometric line-drawing image -> NO_FACE_DETECTED
        line_img = Image.new("RGB", (320, 320), (245, 245, 245))
        draw = ImageDraw.Draw(line_img)
        draw.ellipse([80, 60, 240, 260], outline=(10, 10, 10), width=4)
        draw.line([120, 140, 145, 140], fill=(10, 10, 10), width=4)
        draw.line([175, 140, 200, 140], fill=(10, 10, 10), width=4)
        draw.arc([120, 180, 200, 225], start=0, end=180, fill=(10, 10, 10), width=4)
        r_line = client.analyze_rgb(np.asarray(line_img, dtype=np.uint8), thresholds)
        assert r_line["faces_found"] == 0
        assert r_line["hard_failures"][0]["code"] == "NO_FACE_DETECTED"

        print(
            f"\nOBS engine state={status['state']} model_name={status['model_name']} "
            f"model_version={status['model_version']} dimension={status['dimension']} "
            f"detector={status['detector']} providers={status['providers_in_use']} cold_load_ms={cold_ms:.2f}"
        )
    finally:
        client.close()


def test_real_fixture_person_a_front_determinism_and_perturbations():
    paths = _require_fixtures("person_a_front.jpg")
    client, settings = _require_real_model_client()
    thresholds: QualityThresholds = build_quality_thresholds(settings)

    try:
        status = client.warmup()
        dim = int(status["dimension"])
        processed = normalize_and_reencode_image(paths["person_a_front.jpg"].read_bytes(), settings)

        run1 = client.analyze_rgb(processed.rgb_array, thresholds)
        run2 = client.analyze_rgb(processed.rgb_array, thresholds)

        print("\n" + _format_obs_line("person_a_front.jpg", run1))

        assert run1["faces_found"] == 1
        assert run1["can_enroll"] is True
        assert run1["embedding"]["extracted"] is True
        assert run1["embedding"]["dimension"] == dim

        vec1 = np.frombuffer(run1["embedding_bytes"], dtype="<f4")
        vec2 = np.frombuffer(run2["embedding_bytes"], dtype="<f4")
        assert vec1.dtype == np.float32
        assert vec1.size == dim
        assert np.all(np.isfinite(vec1))
        assert abs(float(np.linalg.norm(vec1)) - 1.0) < 1e-3

        max_abs_diff = float(np.max(np.abs(vec1 - vec2)))
        assert max_abs_diff < 1e-5, f"CPU determinism exceeded 1e-5: {max_abs_diff}"

        # Resized copy similarity check
        pil_base = Image.fromarray(processed.rgb_array, mode="RGB")
        resized_pil = pil_base.resize((max(160, processed.width // 2), max(160, processed.height // 2)))
        r_resized = client.analyze_rgb(np.asarray(resized_pil, dtype=np.uint8), thresholds)
        assert r_resized["embedding"]["extracted"] is True
        vec_resized = np.frombuffer(r_resized["embedding_bytes"], dtype="<f4")
        sim_resized = cosine_similarity(vec1, vec_resized, meta_a=run1["engine"], meta_b=r_resized["engine"])

        # EXIF orientation 6 copy (pre-rotate pixel matrix 90 CW so EXIF Orientation=6 puts it upright again)
        rotated_ccw_for_exif = pil_base.rotate(90, expand=True)
        exif_buf = io.BytesIO()
        exif = Image.Exif()
        exif[274] = 6
        rotated_ccw_for_exif.save(exif_buf, format="JPEG", quality=92, exif=exif)
        exif_proc = normalize_and_reencode_image(exif_buf.getvalue(), settings)
        r_exif = client.analyze_rgb(exif_proc.rgb_array, thresholds)
        assert r_exif["faces_found"] == 1

        # Blurred copy must have lower Laplacian than original
        blurred_pil = pil_base.filter(ImageFilter.GaussianBlur(radius=8.0))
        r_blur = client.analyze_rgb(np.asarray(blurred_pil, dtype=np.uint8), thresholds)
        assert r_blur["faces_found"] >= 1
        orig_lap = _check_map(run1)["blur_laplacian"]["measured"]
        blur_lap = _check_map(r_blur)["blur_laplacian"]["measured"]
        assert blur_lap < orig_lap

        # Darkened copy must have lower mean brightness than original
        dark_arr = np.clip(processed.rgb_array.astype(np.float32) * 0.35, 0, 255).astype(np.uint8)
        r_dark = client.analyze_rgb(dark_arr, thresholds)
        assert r_dark["faces_found"] >= 1
        orig_bright = _check_map(run1)["brightness"]["measured"]
        dark_bright = _check_map(r_dark)["brightness"]["measured"]
        assert dark_bright < orig_bright

        # Observations only (no assertion) for 90-degree and 15-degree physical rotations without EXIF
        r_90 = client.analyze_rgb(np.asarray(pil_base.rotate(90, expand=True), dtype=np.uint8), thresholds)
        r_15 = client.analyze_rgb(np.asarray(pil_base.rotate(15, expand=True), dtype=np.uint8), thresholds)

        print(_format_obs_line("person_a_front_blur", r_blur))
        print(_format_obs_line("person_a_front_dark", r_dark))
        print(_format_obs_line("person_a_front_exif6", r_exif))
        print(_format_obs_line("person_a_front_rot90_obs", r_90))
        print(_format_obs_line("person_a_front_rot15_obs", r_15))
        print(
            f"OBS determinism_max_abs_diff={max_abs_diff:.8f} "
            f"sim_person_a_front_vs_resized={sim_resized:.4f}"
        )
    finally:
        client.close()


def test_real_fixtures_multi_no_face_and_extra_observations():
    paths = _require_fixtures("two_people.jpg", "no_face.jpg")
    client, settings = _require_real_model_client()
    thresholds: QualityThresholds = build_quality_thresholds(settings)

    try:
        client.warmup()

        p_two = normalize_and_reencode_image(paths["two_people.jpg"].read_bytes(), settings)
        r_two = client.analyze_rgb(p_two.rgb_array, thresholds)
        print("\n" + _format_obs_line("two_people.jpg", r_two) + f" hard_failures={[f['code'] for f in r_two['hard_failures']]}")

        p_none = normalize_and_reencode_image(paths["no_face.jpg"].read_bytes(), settings)
        r_none = client.analyze_rgb(p_none.rgb_array, thresholds)
        print(_format_obs_line("no_face.jpg", r_none) + f" hard_failures={[f['code'] for f in r_none['hard_failures']]}")
        assert r_none["faces_found"] == 0
        assert r_none["hard_failures"][0]["code"] == "NO_FACE_DETECTED"

        # Record observations on any extra user-supplied real fixtures present on disk
        for extra_name in ("person_a_front_enroll.jpg", "person_a_side.jpg"):
            extra_path = FIXTURES_DIR / extra_name
            if extra_path.is_file():
                p_extra = normalize_and_reencode_image(extra_path.read_bytes(), settings)
                r_extra = client.analyze_rgb(p_extra.rgb_array, thresholds)
                print(
                    _format_obs_line(extra_name, r_extra)
                    + f" warnings={[w['code'] for w in r_extra['warnings']]} "
                    + f"hard_failures={[f['code'] for f in r_extra['hard_failures']]}"
                )
    finally:
        client.close()


def test_real_similarity_ordering_across_persons():
    paths = _require_fixtures("person_a_front.jpg", "person_a_front_2.jpg", "person_b_front.jpg")
    client, settings = _require_real_model_client()
    thresholds: QualityThresholds = build_quality_thresholds(settings)

    try:
        client.warmup()
        p_a1 = normalize_and_reencode_image(paths["person_a_front.jpg"].read_bytes(), settings)
        p_a2 = normalize_and_reencode_image(paths["person_a_front_2.jpg"].read_bytes(), settings)
        p_b1 = normalize_and_reencode_image(paths["person_b_front.jpg"].read_bytes(), settings)

        r_a1 = client.analyze_rgb(p_a1.rgb_array, thresholds)
        r_a2 = client.analyze_rgb(p_a2.rgb_array, thresholds)
        r_b1 = client.analyze_rgb(p_b1.rgb_array, thresholds)

        assert r_a1["embedding"]["extracted"] is True
        assert r_a2["embedding"]["extracted"] is True
        assert r_b1["embedding"]["extracted"] is True

        pil_a1 = Image.fromarray(p_a1.rgb_array, mode="RGB")
        resized_arr = np.asarray(
            pil_a1.resize((max(160, p_a1.width // 2), max(160, p_a1.height // 2))),
            dtype=np.uint8,
        )
        r_resized = client.analyze_rgb(resized_arr, thresholds)
        assert r_resized["embedding"]["extracted"] is True

        v_a1 = np.frombuffer(r_a1["embedding_bytes"], dtype="<f4")
        v_a2 = np.frombuffer(r_a2["embedding_bytes"], dtype="<f4")
        v_b1 = np.frombuffer(r_b1["embedding_bytes"], dtype="<f4")
        v_res = np.frombuffer(r_resized["embedding_bytes"], dtype="<f4")

        sim_same = cosine_similarity(v_a1, v_a2, meta_a=r_a1["engine"], meta_b=r_a2["engine"])
        sim_resized = cosine_similarity(v_a1, v_res, meta_a=r_a1["engine"], meta_b=r_resized["engine"])
        sim_diff = cosine_similarity(v_a1, v_b1, meta_a=r_a1["engine"], meta_b=r_b1["engine"])

        print(f"\nOBS sim_same={sim_same:.6f} sim_resized={sim_resized:.6f} sim_diff={sim_diff:.6f}")
        assert sim_resized > sim_diff
        if sim_same > 0.99:
            pytest.skip(
                f"BLOCKED: person_a_front_2.jpg is a near-duplicate of person_a_front.jpg "
                f"(cosine={sim_same:.6f} > 0.99); genuinely distinct same-person photo required."
            )
        assert sim_same > sim_diff
    finally:
        client.close()


def test_real_engine_api_register_restart_and_reenroll(tmp_path: Path):
    enroll_first = (
        "person_a_front_enroll.jpg"
        if (FIXTURES_DIR / "person_a_front_enroll.jpg").is_file()
        else "person_a_front.jpg"
    )
    enroll_second = (
        "person_a_front_2.jpg"
        if (FIXTURES_DIR / "person_a_front_2.jpg").is_file()
        else "person_a_side.jpg"
    )
    paths = _require_fixtures(enroll_first, enroll_second)

    real_settings = get_settings()
    model_pack_dir = real_settings.face_model_dir_path / "models" / real_settings.FACE_MODEL_NAME
    if not model_pack_dir.is_dir() or not list(model_pack_dir.glob("*.onnx")):
        pytest.skip(f"InsightFace model pack '{real_settings.FACE_MODEL_NAME}' is missing.")

    db_file = tmp_path / "real_flow.db"
    storage_dir = tmp_path / "storage" / "videos"
    storage_dir.mkdir(parents=True, exist_ok=True)
    test_settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_DIR=str(storage_dir),
        FACE_MODEL_NAME=real_settings.FACE_MODEL_NAME,
        FACE_MODEL_DIR=str(real_settings.face_model_dir_path),
        FACE_DEVICE=real_settings.FACE_DEVICE,
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
    )

    first_bytes = paths[enroll_first].read_bytes()
    if len(first_bytes) > 5 * 1024 * 1024:
        first_bytes = normalize_and_reencode_image(first_bytes, test_settings).jpeg_bytes
    second_bytes = paths[enroll_second].read_bytes()
    if len(second_bytes) > 5 * 1024 * 1024:
        second_bytes = normalize_and_reencode_image(second_bytes, test_settings).jpeg_bytes

    engine_1 = build_engine(test_settings.DATABASE_URL)
    Base.metadata.create_all(bind=engine_1)
    SL1 = sessionmaker(bind=engine_1, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL1() as db:
        from tests.conftest import clear_test_must_change_password

        seed_initial_data(db, test_settings)
        clear_test_must_change_password(db)

    def _make_wired_app(sl):
        app_inst = create_app(custom_settings=test_settings)

        def _override():
            db = sl()
            try:
                yield db
            finally:
                db.close()

        app_inst.dependency_overrides[get_db] = _override
        return app_inst

    # Phase A: Register through real HTTP API + real spawned buffalo_l worker
    app1 = _make_wired_app(SL1)
    with TestClient(app1) as c1:
        op_hdr = auth_header(c1, "operator", "operator123")
        reg = c1.post(
            "/api/persons/register",
            headers=op_hdr,
            files={"photo": (enroll_first, first_bytes, "image/jpeg")},
            data={
                "case_ref": "REAL-FLOW-001",
                "display_name": "Real Pipeline Verification",
                "case_type": "other",
                "authorization_confirmed": "true",
                "acknowledge_warnings": "true",
            },
        )
        assert reg.status_code == 201, reg.text
        person_id = reg.json()["person"]["id"]
        first_model_ver = reg.json()["person"]["model"]["version"]
    engine_1.dispose()

    # Phase B: Simulate full server restart (new FastAPI app + new DB engine + fresh worker warmup), verify still enrolled -> re-enroll
    engine_2 = build_engine(test_settings.DATABASE_URL)
    SL2 = sessionmaker(bind=engine_2, autoflush=False, autocommit=False, expire_on_commit=False)
    app2 = _make_wired_app(SL2)
    with TestClient(app2) as c2:
        admin_hdr = auth_header(c2, "admin", "admin123")
        op_hdr_2 = auth_header(c2, "operator", "operator123")

        warm = c2.post("/api/face-engine/warmup", headers=admin_hdr)
        assert warm.status_code == 200
        assert warm.json()["model_version"] == first_model_ver

        fetched = c2.get(f"/api/persons/{person_id}", headers=op_hdr_2)
        assert fetched.status_code == 200
        assert fetched.json()["enrollment_status"] == "enrolled"
        assert fetched.json()["model"]["version"] == first_model_ver

        reenroll = c2.post(
            f"/api/persons/{person_id}/enroll",
            headers=op_hdr_2,
            files={"photo": (enroll_second, second_bytes, "image/jpeg")},
            data={
                "authorization_confirmed": "true",
                "acknowledge_warnings": "true",
                "replace": "true",
                "replace_reason": "Secondary fixture replacement verification",
            },
        )
        assert reenroll.status_code == 200, reenroll.text
        assert reenroll.json()["person"]["replace_count"] == 1

    with SL2() as db:
        rows = list(db.scalars(select(FaceEmbedding).where(FaceEmbedding.person_id == person_id)).all())
        assert len(rows) == 2
        inactive_rows = [r for r in rows if not r.is_active]
        active_rows = [r for r in rows if r.is_active]
        assert len(inactive_rows) == 1
        assert len(active_rows) == 1
        assert inactive_rows[0].deactivated_reason == "replaced"
    engine_2.dispose()
