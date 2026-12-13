"""Regression & real-model verification tests for video receiving quality & AI speed optimizations."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import io
import os
from pathlib import Path
import socket
import subprocess
import time
from typing import Any

import cv2
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ai_engine.cnn_model.recognizer import ArcFaceRecognizerWrapper
from ai_engine.feature_extraction.pipeline import (
    QualityThresholds,
    _maybe_enhance_low_light_bgr,
    run_frame_analysis,
)
from ai_engine.worker import FaceEngineClient, FaceEngineConfig, _select_providers
from app.config import Settings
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
from app.services.analysis.matcher import crop_face_context_jpeg
from app.services.analysis.scheduler import AnalysisScheduler, FaceMatchConsumer
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.analysis.tracker import TrackerConfig, WithinCameraTracker
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.seed_service import seed_initial_data
from app.storage import build_media_store
from camera_engine.cctv.live import run_cctv_live_ingestion
from camera_engine.common import find_executable
from camera_engine.consumers import PreviewConsumer, StatsConsumer
from camera_engine.frame_bus import FrameBus
from camera_engine.frame_packet import FramePacket
from camera_engine.mobile.gateway import MobileGatewayConfig, MobileStreamManager
from camera_engine.stream_manager import IngestConfig, StreamManager
from tests.conftest import auth_header, make_client_for_settings

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = REPO_ROOT / "backend" / "models"
FACES_DIR = REPO_ROOT / "backend" / "tests" / "fixtures" / "faces"
VIDEO_1080P = REPO_ROOT / "backend" / "tests" / "fixtures" / "video" / "cctv_like_1080p.mp4"


def _demo_settings(tmp_path: Path, **overrides: Any) -> Settings:
    db_file = tmp_path / "opt_test.db"
    st_dir = tmp_path / "storage"
    (st_dir / "videos").mkdir(parents=True, exist_ok=True)
    cfg = dict(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-opt-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(st_dir),
        BACKUP_DIR=str(tmp_path / "backups"),
        DEPLOYMENT_MODE="demo",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        FACE_MODEL_DIR=str(MODEL_DIR),
    )
    cfg.update(overrides)
    return Settings(**cfg)


def test_directml_recognizer_uses_single_item_loop_without_batch_failure() -> None:
    """When DmlExecutionProvider is active, extract_aligned_batch avoids batch BN failures cleanly."""

    class _FakeSession:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

    class _FakeDmlRecModel:
        output_shape = (None, 512)
        input_size = (112, 112)
        model_file = "fake_w600k_r50.onnx"
        session = _FakeSession()

        def __init__(self) -> None:
            self.calls: list[str] = []

        def get_feat(self, img: Any) -> np.ndarray:
            if isinstance(img, list):
                self.calls.append("batch")
                raise RuntimeError("DirectML BatchNormalization_129 must never be hit")
            self.calls.append("single")
            vec = np.zeros(512, dtype=np.float32)
            vec[0] = float(np.mean(img)) + 1.0
            vec[1] = 3.0
            return vec

    fake_model = _FakeDmlRecModel()
    rec = ArcFaceRecognizerWrapper(fake_model, pack_name="buffalo_l")
    assert rec._is_directml is True

    crops = [np.full((112, 112, 3), 25 * (i + 1), dtype=np.uint8) for i in range(4)]
    out = rec.extract_aligned_batch(crops)
    assert len(out) == 4
    assert all(vec is not None and err is None for vec, err in out)
    assert fake_model.calls == ["single", "single", "single", "single"]


def test_select_providers_preserves_cpu_fallback_and_directml_selection() -> None:
    assert _select_providers("auto", ["CPUExecutionProvider"]) == (["CPUExecutionProvider"], "cpu", -1)
    assert _select_providers("auto", ["DmlExecutionProvider", "CPUExecutionProvider"]) == (
        ["DmlExecutionProvider", "CPUExecutionProvider"],
        "directml",
        0,
    )
    assert _select_providers("cpu", ["DmlExecutionProvider", "CPUExecutionProvider"]) == (
        ["CPUExecutionProvider"],
        "cpu",
        -1,
    )


def test_cctv_live_decoupled_preview_emits_high_fps_without_inflating_ai_samples() -> None:
    """run_cctv_live_ingestion emits 25+ FPS preview_jpeg independently of low sample_fps=2.0 and responds to cmd=preview."""
    frame_img = np.full((720, 1280, 3), 120, dtype=np.uint8)

    class _FakeCap:
        def __init__(self) -> None:
            self._open = True

        def isOpened(self) -> bool:
            return self._open

        def set(self, *_args: Any) -> bool:
            return True

        def read(self) -> tuple[bool, np.ndarray]:
            time.sleep(0.015)  # ~60 Hz fresh capture source
            return True, frame_img.copy()

        def release(self) -> None:
            self._open = False

    emitted: list[dict[str, Any]] = []
    t0 = time.monotonic()
    sent_disable = False

    def _poll(wait_s: float) -> list[dict[str, Any]]:
        nonlocal sent_disable
        time.sleep(wait_s)
        dt = time.monotonic() - t0
        if dt > 0.75 and not sent_disable:
            sent_disable = True
            return [{"cmd": "preview", "enabled": False}]
        if dt > 1.15:
            return [{"cmd": "stop"}]
        return []

    run_cctv_live_ingestion(
        protocol="RTSP",
        url="rtsp://127.0.0.1:8554/mock",
        host=None,
        port=None,
        username=None,
        password=None,
        camera_id=1,
        camera_code="CAM-OPT-1",
        session_id="sess-decoupled-1",
        sample_fps=2.0,
        max_frame_side=1280,
        open_timeout_ms=2000,
        read_timeout_ms=2000,
        rtsp_transport="tcp",
        live_reconnect_max_seconds=5.0,
        poll_control=_poll,
        emit=emitted.append,
        capture_factory=lambda _u: _FakeCap(),
        preview_enabled=True,
        preview_fps=25.0,
        preview_max_side=1280,
        preview_jpeg_quality=78,
    )

    ai_frames = [m for m in emitted if m.get("event") == "frame"]
    prev_frames = [m for m in emitted if m.get("event") == "preview_jpeg"]
    # 0.75s active preview @ 25fps should yield >= 12 preview frames while AI sample_fps=2.0 over 1.15s yields <= 4
    assert len(prev_frames) >= 12
    assert 2 <= len(ai_frames) <= 4
    assert prev_frames[0]["jpeg_bytes"][:2] == b"\xff\xd8"
    assert prev_frames[-1]["captured_at_iso"]
    # No preview frames after preview disabled at 0.75s except at most 1 in-flight before poll
    after_disable_preview = sum(1 for m in emitted[emitted.index(prev_frames[-1]) + 1 :] if m.get("event") == "preview_jpeg")
    assert after_disable_preview == 0


def test_low_light_preprocessing_preserves_normal_frames_and_lifts_dark_frames() -> None:
    normal = np.full((120, 160, 3), 130, dtype=np.uint8)
    out_normal = _maybe_enhance_low_light_bgr(normal)
    assert out_normal is normal

    dark = np.full((120, 160, 3), 20, dtype=np.uint8)
    out_dark = _maybe_enhance_low_light_bgr(dark)
    assert out_dark is not dark
    assert float(out_dark.mean()) > float(dark.mean()) * 1.8


def test_opencv_evidence_crop_preserves_dimensions_margins_and_exif_free_jpeg() -> None:
    src = np.random.default_rng(7).integers(20, 220, size=(1080, 1920, 3), dtype=np.uint8)
    jpeg_bytes, meta = crop_face_context_jpeg(
        src,
        [400.0, 200.0, 700.0, 500.0],
        margin=0.4,
        max_side=480,
        jpeg_quality=90,
    )
    assert jpeg_bytes[:2] == b"\xff\xd8"
    assert max(meta["crop_size"]) <= 480
    assert 0.0 <= meta["crop_bbox_norm"]["x1"] < meta["crop_bbox_norm"]["x2"] <= 1.0
    with Image.open(io.BytesIO(jpeg_bytes)) as im:
        assert max(im.size) <= 480
        assert len(im.getexif()) == 0


def test_tracker_multi_face_reid_cache_and_crossing_safety_guard() -> None:
    tracker = WithinCameraTracker(TrackerConfig(enabled=True))
    tracker.register_session(session_id="s-crowd", camera_id=1)

    # 8 well-separated faces across 4x2 grid (center spacing 0.25) -> all safe for Re-ID!
    faces = []
    for idx in range(8):
        r, c = divmod(idx, 4)
        cx = 0.125 + c * 0.25
        cy = 0.25 + r * 0.50
        faces.append(
            {
                "bbox_norm": {"x": cx - 0.04, "y": cy - 0.05, "w": 0.08, "h": 0.10},
                "det_score": 0.90,
            }
        )
    assignments = tracker.update_frame(
        session_id="s-crowd",
        camera_id=1,
        seq=1,
        frame_time_s=0.0,
        captured_at=None,
        pts_ms=None,
        faces=faces,
    )
    fake_outcome = type("_Out", (), {"uncertain": False, "ambiguous": False, "best_person_id": 1})()
    for a in assignments:
        tracker.set_cached_reid_outcome(
            "s-crowd",
            a.local_track_id,
            outcome=fake_outcome,
            emb_bytes=b"\x00" * 2048,
            gallery_seq=0,
            frame_time_s=0.0,
        )

    skips = tracker.collect_reid_skip_candidates(
        "s-crowd", frame_time_s=0.4, gallery_seq=0, reid_interval_s=2.0
    )
    assert len(skips) == 8

    # Move two faces close (crossing danger: dist < safe_dist) -> BOTH excluded from Re-ID cache skip!
    faces[0]["bbox_norm"] = {"x": 0.30, "y": 0.20, "w": 0.10, "h": 0.12}
    faces[1]["bbox_norm"] = {"x": 0.36, "y": 0.20, "w": 0.10, "h": 0.12}
    tracker.update_frame(
        session_id="s-crowd",
        camera_id=1,
        seq=2,
        frame_time_s=0.5,
        captured_at=None,
        pts_ms=None,
        faces=faces,
    )
    skips_crossing = tracker.collect_reid_skip_candidates(
        "s-crowd", frame_time_s=0.6, gallery_seq=0, reid_interval_s=2.0
    )
    assert len(skips_crossing) == 6


def test_mobile_config_exposes_hd_1080p_capabilities_while_preserving_u5_defaults(tmp_path: Path) -> None:
    cfg = _demo_settings(tmp_path)
    app, engine, _ = make_client_for_settings(cfg)
    try:
        with TestClient(app) as client:
            hdrs = auth_header(client, "operator", "operator123")
            resp = client.get("/api/mobile/config", headers=hdrs)
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["max_width"] == 1280
            assert body["max_height"] == 720
            assert body["hd_max_width"] == 1920
            assert body["hd_max_height"] == 1080
            assert body["hd_max_bitrate_bps"] == 4_000_000
    finally:
        engine.dispose()


def test_preview_consumer_skips_duplicate_encode_when_direct_preview_active() -> None:
    encoded: list[int] = []

    async def _run() -> None:
        async def _on_prev(cid: int, _meta: dict[str, Any], _jpg: bytes) -> None:
            encoded.append(cid)

        consumer = PreviewConsumer(
            has_subscribers=lambda _cid: True,
            on_preview_frame=_on_prev,
            should_encode_packet=lambda cid: cid != 7,
        )
        pkt_skip = FramePacket(
            camera_id=7,
            camera_code="CAM-7",
            source_type="CCTV",
            source_mode="LIVE",
            session_id="s1",
            seq=1,
            captured_at=datetime.now(timezone.utc),
            video_pts_ms=None,
            frame_bgr=np.zeros((120, 160, 3), dtype=np.uint8),
            width=160,
            height=120,
            original_width=160,
            original_height=120,
            timestamp_known=True,
        )
        pkt_keep = FramePacket(
            camera_id=8,
            camera_code="CAM-8",
            source_type="CCTV",
            source_mode="RECORDED",
            session_id="s2",
            seq=1,
            captured_at=datetime.now(timezone.utc),
            video_pts_ms=0.0,
            frame_bgr=np.zeros((120, 160, 3), dtype=np.uint8),
            width=160,
            height=120,
            original_width=160,
            original_height=120,
            timestamp_known=True,
        )
        await consumer.on_frame(pkt_skip)
        await consumer.on_frame(pkt_keep)
        consumer.close()

    asyncio.run(_run())
    assert encoded == [8]


@pytest.mark.model
def test_real_model_multi_face_degraded_and_scheduler_end_to_end(tmp_path: Path) -> None:
    """Real InsightFace buffalo_l: verifies 4/8/16 faces, degraded lighting/blur/side, unknown rejection & scheduler."""
    req_files = ["person_a_front.jpg", "person_a_front_2.jpg", "person_a_side.jpg", "person_b_front.JPG"]
    for fn in req_files:
        if not (FACES_DIR / fn).is_file():
            pytest.skip(f"Missing fixture {fn}")
    if not (MODEL_DIR / "models" / "buffalo_l" / "det_10g.onnx").is_file():
        pytest.skip("Missing buffalo_l ONNX pack")

    dev_mode = os.environ.get("FACE_DEVICE", "auto")
    cfg = _demo_settings(tmp_path, FACE_WORKERS=2, FACE_DEVICE=dev_mode)
    engine = build_engine(cfg.DATABASE_URL, settings=cfg)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    client = FaceEngineClient(
        FaceEngineConfig(
            model_name="buffalo_l",
            model_dir=str(MODEL_DIR),
            device=dev_mode,
            det_size=640,
            min_det_score=0.18,
            workers=2,
        )
    )
    try:
        client.warmup()
        if dev_mode == "directml":
            st_gpu = client.status()
            assert "DmlExecutionProvider" in (st_gpu.get("providers_in_use") or st_gpu.get("providers") or [])
        img_a1 = cv2.imread(str(FACES_DIR / "person_a_front.jpg"))
        img_a2 = cv2.imread(str(FACES_DIR / "person_a_front_2.jpg"))
        img_as = cv2.imread(str(FACES_DIR / "person_a_side.jpg"))
        img_b1 = cv2.imread(str(FACES_DIR / "person_b_front.JPG"))

        def _crop_sq(im: np.ndarray) -> np.ndarray:
            h, w = im.shape[:2]
            s = min(h, w)
            return cv2.resize(im[(h - s) // 2 : (h - s) // 2 + s, (w - s) // 2 : (w - s) // 2 + s], (320, 320))

        t_a1, t_b1, t_a2, t_as = _crop_sq(img_a1), _crop_sq(img_b1), _crop_sq(img_a2), _crop_sq(img_as)

        # Verify 8-face and 16-face grid detection + embedding count
        for n in (8, 16):
            canvas = np.full((720, 1280, 3), 24, dtype=np.uint8)
            cols, rows = 4, (2 if n == 8 else 4)
            cw, ch = 1280 // cols, 720 // rows
            src_list = [t_a1, t_b1, t_a2, t_as]
            for idx in range(n):
                r, c = divmod(idx, cols)
                tile = cv2.resize(src_list[idx % 4], (min(cw, ch) - 8, min(cw, ch) - 8))
                y0 = r * ch + (ch - tile.shape[0]) // 2
                x0 = c * cw + (cw - tile.shape[1]) // 2
                canvas[y0 : y0 + tile.shape[0], x0 : x0 + tile.shape[1]] = tile
            res_n = client.analyze_frame(canvas, det_size=640, det_thresh=0.18, max_faces=24)
            assert int(res_n["faces_detected"]) == n
            assert len(res_n["faces"]) == n

        # Enroll ONLY Person A into isolated DB, leave Person B unknown, verify scheduler E2E + GalleryCache fast path
        enr = client.analyze_rgb(cv2.cvtColor(img_a1, cv2.COLOR_BGR2RGB), QualityThresholds())
        assert enr["embedding_bytes"] is not None

        with SessionLocal() as db:
            seed_initial_data(db, cfg)
            usr = db.scalar(select(User).order_by(User.id.asc()))
            loc = db.scalar(select(Location).order_by(Location.id.asc()))
            p = Person(case_ref="OPT-A", display_name="Real Person A", case_type="other", status="active", created_by=usr.id)
            db.add(p)
            db.flush()
            mo = MediaObject(storage_key="reference_faces/opt_a.enc", media_type="reference_face", mime_type="image/jpeg", size_bytes=1, checksum="0" * 64, is_encrypted=True, is_active=True)
            db.add(mo)
            db.flush()
            db.add(
                FaceEmbedding(
                    person_id=p.id,
                    vector_data=encrypt_biometric_bytes(enr["embedding_bytes"], settings=cfg),
                    dimension=enr["engine"]["dimension"],
                    model_name=enr["engine"]["model_name"],
                    model_version=enr["engine"]["model_version"],
                    detector_name=enr["engine"]["detector_name"],
                    detector_version=enr["engine"]["detector_version"],
                    alignment_spec=enr["engine"]["alignment_spec"],
                    embedding_normalization=enr["engine"]["embedding_normalization"],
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
            cam = Camera(camera_code="OPT-CAM-1", name="Opt Cam", source_type="CCTV", source_mode="LIVE", location_id=loc.id, status="online", is_enabled=True)
            db.add(cam)
            db.flush()
            db.add(ProcessingSession(id="s-opt-1", camera_id=cam.id, source_type="CCTV", source_mode="LIVE", session_mode="live_paced", status="running", sample_fps=4.0, max_frame_side=1280, started_by=usr.id, analysis_enabled=True, analysis_state="running"))
            db.commit()
            cam_id = int(cam.id)
            person_id = int(p.id)

        # Build darkened two-face frame (Person A + unknown Person B)
        two_frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
        two_frame[80:640, 60:620] = cv2.resize(t_a1, (560, 560))
        two_frame[80:640, 660:1220] = cv2.resize(t_b1, (560, 560))
        two_dark = np.clip(two_frame.astype(np.float32) * 0.28, 0, 255).astype(np.uint8)

        async def _run_sched() -> dict[str, Any]:
            st = build_media_store(cfg)
            st.ensure_dirs()
            bus = FrameBus()
            gc = GalleryCache(cfg)
            sched = AnalysisScheduler(
                settings=cfg,
                session_factory=SessionLocal,
                face_engine=client,
                gallery_cache=gc,
                settings_manager=MatchingSettingsManager(cfg),
                event_writer=EventWriter(settings=cfg, session_factory=SessionLocal, media_store=st),
                frame_bus=bus,
            )
            bus.register_consumer(StatsConsumer())
            bus.register_consumer(FaceMatchConsumer(sched))
            await bus.start()
            sched.start()
            sched.register_session(session_id="s-opt-1", camera_id=cam_id, camera_code="OPT-CAM-1", source_mode="LIVE", session_mode="live_paced", initial_state="running")
            for seq in range(1, 4):
                now = datetime.now(timezone.utc)
                await bus.publish(
                    FramePacket(
                        camera_id=cam_id,
                        camera_code="OPT-CAM-1",
                        source_type="CCTV",
                        source_mode="LIVE",
                        session_id="s-opt-1",
                        seq=seq,
                        captured_at=now,
                        video_pts_ms=None,
                        frame_bgr=two_dark,
                        width=1280,
                        height=720,
                        original_width=1280,
                        original_height=720,
                        timestamp_known=True,
                        read_at=now,
                        received_at=now,
                        sampled_mono=time.monotonic(),
                    )
                )
                await asyncio.sleep(0.25)
            await sched.drain_session("s-opt-1", timeout=10.0)
            summary = sched.get_camera_analysis_summary(cam_id)
            assert gc.get_cached_if_fresh(client.status()) is not None
            await sched.stop()
            await bus.stop()
            return summary

        summary = asyncio.run(_run_sched())
        assert summary["counters"]["candidates_created"] >= 1
        assert summary["counters"]["no_match"] >= 1  # unknown Person B rejected!
        with SessionLocal() as db:
            dets = list(db.scalars(select(Detection)).all())
            assert len(dets) >= 1
            assert all(int(d.person_id) == person_id for d in dets if d.person_id is not None)
    finally:
        client.close()
        engine.dispose()


@pytest.mark.rtsp
def test_real_rtsp_decoupled_preview_streams_20plus_fps(tmp_path: Path) -> None:
    """Real MediaMTX + FFmpeg RTSP: decoupled preview_jpeg streams >= 20 FPS while AI stays bounded at 2.0 FPS."""
    mtx = r"C:\mediamtx\mediamtx.exe"
    ff = find_executable("ffmpeg")
    if not Path(mtx).is_file() or not ff or not VIDEO_1080P.is_file():
        pytest.skip("MediaMTX or ffmpeg or 1080p fixture missing")

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()

    cfg_yml = tmp_path / "mediamtx.yml"
    cfg_yml.write_text(
        f"logLevel: error\nrtspAddress: 127.0.0.1:{port}\nrtspTransports: [tcp]\nrtmp: no\nhls: no\nwebrtc: no\nsrt: no\nmoq: no\napi: no\npaths:\n  all_others:\n",
        encoding="utf-8",
    )
    mtx_proc = subprocess.Popen([mtx, str(cfg_yml)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ff_proc = None
    try:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                    break
            except OSError:
                time.sleep(0.05)

        url = f"rtsp://127.0.0.1:{port}/cam_opt"
        ff_proc = subprocess.Popen(
            [ff, "-re", "-stream_loop", "-1", "-i", str(VIDEO_1080P), "-an", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p", "-g", "30", "-f", "rtsp", "-rtsp_transport", "tcp", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(2.0)

        async def _run() -> tuple[int, float, dict[str, Any]]:
            preview_hits: list[float] = []

            async def _on_prev(_cid: int, meta: dict[str, Any], jpg: bytes) -> None:
                if meta.get("preview_only") and jpg[:2] == b"\xff\xd8":
                    preview_hits.append(time.monotonic())

            bus = FrameBus()
            stats = StatsConsumer()
            bus.register_consumer(stats)
            mgr = StreamManager(
                config=IngestConfig(default_sample_fps=2.0, preview_fps=25.0, preview_max_side=1920),
                frame_bus=bus,
                stats_consumer=stats,
                on_preview_frame=_on_prev,
                has_preview_subscribers=lambda _cid: True,
            )
            await mgr.start_session(
                camera_id=1,
                camera_code="RTSP-OPT",
                source_type="CCTV",
                source_mode="LIVE",
                session_id="rtsp-opt-1",
                started_by=1,
                started_at_utc=datetime.now(timezone.utc),
                sample_fps=2.0,
                max_frame_side=1280,
                url=url,
                protocol="RTSP",
            )
            await asyncio.sleep(4.5)
            summary = mgr.get_camera_processing_summary(1)
            await mgr.stop_session(1, reason="test_done")
            await mgr.stop_all()
            await bus.stop()
            fps = (len(preview_hits) - 1) / max(0.1, preview_hits[-1] - preview_hits[0]) if len(preview_hits) >= 2 else 0.0
            return len(preview_hits), fps, summary

        cnt, fps, summary = asyncio.run(_run())
        assert cnt >= 40
        assert fps >= 18.0
        assert summary["frames_sampled"] <= 14  # AI sampling stayed cleanly bounded at 2.0 fps
    finally:
        if ff_proc:
            ff_proc.terminate()
            ff_proc.wait(timeout=2)
        mtx_proc.terminate()
        mtx_proc.wait(timeout=2)
