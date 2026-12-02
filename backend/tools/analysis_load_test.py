from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any

from cryptography.fernet import Fernet
import numpy as np
import psutil
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]
for p in (str(BACKEND_ROOT), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from ai_engine.worker import FaceEngineClient, FaceEngineConfig
from app.config import Settings, get_settings
from app.database.base import Base
from app.database.session import build_engine
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, MediaObject
from app.models.facility import Facility, Location
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.analysis.evaluator import run_face_evaluation  # noqa: F401
from app.services.analysis.event_writer import EventWriter
from app.services.analysis.gallery_cache import GalleryCache
from app.services.analysis.scheduler import AnalysisScheduler, FaceMatchConsumer
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.biometric_crypto import encrypt_embedding_vector
from app.services.image_intake import normalize_and_reencode_image
from app.services.seed_service import seed_initial_data
from camera_engine.common import find_executable
from camera_engine.consumers import PreviewConsumer, StatsConsumer
from camera_engine.frame_bus import FrameBus
from camera_engine.frame_processor import utc_now
from camera_engine.mobile.frame_slot import LatestFrameSlot
from camera_engine.stream_manager import IngestConfig, StreamManager


def _find_mediamtx() -> str | None:
    env_p = os.environ.get("MEDIAMTX_PATH", "").strip()
    if env_p and Path(env_p).is_file():
        return env_p
    if sys.platform == "win32":
        try:
            import winreg

            for root, sub in (
                (winreg.HKEY_CURRENT_USER, r"Environment"),
                (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            ):
                try:
                    with winreg.OpenKey(root, sub) as key:
                        val, _ = winreg.QueryValueEx(key, "MEDIAMTX_PATH")
                        if val and Path(str(val).strip()).is_file():
                            return str(val).strip()
                except OSError:
                    continue
        except Exception:
            pass
    return find_executable("mediamtx")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_tcp(host: str, port: int, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.4):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {host}:{port}")


class _FakeMobAvFrame:
    def __init__(self, img_bgr: np.ndarray) -> None:
        self.height, self.width = img_bgr.shape[:2]
        self._arr = img_bgr

    def to_ndarray(self, format: str = "bgr24") -> np.ndarray:
        _ = format
        return self._arr


class _SyntheticMobileGateway:
    def __init__(self) -> None:
        self._slots: dict[int, LatestFrameSlot] = {}
        self._states: dict[int, dict[str, Any]] = {}

    def register(self, cam_id: int) -> None:
        self._slots[cam_id] = LatestFrameSlot()
        self._states[cam_id] = {"state": "connected", "frames_received": 0}

    def get_frame_slot(self, cam_id: int) -> LatestFrameSlot | None:
        return self._slots.get(cam_id)

    def get_session_info(self, cam_id: int) -> dict[str, Any] | None:
        return self._states.get(cam_id)

    def push_frame(self, cam_id: int, img_bgr: np.ndarray, seq: int) -> None:
        self._slots[cam_id].put(
            _FakeMobAvFrame(img_bgr),
            captured_at_utc=utc_now(),
            captured_monotonic=time.monotonic(),
        )
        self._states[cam_id]["frames_received"] = seq


async def _drive_mobile_publisher(
    gw: _SyntheticMobileGateway,
    cam_id: int,
    img_bgr: np.ndarray,
    stop_evt: asyncio.Event,
    fps: float = 15.0,
) -> None:
    seq = 0
    interval = 1.0 / fps
    while not stop_evt.is_set():
        seq += 1
        gw.push_frame(cam_id, img_bgr, seq)
        await asyncio.sleep(interval)


async def _measure_event_loop_lag(stop_evt: asyncio.Event, samples_ms: list[float]) -> None:
    while not stop_evt.is_set():
        t0 = time.perf_counter()
        await asyncio.sleep(0.05)
        lag = (time.perf_counter() - t0 - 0.05) * 1000.0
        samples_ms.append(max(0.0, lag))


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    return float(sorted_vals[int(q * (len(sorted_vals) - 1))])


def _prepare_media_clips(
    *,
    ff_bin: str,
    tmp_dir: Path,
    duration_seconds: float,
    tag: str,
) -> tuple[Path, Path, np.ndarray]:
    fixture_1080 = BACKEND_ROOT / "tests" / "fixtures" / "video" / "cctv_like_1080p.mp4"
    face_img_path = BACKEND_ROOT / "tests" / "fixtures" / "faces" / "person_a_front.jpg"
    rtsp_src = tmp_dir / f"rtsp_1080p15_{tag}.mp4"
    rec_clip = tmp_dir / f"rec_1080p_{tag}.mp4"

    # Compose continuous 10s 1080p15 base + looped portrait overlay so SCRFD+ArcFace+Gallery+Writer run end-to-end
    if fixture_1080.is_file() and face_img_path.is_file():
        subprocess.run(
            [
                ff_bin,
                "-y",
                "-stream_loop",
                "-1",
                "-i",
                str(fixture_1080),
                "-loop",
                "1",
                "-i",
                str(face_img_path),
                "-filter_complex",
                "[0:v]scale=1920:1080,fps=15[bg];[1:v]scale=320:-1[fc];[bg][fc]overlay=120:120:shortest=0",
                "-t",
                "10",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-tune",
                "zerolatency",
                "-pix_fmt",
                "yuv420p",
                "-g",
                "15",
                "-keyint_min",
                "15",
                str(rtsp_src),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        subprocess.run(
            [
                ff_bin,
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=1920x1080:rate=15",
                "-t",
                "10",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-tune",
                "zerolatency",
                "-pix_fmt",
                "yuv420p",
                "-g",
                "15",
                "-keyint_min",
                "15",
                str(rtsp_src),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    loop_count = max(4, int((duration_seconds + 40.0) // 10.0))
    subprocess.run(
        [
            ff_bin,
            "-y",
            "-stream_loop",
            str(loop_count),
            "-i",
            str(rtsp_src),
            "-c:v",
            "copy",
            "-t",
            str(duration_seconds + 35.0),
            str(rec_clip),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    mob_bgr = np.full((480, 640, 3), 80, dtype=np.uint8)
    if face_img_path.is_file():
        import cv2

        arr = cv2.imread(str(face_img_path))
        if arr is not None:
            fh, fw = arr.shape[:2]
            scale = 240.0 / max(fh, fw)
            small = cv2.resize(arr, (max(1, int(fw * scale)), max(1, int(fh * scale))))
            sh, sw = small.shape[:2]
            mob_bgr[60 : 60 + sh, 120 : 120 + sw] = small

    return rtsp_src, rec_clip, mob_bgr


async def run_analysis_scenario(
    *,
    streams: int,
    duration_seconds: float,
    sample_fps: float,
    face_workers: int,
    gallery_count: int,
    ff_bin: str,
    mtx_bin: str | None,
    tmp_dir: Path,
    cctv_only: bool = False,
    ort_intra_op_threads: int = 0,
    ort_inter_op_threads: int = 0,
    tracking_enabled: bool = True,
) -> dict[str, Any]:
    tag = f"s{streams}_fps{sample_fps}_w{face_workers}_i{ort_intra_op_threads}_e{ort_inter_op_threads}_tr{int(tracking_enabled)}".replace(".", "_")
    scen_dir = tmp_dir / tag
    scen_dir.mkdir(parents=True, exist_ok=True)
    db_file = scen_dir / "bench.db"
    st_dir = scen_dir / "storage"
    st_dir.mkdir(parents=True, exist_ok=True)

    base_cfg = get_settings()
    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="bench-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        STORAGE_DIR=str(st_dir),
        FACE_MODEL_NAME=base_cfg.FACE_MODEL_NAME,
        FACE_MODEL_DIR=str(base_cfg.face_model_dir_path),
        FACE_DEVICE=base_cfg.FACE_DEVICE,
        FACE_WORKERS=face_workers,
        MAX_ACTIVE_SOURCES=max(4, streams),
        MAX_CONCURRENT_PROCESSING=max(4, streams),
        TRACKING_ENABLED=tracking_enabled,
    )

    engine = build_engine(settings.DATABASE_URL)
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SessionLocal() as sdb:
        seed_initial_data(sdb, settings)

    face_cfg = FaceEngineConfig(
        model_name=settings.FACE_MODEL_NAME,
        model_dir=str(settings.face_model_dir_path),
        device=settings.FACE_DEVICE,
        det_size=settings.FACE_DET_SIZE,
        min_det_score=settings.FACE_MIN_DET_SCORE,
        job_timeout_seconds=60.0,
        max_pending_jobs=8,
        workers=face_workers,
        ort_intra_op_threads=ort_intra_op_threads,
        ort_inter_op_threads=ort_inter_op_threads,
    )
    face_client = FaceEngineClient(face_cfg)
    engine_meta = face_client.warmup()

    # Enroll person_a_front + synthetic gallery entries up to gallery_count
    face_path = BACKEND_ROOT / "tests" / "fixtures" / "faces" / "person_a_front.jpg"
    ref_vec: np.ndarray | None = None
    if face_path.is_file():
        proc_img = normalize_and_reencode_image(face_path.read_bytes(), settings)
        ref_out = face_client.analyze_frame(proc_img.rgb_array[:, :, ::-1].copy(), det_size=640, max_faces=1)
        if ref_out["faces"] and ref_out["faces"][0].get("embedding_bytes"):
            ref_vec = np.frombuffer(ref_out["faces"][0]["embedding_bytes"], dtype=np.float32).copy()

    rng = np.random.default_rng(42)
    with SessionLocal() as db:
        adm = db.query(User).filter(User.username == "admin").one()
        fac = Facility(name="Bench Site", facility_type="custom")
        db.add(fac)
        db.flush()
        loc = Location(facility_id=fac.id, name="Zone B", location_type="zone")
        db.add(loc)
        db.flush()

        for g_idx in range(gallery_count):
            p = Person(
                case_ref=f"BENCH-P-{g_idx+1:03d}",
                display_name=f"Bench Person {g_idx+1}",
                case_type="other",
                status="active",
                created_by=adm.id,
            )
            db.add(p)
            db.flush()
            m = MediaObject(
                storage_key=f"bench_ref_{g_idx}.bin",
                media_type="person_reference",
                mime_type="image/jpeg",
                size_bytes=64,
                checksum="bench",
                is_encrypted=True,
                is_active=True,
            )
            db.add(m)
            db.flush()
            if g_idx == 0 and ref_vec is not None:
                vec = ref_vec
            else:
                v = rng.normal(size=int(engine_meta["dimension"])).astype(np.float32)
                vec = v / np.linalg.norm(v)
            db.add(
                FaceEmbedding(
                    person_id=p.id,
                    source_media_id=m.id,
                    model_name=engine_meta["model_name"],
                    model_version=engine_meta["model_version"],
                    detector_name=engine_meta["detector"],
                    detector_version=engine_meta["detector_version"],
                    alignment_spec="arcface_112_5pt_similarity",
                    embedding_normalization="l2",
                    similarity_metric="cosine",
                    dimension=int(engine_meta["dimension"]),
                    vector_data=encrypt_embedding_vector(
                        np.asarray(vec, dtype="<f4").tobytes(),
                        int(engine_meta["dimension"]),
                        settings,
                    ),
                    det_score=0.92,
                    bbox_json={"x": 10, "y": 10, "w": 120, "h": 120},
                    quality_json={"face_px": 120.0, "warnings": []},
                    authorization_confirmed=True,
                    warnings_acknowledged=False,
                    is_active=True,
                    enrolled_by=adm.id,
                )
            )
        db.commit()

    rtsp_src, rec_clip, mob_bgr = _prepare_media_clips(
        ff_bin=ff_bin,
        tmp_dir=scen_dir,
        duration_seconds=duration_seconds,
        tag=tag,
    )

    mtx_proc = None
    ff_pub_proc = None
    excluded_pids: set[int] = set()
    rtsp_url: str | None = None
    if mtx_bin:
        import json as _json
        import urllib.request as _urllib_req

        port = _free_port()
        api_port = _free_port()
        cfg_file = scen_dir / "mediamtx.yml"
        cfg_file.write_text(
            f"rtspAddress: 127.0.0.1:{port}\n"
            "rtspTransports: [tcp]\n"
            "rtmp: no\nhls: no\nwebrtc: no\nsrt: no\nmoq: no\n"
            f"api: yes\napiAddress: 127.0.0.1:{api_port}\n"
            "paths:\n  all_others:\n",
            encoding="utf-8",
        )
        mtx_proc = subprocess.Popen([mtx_bin, str(cfg_file)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        excluded_pids.add(mtx_proc.pid)
        _wait_tcp("127.0.0.1", port, timeout=10.0)
        rtsp_url = f"rtsp://127.0.0.1:{port}/bench_{tag}"
        ff_pub_proc = subprocess.Popen(
            [
                ff_bin,
                "-re",
                "-stream_loop",
                "-1",
                "-i",
                str(rtsp_src),
                "-c:v",
                "copy",
                "-f",
                "rtsp",
                "-rtsp_transport",
                "tcp",
                rtsp_url,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        excluded_pids.add(ff_pub_proc.pid)
        ready_deadline = time.monotonic() + 12.0
        while time.monotonic() < ready_deadline:
            try:
                with _urllib_req.urlopen(f"http://127.0.0.1:{api_port}/v3/paths/list", timeout=1.0) as resp:
                    pl = _json.loads(resp.read().decode("utf-8"))
                if any(it.get("ready") for it in (pl.get("items") or [])):
                    break
            except Exception:
                pass
            await asyncio.sleep(0.2)

    gallery_cache = GalleryCache(settings)
    gallery_cache.get_snapshot(SessionLocal, engine_meta=engine_meta)
    settings_mgr = MatchingSettingsManager(settings)
    event_writer = EventWriter(settings=settings, session_factory=SessionLocal)
    scheduler = AnalysisScheduler(
        settings=settings,
        session_factory=SessionLocal,
        face_engine=face_client,
        gallery_cache=gallery_cache,
        settings_manager=settings_mgr,
        event_writer=event_writer,
    )
    match_consumer = FaceMatchConsumer(scheduler)
    stats_consumer = StatsConsumer()
    preview_consumer = PreviewConsumer(
        has_subscribers=lambda _cid: True,
        on_preview_frame=lambda _cid, _m, _b: asyncio.sleep(0),  # type: ignore[arg-type,return-value]
        jpeg_quality=80,
    )
    bus = FrameBus()
    bus.register_consumer(stats_consumer)
    bus.register_consumer(preview_consumer)
    bus.register_consumer(match_consumer)

    mob_gw = _SyntheticMobileGateway()
    sm = StreamManager(
        config=IngestConfig(
            max_concurrent=max(4, streams),
            default_sample_fps=sample_fps,
            recorded_credits=8,
            child_stop_timeout_seconds=4.0,
        ),
        frame_bus=bus,
        stats_consumer=stats_consumer,
        mobile_gateway=mob_gw,  # type: ignore[arg-type]
    )
    scheduler.attach_pipeline(stream_manager=sm, frame_bus=bus)

    stop_evt = asyncio.Event()
    mobile_tasks: list[asyncio.Task[Any]] = []
    specs: list[tuple[int, str, str, str]] = []
    sess_ids: dict[int, str] = {}

    await bus.start()
    scheduler.start()
    try:
        with SessionLocal() as db:
            loc = db.query(Location).first()
            adm = db.query(User).filter(User.username == "admin").one()
            if cctv_only:
                if rtsp_url:
                    specs.append((1, "BN-RTSP-1", "CCTV", "LIVE"))
                else:
                    specs.append((1, "BN-REC-1", "CCTV", "RECORDED"))
                for s_idx in range(2, streams + 1):
                    specs.append((s_idx, f"BN-REC-{s_idx}", "CCTV", "RECORDED"))
            else:
                # 1 -> RTSP (or Rec fallback), 2 -> Recorded, 3 -> Mobile LIVE, 4 -> Mobile Recorded
                if rtsp_url:
                    specs.append((1, "BN-RTSP-1", "CCTV", "LIVE"))
                else:
                    specs.append((1, "BN-REC-1", "CCTV", "RECORDED"))
                if streams >= 2:
                    specs.append((2, "BN-REC-2", "CCTV", "RECORDED"))
                if streams >= 3:
                    specs.append((3, "BN-MOB-3", "MOBILE", "LIVE"))
                if streams >= 4:
                    specs.append((4, "BN-MREC-4", "MOBILE", "RECORDED"))

            for cid_idx, code, stype, smode in specs:
                cam = Camera(
                    camera_code=code,
                    name=code,
                    source_type=stype,
                    source_mode=smode,
                    location_id=loc.id,
                    is_enabled=True,
                    status="online",
                )
                db.add(cam)
                db.flush()
                sid = f"b-{tag}-{cam.id}"
                sess_ids[cam.id] = sid
                db.add(
                    ProcessingSession(
                        id=sid,
                        camera_id=cam.id,
                        source_type=stype,
                        source_mode=smode,
                        status="running",
                        sample_fps=sample_fps,
                        max_frame_side=960,
                        playback_speed=1.0 if smode == "RECORDED" else None,
                        started_by=adm.id,
                        analysis_enabled=True,
                    )
                )
                # Mutate spec tuple with real cam.id cleanly
                specs[specs.index((cid_idx, code, stype, smode))] = (cam.id, code, stype, smode)
            db.commit()

        for cam_id, code, stype, smode in specs:
            sid = sess_ids[cam_id]
            scheduler.register_session(session_id=sid, camera_id=cam_id, camera_code=code, source_mode=smode)
            if stype == "MOBILE" and smode == "LIVE":
                mob_gw.register(cam_id)
                mob_gw.push_frame(cam_id, mob_bgr, 1)
                mobile_tasks.append(asyncio.create_task(_drive_mobile_publisher(mob_gw, cam_id, mob_bgr, stop_evt, fps=15.0)))
                await sm.start_session(
                    camera_id=cam_id,
                    camera_code=code,
                    source_type=stype,
                    source_mode=smode,
                    session_id=sid,
                    started_by=1,
                    started_at_utc=datetime.now(timezone.utc),
                    sample_fps=sample_fps,
                    max_frame_side=960,
                )
            elif stype == "CCTV" and smode == "LIVE":
                assert rtsp_url is not None
                await sm.start_session(
                    camera_id=cam_id,
                    camera_code=code,
                    source_type=stype,
                    source_mode=smode,
                    session_id=sid,
                    started_by=1,
                    started_at_utc=datetime.now(timezone.utc),
                    sample_fps=sample_fps,
                    max_frame_side=960,
                    protocol="RTSP",
                    url=rtsp_url,
                )
            else:
                await sm.start_session(
                    camera_id=cam_id,
                    camera_code=code,
                    source_type=stype,
                    source_mode=smode,
                    session_id=sid,
                    started_by=1,
                    started_at_utc=datetime.now(timezone.utc),
                    sample_fps=sample_fps,
                    max_frame_side=960,
                    playback_speed=1.0,
                    recording_time_unknown=True,
                    file_path=str(rec_clip),
                )

        t_session_start = time.monotonic()
        # Wait up to 8s for all live/recorded sources to emit at least 1 frame before steady-state CPU loop
        warm_deadline = time.monotonic() + 8.0
        while time.monotonic() < warm_deadline:
            all_ready = all(
                sm.get_camera_processing_summary(cid)["frames_sampled"] >= 1
                for cid, _, _, _ in specs
            )
            if all_ready:
                break
            await asyncio.sleep(0.25)

        parent_proc = psutil.Process()
        trackers: dict[int, psutil.Process] = {parent_proc.pid: parent_proc}
        parent_proc.cpu_percent(None)

        lag_samples: list[float] = []
        lag_task = asyncio.create_task(_measure_event_loop_lag(stop_evt, lag_samples))
        rss_samples_mb: list[float] = []
        cpu_samples_pct: list[float] = []

        deadline = time.monotonic() + duration_seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(1.0)
            active_procs: list[psutil.Process] = [parent_proc]
            for child in parent_proc.children(recursive=True):
                if child.pid in excluded_pids:
                    continue
                if child.pid not in trackers:
                    trackers[child.pid] = child
                    try:
                        child.cpu_percent(None)
                    except psutil.Error:
                        pass
                active_procs.append(trackers[child.pid])
            tot_rss = 0.0
            tot_cpu = 0.0
            for pr in active_procs:
                try:
                    tot_rss += pr.memory_info().rss / (1024 * 1024)
                    tot_cpu += pr.cpu_percent(None)
                except psutil.Error:
                    pass
            rss_samples_mb.append(tot_rss)
            cpu_samples_pct.append(tot_cpu)

        stop_evt.set()
        await lag_task
        if mobile_tasks:
            await asyncio.gather(*mobile_tasks, return_exceptions=True)

        await sm.stop_all(reason="benchmark_complete")
        elapsed = time.monotonic() - t_session_start

        # Snapshot exact finalized metrics after stopping ingestion & draining in-flight scheduler jobs
        per_source = []
        for cam_id, code, stype, smode in specs:
            an_stat = scheduler.finalize_session_summary(sess_ids[cam_id], cam_id) or scheduler.get_session_analysis_summary(sess_ids[cam_id])
            c_an = an_stat["counters"]
            cov = an_stat["coverage"]
            lats = an_stat["latencies"]
            ingest_counts = sm.get_session_ingestion_counts(sess_ids[cam_id]) or {}
            sampled_cnt = max(int(c_an["frames_sampled"]), int(ingest_counts.get("frames_sampled") or 0))
            analyzed_cnt = int(c_an["frames_analyzed"])
            drop_before_cnt = int(c_an.get("frames_dropped_before_analysis") or 0)
            skipped_cnt = int(c_an["frames_skipped_busy"])
            cov_val = float(cov["ratio"])
            assert analyzed_cnt + drop_before_cnt + skipped_cnt <= sampled_cnt, (
                f"Coverage invariant violated for {code}: "
                f"analyzed={analyzed_cnt} + drop_before={drop_before_cnt} + skipped={skipped_cnt} > sampled={sampled_cnt}"
            )
            assert 0.0 <= cov_val <= 1.0, f"Coverage out of bounds: {cov_val}"
            per_source.append(
                {
                    "camera_id": cam_id,
                    "code": code,
                    "type": f"{stype}/{smode}",
                    "target_fps": sample_fps,
                    "ingest_fps": round(sampled_cnt / max(0.5, elapsed), 2),
                    "analysis_fps": round(analyzed_cnt / max(0.5, elapsed), 2),
                    "frames_sampled": sampled_cnt,
                    "frames_analyzed": analyzed_cnt,
                    "coverage": cov_val,
                    "rolling_60s_coverage": float(cov.get("rolling_60s_ratio") or cov_val),
                    "drop_before": drop_before_cnt,
                    "skipped_busy": skipped_cnt,
                    "candidates": c_an["candidates_created"],
                    "tracks_created": int(c_an.get("tracks_created") or 0),
                    "tracks_with_events": int(c_an.get("tracks_with_events") or 0),
                    "eng_p50_ms": lats["engine_p50_ms"] or 0.0,
                    "eng_p95_ms": lats["engine_p95_ms"] or 0.0,
                    "e2e_p50_ms": lats["end_to_end_p50_ms"] or 0.0,
                    "e2e_p95_ms": lats["end_to_end_p95_ms"] or 0.0,
                }
            )

        await bus.stop()
        await scheduler.stop()
        face_client.close()
        await asyncio.sleep(0.25)

        leftover = [
            c.pid
            for c in parent_proc.children(recursive=True)
            if c.pid not in excluded_pids and c.is_running()
        ]
        sorted_lag = sorted(lag_samples)
        return {
            "streams": streams,
            "sample_fps": sample_fps,
            "face_workers": face_workers,
            "ort_intra_op_threads": ort_intra_op_threads,
            "ort_inter_op_threads": ort_inter_op_threads,
            "tracking_enabled": tracking_enabled,
            "duration_s": round(elapsed, 2),
            "device": engine_meta["device"],
            "providers": engine_meta["providers_in_use"],
            "cpu_avg_pct": round(sum(cpu_samples_pct) / max(1, len(cpu_samples_pct)), 1),
            "cpu_peak_pct": round(max(cpu_samples_pct) if cpu_samples_pct else 0.0, 1),
            "rss_avg_mb": round(sum(rss_samples_mb) / max(1, len(rss_samples_mb)), 1),
            "rss_peak_mb": round(max(rss_samples_mb) if rss_samples_mb else 0.0, 1),
            "loop_lag_p50_ms": round(_quantile(sorted_lag, 0.50), 2),
            "loop_lag_p95_ms": round(_quantile(sorted_lag, 0.95), 2),
            "per_source": per_source,
            "leftover_worker_pids": leftover,
        }
    finally:
        stop_evt.set()
        face_client.close()
        engine.dispose()
        if ff_pub_proc is not None:
            try:
                ff_pub_proc.terminate()
                ff_pub_proc.wait(timeout=4)
            except Exception:
                pass
        if mtx_proc is not None:
            try:
                mtx_proc.terminate()
                mtx_proc.wait(timeout=4)
            except Exception:
                pass


def _print_result(res: dict[str, Any]) -> None:
    print(
        f"\n=== Analysis Load: {res['streams']} source(s) @ {res['sample_fps']} fps x {res['duration_s']}s "
        f"(workers={res['face_workers']}, ort_intra={res['ort_intra_op_threads']}, ort_inter={res['ort_inter_op_threads']}, "
        f"tracker={'ON' if res.get('tracking_enabled', True) else 'OFF'}, device={res['device']}, providers={res['providers']}) ==="
    )
    print(
        f"CPU (parent+children): avg={res['cpu_avg_pct']}% peak={res['cpu_peak_pct']}% | "
        f"RSS RAM: avg={res['rss_avg_mb']} MB peak={res['rss_peak_mb']} MB | "
        f"Loop lag p50={res['loop_lag_p50_ms']}ms p95={res['loop_lag_p95_ms']}ms | "
        f"Leftover PIDs={res['leftover_worker_pids']}"
    )
    print(
        f"{'Source':<12} {'Type':<15} {'TgtFPS':>6} {'IngFPS':>6} {'AnlFPS':>6} {'Anl/Smp':>9} "
        f"{'Cov':>6} {'Cov60':>6} {'DropB':>6} {'SkipB':>6} {'Cand':>5} {'Trk':>4} {'TrkE':>4} {'Eng50':>6} {'Eng95':>6} {'E2E50':>7} {'E2E95':>7}"
    )
    for row in res["per_source"]:
        print(
            f"{row['code']:<12} {row['type']:<15} {row['target_fps']:>6.1f} {row['ingest_fps']:>6.2f} "
            f"{row['analysis_fps']:>6.2f} {row['frames_analyzed']:>4d}/{row['frames_sampled']:<4d} "
            f"{row['coverage']:>6.2f} {row['rolling_60s_coverage']:>6.2f} {row['drop_before']:>6d} {row['skipped_busy']:>6d} "
            f"{row['candidates']:>5d} {row.get('tracks_created', 0):>4d} {row.get('tracks_with_events', 0):>4d} "
            f"{row['eng_p50_ms']:>6.1f} {row['eng_p95_ms']:>6.1f} {row['e2e_p50_ms']:>7.1f} {row['e2e_p95_ms']:>7.1f}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 6/7 real face-analysis load benchmark")
    parser.add_argument("--scenarios", nargs="+", type=int, default=[1, 2, 4])
    parser.add_argument("--fps-list", nargs="+", type=float, default=[2.0, 4.0])
    parser.add_argument("--duration", type=float, default=60.0)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--ort-intra-threads", type=int, default=0)
    parser.add_argument("--ort-inter-threads", type=int, default=0)
    parser.add_argument("--no-tracker", action="store_true", help="Disable Phase 7 within-camera tracker")
    parser.add_argument("--gallery-size", type=int, default=25)
    parser.add_argument(
        "--cctv-only",
        action="store_true",
        help="Benchmark real CCTV/LIVE + CCTV/RECORDED sources only (no mobile source)",
    )
    args = parser.parse_args()

    ff_bin = find_executable("ffmpeg")
    if not ff_bin:
        print("ERROR: ffmpeg not found")
        return 1
    mtx_bin = _find_mediamtx()
    mode_label = "CCTV/RECORDED ONLY (no mobile source)" if args.cctv_only else "Mixed (CCTV/RTSP + Recorded + Mobile)"
    print(f"ffmpeg={ff_bin} mediamtx={mtx_bin or 'NOT FOUND (recorded + mobile only)'} sources={mode_label}")

    tmp_dir = Path(tempfile.mkdtemp(prefix="publivex_p6_load_"))
    try:
        for fps in args.fps_list:
            for count in args.scenarios:
                res = asyncio.run(
                    run_analysis_scenario(
                        streams=count,
                        duration_seconds=args.duration,
                        sample_fps=fps,
                        face_workers=args.workers,
                        gallery_count=args.gallery_size,
                        ff_bin=ff_bin,
                        mtx_bin=mtx_bin,
                        tmp_dir=tmp_dir,
                        cctv_only=args.cctv_only,
                        ort_intra_op_threads=args.ort_intra_threads,
                        ort_inter_op_threads=args.ort_inter_threads,
                        tracking_enabled=not args.no_tracker,
                    )
                )
                _print_result(res)
                if res["leftover_worker_pids"]:
                    print(f"ERROR: Leftover worker PIDs: {res['leftover_worker_pids']}")
                    return 2
        return 0
    finally:
        import shutil

        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
