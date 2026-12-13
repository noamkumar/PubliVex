"""Phase 1 tests: hardware-independent AI initialization, auto-workers, CPU fallback & health telemetry."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
from pathlib import Path
import time
from typing import Any

from fastapi.testclient import TestClient
import numpy as np
import pytest

from ai_engine.hardware import (
    HardwareMonitor,
    compute_ort_thread_budget,
    get_hardware_snapshot,
    resolve_auto_worker_count,
    resolve_runtime_profile,
)
from ai_engine.worker import FaceEngineClient, FaceEngineConfig, FakeFaceEngine, _load_real_models
from app.config import Settings, validate_security_settings
from app.main import create_app


def _p1_settings(tmp_path: Path, **overrides: Any) -> Settings:
    from cryptography.fernet import Fernet

    db_path = tmp_path / "phase1.sqlite3"
    base = dict(
        DATABASE_URL=f"sqlite:///{db_path.as_posix()}",
        DEPLOYMENT_MODE="demo",
        JWT_SECRET="phase1-jwt-secret-key-minimum-32-chars!!",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        LOG_DIR=str(tmp_path / "logs"),
        HOST="127.0.0.1",
        PORT=8091,
        FACE_PRELOAD=False,
        FACE_WORKERS=0,
        FACE_ALLOW_CPU_FALLBACK=True,
        RUNTIME_PROFILE="auto",
        ADAPTIVE_HARDWARE_ENABLED=True,
        RETENTION_AUTORUN=False,
        HEALTH_MONITOR_ENABLED=False,
        ALLOW_INSECURE_LAN=True,
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_hardware_monitor_and_auto_worker_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    mon = HardwareMonitor(ttl_seconds=10.0)
    snap1 = mon.snapshot()
    snap2 = mon.snapshot()
    assert snap1 is snap2  # TTL cache hit
    assert snap1.cpu_logical >= 1
    assert snap1.cpu_physical >= 1
    assert snap1.ram_total_gb > 0.0
    assert snap1.preferred_device in {"cuda", "directml", "cpu"}
    assert "CPUExecutionProvider" in snap1.available_providers or snap1.available_providers == ()

    # Global helper works without errors
    assert get_hardware_snapshot().cpu_logical >= 1

    # GPU hardware never spawns duplicate model copies by default
    gpu_snap = mon.snapshot(force_refresh=True)
    assert resolve_auto_worker_count(0, device="directml", cpu_logical=16, total_ram_gb=32.0) == 1

    # Low-resource CPU stays single-worker
    assert resolve_auto_worker_count(0, device="cpu", cpu_logical=4, total_ram_gb=4.0) == 1

    # Strong 8+ core 8+ GB CPU scales to 2 workers
    assert resolve_auto_worker_count(0, device="cpu", cpu_logical=12, total_ram_gb=16.0) == 2

    # Explicit user configuration overrides auto selection (clamped 1..4)
    assert resolve_auto_worker_count(3, device="directml", cpu_logical=16, total_ram_gb=32.0) == 3

    # Explicit ORT thread budget keeps aggregate worker threads within P-core budget (<=4)
    intra1, inter1 = compute_ort_thread_budget(
        device="cpu", worker_count=2, cpu_logical=12, cpu_physical=8, configured_intra=0, configured_inter=0
    )
    assert 1 <= intra1 <= 2
    assert inter1 == 1
    assert compute_ort_thread_budget(
        device="cpu", worker_count=1, cpu_logical=8, cpu_physical=4, configured_intra=3, configured_inter=1
    ) == (3, 1)


def test_runtime_profile_adaptation() -> None:
    perf = resolve_runtime_profile(
        requested_profile="auto",
        device="directml",
        cpu_logical=16,
        total_ram_gb=16.0,
        available_ram_gb=6.0,
        cpu_percent=30.0,
        ram_percent=50.0,
        active_cameras=1,
        engine_p50_ms=42.0,
    )
    assert perf.profile == "performance"
    assert perf.det_size_cap >= 800
    assert perf.multi_scale_enabled is True

    bal_multi_cam = resolve_runtime_profile(
        requested_profile="auto",
        device="directml",
        cpu_logical=16,
        total_ram_gb=16.0,
        available_ram_gb=6.0,
        cpu_percent=40.0,
        ram_percent=55.0,
        active_cameras=4,
        engine_p50_ms=95.0,
    )
    assert bal_multi_cam.profile == "balanced"
    assert bal_multi_cam.det_size_cap == 640

    low_cpu_laptop = resolve_runtime_profile(
        requested_profile="auto",
        device="cpu",
        cpu_logical=4,
        total_ram_gb=8.0,
        available_ram_gb=3.0,
        cpu_percent=45.0,
        ram_percent=60.0,
        active_cameras=1,
        engine_p50_ms=110.0,
    )
    assert low_cpu_laptop.profile == "low_resource"
    assert low_cpu_laptop.det_size_cap == 480
    assert low_cpu_laptop.max_faces_per_frame == 10

    forced = resolve_runtime_profile(
        requested_profile="performance",
        device="cpu",
        cpu_logical=4,
        total_ram_gb=4.0,
        available_ram_gb=1.0,
        cpu_percent=90.0,
        ram_percent=90.0,
        active_cameras=4,
    )
    assert forced.profile == "performance"
    assert forced.reason == "configured=performance"


def test_gpu_failure_safely_falls_back_to_cpu(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import onnxruntime as ort
    import ai_engine.worker as worker_mod

    monkeypatch.setattr(ort, "get_available_providers", lambda: ["DmlExecutionProvider", "CPUExecutionProvider"])

    calls: list[tuple[list[str], str]] = []

    class _FakeDet:
        detector_name = "scrfd"
        detector_version = "det_10g"
        providers_in_use = ["CPUExecutionProvider"]

        def detect(self, *args: Any, **kwargs: Any) -> list[Any]:
            return []

    class _FakeRec:
        model_name = "buffalo_l"
        model_version = "w600k_r50"
        dimension = 512
        providers_in_use = ["CPUExecutionProvider"]

        def extract_aligned_batch(self, crops: list[Any]) -> list[tuple[Any, Any]]:
            return [(None, None) for _ in crops]

    def _mock_init(cfg: FaceEngineConfig, *, providers: list[str], selected_device: str, **kwargs: Any):
        calls.append((list(providers), selected_device))
        if selected_device in {"directml", "cuda"}:
            raise RuntimeError("Simulated GPU driver crash / DXGI device hung")
        return (
            _FakeDet(),
            _FakeRec(),
            {
                "state": "ready",
                "model_name": "buffalo_l",
                "model_version": "w600k_r50",
                "dimension": 512,
                "detector_name": "scrfd",
                "detector_version": "det_10g",
                "alignment_spec": "arcface_112",
                "embedding_normalization": "l2",
                "similarity_metric": "cosine",
                "onnx_files": [],
                "device": "cpu",
                "providers_in_use": ["CPUExecutionProvider"],
                "ort_intra_op_threads": 2,
                "ort_inter_op_threads": 1,
                "load_ms": 1.0,
                "warmup_ms": 1.0,
                "fallback_used": False,
                "fallback_reason": None,
                "last_error": None,
            },
        )

    monkeypatch.setattr(worker_mod, "_init_models_for_provider", _mock_init)

    # Auto / fallback allowed recovers seamlessly on CPUExecutionProvider
    cfg_auto = FaceEngineConfig(model_dir=str(tmp_path), device="auto", allow_cpu_fallback=True, workers=1)
    _, _, meta = _load_real_models(cfg_auto)
    assert meta["device"] == "cpu"
    assert meta["providers_in_use"] == ["CPUExecutionProvider"]
    assert meta["fallback_used"] is True
    assert "init/warmup failed" in (meta["fallback_reason"] or "")
    assert [c[1] for c in calls] == ["directml", "cpu"]

    # Explicit GPU with fallback disabled surfaces error rather than silently ignoring flag
    calls.clear()
    cfg_strict = FaceEngineConfig(model_dir=str(tmp_path), device="directml", allow_cpu_fallback=False, workers=1)
    with pytest.raises(RuntimeError, match="Simulated GPU driver crash"):
        _load_real_models(cfg_strict)
    assert [c[1] for c in calls] == ["directml"]


def test_config_validation_and_parallel_fake_warmup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TESTING", "1")
    good = _p1_settings(tmp_path, FACE_WORKERS=0, RUNTIME_PROFILE="balanced")
    validate_security_settings(good)

    bad_workers = _p1_settings(tmp_path, FACE_WORKERS=6)
    with pytest.raises(RuntimeError, match="FACE_WORKERS"):
        validate_security_settings(bad_workers)

    bad_prof = _p1_settings(tmp_path, RUNTIME_PROFILE="turbo_mode")
    with pytest.raises(RuntimeError, match="RUNTIME_PROFILE"):
        validate_security_settings(bad_prof)

    client = FaceEngineClient(
        FaceEngineConfig(model_dir=str(tmp_path), workers=2, preload=False),
        testing_fake=FakeFaceEngine(),
    )
    meta = client.warmup()
    assert meta["state"] == "ready"
    status = client.status()
    assert status["workers"] == 2
    assert isinstance(status["init_ms"], float)
    client.close()


def test_health_endpoint_exposes_hardware_profile_and_non_blocking_preload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database.base import Base  # noqa: PLC0415
    from app.database.session import build_engine  # noqa: PLC0415

    monkeypatch.setenv("TESTING", "1")
    settings = _p1_settings(tmp_path, FACE_PRELOAD=True, FACE_WORKERS=0)
    eng = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(eng)
    eng.dispose()
    app = create_app(custom_settings=settings, testing_fake_face_engine=FakeFaceEngine())
    with TestClient(app) as client:
        # Give background preload task a moment to complete
        for _ in range(25):
            r = client.get("/api/system/health")
            assert r.status_code == 200
            body = r.json()
            if (body.get("face_engine") or {}).get("state") == "ready":
                break
            time.sleep(0.05)
        r = client.get("/api/system/health")
        assert r.status_code == 200
        body = r.json()
        assert body["workers"] >= 1
        assert isinstance(body["hardware"], dict)
        assert body["hardware"]["cpu_logical"] >= 1
        assert body["hardware"]["ram_total_gb"] > 0.0
        assert isinstance(body["runtime_profile"], dict)
        assert body["runtime_profile"]["profile"] in {"performance", "balanced", "low_resource"}
        assert body["face_engine"]["runtime_profile_setting"] == "auto"
        assert body["face_engine"]["adaptive_hardware_enabled"] is True
