from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import av
import cv2
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import numpy as np
import pytest
from sqlalchemy.orm import sessionmaker

from ai_engine.cnn_model.recognizer import ArcFaceRecognizerWrapper
from ai_engine.face_detection.detector import DetectedFace
from ai_engine.feature_extraction.pipeline import run_frame_analysis
from ai_engine.worker import FaceEngineClient, FaceEngineConfig
from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import MediaObject
from app.models.user import User
from app.services.analysis.gallery_cache import GalleryCache, GallerySnapshot
from app.services.analysis.matcher import match_probe_against_gallery
from app.services.analysis.scheduler import AnalysisScheduler, FramePacket
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.biometric_crypto import encrypt_embedding_vector
from app.services.frame_hub import FramePreviewHub
from app.services.runtime import MobileRuntime
from app.services.status_hub import StatusHub
from camera_engine.frame_bus import FrameBus
from camera_engine.mobile.frame_slot import LatestFrameSlot
from camera_engine.mobile.sampler import MobileSlotSampler, _decode_and_normalize_av_frame
from tests.conftest import auth_header, make_client_for_settings


def _demo_settings(tmp_path: Path, **overrides: Any) -> Settings:
    db_file = tmp_path / "u5_test.db"
    storage_dir = tmp_path / "storage" / "videos"
    storage_dir.mkdir(parents=True, exist_ok=True)
    base = dict(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-u5-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        STORAGE_DIR=str(storage_dir),
        BACKUP_DIR=str(tmp_path / "backups"),
        DEPLOYMENT_MODE="demo",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
    )
    base.update(overrides)
    return Settings(**base)


def _unit_vec(index: int, val: float = 1.0, dim: int = 512) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[index] = float(val)
    n = float(np.linalg.norm(v))
    return (v / n).astype(np.float32) if n > 0 else v


class _DummyWs:
    def __init__(self) -> None:
        self.sent_json: list[dict[str, Any]] = []
        self.sent_bytes: list[bytes] = []
        self.closed = False

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent_json.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000) -> None:
        self.closed = True


def test_u5_recognizer_extract_aligned_batch_parity_and_fallback() -> None:
    """ArcFaceRecognizerWrapper.extract_aligned_batch uses one batched call and falls back per-item cleanly."""

    class _FakeRecModel:
        output_shape = (None, 512)
        input_size = (112, 112)
        model_file = "fake_w600k_r50.onnx"

        def __init__(self, fail_batch: bool = False) -> None:
            self.fail_batch = fail_batch
            self.batch_calls: list[int] = []

        def get_feat(self, imgs: Any) -> Any:
            if isinstance(imgs, list):
                self.batch_calls.append(len(imgs))
                if self.fail_batch:
                    raise RuntimeError("simulated batch shape failure")
                rows = []
                for crop in imgs:
                    val = float(np.mean(crop))
                    v = np.zeros(512, dtype=np.float32)
                    v[0] = val + 1.0
                    v[1] = 2.0
                    rows.append(v)
                return np.stack(rows, axis=0)
            self.batch_calls.append(1)
            val = float(np.mean(imgs))
            if val < 1.0:
                raise ValueError("bad crop")
            v = np.zeros(512, dtype=np.float32)
            v[0] = val + 1.0
            v[1] = 2.0
            return v

    crops = [np.full((112, 112, 3), 20 * (i + 1), dtype=np.uint8) for i in range(4)]
    fake_model = _FakeRecModel(fail_batch=False)
    rec = ArcFaceRecognizerWrapper(fake_model, pack_name="buffalo_l")

    assert rec.extract_aligned_batch([]) == []
    batch_res = rec.extract_aligned_batch(crops)
    assert fake_model.batch_calls == [4]
    assert len(batch_res) == 4
    for crop, (vec, err) in zip(crops, batch_res):
        assert err is None
        assert vec is not None
        assert abs(float(np.linalg.norm(vec)) - 1.0) < 1e-6
        single = rec._normalize_raw_vector(fake_model.get_feat(crop))
        assert float(np.max(np.abs(vec - single))) < 1e-6

    # Batch error triggers per-item fallback isolation without failing sibling faces
    bad_then_good = [np.zeros((112, 112, 3), dtype=np.uint8), crops[0], crops[1]]
    fallback_model = _FakeRecModel(fail_batch=True)
    rec_fb = ArcFaceRecognizerWrapper(fallback_model, pack_name="buffalo_l")
    fb_res = rec_fb.extract_aligned_batch(bad_then_good)
    assert fallback_model.batch_calls == [3, 1, 1, 1]
    assert fb_res[0][0] is None and "bad crop" in str(fb_res[0][1])
    assert fb_res[1][0] is not None and fb_res[1][1] is None
    assert fb_res[2][0] is not None and fb_res[2][1] is None


def test_u5_pipeline_side_angle_yaw_ratio_mirror_flip_and_split_threshold() -> None:
    """run_frame_analysis emits flip_embedding_bytes for yaw_ratio>=0.28 and shards excess crops via split_threshold."""
    img = np.zeros((240, 640, 3), dtype=np.uint8)
    img[:, :160] = 40
    img[:, 160:320] = 80
    img[:, 320:480] = 120
    img[:, 480:] = 160

    detected_faces = [
        DetectedFace(
            bbox=(20.0, 40.0, 120.0, 180.0),
            det_score=0.95,
            landmarks=[(45.0, 90.0), (95.0, 90.0), (70.0, 115.0), (50.0, 145.0), (90.0, 145.0)],
            face_px=100.0,
            area=14000.0,
        ),
        DetectedFace(
            bbox=(180.0, 40.0, 280.0, 180.0),
            det_score=0.92,
            landmarks=[(200.0, 90.0), (260.0, 90.0), (255.0, 115.0), (210.0, 145.0), (250.0, 145.0)],
            face_px=100.0,
            area=14000.0,
        ),
        DetectedFace(
            bbox=(340.0, 40.0, 440.0, 180.0),
            det_score=0.90,
            landmarks=[(365.0, 90.0), (415.0, 90.0), (390.0, 115.0), (370.0, 145.0), (410.0, 145.0)],
            face_px=100.0,
            area=14000.0,
        ),
        DetectedFace(
            bbox=(500.0, 40.0, 600.0, 180.0),
            det_score=0.89,
            landmarks=[(525.0, 90.0), (575.0, 90.0), (550.0, 115.0), (530.0, 145.0), (570.0, 145.0)],
            face_px=100.0,
            area=14000.0,
        ),
    ]

    class _Det:
        def detect(self, _img: np.ndarray, *, det_size: int | None = None) -> list[DetectedFace]:
            return list(detected_faces)

    class _Rec:
        def __init__(self) -> None:
            self.saw_mirrored_crop = False
            self.last_batch_len = 0

        def align_face(self, bgr: np.ndarray, landmarks: list[tuple[float, float]]) -> np.ndarray:
            cx = int(landmarks[2][0])
            crop = np.full((112, 112, 3), min(250, max(10, cx // 3)), dtype=np.uint8)
            crop[:, :56] = 10
            return crop

        def extract_aligned_batch(self, crops: list[np.ndarray]) -> list[tuple[np.ndarray | None, str | None]]:
            self.last_batch_len = len(crops)
            out = []
            for crop in crops:
                v = np.zeros(512, dtype=np.float32)
                if int(crop[0, 100, 0]) == 10:
                    self.saw_mirrored_crop = True
                    v[1] = 1.0
                else:
                    v[0] = 1.0
                out.append((v, None))
            return out

    rec = _Rec()
    meta = {
        "model_name": "buffalo_l/w600k_r50",
        "model_version": "test",
        "dimension": 512,
        "detector_name": "buffalo_l/det_10g",
        "detector_version": "test",
    }

    res = run_frame_analysis(
        bgr_image=img,
        detector=_Det(),
        recognizer=rec,
        model_meta=meta,
        reid_skip_boxes=[(340.0 / 640.0, 40.0 / 240.0, 440.0 / 640.0, 180.0 / 240.0)],
        split_threshold=2,
    )
    assert res["faces_detected"] == 4
    faces = res["faces"]
    assert faces[0]["yaw_ratio"] < 0.05
    assert faces[0]["flip_embedding_bytes"] is None
    assert faces[1]["yaw_ratio"] >= 0.28
    assert faces[2]["embedding_skipped_reid"] is True
    assert len(res.get("pending_embed_jobs", [])) >= 1

    res_full = run_frame_analysis(
        bgr_image=img,
        detector=_Det(),
        recognizer=rec,
        model_meta=meta,
        reid_skip_boxes=[(340.0 / 640.0, 40.0 / 240.0, 440.0 / 640.0, 180.0 / 240.0)],
        split_threshold=None,
    )
    assert res_full.get("pending_embed_jobs", []) == []
    assert rec.saw_mirrored_crop is True
    assert res_full["faces"][1]["flip_embedding_bytes"] is not None
    flip_vec = np.frombuffer(res_full["faces"][1]["flip_embedding_bytes"], dtype=np.float32)
    assert abs(float(flip_vec[1]) - 1.0) < 1e-6


def test_u5_matcher_symmetric_flip_probe_boosts_side_angles_safely() -> None:
    """flip_probe_vec recovers high-yaw gallery matches via raw/flip/fused max without passing unknowns."""
    meta = {
        "model_name": "buffalo_l/w600k_r50",
        "model_version": "v1",
        "dimension": 512,
        "alignment_spec": "arcface_112_5pt_similarity",
        "embedding_normalization": "l2",
    }
    enroll_vec = _unit_vec(0)
    gallery = GallerySnapshot(
        version=1,
        person_ids=(1,),
        case_refs=("P-1",),
        display_names=("Person One",),
        case_types=("other",),
        matrix=enroll_vec.reshape(1, 512),
        dimension=512,
        model_meta=meta,
        size=1,
        excluded_incompatible=0,
        excluded_inactive=0,
        fingerprint="u5-test",
    )

    raw_probe = np.zeros(512, dtype=np.float32)
    raw_probe[0] = 0.40
    raw_probe[1] = float(np.sqrt(1.0 - 0.40**2))

    flip_probe = np.zeros(512, dtype=np.float32)
    flip_probe[0] = 0.88
    flip_probe[2] = float(np.sqrt(1.0 - 0.88**2))

    without_flip = match_probe_against_gallery(
        probe_vec=raw_probe,
        probe_meta=meta,
        gallery=gallery,
        match_threshold=0.55,
        ambiguity_margin=0.05,
        uncertain_margin=0.08,
    )
    assert without_flip.kind == "no_match"

    with_flip = match_probe_against_gallery(
        probe_vec=raw_probe,
        probe_meta=meta,
        gallery=gallery,
        match_threshold=0.55,
        ambiguity_margin=0.05,
        uncertain_margin=0.08,
        flip_probe_vec=flip_probe,
    )
    assert with_flip.kind == "candidate"
    assert with_flip.best_person_id == 1
    assert with_flip.similarity_score is not None and with_flip.similarity_score >= 0.88

    # Unknown person orthogonal in both orientations stays firmly rejected
    rejected = match_probe_against_gallery(
        probe_vec=_unit_vec(10),
        probe_meta=meta,
        gallery=gallery,
        match_threshold=0.55,
        ambiguity_margin=0.05,
        uncertain_margin=0.08,
        flip_probe_vec=_unit_vec(11),
    )
    assert rejected.kind == "no_match"
    assert (rejected.similarity_score or 0.0) < 0.05


def test_u5_scheduler_ws_before_db_single_ocr_and_reid_fallback(tmp_path: Path) -> None:
    """AnalysisScheduler emits WS results before persistence/OCR, OCRs once per frame, and uses fast Re-ID fallback."""
    settings = _demo_settings(
        tmp_path,
        ANALYSIS_ENABLED=True,
        REID_CACHE_ENABLED=True,
        REID_INTERVAL_SECONDS=2.0,
        FRAME_GATE_ENABLED=False,
        MATCH_THRESHOLD=0.55,
    )
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    enroll_vec = _unit_vec(0)
    side_weak = np.zeros(512, dtype=np.float32)
    side_weak[0] = 0.42
    side_weak[3] = float(np.sqrt(1.0 - 0.42**2))

    try:
        with sf() as db:
            admin = User(username="u5admin", password_hash="x", role="admin", is_active=True, display_name="A")
            db.add(admin)
            db.flush()
            media = MediaObject(
                storage_key="u5-ref-1",
                media_type="reference_face",
                mime_type="image/jpeg",
                size_bytes=120,
                checksum="b" * 64,
            )
            db.add(media)
            db.flush()
            p = Person(case_ref="U5-1", display_name="Side Person", case_type="other", status="active", created_by=admin.id)
            db.add(p)
            db.flush()
            db.add(
                FaceEmbedding(
                    person_id=p.id,
                    is_active=True,
                    model_name="buffalo_l/w600k_r50",
                    model_version="buffalo_l-test",
                    dimension=512,
                    detector_name="buffalo_l/det_10g",
                    detector_version="buffalo_l-testdet",
                    alignment_spec="arcface_112_5pt_similarity",
                    embedding_normalization="l2",
                    det_score=0.95,
                    bbox_json={"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.3},
                    quality_json={"ok": True},
                    source_media_id=media.id,
                    enrolled_by=admin.id,
                    authorization_confirmed=True,
                    vector_data=encrypt_embedding_vector(enroll_vec.tobytes(), 512, settings),
                )
            )
            db.commit()

        call_order: list[str] = []

        class _StubEngine:
            def __init__(self) -> None:
                self.meta = {
                    "state": "ready",
                    "model_name": "buffalo_l/w600k_r50",
                    "model_version": "buffalo_l-test",
                    "dimension": 512,
                    "detector_name": "buffalo_l/det_10g",
                    "detector_version": "buffalo_l-testdet",
                    "alignment_spec": "arcface_112_5pt_similarity",
                    "embedding_normalization": "l2",
                }
                self.analyze_calls = 0
                self.ocr_calls = 0
                self.embed_landmarks_calls = 0

            def status(self) -> dict[str, Any]:
                return dict(self.meta)

            def warmup(self) -> dict[str, Any]:
                return dict(self.meta)

            def ocr_region(
                self,
                bgr_image: np.ndarray,
                *,
                roi_norm: Any = None,
                date_format: str = "auto",
                timezone_name: str = "UTC",
            ) -> dict[str, Any]:
                self.ocr_calls += 1
                call_order.append("ocr")
                return {"found": False, "parsed_utc": None, "raw_text": None, "confidence": 0.0}

            def analyze_frame(
                self,
                bgr_image: np.ndarray,
                *,
                det_size: int | None = None,
                max_faces: int = 20,
                reid_skip_boxes: list[tuple[float, float, float, float]] | None = None,
            ) -> dict[str, Any]:
                self.analyze_calls += 1
                h, w = bgr_image.shape[:2]
                # On call 2 (with simulate_fallback on face 0), return skipped_reid=True without cache to test embed_face_landmarks
                simulate_skip = self.analyze_calls == 2
                faces = []
                for idx in range(3):
                    x0 = 0.08 + idx * 0.28
                    faces.append(
                        {
                            "bbox": [x0 * w, 0.2 * h, (x0 + 0.18) * w, 0.55 * h],
                            "bbox_norm": {"x": x0, "y": 0.2, "w": 0.18, "h": 0.35},
                            "landmarks": [[(x0 + 0.05) * w, 0.3 * h]] * 5,
                            "landmarks_norm": [{"x": x0 + 0.05, "y": 0.3}] * 5,
                            "det_score": 0.93,
                            "face_px": 100.0,
                            "yaw_ratio": 0.45 if idx == 0 else 0.05,
                            "border_touch": False,
                            "embedding_bytes": None if (simulate_skip and idx == 1) else (side_weak.tobytes() if idx == 0 else _unit_vec(20 + idx).tobytes()),
                            "flip_embedding_bytes": None if (simulate_skip or idx != 0) else enroll_vec.tobytes(),
                            "embedding_error": None,
                            "embedding_skipped_reid": bool(simulate_skip and idx == 1),
                        }
                    )
                return {
                    "engine": dict(self.meta),
                    "image": {"width": w, "height": h},
                    "faces_detected": 3,
                    "faces_skipped_cap": 0,
                    "faces": faces,
                    "timings_ms": {"detect": 5.0, "embed": 12.0, "total": 17.0},
                }

            def embed_face_landmarks(
                self,
                bgr_image: np.ndarray,
                landmarks_list: list[list[list[float]]],
                *,
                yaw_ratios: list[float] | None = None,
            ) -> list[dict[str, Any]]:
                self.embed_landmarks_calls += 1
                return [
                    {
                        "embedding_bytes": _unit_vec(21).tobytes(),
                        "flip_embedding_bytes": None,
                        "embedding_error": None,
                    }
                    for _ in landmarks_list
                ]

        class _OrderWriter:
            def start(self) -> None:
                pass

            async def stop(self) -> None:
                pass

            async def drain(self, timeout: float = 5.0) -> None:
                pass

            async def enqueue(self, *args: Any, **kwargs: Any) -> bool:
                call_order.append("writer")
                return True

            async def enqueue_samples(self, *args: Any, **kwargs: Any) -> None:
                pass

            def queue_depth(self) -> int:
                return 0

            def tracks_with_events_count(self, session_id: str) -> int:
                return 0

        published: list[dict[str, Any]] = []

        async def _on_result(cam_id: int, payload: dict[str, Any]) -> None:
            call_order.append("ws")
            published.append(payload)

        async def _run() -> tuple[_StubEngine, list[dict[str, Any]]]:
            stub = _StubEngine()
            sched = AnalysisScheduler(
                settings=settings,
                session_factory=sf,
                face_engine=stub,  # type: ignore[arg-type]
                gallery_cache=GalleryCache(settings),
                settings_manager=MatchingSettingsManager(settings),
                event_writer=_OrderWriter(),  # type: ignore[arg-type]
                on_analysis_result=_on_result,
            )
            sched.start()
            try:
                sched.register_session(
                    session_id="u5-rec",
                    camera_id=1,
                    camera_code="C-U5",
                    source_mode="RECORDED",
                    session_mode="recorded_offline",
                    ocr_enabled=True,
                    ocr_roi_norm={"x": 0.0, "y": 0.0, "w": 0.3, "h": 0.1},
                )
                frame_bgr = np.full((360, 640, 3), 128, dtype=np.uint8)
                await sched.enqueue_packet(
                    FramePacket(
                        camera_id=1,
                        camera_code="C-U5",
                        source_type="CCTV",
                        source_mode="RECORDED",
                        session_id="u5-rec",
                        seq=1,
                        captured_at=datetime(2026, 12, 8, 10, 0, 0, tzinfo=timezone.utc),
                        video_pts_ms=0.0,
                        frame_bgr=frame_bgr,
                        width=640,
                        height=360,
                        original_width=640,
                        original_height=360,
                        timestamp_known=False,
                        timestamp_source="none",
                        sampled_mono=1.0,
                        session_mode="recorded_offline",
                    )
                )
                await sched.drain_session("u5-rec", timeout=5.0)

                # Enqueue 2nd packet on a clean live_paced session with no prior Re-ID cache to test embed_face_landmarks fallback
                sched.register_session(
                    session_id="u5-reid-fb",
                    camera_id=2,
                    camera_code="C-U5-2",
                    source_mode="LIVE",
                    session_mode="live_paced",
                )
                await sched.enqueue_packet(
                    FramePacket(
                        camera_id=2,
                        camera_code="C-U5-2",
                        source_type="CCTV",
                        source_mode="LIVE",
                        session_id="u5-reid-fb",
                        seq=2,
                        captured_at=datetime(2026, 12, 8, 10, 0, 1, tzinfo=timezone.utc),
                        video_pts_ms=1000.0,
                        frame_bgr=frame_bgr,
                        width=640,
                        height=360,
                        original_width=640,
                        original_height=360,
                        timestamp_known=True,
                        timestamp_source="server_receive",
                        sampled_mono=2.0,
                        session_mode="live_paced",
                    )
                )
                await sched.drain_session("u5-reid-fb", timeout=5.0)
                return stub, list(published)
            finally:
                await sched.stop()

        stub_used, payloads = asyncio.run(_run())
        assert stub_used.ocr_calls == 1, f"Expected single OCR per 3-face frame, got {stub_used.ocr_calls}"
        assert call_order.index("ws") < call_order.index("ocr")
        assert call_order.index("ws") < call_order.index("writer")
        assert len(payloads) == 2
        assert payloads[0]["faces"][0]["kind"] == "candidate"
        assert stub_used.embed_landmarks_calls == 1
        assert stub_used.analyze_calls == 2
    finally:
        engine.dispose()


def test_u5_frame_hub_include_frames_and_runtime_mobile_stats(tmp_path: Path) -> None:
    """FramePreviewHub skips JPEGs when include_frames=False and MobileRuntime pushes stream_stats to mobile sockets."""

    async def _run() -> None:
        hub = FramePreviewHub()
        ws_meta_only = _DummyWs()
        sub_meta = hub.register_subscriber(1, ws_meta_only, user_id=1, include_frames=False, can_view_biometric=True)  # type: ignore[arg-type]
        assert hub.has_frame_subscribers(1) is False

        await hub.broadcast_frame(1, {"seq": 1, "camera_id": 1, "width": 1280, "height": 720}, b"\xff\xd8jpeg")
        await hub.broadcast_analysis_result(1, {"type": "analysis_result", "camera_id": 1, "seq": 1, "faces": []})
        await asyncio.sleep(0.05)
        assert ws_meta_only.sent_bytes == []
        assert any(m.get("type") == "analysis_result" for m in ws_meta_only.sent_json)

        ws_jpeg = _DummyWs()
        sub_jpeg = hub.register_subscriber(1, ws_jpeg, user_id=2, include_frames=True, can_view_biometric=True)  # type: ignore[arg-type]
        assert hub.has_frame_subscribers(1) is True
        await hub.broadcast_frame(1, {"seq": 2, "camera_id": 1, "width": 1280, "height": 720}, b"\xff\xd8jpeg2")
        await asyncio.sleep(0.05)
        assert len(ws_jpeg.sent_bytes) == 1
        assert ws_meta_only.sent_bytes == []

        hub.unregister_subscriber(1, sub_meta.subscriber_id)
        hub.unregister_subscriber(1, sub_jpeg.subscriber_id)
        await hub.close_all()

        settings = _demo_settings(tmp_path)
        engine = build_engine(settings.DATABASE_URL, settings=settings)
        Base.metadata.create_all(engine)
        sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        status_hub = StatusHub(stats_coalesce_seconds=0.0)
        rt = MobileRuntime(
            settings=settings,
            session_factory=sf,
            gateway=None,  # type: ignore[arg-type]
            status_hub=status_hub,
            session_guard=None,  # type: ignore[arg-type]
            rate_limiter=None,  # type: ignore[arg-type]
            face_engine=None,  # type: ignore[arg-type]
            enroll_rate_limiter=None,  # type: ignore[arg-type]
        )
        mob_ws = _DummyWs()
        sid = "mob-sess-u5"
        status_hub.register_mobile_socket(sid, mob_ws, user_id=1)  # type: ignore[arg-type]
        try:
            await rt.on_stats_sample(
                7,
                {
                    "state": "connected",
                    "session_id": sid,
                    "fps": 30.0,
                    "frames_received": 120,
                    "width": 1280,
                    "height": 720,
                    "viewer_count": 1,
                },
            )
            assert len(mob_ws.sent_json) == 1
            msg = mob_ws.sent_json[0]
            assert msg["type"] == "stream_stats"
            assert msg["camera_id"] == 7
            assert msg["stream"]["fps"] == 30.0
            assert msg["stream"]["width"] == 1280
            assert msg["stream"]["height"] == 720
        finally:
            rt.background_executor.shutdown(wait=True)
            await status_hub.close_all()
            engine.dispose()

    asyncio.run(_run())


def test_u5_mobile_config_defaults_and_sampler_single_decode(tmp_path: Path) -> None:
    """GET /api/mobile/config returns U5 720p@30 / 2Mbps caps and MobileSlotSampler decodes cleanly."""
    default_cfg = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'cfg.db').as_posix()}",
        JWT_SECRET="pytest-u5-cfg-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
    )
    assert default_cfg.MOBILE_VIDEO_MAX_WIDTH == 1280
    assert default_cfg.MOBILE_VIDEO_MAX_HEIGHT == 720
    assert default_cfg.MOBILE_VIDEO_MAX_FPS == 30
    assert default_cfg.MOBILE_VIDEO_MAX_BITRATE_BPS == 2_000_000

    app, engine, _sf = make_client_for_settings(default_cfg)
    try:
        with TestClient(app) as client:
            hdrs = auth_header(client, "operator", "operator123")
            r = client.get("/api/mobile/config", headers=hdrs)
            assert r.status_code == 200
            body = r.json()
            assert body["max_width"] == 1280
            assert body["max_height"] == 720
            assert body["max_fps"] == 30
            assert body["max_bitrate_bps"] == 2_000_000
    finally:
        engine.dispose()

    av_frame = av.VideoFrame.from_ndarray(np.full((720, 1280, 3), 140, dtype=np.uint8), format="bgr24")
    norm_bgr, w, h, ow, oh = _decode_and_normalize_av_frame(av_frame, 960)
    assert ow == 1280 and oh == 720
    assert max(w, h) <= 960
    assert norm_bgr.shape[:2] == (h, w)

    async def _sample_run() -> tuple[list[FramePacket], int]:
        slot = LatestFrameSlot()
        slot.put(av_frame, captured_at_utc=datetime.now(timezone.utc), captured_monotonic=0.0)

        class _FakeGw:
            def get_session_info(self, _cam_id: int) -> dict[str, Any]:
                return {"state": "connected", "session_id": "s-u5", "frames_received": slot.sequence}

            def get_frame_slot(self, _cam_id: int) -> LatestFrameSlot:
                return slot

        packets: list[FramePacket] = []
        done_evt = asyncio.Event()

        class _CatchBus:
            async def publish(self, pkt: FramePacket) -> None:
                packets.append(pkt)
                if len(packets) >= 3:
                    done_evt.set()

        async def _on_status(_ev: dict[str, Any]) -> None:
            pass

        sampler = MobileSlotSampler(
            camera_id=9,
            camera_code="MOB-U5",
            session_id="s-u5",
            sample_fps=25.0,
            max_frame_side=960,
            gateway=_FakeGw(),  # type: ignore[arg-type]
            frame_bus=_CatchBus(),  # type: ignore[arg-type]
            on_status=_on_status,
        )
        sampler.start()
        try:
            for idx in range(1, 10):
                slot.put(av_frame, captured_at_utc=datetime.now(timezone.utc), captured_monotonic=0.04 * idx)
                if done_evt.is_set():
                    break
                await asyncio.sleep(0.05)
            await asyncio.wait_for(done_evt.wait(), timeout=2.0)
        finally:
            await sampler.stop()
        return packets, sampler.frames_sampled

    pkts, sampled_n = asyncio.run(_sample_run())
    assert sampled_n >= 3
    assert len(pkts) >= 3
    assert pkts[0].original_width == 1280 and pkts[0].original_height == 720


@pytest.mark.model
def test_u5_real_model_cpu_ort_threads_batched_side_angle_and_multiface() -> None:
    """Real buffalo_l verification: bounded CPU ORT threads, multi-worker batch split, mirrored side-angle boost & unknown rejection."""
    fixtures = Path(__file__).resolve().parent / "fixtures" / "faces"
    model_dir = Path(__file__).resolve().parents[1] / "models"
    client = FaceEngineClient(
        FaceEngineConfig(
            model_name="buffalo_l",
            model_dir=str(model_dir),
            device="cpu",
            det_size=640,
            workers=2,
        )
    )
    try:
        client.start(preload=True)
        meta = client.status()
        assert meta["state"] == "ready"
        assert 1 <= int(meta.get("ort_intra_op_threads", 0)) <= 4
        assert int(meta.get("ort_inter_op_threads", 0)) == 1

        enroll_bgr = cv2.imread(str(fixtures / "person_a_front_enroll.jpg"))
        person_b_bgr = cv2.imread(str(fixtures / "person_b_front.JPG"))
        side_orig_bgr = cv2.imread(str(fixtures / "person_a_side.jpg"))
        assert enroll_bgr is not None and person_b_bgr is not None and side_orig_bgr is not None
        side_opp_bgr = np.ascontiguousarray(cv2.flip(side_orig_bgr, 1))

        enr_res = client.analyze_frame(enroll_bgr, det_size=640, max_faces=1)
        assert enr_res["faces_detected"] >= 1
        assert enr_res["faces"][0]["embedding_bytes"] is not None
        enroll_vec = np.frombuffer(enr_res["faces"][0]["embedding_bytes"], dtype=np.float32)

        tile_a = cv2.resize(enroll_bgr, (320, 320))
        tile_b = cv2.resize(person_b_bgr, (320, 320))
        collage = np.hstack([tile_a, tile_b, cv2.flip(tile_a, 1), tile_b])
        multi = client.analyze_frame(collage, det_size=640, max_faces=10)
        assert multi["faces_detected"] >= 4
        for f in multi["faces"][:4]:
            assert f["embedding_error"] is None
            assert f["embedding_bytes"] is not None

        side_enr_res = client.analyze_frame(side_orig_bgr, det_size=480, max_faces=1)
        assert side_enr_res["faces_detected"] >= 1
        side_enroll_vec = np.frombuffer(side_enr_res["faces"][0]["embedding_bytes"], dtype=np.float32)

        side_res = client.analyze_frame(side_opp_bgr, det_size=480, max_faces=5)
        assert side_res["faces_detected"] >= 1
        top_side = side_res["faces"][0]
        assert float(top_side["yaw_ratio"]) >= 0.28
        assert top_side["flip_embedding_bytes"] is not None
        raw_opp_vec = np.frombuffer(top_side["embedding_bytes"], dtype=np.float32)
        flip_vec = np.frombuffer(top_side["flip_embedding_bytes"], dtype=np.float32)
        assert float(np.dot(flip_vec, enroll_vec)) > 0.55
        assert float(np.dot(flip_vec, side_enroll_vec)) > 0.85
        assert float(np.dot(flip_vec, side_enroll_vec)) > float(np.dot(raw_opp_vec, side_enroll_vec))

        # Unrelated identity (person B against Person A gallery) stays cleanly rejected even with flip fusion
        unk_res = client.analyze_frame(person_b_bgr, det_size=480, max_faces=5)
        assert unk_res["faces_detected"] >= 1
        unk_top = unk_res["faces"][0]
        raw_unk = np.frombuffer(unk_top["embedding_bytes"], dtype=np.float32)
        max_unk_sim = float(np.dot(raw_unk, enroll_vec))
        if unk_top.get("flip_embedding_bytes"):
            max_unk_sim = max(
                max_unk_sim,
                float(np.dot(np.frombuffer(unk_top["flip_embedding_bytes"], dtype=np.float32), enroll_vec)),
            )
        assert max_unk_sim < 0.45
    finally:
        client.close()
