"""Phase 3 tests: continuous person tracking, identity hysteresis, conflict safety, and visual reassociation."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet
import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ai_engine.worker import FaceEngineClient, FaceEngineConfig, FakeFaceEngine
from app.config import Settings, validate_security_settings
from app.database.base import Base
from app.database.session import build_engine
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, MediaObject
from app.models.detection import Detection
from app.models.facility import Location
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.analysis.event_writer import EventWriter
from app.services.analysis.gallery_cache import GalleryCache
from app.services.analysis.scheduler import AnalysisScheduler, FaceMatchConsumer
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.analysis.tracker import TrackerConfig, WithinCameraTracker
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.seed_service import seed_initial_data
from app.storage import build_media_store
from camera_engine.frame_bus import FrameBus
from camera_engine.frame_packet import FramePacket


def _unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(512).astype(np.float32)
    return (v / np.linalg.norm(v)).astype(np.float32)


def _p3_settings(tmp_path: Path, **overrides: Any) -> Settings:
    db_path = tmp_path / "phase3.sqlite3"
    base = dict(
        DATABASE_URL=f"sqlite:///{db_path.as_posix()}",
        DEPLOYMENT_MODE="demo",
        JWT_SECRET="phase3-jwt-secret-key-minimum-32-chars!!",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        LOG_DIR=str(tmp_path / "logs"),
        HOST="127.0.0.1",
        PORT=8093,
        FACE_PRELOAD=False,
        FACE_WORKERS=1,
        RETENTION_AUTORUN=False,
        HEALTH_MONITOR_ENABLED=False,
        ALLOW_INSECURE_LAN=True,
        TRACK_IDENTITY_HOLD_SECONDS=3.0,
        TRACK_IDENTITY_UNCERTAIN_SECONDS=2.0,
        TRACK_REASSOCIATION_COSINE=0.58,
        FRAME_GATE_ENABLED=False,
        REID_CACHE_ENABLED=False,
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_phase3_config_validation_bounds(tmp_path: Path) -> None:
    validate_security_settings(_p3_settings(tmp_path))
    with pytest.raises(RuntimeError, match="TRACK_IDENTITY_HOLD_SECONDS"):
        validate_security_settings(_p3_settings(tmp_path, TRACK_IDENTITY_HOLD_SECONDS=25.0))
    with pytest.raises(RuntimeError, match="TRACK_REASSOCIATION_COSINE"):
        validate_security_settings(_p3_settings(tmp_path, TRACK_REASSOCIATION_COSINE=0.20))


def test_tracker_identity_states_hysteresis_reassociation_and_eviction() -> None:
    vec_a = _unit_vec(101)
    vec_b = _unit_vec(202)
    tracker = WithinCameraTracker(
        TrackerConfig(
            enabled=True,
            min_consecutive=2,
            lost_seconds=1.5,
            reset_gap_seconds=8.0,
            identity_hold_seconds=2.5,
            identity_uncertain_seconds=1.5,
            reassociation_cosine=0.58,
        )
    )
    tracker.register_session(session_id="s-p3", camera_id=1)

    # Frame 1 -> 'detected' (< min_consecutive=2)
    a1 = tracker.update_frame(
        session_id="s-p3", camera_id=1, seq=1, frame_time_s=0.0, captured_at=None, pts_ms=0.0,
        faces=[{"bbox_norm": [0.2, 0.2, 0.35, 0.45], "det_score": 0.90, "embedding_bytes": vec_a.tobytes(), "blur_laplacian": 120.0}],
    )
    assert a1[0].local_track_id is None
    assert a1[0].identity_state == "detected"

    # Frame 2 -> promoted to 'tracking', then confirmed -> 'recognized'
    a2 = tracker.update_frame(
        session_id="s-p3", camera_id=1, seq=2, frame_time_s=0.2, captured_at=None, pts_ms=200.0,
        faces=[{"bbox_norm": [0.21, 0.2, 0.36, 0.45], "det_score": 0.91, "embedding_bytes": vec_a.tobytes(), "blur_laplacian": 125.0}],
    )
    tid = int(a2[0].local_track_id)
    assert a2[0].identity_state == "tracking"
    tracker.record_track_embedding("s-p3", tid, emb_bytes=vec_a.tobytes(), det_score=0.91, face_px=95.0, blur_laplacian=125.0)
    tracker.record_confirmed_identity(
        "s-p3", tid, person_id=11, case_ref="C-11", display_name="Alice", case_type="other",
        score=0.84, frame_time_s=0.2, gallery_seq=1,
    )
    tracker.record_confirmed_identity(
        "s-p3", tid, person_id=11, case_ref="C-11", display_name="Alice", case_type="other",
        score=0.86, frame_time_s=0.4, gallery_seq=1,
    )
    stats = tracker.get_session_stats("s-p3")
    assert stats["recognized_tracks"] == 1

    # Within hold_seconds (1.0s after confirm) on blurry dip -> remains 'recognized'
    held1 = tracker.resolve_identity_fallback(
        "s-p3", tid, frame_time_s=1.4, gallery_seq=1, track_conflict=False, blur_laplacian=15.0
    )
    assert held1 is not None and held1["state"] == "recognized" and held1["person_id"] == 11

    # Beyond hold_seconds (2.5s) inside uncertain tail (4.0s total) -> 'temporarily_uncertain'
    held2 = tracker.resolve_identity_fallback(
        "s-p3", tid, frame_time_s=3.4, gallery_seq=1, track_conflict=False, blur_laplacian=15.0
    )
    assert held2 is not None and held2["state"] == "temporarily_uncertain" and held2["person_id"] == 11

    # Sharp visual contradiction (Person B overlaps cleanly) immediately clears identity
    contra = tracker.resolve_identity_fallback(
        "s-p3", tid, frame_time_s=3.5, gallery_seq=1, track_conflict=False,
        probe_emb_bytes=vec_b.tobytes(), det_score=0.92, blur_laplacian=130.0,
    )
    assert contra is None

    # Disappear beyond lost_seconds (2.2s gap) so track moves into 'retired_tracks', then reappear across frame with vec_a -> reassociated!
    tracker.record_confirmed_identity(
        "s-p3", tid, person_id=11, case_ref="C-11", display_name="Alice", case_type="other",
        score=0.85, frame_time_s=4.0, gallery_seq=1,
    )
    _ = tracker.update_frame(
        session_id="s-p3", camera_id=1, seq=3, frame_time_s=6.5, captured_at=None, pts_ms=6500.0,
        faces=[],
    )
    assert tracker.get_session_stats("s-p3")["lost_tracks"] >= 1
    re_a = tracker.update_frame(
        session_id="s-p3", camera_id=1, seq=4, frame_time_s=7.0, captured_at=None, pts_ms=7000.0,
        faces=[{"bbox_norm": [0.70, 0.25, 0.85, 0.50], "det_score": 0.90, "embedding_bytes": vec_a.tobytes(), "blur_laplacian": 120.0}],
    )
    assert re_a[0].local_track_id == tid
    assert tracker.get_session_stats("s-p3")["tracks_reassociated"] == 1

    # Evicting person_id=11 immediately strips identity
    assert tracker.evict_person(11) >= 1
    assert tracker.resolve_identity_fallback("s-p3", tid, frame_time_s=7.1, gallery_seq=1) is None


def test_scheduler_hysteresis_blur_continuity_and_duplicate_anti_swap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TESTING", "1")
    cfg = _p3_settings(tmp_path)
    eng = build_engine(cfg.DATABASE_URL, settings=cfg)
    Base.metadata.create_all(eng)
    SessionLocal = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)

    vec_a = _unit_vec(77)
    vec_b = _unit_vec(88)
    with SessionLocal() as db:
        seed_initial_data(db, cfg)
        usr = db.scalar(select(User).order_by(User.id.asc()))
        loc = db.scalar(select(Location).order_by(Location.id.asc()))
        p = Person(case_ref="P3-ALICE", display_name="Alice Walker", case_type="other", status="active", created_by=usr.id)
        db.add(p)
        db.flush()
        mo = MediaObject(storage_key="reference_faces/p3_a.enc", media_type="reference_face", mime_type="image/jpeg", size_bytes=1, checksum="0" * 64, is_encrypted=True, is_active=True)
        db.add(mo)
        db.flush()
        db.add(
            FaceEmbedding(
                person_id=p.id,
                vector_data=encrypt_biometric_bytes(vec_a.tobytes(), settings=cfg),
                dimension=512,
                model_name="buffalo_l/w600k_r50",
                model_version="buffalo_l-fake00000001",
                detector_name="buffalo_l/det_10g",
                detector_version="buffalo_l-fakedet0001",
                alignment_spec="arcface_112_5pt_similarity",
                embedding_normalization="l2",
                similarity_metric="cosine",
                det_score=0.95,
                bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.9, "y2": 0.9},
                quality_json={"quality_tier": "high"},
                source_media_id=mo.id,
                enrolled_by=usr.id,
                authorization_confirmed=True,
                is_active=True,
            )
        )
        cam = Camera(camera_code="P3-CAM", name="P3 Cam", source_type="CCTV", source_mode="LIVE", location_id=loc.id, status="online", is_enabled=True)
        db.add(cam)
        db.flush()
        db.add(ProcessingSession(id="s-p3-sched", camera_id=cam.id, source_type="CCTV", source_mode="LIVE", session_mode="live_paced", status="running", sample_fps=4.0, max_frame_side=1280, started_by=usr.id, analysis_enabled=True, analysis_state="running"))
        db.commit()
        cam_id = int(cam.id)
        person_id = int(p.id)

    # Sequence 1: crisp Alice, Seq 2: heavily blurred dip on Alice's moving track (must stay recognized via hysteresis!),
    # Seq 3: another track shows Alice DIRECTLY while stale held track cannot duplicate Alice simultaneously.
    seq_counter = {"n": 0}
    def _fake_handler(_bgr: np.ndarray) -> dict[str, Any]:
        seq_counter["n"] += 1
        step = seq_counter["n"]
        if step == 1:
            return {"faces": [{"bbox": (100, 100, 260, 260), "det_score": 0.95, "blur_laplacian": 140.0, "landmarks": [(140, 140), (220, 140), (180, 175), (150, 215), (210, 215)], "embedding": vec_a}]}
        if step == 2:
            return {"faces": [{"bbox": (112, 102, 272, 262), "det_score": 0.35, "blur_laplacian": 12.0, "landmarks": [(152, 142), (232, 142), (192, 177), (162, 217), (222, 217)], "embedding": vec_b}]}
        return {"faces": [
            {"bbox": (120, 104, 280, 264), "det_score": 0.35, "blur_laplacian": 12.0, "landmarks": [(160, 144), (240, 144), (200, 179), (170, 219), (230, 219)], "embedding": vec_b},
            {"bbox": (650, 100, 810, 260), "det_score": 0.96, "blur_laplacian": 150.0, "landmarks": [(690, 140), (770, 140), (730, 175), (700, 215), (760, 215)], "embedding": vec_a},
        ]}

    client = FaceEngineClient(FaceEngineConfig(model_dir=str(tmp_path / "models"), preload=False), testing_fake=FakeFaceEngine(handler=_fake_handler))
    ws_events: list[dict[str, Any]] = []

    async def _run() -> tuple[list[dict[str, Any]], dict[str, Any]]:
        st = build_media_store(cfg)
        st.ensure_dirs()
        bus = FrameBus()
        sched = AnalysisScheduler(
            settings=cfg,
            session_factory=SessionLocal,
            face_engine=client,
            gallery_cache=GalleryCache(cfg),
            settings_manager=MatchingSettingsManager(cfg),
            event_writer=EventWriter(settings=cfg, session_factory=SessionLocal, media_store=st),
            frame_bus=bus,
            on_analysis_result=lambda _cid, msg: ws_events.append(msg),
        )
        bus.register_consumer(FaceMatchConsumer(sched))
        await bus.start()
        sched.start()
        sched.register_session(session_id="s-p3-sched", camera_id=cam_id, camera_code="P3-CAM", source_mode="LIVE", session_mode="live_paced", initial_state="running")
        rng = np.random.default_rng(7)
        sharp_frame = rng.integers(30, 225, size=(720, 1280, 3), dtype=np.uint8)
        blur_frame = np.full((720, 1280, 3), 120, dtype=np.uint8)
        t_base = 100.0
        for s in range(1, 4):
            now = datetime.now(timezone.utc)
            frame_img = blur_frame if s == 2 else sharp_frame
            await bus.publish(
                FramePacket(
                    camera_id=cam_id, camera_code="P3-CAM", source_type="CCTV", source_mode="LIVE",
                    session_id="s-p3-sched", seq=s, captured_at=now, video_pts_ms=None,
                    frame_bgr=frame_img, width=1280, height=720,
                    original_width=1280, original_height=720, timestamp_known=True,
                    read_at=now, received_at=now, sampled_mono=t_base + 0.3 * s,
                )
            )
            await asyncio.sleep(0.08)
        await sched.drain_session("s-p3-sched", timeout=5.0)
        summary = sched.get_camera_analysis_summary(cam_id)
        await sched.stop()
        await bus.stop()
        return ws_events, summary

    try:
        evs, summary = asyncio.run(_run())
        assert len(evs) == 3
        # Frame 1: confident direct match
        f1 = evs[0]["faces"][0]
        assert f1["kind"] == "candidate" and f1["identity_state"] == "recognized" and f1["person_id"] == person_id
        # Frame 2: blurred low-quality probe holds Alice smoothly via hysteresis
        f2 = evs[1]["faces"][0]
        assert f2["kind"] == "candidate" and f2["identity_state"] == "recognized" and f2["held_from_track"] is True and f2["person_id"] == person_id
        # Frame 3: direct match on track 2 claims Alice exclusively; stale held track 1 must not duplicate Alice
        f3_recognised = [f for f in evs[2]["faces"] if f.get("person_id") == person_id and f.get("kind") == "candidate"]
        assert len(f3_recognised) == 1
        assert summary["tracking"]["recognized_tracks"] >= 1
    finally:
        client.close()
        eng.dispose()
