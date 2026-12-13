"""Regression and real-model validation suite for U7 High-Speed Multi-Person Detection & Validation."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import threading
import time
from typing import Any

import av
import cv2
from cryptography.fernet import Fernet
import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ai_engine.feature_extraction.pipeline import QualityThresholds, run_frame_analysis
from ai_engine.worker import FaceEngineClient, FaceEngineConfig, _load_real_models
from app.config import Settings, get_settings
from app.database.base import Base
from app.database.session import build_engine
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, MediaObject
from app.models.facility import Location
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.analysis.event_writer import EventWriter
from app.services.analysis.gallery_cache import GalleryCache
from app.services.analysis.matcher import classify_live_probe_quality
from app.services.analysis.scheduler import AnalysisScheduler, FaceMatchConsumer
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.analysis.tracker import TrackerConfig, WithinCameraTracker
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.seed_service import seed_initial_data
from app.storage import build_media_store
from camera_engine.cctv.live import run_cctv_live_ingestion
from camera_engine.consumers import StatsConsumer
from camera_engine.frame_bus import FrameBus, FrameConsumer
from camera_engine.frame_packet import FramePacket
from camera_engine.frame_processor import MotionOnsetDetector
from camera_engine.mobile.frame_slot import LatestFrameSlot
from camera_engine.mobile.sampler import MobileSlotSampler

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = REPO_ROOT / "backend" / "models"
FACES_DIR = REPO_ROOT / "backend" / "tests" / "fixtures" / "faces"


def _require_model_and_fixtures(*names: str) -> dict[str, Path]:
    base_settings = get_settings()
    model_pack_dir = base_settings.face_model_dir_path / "models" / base_settings.FACE_MODEL_NAME
    if not model_pack_dir.is_dir() or not list(model_pack_dir.glob("*.onnx")):
        pytest.skip(f"Missing InsightFace model pack in {model_pack_dir}")
    missing = [n for n in names if not (FACES_DIR / n).is_file()]
    if missing:
        pytest.skip(f"Missing consenting-adult fixture(s) in {FACES_DIR}: {', '.join(missing)}")
    return {n: FACES_DIR / n for n in names}


def _u7_settings(tmp_path: Path, **overrides: Any) -> Settings:
    db_file = tmp_path / "u7_test.db"
    st_dir = tmp_path / "storage"
    (st_dir / "videos").mkdir(parents=True, exist_ok=True)
    cfg = dict(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-u7-jwt-secret-key-at-least-32-chars",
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


def _unit_vec(idx: int, dim: int = 512) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[idx % dim] = 1.0
    return v


def _crop_center_face_tile(img: np.ndarray) -> np.ndarray:
    h, w = img.shape[:2]
    s = min(h, w)
    y0 = max(0, (h - s) // 2)
    x0 = max(0, (w - s) // 2)
    return cv2.resize(img[y0 : y0 + s, x0 : x0 + s], (260, 260), interpolation=cv2.INTER_AREA)


def _compose_scene(bg: np.ndarray, placements: list[tuple[np.ndarray, int, int, int]]) -> np.ndarray:
    frame = bg.copy()
    fh, fw = frame.shape[:2]
    for tile, cx, cy, sz in placements:
        s = max(12, int(sz))
        x1 = cx - s // 2
        y1 = cy - s // 2
        x2 = x1 + s
        y2 = y1 + s
        patch = cv2.resize(tile, (s, s), interpolation=cv2.INTER_AREA if tile.shape[0] >= s else cv2.INTER_CUBIC)
        dx1, dy1 = max(0, x1), max(0, y1)
        dx2, dy2 = min(fw, x2), min(fh, y2)
        if dx2 > dx1 and dy2 > dy1:
            frame[dy1:dy2, dx1:dx2] = patch[dy1 - y1 : dy2 - y1, dx1 - x1 : dx2 - x1]
    return frame


def _apply_motion_blur(img: np.ndarray, ksize: int) -> np.ndarray:
    kernel = np.zeros((ksize, ksize), dtype=np.float32)
    kernel[ksize // 2, :] = 1.0 / float(ksize)
    return cv2.filter2D(img, -1, kernel)


def _apply_low_light(img: np.ndarray, scale: float) -> np.ndarray:
    return np.clip(img.astype(np.float32) * float(scale), 0, 255).astype(np.uint8)


def test_u7_motion_onset_detector_cooldown_and_budget() -> None:
    """Brief intrusions right after cooldown must still fire while continuous motion stays token-budgeted."""
    det = MotionOnsetDetector(sample_fps=2.0)
    calm = np.full((360, 640, 3), 42, dtype=np.uint8)
    intruder = calm.copy()
    intruder[90:240, 220:390] = (230, 200, 185)

    det.record_emitted(calm, 10.00)
    # Calm checks must not fire
    assert det.should_burst(calm, 10.12) is False
    # Intrusion appearing during post-emit cooldown must NOT poison calm history
    assert det.should_burst(intruder, 10.03) is False
    # Right after cooldown passes (~0.09s), the intruder fires immediately
    assert det.should_burst(intruder, 10.18) is True
    assert det.onset_bursts_triggered == 1
    det.record_emitted(intruder, 10.18)

    # Immediate repeated full-scene change consumes no extra burst until token refills (~2.85s)
    changed2 = np.full((360, 640, 3), 210, dtype=np.uint8)
    assert det.should_burst(changed2, 10.40) is False
    assert det.onset_bursts_triggered == 1


def test_u7_cctv_and_mobile_capture_brief_200ms_appearance_window() -> None:
    """Both CCTV live ingestion and MobileSlotSampler capture a brief ~220ms entrant despite low base sample_fps=2.0."""
    calm = np.full((360, 640, 3), 38, dtype=np.uint8)
    intruder = calm.copy()
    intruder[100:260, 240:400] = (225, 195, 175)

    class _BriefWindowCap:
        def __init__(self) -> None:
            self._open = True
            self._start = time.monotonic()

        def isOpened(self) -> bool:
            return self._open

        def read(self) -> tuple[bool, np.ndarray]:
            time.sleep(0.035)
            elapsed = time.monotonic() - self._start
            # Frame 0 is emitted right around t=0.0s, so the next scheduled timer tick is t=0.50s.
            # Person enters strictly inside [0.11s, 0.34s] (~230ms window) and exits before t=0.50s.
            if 0.11 <= elapsed <= 0.35:
                return True, intruder.copy()
            return True, calm.copy()

        def release(self) -> None:
            self._open = False

    emitted: list[dict[str, Any]] = []
    stop_flag = {"done": False}
    cap_obj = _BriefWindowCap()

    def _poll(wait_s: float) -> list[dict[str, Any]]:
        if wait_s > 0:
            time.sleep(wait_s)
        return [{"cmd": "stop"}] if stop_flag["done"] else []

    def _stopper() -> None:
        time.sleep(0.75)
        stop_flag["done"] = True

    t_stop = threading.Thread(target=_stopper, daemon=True)
    t_stop.start()
    run_cctv_live_ingestion(
        url="rtsp://127.0.0.1:8554/u7-brief",
        protocol="RTSP",
        host=None,
        port=None,
        username=None,
        password=None,
        camera_id=91,
        camera_code="U7-BRIEF",
        session_id="u7-brief-cctv",
        sample_fps=2.0,
        max_frame_side=640,
        open_timeout_ms=1000,
        read_timeout_ms=1000,
        live_reconnect_max_seconds=0.1,
        rtsp_transport="tcp",
        preview_enabled=False,
        poll_control=_poll,
        emit=emitted.append,
        capture_factory=lambda _u, c=cap_obj: c,
    )
    t_stop.join(timeout=1.5)

    sampled = [e for e in emitted if e.get("event") == "frame"]
    captured_intruder = False
    for ev in sampled:
        arr = np.frombuffer(ev["bgr_bytes"], dtype=np.uint8).reshape(ev["shape"])
        if float(np.mean(np.abs(arr[120:220, 260:380].astype(np.int16) - calm[120:220, 260:380].astype(np.int16)))) > 10.0:
            captured_intruder = True
            break
    assert captured_intruder, f"Expected brief 230ms intruder to be captured, got {len(sampled)} samples"

    # MobileSlotSampler with sample_fps=2.0 also fires onset burst on brief phone entrant
    class _FakeMobileGw:
        def __init__(self, slot: LatestFrameSlot) -> None:
            self.slot = slot
            self.info = {"state": "connected", "frames_received": 1}

        def get_frame_slot(self, _cid: int) -> LatestFrameSlot | None:
            return self.slot

        def get_session_info(self, _cid: int):
            return self.info

    class _Collector(FrameConsumer):
        name = "u7_mob_col"
        policy = "drop_oldest"
        queue_maxsize = 16

        def __init__(self) -> None:
            self.packets: list[FramePacket] = []

        async def on_frame(self, packet: FramePacket) -> None:
            self.packets.append(packet)

    async def _run_mobile() -> list[FramePacket]:
        slot = LatestFrameSlot()
        gw = _FakeMobileGw(slot)
        bus = FrameBus()
        col = _Collector()
        bus.register_consumer(col)
        await bus.start()

        async def _st(_msg: dict[str, Any]) -> None:
            pass

        sampler = MobileSlotSampler(
            camera_id=92,
            camera_code="U7-MOB-BRIEF",
            session_id="u7-brief-mob",
            sample_fps=2.0,
            max_frame_side=640,
            gateway=gw,  # type: ignore[arg-type]
            frame_bus=bus,
            on_status=_st,
        )
        av_calm = av.VideoFrame.from_ndarray(calm, format="bgr24").reformat(format="yuv420p")
        av_intr = av.VideoFrame.from_ndarray(intruder, format="bgr24").reformat(format="yuv420p")
        sampler.start()
        slot.put(av_calm, captured_at_utc=datetime.now(timezone.utc), captured_monotonic=time.monotonic())
        await asyncio.sleep(0.14)
        # Intruder arrives right inside timer gap (next timer at ~0.50s)
        gw.info["frames_received"] = 2
        slot.put(av_intr, captured_at_utc=datetime.now(timezone.utc), captured_monotonic=time.monotonic())
        await asyncio.sleep(0.18)
        await sampler.stop(reason="test_done")
        await bus.stop()
        return col.packets

    mob_pkts = asyncio.run(_run_mobile())
    mob_hit = any(
        float(np.mean(np.abs(p.frame_bgr[120:220, 260:380].astype(np.int16) - calm[120:220, 260:380].astype(np.int16)))) > 10.0
        for p in mob_pkts
    )
    assert mob_hit, f"Expected MobileSlotSampler to burst-capture brief entrant, packets={len(mob_pkts)}"


def test_u7_tracker_fast_motion_continuity_occlusion_and_crossing_anti_swap() -> None:
    """Zero-IoU fast lateral runners keep one track, while crossing different embeddings never swap."""
    tracker = WithinCameraTracker(
        TrackerConfig(
            enabled=True,
            high_score=0.35,
            match_iou=0.20,
            lost_seconds=3.0,
            track_agg_max_frames=8,
            track_agg_min_consistency=0.42,
        )
    )
    tracker.register_session(session_id="u7-fast", camera_id=1)
    vec_a = _unit_vec(0)
    vec_b = _unit_vec(5)

    # Fast lateral motion with zero IoU between steps (shifts by 0.14 width per 0.18s)
    track_ids: list[int] = []
    for step, x0 in enumerate([0.08, 0.22, 0.36, 0.50, 0.64]):
        res = tracker.update_frame(
            session_id="u7-fast",
            camera_id=1,
            seq=step + 1,
            frame_time_s=step * 0.18,
            captured_at=None,
            pts_ms=step * 180.0,
            faces=[
                {
                    "bbox_norm": [x0, 0.28, x0 + 0.08, 0.44],
                    "det_score": 0.90,
                    "blur_laplacian": 110.0,
                    "embedding_bytes": vec_a.tobytes(),
                }
            ],
        )
        assert len(res) == 1
        tid = int(res[0].local_track_id)
        track_ids.append(tid)
        tracker.record_track_embedding("u7-fast", tid, emb_bytes=vec_a.tobytes(), det_score=0.90, face_px=75.0, blur_laplacian=110.0, yaw_ratio=0.05)

    assert len(set(track_ids)) == 1, f"Expected single track for fast runner, got {track_ids}"
    tid_runner = track_ids[0]

    # Temporary 1-frame occlusion recovery (seq 6 missing, seq 7 reappears slightly further right)
    assert tracker.update_frame(session_id="u7-fast", camera_id=1, seq=6, frame_time_s=0.90, captured_at=None, pts_ms=900.0, faces=[]) == []
    res_rec = tracker.update_frame(
        session_id="u7-fast",
        camera_id=1,
        seq=7,
        frame_time_s=1.08,
        captured_at=None,
        pts_ms=1080.0,
        faces=[{"bbox_norm": [0.76, 0.28, 0.84, 0.44], "det_score": 0.89, "blur_laplacian": 105.0, "embedding_bytes": vec_a.tobytes()}],
    )
    assert int(res_rec[0].local_track_id) == tid_runner

    # Priority state helper accurately separates confirmed stable tracks vs young/uncertain
    tracker.mark_track_outcome("u7-fast", tid_runner, uncertain=False, confirmed=True)
    pst = tracker.get_session_priority_state("u7-fast")
    assert pst["active_tracks"] == 1
    assert pst["all_stable_confirmed"] is True

    # Crossing scene with opposing identity vec_b inside same location must NEVER reuse tid_runner
    res_cross = tracker.update_frame(
        session_id="u7-fast",
        camera_id=1,
        seq=8,
        frame_time_s=1.26,
        captured_at=None,
        pts_ms=1260.0,
        faces=[{"bbox_norm": [0.77, 0.28, 0.85, 0.44], "det_score": 0.92, "blur_laplacian": 120.0, "embedding_bytes": vec_b.tobytes()}],
    )
    assert int(res_cross[0].local_track_id) != tid_runner


def test_u7_classify_live_probe_quality_permits_sharp_distant_faces_and_rejects_blurry_or_border() -> None:
    """Running/distant sharp faces (~35-38px, high det, sharp) pass live gating while blurry/border/tiny stay rejected."""
    # Standard strict face
    assert classify_live_probe_quality(0.65, 56.0, min_det_score=0.60, min_face_px=50, blur_laplacian=60.0, border_touch=False) is True
    # Crisp distant running face (~36px, det 0.84, sharp 95.0, non-border) passes live gating
    assert classify_live_probe_quality(0.84, 36.0, min_det_score=0.60, min_face_px=50, blur_laplacian=95.0, border_touch=False) is True
    # Blurry small face is still rejected
    assert classify_live_probe_quality(0.84, 36.0, min_det_score=0.60, min_face_px=50, blur_laplacian=15.0, border_touch=False) is False
    # Border-clipped small face is rejected
    assert classify_live_probe_quality(0.84, 36.0, min_det_score=0.60, min_face_px=50, blur_laplacian=95.0, border_touch=True) is False
    # Too tiny (<24px) rejected even if sharp
    assert classify_live_probe_quality(0.92, 18.0, min_det_score=0.60, min_face_px=50, blur_laplacian=120.0, border_touch=False) is False


@pytest.mark.model
def test_u7_real_model_running_crossing_group_and_priority_scheduling(tmp_path: Path) -> None:
    """Real InsightFace validates single-photo running, crossing/group separation, and constrained 4-cam adaptive priority."""
    paths = _require_model_and_fixtures("no_face.jpg", "person_a_front.jpg", "person_a_front_enroll.jpg", "person_b_front.JPG")
    dev = os.environ.get("FACE_DEVICE", "auto")
    cfg = _u7_settings(tmp_path, FACE_DEVICE=dev, FACE_WORKERS=1)
    engine = build_engine(cfg.DATABASE_URL, settings=cfg)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    bg = cv2.resize(cv2.imread(str(paths["no_face.jpg"])), (1280, 720))
    img_a_ref = cv2.imread(str(paths["person_a_front.jpg"]))
    t_a = _crop_center_face_tile(cv2.imread(str(paths["person_a_front_enroll.jpg"])))
    t_b = _crop_center_face_tile(cv2.imread(str(paths["person_b_front.JPG"])))

    client = FaceEngineClient(FaceEngineConfig(model_name="buffalo_l", model_dir=str(MODEL_DIR), device=dev, det_size=640, min_det_score=0.18, workers=1))
    try:
        st_meta = client.warmup()
        t_first = time.perf_counter()
        enroll = client.analyze_rgb(cv2.cvtColor(img_a_ref, cv2.COLOR_BGR2RGB), QualityThresholds())
        first_after_warmup_ms = (time.perf_counter() - t_first) * 1000.0
        assert enroll["embedding_bytes"] is not None
        assert first_after_warmup_ms < 2500.0  # D3D12 / ORT shader compilation happened in warmup

        with SessionLocal() as db:
            seed_initial_data(db, cfg)
            usr = db.scalar(select(User).order_by(User.id.asc()))
            loc = db.scalar(select(Location).order_by(Location.id.asc()))
            assert usr is not None and loc is not None
            person = Person(case_ref="U7-TEST-A", display_name="Enrolled Test A", case_type="other", status="active", created_by=usr.id)
            db.add(person)
            db.flush()
            ref_mo = MediaObject(storage_key="reference_faces/u7_t_a.enc", media_type="reference_face", mime_type="image/jpeg", size_bytes=100, checksum="0" * 64, is_encrypted=True, is_active=True)
            db.add(ref_mo)
            db.flush()
            db.add(
                FaceEmbedding(
                    person_id=person.id,
                    vector_data=encrypt_biometric_bytes(enroll["embedding_bytes"], settings=cfg),
                    dimension=enroll["engine"]["dimension"],
                    model_name=enroll["engine"]["model_name"],
                    model_version=enroll["engine"]["model_version"],
                    detector_name=enroll["engine"]["detector_name"],
                    detector_version=enroll["engine"]["detector_version"],
                    alignment_spec=enroll["engine"]["alignment_spec"],
                    embedding_normalization=enroll["engine"]["embedding_normalization"],
                    similarity_metric="cosine",
                    det_score=0.92,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.9, "y2": 0.9},
                    quality_json={"quality_tier": "high", "pose_category": "frontal"},
                    source_media_id=ref_mo.id,
                    enrolled_by=usr.id,
                    authorization_confirmed=True,
                    is_active=True,
                )
            )
            cam_ids: list[int] = []
            for idx in range(1, 5):
                cam = Camera(camera_code=f"U7-T-{idx}", name=f"U7 Test {idx}", source_type="CCTV", source_mode="LIVE", location_id=loc.id, status="online", is_enabled=True)
                db.add(cam)
                db.flush()
                cam_ids.append(cam.id)
                db.add(ProcessingSession(id=f"u7-t-{cam.id}", camera_id=cam.id, source_type="CCTV", source_mode="LIVE", session_mode="live_paced", status="running", sample_fps=2.0, max_frame_side=1280, started_by=usr.id, analysis_enabled=True, analysis_state="running"))
            db.commit()
            person_a_id = int(person.id)

        media_store = build_media_store(cfg)
        media_store.ensure_dirs()

        async def _run_4cam_and_runner() -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]]]:
            bus = FrameBus()
            ws_events: list[dict[str, Any]] = []

            async def _on_ws(cid: int, payload: dict[str, Any]) -> None:
                ws_events.append({"cam_id": cid, "payload": payload})

            gc = GalleryCache(cfg)
            smgr = MatchingSettingsManager(cfg)
            gc.get_snapshot(SessionLocal, engine_meta=st_meta)
            smgr.ensure_loaded(SessionLocal)
            sched = AnalysisScheduler(
                settings=cfg,
                session_factory=SessionLocal,
                face_engine=client,
                gallery_cache=gc,
                settings_manager=smgr,
                event_writer=EventWriter(settings=cfg, session_factory=SessionLocal, media_store=media_store),
                frame_bus=bus,
                on_analysis_result=_on_ws,
            )
            bus.register_consumer(StatsConsumer())
            bus.register_consumer(FaceMatchConsumer(sched))
            await bus.start()
            sched.start()
            for idx, cid in enumerate(cam_ids, start=1):
                sched.register_session(session_id=f"u7-t-{cid}", camera_id=cid, camera_code=f"U7-T-{idx}", source_mode="LIVE", session_mode="live_paced", initial_state="running")

            # 4 concurrent realistic cameras under constrained workers=1:
            # Cam 1: Stationary already-enrolled Person A
            # Cam 2: Calm background
            # Cam 3: Fast small sharp running Person A across steps 3..7 (66px tile -> ~36px face)
            # Cam 4: Crossing group of Person A + Unknown B
            xs_run = [180, 380, 580, 780, 980]
            for step in range(1, 8):
                f1 = _compose_scene(bg, [(t_a, 640, 360, 140)])
                f2 = bg
                f3 = bg if step < 3 else _compose_scene(bg, [(t_a, xs_run[step - 3], 360, 66)])
                t_step = step - 1
                f4 = _compose_scene(bg, [(t_a, int(280 + t_step * 95), 340, 130), (t_b, int(980 - t_step * 95), 355, 130)])
                for cid, code, frm in [
                    (cam_ids[0], "U7-T-1", f1),
                    (cam_ids[1], "U7-T-2", f2),
                    (cam_ids[2], "U7-T-3", f3),
                    (cam_ids[3], "U7-T-4", f4),
                ]:
                    now_dt = datetime.now(timezone.utc)
                    await bus.publish(
                        FramePacket(
                            camera_id=cid,
                            camera_code=code,
                            source_type="CCTV",
                            source_mode="LIVE",
                            session_id=f"u7-t-{cid}",
                            seq=step,
                            captured_at=now_dt,
                            video_pts_ms=None,
                            frame_bgr=frm,
                            width=1280,
                            height=720,
                            original_width=1280,
                            original_height=720,
                            timestamp_known=True,
                            timestamp_source="server_receive",
                            read_at=now_dt,
                            received_at=now_dt,
                            sampled_mono=time.monotonic(),
                        )
                    )
                await asyncio.sleep(0.50)

            for cid in cam_ids:
                await sched.drain_session(f"u7-t-{cid}", timeout=15.0)
            summaries = {cid: sched.get_camera_analysis_summary(cid) for cid in cam_ids}
            await sched.stop()
            await bus.stop()
            return summaries, ws_events

        summaries, ws_events = asyncio.run(_run_4cam_and_runner())

        # Zero camera starvation
        for cid in cam_ids:
            assert summaries[cid]["counters"]["frames_analyzed"] >= 1, summaries

        # Sudden small sharp running Person A (Cam 3) must produce candidates!
        assert summaries[cam_ids[2]]["counters"]["candidates_created"] >= 1, summaries[cam_ids[2]]

        # Group / crossing Cam 4 recognizes Person A AND rejects Unknown B with zero false IDs!
        assert summaries[cam_ids[3]]["counters"]["candidates_created"] >= 1, summaries[cam_ids[3]]
        assert summaries[cam_ids[3]]["counters"]["no_match"] >= 1, summaries[cam_ids[3]]

        for ev in ws_events:
            for f in ev["payload"].get("faces") or []:
                if f.get("person_id") is not None and f.get("kind") in {"candidate", "uncertain"}:
                    assert int(f["person_id"]) == person_a_id
    finally:
        client.close()
        engine.dispose()


@pytest.mark.model
def test_u7_real_model_low_quality_resolutions_degradations_and_side_profile() -> None:
    """Verify minimum usable CCTV resolutions, blur/JPEG/low-light tolerance, side recognition, and >=0.55 unknown rejection."""
    paths = _require_model_and_fixtures("no_face.jpg", "person_a_front.jpg", "person_a_front_enroll.jpg", "person_a_side.jpg", "person_b_front.JPG")
    dev = os.environ.get("FACE_DEVICE", "auto")
    bg_720 = cv2.resize(cv2.imread(str(paths["no_face.jpg"])), (1280, 720))
    t_a_ref = cv2.imread(str(paths["person_a_front.jpg"]))
    t_a = _crop_center_face_tile(cv2.imread(str(paths["person_a_front_enroll.jpg"])))
    t_as = _crop_center_face_tile(cv2.imread(str(paths["person_a_side.jpg"])))
    t_b = _crop_center_face_tile(cv2.imread(str(paths["person_b_front.JPG"])))

    cfg_engine = FaceEngineConfig(model_name="buffalo_l", model_dir=str(MODEL_DIR), device=dev, det_size=640, min_det_score=0.18, workers=1)
    detector, recognizer, meta = _load_real_models(cfg_engine)
    enr = run_frame_analysis(bgr_image=cv2.resize(t_a_ref, (640, 480)), detector=detector, recognizer=recognizer, model_meta=meta, det_size=640, det_thresh=0.18)
    assert enr["faces"] and enr["faces"][0]["embedding_bytes"]
    emb_a = np.frombuffer(enr["faces"][0]["embedding_bytes"], dtype="<f4")

    def _score_best(im_bgr: np.ndarray) -> tuple[int, float]:
        out = run_frame_analysis(bgr_image=im_bgr, detector=detector, recognizer=recognizer, model_meta=meta, det_size=640, det_thresh=0.18, max_faces=10)
        if not out["faces"]:
            return 0, -1.0
        best_sim = -1.0
        for f in out["faces"]:
            for k in ("embedding_bytes", "flip_embedding_bytes"):
                if f.get(k):
                    v = np.frombuffer(f[k], dtype="<f4")
                    best_sim = max(best_sim, float(np.dot(emb_a, v)))
        return int(out["faces_detected"]), best_sim

    scene_a = _compose_scene(bg_720, [(t_a, 640, 360, 300)])
    scene_b = _compose_scene(bg_720, [(t_b, 640, 360, 300)])

    # Usable resolutions >= 320x240 recognize A >= 0.55 while unknown B stays < 0.55
    for rw, rh in ((320, 240), (426, 240), (640, 360), (1280, 720)):
        n_a, sim_a = _score_best(cv2.resize(scene_a, (rw, rh), interpolation=cv2.INTER_AREA))
        n_b, sim_b = _score_best(cv2.resize(scene_b, (rw, rh), interpolation=cv2.INTER_AREA))
        assert n_a >= 1 and sim_a >= 0.55, f"{rw}x{rh} A failed: det={n_a} sim={sim_a}"
        assert sim_b < 0.55, f"{rw}x{rh} unknown B falsely exceeded 0.55: sim={sim_b}"

    # Blur (k=11), JPEG q=15, low light 0.28, and side profile recognize A while unknown B stays rejected < 0.55
    for label, im_a, im_b in [
        ("blur_k11", _apply_motion_blur(scene_a, 11), _apply_motion_blur(scene_b, 11)),
        ("jpeg_q15", cv2.imdecode(cv2.imencode(".jpg", scene_a, [cv2.IMWRITE_JPEG_QUALITY, 15])[1], cv2.IMREAD_COLOR), cv2.imdecode(cv2.imencode(".jpg", scene_b, [cv2.IMWRITE_JPEG_QUALITY, 15])[1], cv2.IMREAD_COLOR)),
        ("low_light_028", _apply_low_light(scene_a, 0.28), _apply_low_light(scene_b, 0.28)),
        ("side_profile", _compose_scene(bg_720, [(t_as, 640, 360, 300)]), scene_b),
    ]:
        na, sa = _score_best(im_a)
        _, sb = _score_best(im_b)
        assert na >= 1 and sa >= 0.55, f"{label} A sim={sa}"
        assert sb < 0.55, f"{label} unknown B false match sim={sb}"
