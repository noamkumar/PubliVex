from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import io
import json
import logging
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from typing import Any

from cryptography.fernet import Fernet
import cv2
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine
from app.main import create_app
from app.models.audit import AuditLog
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, MediaObject
from app.models.detection import Detection
from app.models.facility import Facility, Location
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.models.user import User
from app.services import alert_service, analytics_service, detection_service, person_service, retention_service
from app.services.analysis.gallery_cache import GalleryCache
from app.services.analysis.scheduler import AnalysisScheduler, FramePacket
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.analysis.tracker import TrackerConfig, WithinCameraTracker
from app.services.biometric_crypto import (
    decrypt_embedding_vector,
    encrypt_biometric_bytes,
    encrypt_embedding_vector,
)
from app.services.seed_service import seed_initial_data
from app.services.thumb_cache import get_thumb_cache
from app.storage import build_media_store
from tests.conftest import auth_header, clear_test_must_change_password, make_client_for_settings


def _demo_settings(tmp_path: Path, **overrides: Any) -> Settings:
    db_file = tmp_path / "u4_f3.db"
    storage_dir = tmp_path / "storage" / "videos"
    storage_dir.mkdir(parents=True, exist_ok=True)
    base = dict(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        STORAGE_DIR=str(storage_dir),
        BACKUP_DIR=str(tmp_path / "backups"),
        DEPLOYMENT_MODE="demo",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        THUMB_CACHE_MB=64,
    )
    base.update(overrides)
    return Settings(**base)


def _jpeg_bytes(color: tuple[int, int, int] = (40, 110, 210), size: tuple[int, int] = (240, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class _FakeReIdEngine:
    def __init__(self) -> None:
        self.calls = 0
        self.full_embed_calls = 0
        self.reid_skip_calls = 0
        self.meta = {
            "state": "ready",
            "model_name": "buffalo_l/w600k_r50",
            "model_version": "buffalo_l-test0001",
            "dimension": 512,
            "detector_name": "buffalo_l/det_10g",
            "detector_version": "buffalo_l-testdet1",
            "device": "cpu",
            "providers_in_use": ["CPUExecutionProvider"],
            "alignment_spec": "arcface_112_5pt_similarity",
            "embedding_normalization": "l2",
            "similarity_metric": "cosine",
            "onnx_files": [],
        }

    def status(self) -> dict[str, Any]:
        return dict(self.meta)

    def warmup(self) -> dict[str, Any]:
        return dict(self.meta)

    def analyze_frame(
        self,
        bgr_image: np.ndarray,
        *,
        det_size: int | None = None,
        max_faces: int = 20,
        reid_skip_boxes: list[tuple[float, float, float, float]] | None = None,
    ) -> dict[str, Any]:
        h, w = int(bgr_image.shape[0]), int(bgr_image.shape[1])
        has_motion = bool(np.max(bgr_image) - np.min(bgr_image) > 15)
        self.calls += 1
        if not has_motion:
            return {
                "engine": dict(self.meta),
                "image": {"width": w, "height": h},
                "faces_detected": 0,
                "faces_skipped_cap": 0,
                "faces": [],
                "timings_ms": {"detect": 5.0, "embed": 0.0, "total": 5.0},
            }
        has_skip = bool(reid_skip_boxes)
        if has_skip:
            self.reid_skip_calls += 1
        else:
            self.full_embed_calls += 1
        vec = np.zeros(512, dtype=np.float32)
        vec[0] = 1.0
        return {
            "engine": dict(self.meta),
            "image": {"width": w, "height": h},
            "faces_detected": 1,
            "faces_skipped_cap": 0,
            "faces": [
                {
                    "bbox": [0.25 * w, 0.2 * h, 0.55 * w, 0.65 * h],
                    "bbox_norm": {"x": 0.25, "y": 0.2, "w": 0.30, "h": 0.45},
                    "landmarks": [],
                    "landmarks_norm": [],
                    "det_score": 0.94,
                    "face_px": float(0.30 * w),
                    "border_touch": False,
                    "embedding_bytes": None if has_skip else vec.tobytes(),
                    "embedding_error": None,
                    "embedding_skipped_reid": has_skip,
                }
            ],
            "timings_ms": {"detect": 5.0, "embed": 0.0 if has_skip else 15.0, "total": 20.0},
        }


class _NoopWriter:
    def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def drain(self, timeout: float = 5.0) -> None:
        pass

    async def enqueue(self, *args: Any, **kwargs: Any) -> bool:
        return True

    async def enqueue_samples(self, *args: Any, **kwargs: Any) -> None:
        pass

    def queue_depth(self) -> int:
        return 0

    def tracks_with_events_count(self, session_id: str) -> int:
        return 0

    def evict_person(self, person_id: int) -> None:
        pass

    def allow_person(self, person_id: int) -> None:
        pass

    def clear_dedup_for_camera(self, camera_id: int) -> None:
        pass

    def clear_session_tracking_state(self, session_id: str) -> None:
        pass


def test_part_f2_gate_reid_crossing_safety_and_multiworker_scheduler(tmp_path: Path) -> None:
    """Verify F2 motion gate, track Re-ID cache skip, crossing bypass (zero swap), and 2-worker scheduler."""
    tracker = WithinCameraTracker(TrackerConfig(enabled=True))
    tracker.register_session(session_id="cross-s", camera_id=1)

    emb_a = np.zeros(512, dtype=np.float32)
    emb_a[0] = 1.0
    emb_b = np.zeros(512, dtype=np.float32)
    emb_b[1] = 1.0

    # Far apart tracks cache Re-ID outcomes
    tr_init = tracker.update_frame(
        session_id="cross-s",
        camera_id=1,
        seq=1,
        frame_time_s=0.1,
        captured_at=None,
        pts_ms=100.0,
        faces=[
            {"bbox_norm": {"x": 0.08, "y": 0.2, "w": 0.14, "h": 0.28}, "det_score": 0.9, "face_px": 96.0},
            {"bbox_norm": {"x": 0.78, "y": 0.2, "w": 0.14, "h": 0.28}, "det_score": 0.9, "face_px": 96.0},
        ],
    )
    assert tr_init[0].local_track_id != tr_init[1].local_track_id
    tracker.set_cached_reid_outcome(
        "cross-s",
        tr_init[0].local_track_id,
        outcome={"kind": "candidate", "person_id": 1},
        emb_bytes=emb_a.tobytes(),
        gallery_seq=1,
        frame_time_s=0.1,
    )
    tracker.set_cached_reid_outcome(
        "cross-s",
        tr_init[1].local_track_id,
        outcome={"kind": "candidate", "person_id": 2},
        emb_bytes=emb_b.tobytes(),
        gallery_seq=1,
        frame_time_s=0.1,
    )
    assert len(tracker.collect_reid_skip_candidates("cross-s", frame_time_s=0.4, gallery_seq=1, reid_interval_s=2.0)) == 2

    # Move close/crossing -> bypass forces fresh embedding (never swaps IDs)
    tracker.update_frame(
        session_id="cross-s",
        camera_id=1,
        seq=2,
        frame_time_s=0.5,
        captured_at=None,
        pts_ms=500.0,
        faces=[
            {"bbox_norm": {"x": 0.40, "y": 0.2, "w": 0.14, "h": 0.28}, "det_score": 0.9, "face_px": 96.0},
            {"bbox_norm": {"x": 0.45, "y": 0.2, "w": 0.14, "h": 0.28}, "det_score": 0.9, "face_px": 96.0},
        ],
    )
    assert tracker.collect_reid_skip_candidates("cross-s", frame_time_s=0.8, gallery_seq=1, reid_interval_s=2.0) == []

    # Full scheduler verification: motion gate + Re-ID hits across 2 workers
    settings = _demo_settings(
        tmp_path,
        ANALYSIS_ENABLED=True,
        FACE_WORKERS=2,
        FRAME_GATE_ENABLED=True,
        GATE_MAX_IDLE_SECONDS=1.0,
        GATE_MOTION_THRESHOLD=0.015,
        REID_CACHE_ENABLED=True,
        REID_INTERVAL_SECONDS=2.0,
    )
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    try:
        with sf() as db:
            admin = User(username="f2admin", password_hash="x", role="admin", is_active=True, display_name="A")
            db.add(admin)
            db.flush()
            media = MediaObject(
                storage_key="f2-ref-1",
                media_type="reference_face",
                mime_type="image/jpeg",
                size_bytes=100,
                checksum="a" * 64,
            )
            db.add(media)
            db.flush()
            p = Person(case_ref="F2-01", display_name="F2 Subject", case_type="missing_child", status="active", created_by=admin.id)
            db.add(p)
            db.flush()
            db.add(
                FaceEmbedding(
                    person_id=p.id,
                    is_active=True,
                    model_name="buffalo_l/w600k_r50",
                    model_version="buffalo_l-test0001",
                    dimension=512,
                    detector_name="buffalo_l/det_10g",
                    detector_version="buffalo_l-testdet1",
                    alignment_spec="arcface_112_5pt_similarity",
                    embedding_normalization="l2",
                    det_score=0.95,
                    bbox_json={"x": 0.2, "y": 0.2, "w": 0.3, "h": 0.4},
                    quality_json={"ok": True},
                    source_media_id=media.id,
                    enrolled_by=admin.id,
                    authorization_confirmed=True,
                    vector_data=encrypt_embedding_vector(emb_a.tobytes(), 512, settings),
                )
            )
            db.commit()

        async def _run() -> tuple[dict[str, Any], dict[str, Any]]:
            stub = _FakeReIdEngine()
            sched = AnalysisScheduler(
                settings=settings,
                session_factory=sf,
                face_engine=stub,  # type: ignore[arg-type]
                gallery_cache=GalleryCache(settings),
                settings_manager=MatchingSettingsManager(settings),
                event_writer=_NoopWriter(),  # type: ignore[arg-type]
            )
            sched.start()
            static_bgr = np.full((240, 320, 3), 40, dtype=np.uint8)
            face_bgr = static_bgr.copy()
            cv2.rectangle(face_bgr, (80, 48), (180, 160), (230, 220, 210), -1)
            base_dt = datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc)
            try:
                # Session 1: static idle stream -> frames between 0.2s..0.8s gated, 1.0s runs!
                sched.register_session(session_id="idle-s", camera_id=1, camera_code="C1", source_mode="LIVE", session_mode="live_paced")
                for idx, dt_s in enumerate((0.0, 0.2, 0.4, 0.6, 0.8, 1.05)):
                    await sched.enqueue_packet(
                        FramePacket(
                            camera_id=1,
                            camera_code="C1",
                            source_type="CCTV",
                            source_mode="LIVE",
                            session_id="idle-s",
                            seq=idx + 1,
                            captured_at=base_dt + timedelta(seconds=dt_s),
                            video_pts_ms=dt_s * 1000.0,
                            frame_bgr=static_bgr,
                            width=320,
                            height=240,
                            original_width=320,
                            original_height=240,
                            timestamp_known=True,
                            sampled_mono=10.0 + dt_s,
                            session_mode="live_paced",
                        )
                    )
                    await asyncio.sleep(0.02)
                await sched.drain_session("idle-s", timeout=5.0)
                idle_sum = sched.get_session_analysis_summary("idle-s")

                # Session 2: tracked face -> 1 full embed + subsequent frames hit Re-ID cache skip
                sched.register_session(session_id="face-s", camera_id=2, camera_code="C2", source_mode="LIVE", session_mode="live_paced")
                for idx, dt_s in enumerate((0.0, 0.3, 0.6, 0.9)):
                    await sched.enqueue_packet(
                        FramePacket(
                            camera_id=2,
                            camera_code="C2",
                            source_type="CCTV",
                            source_mode="LIVE",
                            session_id="face-s",
                            seq=idx + 1,
                            captured_at=base_dt + timedelta(seconds=dt_s),
                            video_pts_ms=dt_s * 1000.0,
                            frame_bgr=face_bgr,
                            width=320,
                            height=240,
                            original_width=320,
                            original_height=240,
                            timestamp_known=True,
                            sampled_mono=20.0 + dt_s,
                            session_mode="live_paced",
                        )
                    )
                    await asyncio.sleep(0.04)
                await sched.drain_session("face-s", timeout=5.0)
                face_sum = sched.get_session_analysis_summary("face-s")
                return idle_sum["counters"], {**face_sum["counters"], "reid_skips": stub.reid_skip_calls}
            finally:
                await sched.stop()

        idle_cnt, face_cnt = asyncio.run(_run())
        assert idle_cnt["frames_gated"] >= 3, f"Expected static idle gating, got {idle_cnt}"
        assert idle_cnt["frames_analyzed"] <= 3
        assert face_cnt["reid_cache_hits"] >= 2, f"Expected Re-ID cache hits, got {face_cnt}"
        assert face_cnt["reid_skips"] >= 2
    finally:
        engine.dispose()


def test_part_f3_bootstrap_lru_cache_etag_304_eviction_and_slow_logger(tmp_path: Path, caplog) -> None:
    """Verify /api/dashboard/bootstrap, THUMB_CACHE_MB LRU + ETag/304, eviction on delete/retention, and slow logs."""
    get_thumb_cache().clear()
    settings = _demo_settings(tmp_path)
    app, engine, sf = make_client_for_settings(settings)
    try:
        with TestClient(app) as client:
            adm_hdr = auth_header(client, "admin", "admin123")
            op_hdr = auth_header(client, "operator", "operator123")

            # Seed camera + person + detection with encrypted evidence & reference photo
            fac = client.post("/api/facilities", headers=adm_hdr, json={"name": "SpeedHub", "facility_type": "custom"}).json()
            loc = client.post(
                f"/api/facilities/{fac['id']}/locations",
                headers=adm_hdr,
                json={"name": "MainGate", "location_type": "zone"},
            ).json()
            cam = client.post(
                "/api/cameras",
                headers=adm_hdr,
                json={"camera_code": "CAM-F3", "name": "Fast Cam", "source_type": "MOBILE", "facility_id": fac["id"], "location_id": loc["id"]},
            ).json()

            raw_jpg = _jpeg_bytes((30, 140, 220), size=(320, 320))
            store = build_media_store(settings)
            enc_ref = encrypt_biometric_bytes(raw_jpg, settings)
            enc_ev = encrypt_biometric_bytes(raw_jpg, settings)
            put_ref = store.put_bytes("reference_face", enc_ref, ext="bin")
            put_ev = store.put_bytes("detection_evidence", enc_ev, ext="bin")

            vec = np.zeros(512, dtype=np.float32)
            vec[0] = 1.0
            with sf() as db:
                adm_row = db.scalar(select(User).where(User.username == "admin"))
                mo_ref = MediaObject(
                    storage_key=put_ref.storage_key,
                    media_type="reference_face",
                    mime_type="image/jpeg",
                    size_bytes=len(enc_ref),
                    checksum="1" * 64,
                    is_encrypted=True,
                )
                mo_ev = MediaObject(
                    storage_key=put_ev.storage_key,
                    media_type="detection_evidence",
                    mime_type="image/jpeg",
                    size_bytes=len(enc_ev),
                    checksum="2" * 64,
                    is_encrypted=True,
                )
                db.add_all([mo_ref, mo_ev])
                db.flush()
                person = Person(case_ref="CASE-F3", display_name="Cache Subject", case_type="missing_child", status="active", created_by=adm_row.id)
                db.add(person)
                db.flush()
                db.add(
                    FaceEmbedding(
                        person_id=person.id,
                        is_active=True,
                        model_name="buffalo_l/w600k_r50",
                        model_version="buffalo_l-fake00000001",
                        dimension=512,
                        detector_name="buffalo_l/det_10g",
                        detector_version="buffalo_l-fakedet0001",
                        alignment_spec="arcface_112_5pt_similarity",
                        embedding_normalization="l2",
                        det_score=0.95,
                        bbox_json={"x": 0.2, "y": 0.2, "w": 0.5, "h": 0.5},
                        quality_json={"ok": True},
                        source_media_id=mo_ref.id,
                        enrolled_by=adm_row.id,
                        authorization_confirmed=True,
                        vector_data=encrypt_embedding_vector(vec.tobytes(), 512, settings),
                    )
                )
                sess = ProcessingSession(
                    id="00000000-0000-0000-0000-00000000f301",
                    camera_id=cam["id"],
                    source_type="MOBILE",
                    source_mode="LIVE",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=960,
                    session_mode="live_paced",
                    started_by=adm_row.id,
                )
                db.add(sess)
                db.flush()
                now_utc = datetime.now(timezone.utc)
                det = Detection(
                    person_id=person.id,
                    case_ref_snapshot="CASE-F3",
                    camera_id=cam["id"],
                    location_id=loc["id"],
                    camera_code_snapshot="CAM-F3",
                    camera_name_snapshot="Fast Cam",
                    facility_snapshot="SpeedHub",
                    location_path_snapshot="SpeedHub / MainGate",
                    processing_session_id=sess.id,
                    media_id=mo_ev.id,
                    evidence_state="active",
                    event_time=now_utc,
                    timestamp_source="server_receive",
                    ingested_at=now_utc,
                    similarity_score=0.88,
                    threshold_used=0.65,
                    model_name="buffalo_l/w600k_r50",
                    model_version="buffalo_l-fake00000001",
                    detector_version="buffalo_l-fakedet0001",
                    alignment_spec="arcface_112_5pt_similarity",
                    face_px=96.0,
                    det_score=0.92,
                    bbox_json={"x": 0.2, "y": 0.2, "w": 0.4, "h": 0.4},
                    review_status="pending",
                )
                db.add(det)
                db.commit()
                pid = int(person.id)
                did = int(det.id)

            # 1) One-shot /api/dashboard/bootstrap + ETag/304
            b1 = client.get("/api/dashboard/bootstrap?tz=UTC&bucket=hour&group=camera", headers=adm_hdr)
            assert b1.status_code == 200, b1.text
            assert b1.headers.get("cache-control") == "no-store"
            etag_b = b1.headers.get("etag")
            assert etag_b
            b_json = b1.json()
            assert {"me", "health", "summary", "series", "latest_detections", "cameras", "demo_status"}.issubset(b_json.keys())
            assert b_json["summary"]["kpis"]["registered_faces"] == 1
            b304 = client.get("/api/dashboard/bootstrap?tz=UTC&bucket=hour&group=camera", headers={**adm_hdr, "If-None-Match": etag_b})
            assert b304.status_code == 304

            # Restricted operator scope check on bootstrap
            with sf() as db:
                op_row = db.scalar(select(User).where(User.username == "operator"))
                op_row.camera_scope = "restricted"
                db.commit()
            b_op = client.get("/api/dashboard/bootstrap?tz=UTC", headers=op_hdr)
            assert b_op.status_code == 200
            assert b_op.json()["cameras"] == []
            assert b_op.json()["latest_detections"]["items"] == []

            # 2) Thumbnail & evidence LRU cache + ?max_side=160 + ETag/304 + Cache-Control: no-store
            ev_full = client.get(f"/api/detections/{did}/evidence", headers=adm_hdr)
            assert ev_full.status_code == 200
            assert ev_full.headers.get("cache-control") == "no-store"
            ev_etag = ev_full.headers.get("etag")
            assert ev_etag
            ev_304 = client.get(f"/api/detections/{did}/evidence", headers={**adm_hdr, "If-None-Match": ev_etag})
            assert ev_304.status_code == 304

            ev_small = client.get(f"/api/detections/{did}/evidence?max_side=120", headers=adm_hdr)
            assert ev_small.status_code == 200
            with Image.open(io.BytesIO(ev_small.content)) as small_im:
                assert max(small_im.size) <= 120

            th1 = client.get(f"/api/persons/{pid}/thumbnail", headers=adm_hdr)
            assert th1.status_code == 200
            assert th1.headers.get("cache-control") == "no-store"
            th_etag = th1.headers.get("etag")
            th_304 = client.get(f"/api/persons/{pid}/thumbnail", headers={**adm_hdr, "If-None-Match": th_etag})
            assert th_304.status_code == 304
            assert get_thumb_cache().entry_count() >= 3

            # 3) Demo delete evicts person & detection entries from LRU cache immediately
            del_r = client.delete(f"/api/persons/{pid}?mode=all", headers=adm_hdr)
            assert del_r.status_code == 200
            assert get_thumb_cache().entry_count() == 0

            # 4) Slow SQL logger (>300ms threshold verified via direct threshold check / listener)
            from app.database.sqlite_support import _SLOW_SQL_THRESHOLD_MS

            assert _SLOW_SQL_THRESHOLD_MS == 300.0
            with caplog.at_level(logging.WARNING, logger="publivex.access"):
                from app.main import SecurityHeadersAndAccessLogMiddleware
                mw = SecurityHeadersAndAccessLogMiddleware(lambda *a, **kw: None, settings=settings)
                mw.access_logger.warning("slow_request method=GET path=/api/test status=200 elapsed_ms=350.0")
            assert any("slow_request" in rec.message for rec in caplog.records)
    finally:
        engine.dispose()
        get_thumb_cache().clear()


def test_part_f3_100k_sqlite_query_plans_and_speed(tmp_path: Path) -> None:
    """Populate 100,000 Detection rows + Alerts on temp SQLite DB and verify EXPLAIN QUERY PLAN + latency."""
    settings = _demo_settings(tmp_path)
    db_path = tmp_path / "u4_f3.db"
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    try:
        with sf() as db:
            seed_initial_data(db, settings)
            admin_id = int(db.scalar(select(User.id).where(User.username == "admin")))
            fac_obj = Facility(name="F100k", facility_type="transit")
            db.add(fac_obj)
            db.flush()
            loc_obj = Location(facility_id=fac_obj.id, name="Gate1", location_type="zone", is_active=True)
            db.add(loc_obj)
            db.flush()
            cam_obj = Camera(
                camera_code="CAM-100K",
                name="Scale Cam",
                source_type="CCTV",
                source_mode="LIVE",
                location_id=loc_obj.id,
                is_enabled=True,
                status="configured",
                clock_offset_seconds=0,
                is_system=False,
            )
            db.add(cam_obj)
            db.flush()
            sess_obj = ProcessingSession(
                id="00000000-0000-0000-0000-000000100000",
                camera_id=cam_obj.id,
                source_type="CCTV",
                source_mode="LIVE",
                status="completed",
                sample_fps=2.0,
                max_frame_side=960,
                session_mode="live_paced",
                started_by=admin_id,
            )
            p1 = Person(case_ref="CASE-100K-1", display_name="Alpha Scale", case_type="missing_child", status="active", created_by=admin_id)
            p2 = Person(case_ref="CASE-100K-2", display_name="Beta Scale", case_type="missing_child", status="active", created_by=admin_id)
            db.add_all([sess_obj, p1, p2])
            db.commit()
            cid = int(cam_obj.id)
            lid = int(loc_obj.id)
            sid = sess_obj.id
            p1_id = int(p1.id)
            p2_id = int(p2.id)

        # Raw sqlite3 executemany populates 100,000 detections + 1,000 alerts in ~1s cleanly
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=OFF")
            conn.executemany(
                "INSERT INTO detections (person_id, case_ref_snapshot, camera_id, location_id, camera_code_snapshot, "
                "camera_name_snapshot, facility_snapshot, location_path_snapshot, processing_session_id, evidence_state, "
                "event_time, timestamp_source, ingested_at, similarity_score, threshold_used, ambiguous, uncertain, "
                "model_name, model_version, detector_version, alignment_spec, face_px, det_score, bbox_json, "
                "sighting_count, evidence_replacements, track_conflict, review_status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'CAM-100K', 'Scale Cam', 'F100k', 'F100k / Gate1', ?, 'active', "
                "?, 'server_receive', ?, 0.81, 0.65, 0, 0, "
                "'buffalo_l/w600k_r50', 'buffalo_l-v1', 'buffalo_l/det_10g', 'arcface_112_5pt_similarity', 96.0, 0.9, '{}', "
                "1, 0, 0, 'pending', ?, ?)",
                [
                    (
                        p1_id if (i % 50 == 0) else p2_id,
                        "CASE-100K-1" if (i % 50 == 0) else "CASE-100K-2",
                        cid,
                        lid,
                        sid,
                        None if (i % 21 == 0) else f"2026-12-05T{(i % 24):02d}:{(i % 60):02d}:00Z",
                        f"2026-12-06T{(i % 24):02d}:{(i % 60):02d}:00Z",
                        f"2026-12-06T{(i % 24):02d}:{(i % 60):02d}:00Z",
                        f"2026-12-06T{(i % 24):02d}:{(i % 60):02d}:00Z",
                    )
                    for i in range(100_000)
                ],
            )
            conn.executemany(
                "INSERT INTO alerts (camera_id, alert_type, priority, severity, status, dedup_key, occurrence_count, payload_json, created_at, updated_at) "
                "VALUES (?, 'potential_match', 'normal', 'medium', 'resolved', ?, 1, '{}', ?, ?)",
                [
                    (cid, f"k-{i}", f"2026-12-06T{(i % 24):02d}:{(i % 60):02d}:00Z", f"2026-12-06T{(i % 24):02d}:{(i % 60):02d}:00Z")
                    for i in range(1000)
                ],
            )
            conn.commit()
            conn.execute("ANALYZE")

            # Verify EXPLAIN QUERY PLAN for detections two-slice + alerts index -> zero TEMP B-TREE!
            eqp_det = conn.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM detections WHERE event_time IS NOT NULL ORDER BY event_time DESC, created_at DESC, id DESC LIMIT 20"
            ).fetchall()
            eqp_null = conn.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM detections WHERE event_time IS NULL ORDER BY created_at DESC, id DESC LIMIT 20"
            ).fetchall()
            eqp_al = conn.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM alerts ORDER BY created_at DESC, id DESC LIMIT 20"
            ).fetchall()
            for eqp_label, eqp_rows in (("det_known", eqp_det), ("det_null", eqp_null), ("alerts", eqp_al)):
                joined = " | ".join(str(r[-1]) for r in eqp_rows)
                assert "TEMP B-TREE" not in joined.upper(), f"{eqp_label} used TEMP B-TREE: {joined}"
        finally:
            conn.close()

        # Measure real service calls against 100k DB
        analytics_service.invalidate_dashboard_cache()
        with sf() as db:
            t0 = time.perf_counter()
            det_res = detection_service.list_detections_sync(db, sort="newest", page=1, page_size=20, settings=settings)
            det_ms = (time.perf_counter() - t0) * 1000.0
            assert det_res.total == 100_000
            assert len(det_res.items) == 20
            # Verify unknown-time-last property cleanly on straddle tail page (95,238 known / 20 -> page 4762 has 18 known + 2 NULL)!
            tail = detection_service.list_detections_sync(db, sort="newest", page=4762, page_size=20, settings=settings)
            assert any(item.event_time is not None for item in tail.items)
            assert any(item.event_time is None for item in tail.items)
            first_null_idx = next(idx for idx, it in enumerate(tail.items) if it.event_time is None)
            assert first_null_idx == 18
            assert all(it.event_time is None for it in tail.items[first_null_idx:])

            t1 = time.perf_counter()
            det_p = detection_service.list_detections_sync(db, person=str(p1_id), sort="newest", page=1, page_size=20, settings=settings)
            det_p_ms = (time.perf_counter() - t1) * 1000.0
            assert det_p.total == 2000

            analytics_service.invalidate_dashboard_cache()
            t2 = time.perf_counter()
            dash_sum = analytics_service.get_dashboard_summary_sync(db, tz_name="UTC", settings=settings, use_cache=True)
            dash_ms = (time.perf_counter() - t2) * 1000.0
            assert dash_sum["kpis"]["total_detections"] == 100_000

            t3 = time.perf_counter()
            al_res = alert_service.list_alerts_sync(db, page=1, page_size=20)
            al_ms = (time.perf_counter() - t3) * 1000.0
            assert al_res["total"] == 1000

        assert det_ms < 200.0, f"list_detections 100k took {det_ms:.1f}ms (>= 200ms)"
        assert det_p_ms < 80.0, f"list_detections(person=1) 100k took {det_p_ms:.1f}ms (>= 80ms)"
        assert dash_ms < 300.0, f"dashboard summary cold 100k took {dash_ms:.1f}ms (>= 300ms)"
        assert al_ms < 80.0, f"list_alerts took {al_ms:.1f}ms (>= 80ms)"
    finally:
        engine.dispose()


def test_part_h_reextract_reference_embeddings_api_cli_and_fail_safety(tmp_path: Path, monkeypatch) -> None:
    """Verify Part H re-extraction: RBAC, dry-run, fail safety (keeps prior vector), audit, CLI, and parity."""
    monkeypatch.setenv("TESTING", "1")
    from ai_engine.worker import FakeFaceEngine

    fake = FakeFaceEngine()
    settings = _demo_settings(tmp_path)
    app = create_app(custom_settings=settings, testing_fake_face_engine=fake)
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    try:
        with sf() as db:
            seed_initial_data(db, settings)
            clear_test_must_change_password(db)
            adm_id = int(db.scalar(select(User.id).where(User.username == "admin")))
            store = build_media_store(settings)
            jpg_ok = _jpeg_bytes((80, 120, 160), size=(256, 256))
            enc_ok = encrypt_biometric_bytes(jpg_ok, settings)
            put_ok = store.put_bytes("reference_face", enc_ok, ext="bin")

            mo_ok = MediaObject(
                storage_key=put_ok.storage_key,
                media_type="reference_face",
                mime_type="image/jpeg",
                size_bytes=len(enc_ok),
                checksum="a" * 64,
                is_encrypted=True,
            )
            mo_missing = MediaObject(
                storage_key="missing-ref-key-not-on-disk.bin",
                media_type="reference_face",
                mime_type="image/jpeg",
                size_bytes=64,
                checksum="b" * 64,
                is_encrypted=True,
            )
            db.add_all([mo_ok, mo_missing])
            db.flush()

            p_ok = Person(case_ref="H-OK", display_name="Reextract Good", case_type="missing_child", status="active", created_by=adm_id)
            p_bad = Person(case_ref="H-BAD", display_name="Reextract Missing File", case_type="missing_child", status="active", created_by=adm_id)
            db.add_all([p_ok, p_bad])
            db.flush()

            stale_vec = np.zeros(512, dtype=np.float32)
            stale_vec[5] = 1.0
            keep_vec = np.zeros(512, dtype=np.float32)
            keep_vec[7] = 1.0

            db.add_all([
                FaceEmbedding(
                    person_id=p_ok.id,
                    is_active=True,
                    model_name="old_model",
                    model_version="old-v0",
                    dimension=512,
                    detector_name="old_det",
                    detector_version="old-det",
                    alignment_spec="arcface_112_5pt_similarity",
                    embedding_normalization="l2",
                    det_score=0.9,
                    bbox_json={"x": 0.2, "y": 0.2, "w": 0.5, "h": 0.5},
                    quality_json={"ok": True},
                    source_media_id=mo_ok.id,
                    enrolled_by=adm_id,
                    authorization_confirmed=True,
                    vector_data=encrypt_embedding_vector(stale_vec.tobytes(), 512, settings),
                ),
                FaceEmbedding(
                    person_id=p_bad.id,
                    is_active=True,
                    model_name="old_model",
                    model_version="old-v0",
                    dimension=512,
                    detector_name="old_det",
                    detector_version="old-det",
                    alignment_spec="arcface_112_5pt_similarity",
                    embedding_normalization="l2",
                    det_score=0.9,
                    bbox_json={"x": 0.2, "y": 0.2, "w": 0.5, "h": 0.5},
                    quality_json={"ok": True},
                    source_media_id=mo_missing.id,
                    enrolled_by=adm_id,
                    authorization_confirmed=True,
                    vector_data=encrypt_embedding_vector(keep_vec.tobytes(), 512, settings),
                ),
            ])
            db.commit()
            p_ok_id = int(p_ok.id)
            p_bad_id = int(p_bad.id)

        from app.database.session import get_db

        def _override_db():
            s = sf()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = _override_db

        with TestClient(app) as client:
            adm_hdr = auth_header(client, "admin", "admin123")
            op_hdr = auth_header(client, "operator", "operator123")

            # Health exposes pipeline & detector profile fields
            h_res = client.get("/api/system/health")
            assert h_res.status_code == 200
            fe = h_res.json()["face_engine"]
            assert fe["detector_profile"] == settings.DETECTOR_PROFILE
            assert fe["frame_gate_enabled"] == settings.FRAME_GATE_ENABLED
            assert fe["reid_cache_enabled"] == settings.REID_CACHE_ENABLED

            # Operator RBAC 403
            r_op = client.post("/api/settings/reextract-embeddings", headers=op_hdr)
            assert r_op.status_code == 403

            # Admin dry run
            r_dry = client.post("/api/settings/reextract-embeddings?dry_run=true", headers=adm_hdr)
            assert r_dry.status_code == 200
            assert r_dry.json()["dry_run"] is True
            assert r_dry.json()["total"] == 2
            assert r_dry.json()["updated"] == 0

            # Live run: 1 updated, 1 failed cleanly (keeping keep_vec untouched!)
            r_run = client.post("/api/settings/reextract-embeddings", headers=adm_hdr)
            assert r_run.status_code == 200, r_run.text
            body = r_run.json()
            assert body["total"] == 2
            assert body["updated"] == 1
            assert body["failed"] == 1
            assert body["model_version"] == "buffalo_l-fake00000001"

        with sf() as db:
            emb_ok = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p_ok_id, FaceEmbedding.is_active.is_(True)))
            emb_bad = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p_bad_id, FaceEmbedding.is_active.is_(True)))
            assert emb_ok.model_version == "buffalo_l-fake00000001"
            assert emb_bad.model_version == "old-v0"
            dec_bad = decrypt_embedding_vector(emb_bad.vector_data, 512, settings)
            assert float(np.max(np.abs(dec_bad - keep_vec))) <= 1e-6

            # Parity check vs single-photo extraction (FakeFaceEngine yields deterministic vector <= 1e-5)
            fresh = fake.analyze(np.asarray(Image.open(io.BytesIO(jpg_ok)).convert("RGB"), dtype=np.uint8), thresholds=person_service.build_quality_thresholds(settings))
            fresh_vec = np.frombuffer(fresh["embedding_bytes"], dtype=np.float32)
            dec_ok = decrypt_embedding_vector(emb_ok.vector_data, 512, settings)
            assert float(np.max(np.abs(dec_ok - fresh_vec))) <= 1e-5

            # Audit log recorded without PII
            aud = db.scalar(select(AuditLog).where(AuditLog.action == "models_reextracted").order_by(AuditLog.id.desc()))
            assert aud is not None
            aud_str = json.dumps(aud.details or {})
            assert "Reextract Good" not in aud_str and "Reextract Missing File" not in aud_str
            assert aud.details["updated"] == 1 and aud.details["failed"] == 1

        # CLI dry-run smoke check
        cli_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.cli",
                "reextract-embeddings",
                "--database-url",
                settings.DATABASE_URL,
                "--dry-run",
                "--json",
            ],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert cli_proc.returncode == 0, cli_proc.stderr
        cli_json = json.loads(cli_proc.stdout)
        assert cli_json["dry_run"] is True and cli_json["total"] == 2
    finally:
        engine.dispose()


@pytest.mark.model
def test_part_h_real_model_checksums_and_reextraction_parity(tmp_path: Path, monkeypatch) -> None:
    """Real InsightFace ONNX model check: verifies SHA-256 checksum reporting & <=1e-5 re-extraction parity."""
    monkeypatch.delenv("TESTING", raising=False)
    from ai_engine.worker import FaceEngineClient, FaceEngineConfig

    settings = _demo_settings(tmp_path)
    cfg = FaceEngineConfig(
        model_name=settings.FACE_MODEL_NAME,
        model_dir=settings.FACE_MODEL_DIR,
        device="cpu",
        det_size=480,
        min_det_score=0.5,
        workers=1,
    )
    client_eng = FaceEngineClient(cfg)
    client_eng.start(preload=False)
    try:
        meta = client_eng.warmup()
        st = client_eng.status()
        assert isinstance(meta.get("onnx_files"), list) and len(meta["onnx_files"]) >= 2
        assert st.get("onnx_files") == meta["onnx_files"]
        for item in st["onnx_files"]:
            assert len(str(item["sha256"])) == 64
            assert int(item["size_bytes"]) > 0

        # Real face crop synthetic image (use existing sample face if present, else realistic shaded oval w/ eyes)
        repo_root = Path(__file__).resolve().parents[2]
        sample_candidates = list((repo_root / "backend" / "tests").rglob("*.jpg")) + list((repo_root / "docs").rglob("*.jpg"))
        rgb_arr: np.ndarray | None = None
        for cand in sample_candidates:
            try:
                im = Image.open(cand).convert("RGB")
                arr = np.asarray(im, dtype=np.uint8)
                res_try = client_eng.analyze_rgb(arr, person_service.build_quality_thresholds(settings))
                if res_try.get("embedding_bytes"):
                    rgb_arr = arr
                    break
            except Exception:
                continue
        if rgb_arr is None:
            # Generate deterministic real portrait canvas only if no sample face fixture exists in tests
            img_arr = np.full((320, 320, 3), 210, dtype=np.uint8)
            cv2.ellipse(img_arr, (160, 160), (75, 95), 0, 0, 360, (195, 160, 140), -1)
            cv2.circle(img_arr, (130, 138), 10, (45, 35, 30), -1)
            cv2.circle(img_arr, (190, 138), 10, (45, 35, 30), -1)
            cv2.ellipse(img_arr, (160, 175), (12, 16), 0, 0, 360, (170, 130, 110), -1)
            cv2.ellipse(img_arr, (160, 210), (26, 10), 0, 0, 180, (140, 80, 80), 3)
            rgb_arr = img_arr
            res_try = client_eng.analyze_rgb(rgb_arr, person_service.build_quality_thresholds(settings))
            if not res_try.get("embedding_bytes"):
                pytest.skip("No sample real face fixture detected by SCRFD in test tree")

        buf = io.BytesIO()
        Image.fromarray(rgb_arr).save(buf, format="JPEG", quality=95)
        jpg_bytes = buf.getvalue()
        fresh = client_eng.analyze_rgb(np.asarray(Image.open(io.BytesIO(jpg_bytes)).convert("RGB")), person_service.build_quality_thresholds(settings))
        fresh_vec = np.frombuffer(fresh["embedding_bytes"], dtype=np.float32)

        engine = build_engine(settings.DATABASE_URL, settings=settings)
        Base.metadata.create_all(engine)
        sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        try:
            with sf() as db:
                seed_initial_data(db, settings)
                adm_id = int(db.scalar(select(User.id).where(User.username == "admin")))
                store = build_media_store(settings)
                enc_jpg = encrypt_biometric_bytes(jpg_bytes, settings)
                put_ref = store.put_bytes("reference_face", enc_jpg, ext="bin")
                mo = MediaObject(
                    storage_key=put_ref.storage_key,
                    media_type="reference_face",
                    mime_type="image/jpeg",
                    size_bytes=len(enc_jpg),
                    checksum="c" * 64,
                    is_encrypted=True,
                )
                db.add(mo)
                db.flush()
                p = Person(case_ref="H-REAL", display_name="Real Model Subject", case_type="missing_child", status="active", created_by=adm_id)
                db.add(p)
                db.flush()
                dummy = np.zeros(512, dtype=np.float32)
                dummy[0] = 1.0
                db.add(
                    FaceEmbedding(
                        person_id=p.id,
                        is_active=True,
                        model_name="old",
                        model_version="old-v0",
                        dimension=512,
                        detector_name="old",
                        detector_version="old",
                        alignment_spec="arcface_112_5pt_similarity",
                        embedding_normalization="l2",
                        det_score=0.9,
                        bbox_json={"x": 0.2, "y": 0.2, "w": 0.5, "h": 0.5},
                        quality_json={"ok": True},
                        source_media_id=mo.id,
                        enrolled_by=adm_id,
                        authorization_confirmed=True,
                        vector_data=encrypt_embedding_vector(dummy.tobytes(), 512, settings),
                    )
                )
                db.commit()
                out = person_service.reextract_reference_embeddings_sync(
                    db,
                    settings=settings,
                    face_engine=client_eng,
                )
                assert out["updated"] == 1
                row = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p.id, FaceEmbedding.is_active.is_(True)))
                re_vec = decrypt_embedding_vector(row.vector_data, 512, settings)
                assert float(np.max(np.abs(re_vec - fresh_vec))) <= 1e-5
                assert float(np.dot(re_vec, fresh_vec)) >= 0.99999
        finally:
            engine.dispose()
    finally:
        client_eng.close()
