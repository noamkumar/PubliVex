"""Phase 6 tests: 8-camera fair scheduling (4 CCTV + 4 Mobile), starvation immunity, and per-camera telemetry."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import time
from typing import Any

import cv2
import numpy as np
from cryptography.fernet import Fernet
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ai_engine.feature_extraction.pipeline import QualityThresholds
from ai_engine.worker import FaceEngineClient, FaceEngineConfig
from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, MediaObject
from app.models.facility import Location
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.analysis.event_writer import EventWriter
from app.services.analysis.gallery_cache import GalleryCache
from app.services.analysis.scheduler import AnalysisScheduler
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.seed_service import seed_initial_data
from app.storage import build_media_store
from camera_engine.frame_packet import FramePacket
from camera_engine.stream_manager import IngestConfig
from tests.conftest import auth_header

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = REPO_ROOT / "backend" / "models"
FACES_DIR = REPO_ROOT / "backend" / "tests" / "fixtures" / "faces"


def test_phase6_capacity_defaults_support_4_cctv_plus_4_mobile_and_4_batch() -> None:
    cfg = Settings(
        _env_file=None,
        DATABASE_URL="sqlite:///:memory:",
        JWT_SECRET="test-secret-key-at-least-32-characters-long",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
    )
    ingest = IngestConfig()
    assert cfg.MAX_LIVE_PANEL_SESSIONS >= 8
    assert cfg.MAX_CONCURRENT_PROCESSING >= 12
    assert ingest.max_live_panel_sessions >= 8
    assert ingest.max_concurrent >= 12


@pytest.mark.model
def test_phase6_eight_camera_fair_scheduling_no_starvation_and_per_camera_telemetry(tmp_path: Path) -> None:
    enroll_path = FACES_DIR / "person_a_front_enroll.jpg"
    probe_path = FACES_DIR / "person_a_front.jpg"
    if not enroll_path.is_file() or not probe_path.is_file():
        pytest.skip("Missing face fixtures")
    if not (MODEL_DIR / "models" / "buffalo_l" / "w600k_r50.onnx").is_file():
        pytest.skip("Missing buffalo_l models")

    db_path = tmp_path / "phase6_multicam.db"
    st_dir = tmp_path / "storage"
    (st_dir / "videos").mkdir(parents=True, exist_ok=True)
    dev_mode = os.environ.get("FACE_DEVICE", "auto")
    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_path.as_posix()}",
        JWT_SECRET="phase6-secret-key-at-least-32-characters-long",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(st_dir),
        BACKUP_DIR=str(tmp_path / "backups"),
        DEPLOYMENT_MODE="demo",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        ANALYSIS_DET_SIZE=640,
        TRACKING_ENABLED=True,
        FACE_WORKERS=0,
    )
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    face_client = FaceEngineClient(
        FaceEngineConfig(model_name="buffalo_l", model_dir=str(MODEL_DIR), device=dev_mode, det_size=640, workers=0)
    )
    try:
        meta = face_client.warmup()
        enroll_bgr = cv2.imread(str(enroll_path))
        enr = face_client.analyze_rgb(cv2.cvtColor(enroll_bgr, cv2.COLOR_BGR2RGB), QualityThresholds())
        assert enr["embedding_bytes"] is not None

        meta = enr["engine"]
        with sf() as db:
            seed_initial_data(db, settings)
            usr = db.scalar(select(User).order_by(User.id.asc()))
            loc = db.scalar(select(Location).order_by(Location.id.asc()))
            for i in range(8):
                src = "CCTV" if i < 4 else "MOBILE"
                cam = Camera(
                    id=100 + i,
                    camera_code=f"{src}-0{i}",
                    name=f"{src} Cam {i}",
                    source_type=src,
                    source_mode="LIVE",
                    location_id=loc.id,
                    status="online",
                    is_enabled=True,
                )
                db.add(cam)
                db.flush()
                db.add(
                    ProcessingSession(
                        id=f"p6-sess-{i}",
                        camera_id=cam.id,
                        source_type=src,
                        source_mode="LIVE",
                        session_mode="live_paced",
                        status="running",
                        sample_fps=2.0,
                        max_frame_side=960,
                        started_by=usr.id,
                        analysis_enabled=True,
                        analysis_state="running",
                    )
                )
            p = Person(case_ref="P6-01", display_name="Person Six", case_type="other", status="active", created_by=usr.id)
            db.add(p)
            db.flush()
            mo = MediaObject(
                storage_key="reference_faces/p6_a.enc",
                media_type="reference_face",
                mime_type="image/jpeg",
                size_bytes=1,
                checksum="0" * 64,
                is_encrypted=True,
                is_active=True,
            )
            db.add(mo)
            db.flush()
            db.add(
                FaceEmbedding(
                    person_id=p.id,
                    vector_data=encrypt_biometric_bytes(enr["embedding_bytes"], settings=settings),
                    dimension=int(meta["dimension"]),
                    model_name=meta["model_name"],
                    model_version=meta["model_version"],
                    detector_name=meta["detector_name"],
                    detector_version=meta["detector_version"],
                    alignment_spec=meta["alignment_spec"],
                    embedding_normalization=meta["embedding_normalization"],
                    similarity_metric="cosine",
                    det_score=0.92,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.9, "y2": 0.9},
                    quality_json={"quality_tier": "high"},
                    source_media_id=mo.id,
                    enrolled_by=usr.id,
                    authorization_confirmed=True,
                    is_active=True,
                )
            )
            db.commit()

        raw_probe = cv2.imread(str(probe_path))
        rh, rw = raw_probe.shape[:2]
        scale = min(960.0 / rw, 540.0 / rh)
        pw, ph = max(1, int(round(rw * scale))), max(1, int(round(rh * scale)))
        probe_720 = np.full((540, 960, 3), 24, dtype=np.uint8)
        y0, x0 = (540 - ph) // 2, (960 - pw) // 2
        probe_720[y0 : y0 + ph, x0 : x0 + pw] = cv2.resize(raw_probe, (pw, ph))
        m_shift = np.float32([[1, 0, 28], [0, 1, 0]])
        probe_720_moved = cv2.warpAffine(probe_720, m_shift, (960, 540), borderMode=cv2.BORDER_CONSTANT, borderValue=(24, 24, 24))

        async def _run_8cam() -> tuple[list[dict[str, Any]], dict[str, Any]]:
            media_store = build_media_store(settings)
            media_store.ensure_dirs()
            gc = GalleryCache(settings)
            sm = MatchingSettingsManager(settings)
            ew = EventWriter(session_factory=sf, settings=settings, media_store=media_store)
            sched = AnalysisScheduler(
                settings=settings,
                session_factory=sf,
                face_engine=face_client,
                gallery_cache=gc,
                settings_manager=sm,
                event_writer=ew,
            )
            sched.start()
            try:
                for i in range(8):
                    src = "CCTV" if i < 4 else "MOBILE"
                    sched.register_session(
                        session_id=f"p6-sess-{i}",
                        camera_id=100 + i,
                        camera_code=f"{src}-0{i}",
                        source_mode="LIVE",
                        session_mode="live_paced",
                        initial_state="running",
                    )

                for wave in range(10):
                    now_utc = datetime.now(timezone.utc)
                    now_m = time.monotonic()
                    for i in range(8):
                        src = "CCTV" if i < 4 else "MOBILE"
                        frame = probe_720_moved if (i == 0 and wave % 2 == 1) else probe_720
                        pkt = FramePacket(
                            camera_id=100 + i,
                            camera_code=f"{src}-0{i}",
                            source_type=src,
                            source_mode="LIVE",
                            session_id=f"p6-sess-{i}",
                            seq=wave + 1,
                            captured_at=now_utc,
                            video_pts_ms=None,
                            frame_bgr=frame.copy(),
                            width=960,
                            height=540,
                            original_width=1920,
                            original_height=1080,
                            timestamp_known=True,
                            timestamp_source="server_receive",
                            read_at=now_utc,
                            received_at=now_utc,
                            sampled_mono=now_m,
                        )
                        await sched.enqueue_packet(pkt)
                    await asyncio.sleep(0.28)

                for i in range(8):
                    await sched.drain_session(f"p6-sess-{i}", timeout=25.0)

                telemetry = sched.get_per_camera_telemetry()
                profile = sched.get_runtime_profile_snapshot()
                depths = sched.scheduler_queue_depths()["sessions"]
                assert all(d <= 1 for d in depths.values())
                return telemetry, profile
            finally:
                await sched.stop()

        telemetry, profile = asyncio.run(_run_8cam())
        assert len(telemetry) == 8
        assert profile["active_cameras"] == 8
        counts = [int(item["frames_analyzed"]) for item in telemetry]
        assert min(counts) >= 2, f"Camera starved across 8 streams: {telemetry}"
        assert (max(counts) - min(counts)) <= max(3, max(counts) // 2), f"Unfair skew across 8 streams: {counts}"
        for item in telemetry:
            assert item["recognized_tracks"] >= 1, f"Missing recognition on {item}"
            assert item["engine_p50_ms"] is not None and item["end_to_end_p50_ms"] is not None
    finally:
        face_client.close()


def test_phase6_system_health_exposes_per_camera_and_tracking_totals(app_ctx) -> None:
    client = app_ctx["client"]
    hdr = auth_header(client, "admin", "admin123")
    resp = client.get("/api/system/health", headers=hdr)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "hardware" in body and body["hardware"]["cpu_logical"] >= 1
    assert "runtime_profile" in body
    assert "analysis" in body
    analysis = body["analysis"]
    assert isinstance(analysis["per_camera"], list)
    assert set(analysis["tracking_totals"].keys()) >= {
        "active_tracks",
        "recognized_tracks",
        "uncertain_tracks",
        "unknown_faces",
        "dropped_frames",
    }
    sched = app_ctx["app"].state.mobile_runtime.analysis_scheduler
    sched.start()
    try:
        sched.register_session(
            session_id="health-cam-1",
            camera_id=991,
            camera_code="HLT-01",
            source_mode="LIVE",
            session_mode="live_paced",
            initial_state="running",
        )
        resp2 = client.get("/api/system/health", headers=hdr)
        assert resp2.status_code == 200
        per_cam = resp2.json()["analysis"]["per_camera"]
        row = next(r for r in per_cam if r["camera_code"] == "HLT-01")
        assert set(row.keys()) >= {"camera_fps", "ai_fps", "detect_p50_ms", "embed_p50_ms", "end_to_end_p50_ms", "queue_depth", "frames_dropped"}
    finally:
        sched.finalize_session_summary("health-cam-1", 991)
