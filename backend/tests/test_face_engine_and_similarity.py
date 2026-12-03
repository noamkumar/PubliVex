from __future__ import annotations

import logging
import os
from pathlib import Path
import time
from typing import Any

import numpy as np
import pytest

from ai_engine.face_matching.similarity import (
    IncompatibleEmbeddingError,
    check_compatible,
    cosine_similarity,
    validate_normalized_vector,
)
from ai_engine.feature_extraction.color import rgb_to_bgr
from ai_engine.feature_extraction.pipeline import QualityThresholds
from ai_engine.worker import FaceEngineClient, FaceEngineConfig, FaceEngineError, FakeFaceEngine, _select_providers


# Module-level worker targets for Windows multiprocessing("spawn") tests
def _hanging_worker(conn: Any, _cfg: dict[str, Any]) -> None:
    try:
        while True:
            req = conn.recv()
            cmd = req.get("cmd")
            if cmd == "shutdown":
                break
            if cmd == "warmup":
                conn.send({"ok": True, "status": {"state": "ready", "model_name": "test", "dimension": 4}})
            elif cmd == "analyze":
                time.sleep(8.0)
    except EOFError:
        pass


def _crash_once_or_always_worker(conn: Any, cfg: dict[str, Any]) -> None:
    crash_marker = Path(cfg["model_dir"]) / "crashed_once.flag"
    always_crash = cfg["model_name"] == "always_crash"
    try:
        while True:
            req = conn.recv()
            if req.get("cmd") == "shutdown":
                break
            if always_crash or not crash_marker.exists():
                crash_marker.write_text("1", encoding="utf-8")
                os._exit(1)
            conn.send(
                {
                    "ok": True,
                    "status": {
                        "state": "ready",
                        "model_name": cfg["model_name"],
                        "model_version": "recovered-v1",
                        "dimension": 4,
                        "detector_name": "det-test",
                        "detector_version": "det-v1",
                        "device": "cpu",
                        "providers_in_use": ["CPUExecutionProvider"],
                    },
                }
            )
    except EOFError:
        pass


def _make_base_settings(tmp_path: Path, **overrides: Any):
    from cryptography.fernet import Fernet
    from app.config import Settings

    key1 = Fernet.generate_key().decode("utf-8")
    key2 = Fernet.generate_key().decode("utf-8")
    params: dict[str, Any] = {
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        "JWT_SECRET": "pytest-jwt-secret-key-at-least-32-chars",
        "SECRETS_ENCRYPTION_KEY": key1,
        "BIOMETRIC_ENCRYPTION_KEY": key2,
        "STORAGE_DIR": str(tmp_path / "storage" / "videos"),
        "FACE_MODEL_DIR": str(tmp_path / "models"),
    }
    params.update(overrides)
    return Settings(**params)


def test_fake_face_engine_refuses_without_testing_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("TESTING", raising=False)
    with pytest.raises(RuntimeError, match="TESTING=1"):
        FakeFaceEngine()

    monkeypatch.setenv("TESTING", "1")
    fake = FakeFaceEngine()

    monkeypatch.setenv("TESTING", "0")
    with pytest.raises(RuntimeError, match="TESTING=1"):
        fake.load()
    with pytest.raises(RuntimeError, match="TESTING=1"):
        FaceEngineClient(testing_fake=fake)


def test_rgb_to_bgr_color_conversion_and_validation():
    # Pure RGB red: R=255, G=0, B=0 -> BGR: B=0, G=0, R=255
    rgb = np.zeros((16, 16, 3), dtype=np.uint8)
    rgb[..., 0] = 255
    bgr = rgb_to_bgr(rgb)
    assert bgr.flags["C_CONTIGUOUS"]
    assert bgr.dtype == np.uint8
    assert tuple(int(c) for c in bgr[0, 0]) == (0, 0, 255)

    with pytest.raises(ValueError, match="HxWx3 uint8"):
        rgb_to_bgr(np.zeros((16, 16), dtype=np.uint8))


def test_cosine_similarity_and_compatibility_guards():
    v1 = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    v2 = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)
    v3 = np.array([-1.0, 0.0, 0.0, 0.0], dtype=np.float32)

    assert cosine_similarity(v1, v1) == pytest.approx(1.0, abs=1e-6)
    assert cosine_similarity(v1, v2) == pytest.approx(0.0, abs=1e-6)
    assert cosine_similarity(v1, v3) == pytest.approx(-1.0, abs=1e-6)

    # Non-unit norm rejected
    half_norm = np.array([0.5, 0.0, 0.0, 0.0], dtype=np.float32)
    with pytest.raises(ValueError, match="L2-normalized"):
        cosine_similarity(half_norm, v1)

    # NaN / Inf / dimension mismatch rejected
    with pytest.raises(ValueError, match="non-finite"):
        validate_normalized_vector(np.array([np.nan, 1.0], dtype=np.float32))
    with pytest.raises(ValueError, match="dimension mismatch"):
        cosine_similarity(v1, np.array([1.0, 0.0], dtype=np.float32))

    base_meta = {
        "model_name": "buffalo_l/w600k_r50",
        "model_version": "v1",
        "dimension": 4,
        "alignment_spec": "arcface_112x112_5pt_similarity",
        "embedding_normalization": "L2",
    }
    assert cosine_similarity(v1, v1, meta_a=base_meta, meta_b=dict(base_meta)) == pytest.approx(1.0, abs=1e-6)

    for key, bad_val in (
        ("model_name", "other_model"),
        ("model_version", "v2"),
        ("dimension", 128),
        ("alignment_spec", "mtcnn_crop"),
        ("embedding_normalization", "none"),
    ):
        mismatched = {**base_meta, key: bad_val}
        with pytest.raises(IncompatibleEmbeddingError, match=key):
            cosine_similarity(v1, v1, meta_a=base_meta, meta_b=mismatched)


def test_biometric_key_validation_and_roundtrip(tmp_path: Path):
    from cryptography.fernet import Fernet
    from app.config import validate_security_settings
    from app.services.biometric_crypto import (
        decrypt_biometric_bytes,
        decrypt_embedding_vector,
        encrypt_biometric_bytes,
        encrypt_embedding_vector,
    )

    # Missing key
    with pytest.raises(RuntimeError, match="BIOMETRIC_ENCRYPTION_KEY"):
        validate_security_settings(_make_base_settings(tmp_path, BIOMETRIC_ENCRYPTION_KEY=""))

    # Placeholder key
    with pytest.raises(RuntimeError, match="BIOMETRIC_ENCRYPTION_KEY"):
        validate_security_settings(_make_base_settings(tmp_path, BIOMETRIC_ENCRYPTION_KEY="change-me"))

    # Invalid Fernet key
    with pytest.raises(RuntimeError, match="Invalid BIOMETRIC_ENCRYPTION_KEY"):
        validate_security_settings(_make_base_settings(tmp_path, BIOMETRIC_ENCRYPTION_KEY="not-a-valid-fernet-key"))

    # Equal to SECRETS_ENCRYPTION_KEY
    shared = Fernet.generate_key().decode("utf-8")
    with pytest.raises(RuntimeError, match="distinct from SECRETS_ENCRYPTION_KEY"):
        validate_security_settings(
            _make_base_settings(tmp_path, SECRETS_ENCRYPTION_KEY=shared, BIOMETRIC_ENCRYPTION_KEY=shared)
        )

    # Roundtrip with separate keys
    from sqlalchemy.orm import sessionmaker
    from app.database.base import Base
    from app.database.session import build_engine
    from app.models.camera import MediaObject
    from app.services.person_service import check_biometric_storage_integrity

    settings = _make_base_settings(tmp_path)
    validate_security_settings(settings)

    sample_vec = np.zeros(512, dtype="<f4")
    sample_vec[0] = 0.6
    sample_vec[1] = 0.8
    enc_vec = encrypt_embedding_vector(sample_vec.tobytes(), 512, settings)
    assert enc_vec != sample_vec.tobytes()
    dec_vec = decrypt_embedding_vector(enc_vec, 512, settings)
    assert np.allclose(dec_vec, sample_vec)

    # Wrong key fails decryption
    wrong_settings = _make_base_settings(tmp_path)
    with pytest.raises(Exception, match="could not be decrypted"):
        decrypt_biometric_bytes(enc_vec, wrong_settings)


def test_spawned_worker_timeout_kill_and_crash_recovery(tmp_path: Path):
    cfg = FaceEngineConfig(
        model_name="timeout_test",
        model_dir=str(tmp_path),
        job_timeout_seconds=2.5,
        max_pending_jobs=2,
    )
    client = FaceEngineClient(cfg, worker_target=_hanging_worker)
    try:
        warmup_res = client.warmup()
        assert warmup_res["state"] == "ready"
        old_pid = client._proc.pid

        rgb = np.zeros((64, 64, 3), dtype=np.uint8)
        with pytest.raises(FaceEngineError) as exc_info:
            client.analyze_rgb(rgb, QualityThresholds())
        assert exc_info.value.code == "ENGINE_TIMEOUT"
        assert exc_info.value.http_status == 504
        assert client._proc is None

        # Next call respawns cleanly
        res2 = client.warmup()
        assert res2["state"] == "ready"
        assert client._proc is not None and client._proc.pid != old_pid
    finally:
        client.close()

    # Crash once -> retries automatically and succeeds
    crash_dir = tmp_path / "crash_once"
    crash_dir.mkdir()
    c_cfg = FaceEngineConfig(model_name="crash_once", model_dir=str(crash_dir), job_timeout_seconds=5.0)
    c_client = FaceEngineClient(c_cfg, worker_target=_crash_once_or_always_worker)
    try:
        res = c_client.warmup()
        assert res["state"] == "ready"
        assert res["model_version"] == "recovered-v1"
    finally:
        c_client.close()

    # Crash twice -> raises ENGINE_UNAVAILABLE
    a_cfg = FaceEngineConfig(model_name="always_crash", model_dir=str(crash_dir), job_timeout_seconds=5.0)
    a_client = FaceEngineClient(a_cfg, worker_target=_crash_once_or_always_worker)
    try:
        with pytest.raises(FaceEngineError) as exc_info:
            a_client.warmup()
        assert exc_info.value.code == "ENGINE_UNAVAILABLE"
        assert exc_info.value.http_status == 503
    finally:
        a_client.close()


def test_engine_busy_pending_limit_and_missing_model_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TESTING", "1")
    import threading

    entered = threading.Event()
    release = threading.Event()

    def _slow_handler(_bgr):
        entered.set()
        release.wait(timeout=5.0)
        return {}

    busy_client = FaceEngineClient(
        FaceEngineConfig(max_pending_jobs=1),
        testing_fake=FakeFaceEngine(handler=_slow_handler),
    )
    rgb = np.full((240, 240, 3), 128, dtype=np.uint8)
    errs: list[FaceEngineError] = []

    def _first_call():
        busy_client.analyze_rgb(rgb, QualityThresholds())

    t = threading.Thread(target=_first_call)
    t.start()
    try:
        assert entered.wait(timeout=3.0)
        with pytest.raises(FaceEngineError) as exc_info:
            busy_client.analyze_rgb(rgb, QualityThresholds())
        errs.append(exc_info.value)
        assert exc_info.value.code == "ENGINE_BUSY"
        assert exc_info.value.http_status == 503
    finally:
        release.set()
        t.join(timeout=5.0)
        busy_client.close()

    # Real worker with missing model pack in empty folder must return ENGINE_UNAVAILABLE and never expose full path
    empty_models = tmp_path / "secret_empty_model_root"
    empty_models.mkdir()
    real_client = FaceEngineClient(
        FaceEngineConfig(
            model_name="nonexistent_pack_xyz",
            model_dir=str(empty_models),
            device="cpu",
            job_timeout_seconds=15.0,
        )
    )
    try:
        with pytest.raises(FaceEngineError) as exc_info:
            real_client.warmup()
        assert exc_info.value.code == "ENGINE_UNAVAILABLE"
        assert str(empty_models) not in exc_info.value.message
    finally:
        real_client.close()


def test_provider_selection_and_biometric_storage_integrity(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    assert _select_providers("auto", ["CUDAExecutionProvider", "CPUExecutionProvider"]) == (
        ["CUDAExecutionProvider", "CPUExecutionProvider"],
        "cuda",
        0,
    )
    assert _select_providers("cpu", ["CUDAExecutionProvider", "CPUExecutionProvider"]) == (
        ["CPUExecutionProvider"],
        "cpu",
        -1,
    )
    with pytest.raises(RuntimeError, match="CUDAExecutionProvider"):
        _select_providers("cuda", ["CPUExecutionProvider"])

    from sqlalchemy.orm import sessionmaker
    from app.database.base import Base
    from app.database.session import build_engine
    from app.models.camera import MediaObject
    from app.services.person_service import check_biometric_storage_integrity

    settings = _make_base_settings(tmp_path)
    engine = build_engine(settings.DATABASE_URL)
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    ref_dir = settings.storage_reference_faces_dir
    ref_dir.mkdir(parents=True, exist_ok=True)

    with SessionLocal() as db:
        m1 = MediaObject(
            media_type="reference_face",
            original_filename=None,
            storage_key="present.bin",
            mime_type="image/jpeg",
            size_bytes=123,
            checksum="abc1",
            is_encrypted=True,
            is_active=True,
        )
        m2 = MediaObject(
            media_type="reference_face",
            original_filename=None,
            storage_key="missing_file.bin",
            mime_type="image/jpeg",
            size_bytes=123,
            checksum="abc2",
            is_encrypted=True,
            is_active=True,
        )
        db.add_all([m1, m2])
        db.commit()

        (ref_dir / "present.bin").write_bytes(b"encrypted-blob")
        (ref_dir / "orphan_leftover.bin").write_bytes(b"orphan-blob")

        with caplog.at_level(logging.INFO):
            report = check_biometric_storage_integrity(db, settings)

    engine.dispose()
    assert report["db_reference_media_count"] == 2
    assert report["disk_file_count"] == 2
    assert len(report["missing_files"]) == 1
    assert report["missing_files"][0]["storage_key"] == "missing_file.bin"
    assert report["orphan_files"] == ["orphan_leftover.bin"]


def _missing_ort_worker(conn: Any, cfg: dict[str, Any]) -> None:
    import sys

    sys.modules["onnxruntime"] = None  # type: ignore[assignment]
    from ai_engine.worker import _worker_main

    _worker_main(conn, cfg)


def test_onnxruntime_unavailable_and_health_when_model_absent(tmp_path: Path):
    cfg = FaceEngineConfig(
        model_name="buffalo_l",
        model_dir=str(tmp_path / "empty_models"),
        device="cpu",
        job_timeout_seconds=10.0,
    )
    client = FaceEngineClient(cfg, worker_target=_missing_ort_worker)
    try:
        with pytest.raises(FaceEngineError) as exc_info:
            client.warmup()
        assert exc_info.value.code == "ENGINE_UNAVAILABLE"
        assert exc_info.value.http_status == 503
        st = client.status()
        assert st["state"] == "error"
        assert st["last_error"]
    finally:
        client.close()

    # FastAPI app starts cleanly with empty model dir (state="not_loaded")
    from fastapi.testclient import TestClient
    from sqlalchemy import select
    from sqlalchemy.orm import sessionmaker
    from app.database.base import Base
    from app.database.session import build_engine, get_db
    from app.main import create_app
    from app.models.biometric import FaceEmbedding, Person
    from app.models.camera import MediaObject
    from app.models.user import User
    from app.services.biometric_crypto import encrypt_embedding_vector
    from app.services.seed_service import seed_initial_data
    from tests.conftest import auth_header

    settings = _make_base_settings(tmp_path, SEED_ADMIN_PASSWORD="admin123", SEED_OPERATOR_PASSWORD="operator123")
    engine = build_engine(settings.DATABASE_URL)
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SessionLocal() as db:
        from tests.conftest import clear_test_must_change_password

        seed_initial_data(db, settings)
        clear_test_must_change_password(db)
        op = db.scalar(select(User).where(User.username == "operator"))
        assert op is not None
        media = MediaObject(
            media_type="reference_face",
            original_filename=None,
            storage_key="absent_model.bin",
            mime_type="image/jpeg",
            size_bytes=16,
            checksum="0" * 64,
            is_encrypted=True,
            is_active=True,
        )
        person = Person(
            case_ref="ABSENT-001",
            display_name="Preloaded Before Restart",
            case_type="other",
            status="active",
            created_by=op.id,
        )
        db.add_all([media, person])
        db.flush()
        vec = np.zeros(512, dtype="<f4")
        vec[0] = 1.0
        emb = FaceEmbedding(
            person_id=person.id,
            vector_data=encrypt_embedding_vector(vec.tobytes(), 512, settings),
            dimension=512,
            model_name="buffalo_l/w600k_r50",
            model_version="buffalo_l-absent0001",
            detector_name="buffalo_l/det_10g",
            detector_version="buffalo_l-det0001",
            alignment_spec="arcface_112_5pt_similarity",
            embedding_normalization="l2",
            similarity_metric="cosine",
            det_score=0.95,
            bbox_json={"x": 0.2, "y": 0.2, "w": 0.4, "h": 0.4},
            quality_json={"checks": [], "warnings": []},
            source_media_id=media.id,
            enrolled_by=op.id,
            authorization_confirmed=True,
            warnings_acknowledged=False,
            is_active=True,
        )
        db.add(emb)
        db.commit()

    app = create_app(custom_settings=settings)

    def _override():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as api_client:
        health = api_client.get("/api/system/health")
        assert health.status_code == 200
        fe = health.json()["face_engine"]
        assert fe["state"] == "not_loaded"
        assert fe["dimension"] is None

        op_hdr = auth_header(api_client, "operator", "operator123")
        listed = api_client.get("/api/persons", headers=op_hdr)
        assert listed.status_code == 200
        assert listed.json()["items"][0]["enrollment_status"] == "unknown (engine not loaded)"

    engine.dispose()

