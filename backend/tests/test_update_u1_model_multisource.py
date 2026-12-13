from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
import time
from typing import Any

from alembic import command as alembic_cmd
from alembic.config import Config as AlembicConfig
import cv2
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ai_engine.worker import FaceEngineClient, FaceEngineConfig
from app.config import Settings, get_settings
from app.database.base import Base
from app.database.session import build_engine, get_db
from app.main import create_app
from app.models.detection import Detection, DetectionSample
from app.models.retention import Alert
from app.services.seed_service import seed_initial_data
from tests.conftest import auth_header, clear_test_must_change_password
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_webrtc_integration import _gather_complete, _require_webrtc_imports
from tools.make_synthetic_multicam import _blank_background, _load_face_patch, _paste_patch, _write_clip


def _require_model_pack(base_settings: Settings) -> Path:
    model_pack_dir = base_settings.face_model_dir_path / "models" / base_settings.FACE_MODEL_NAME
    if not model_pack_dir.is_dir() or not list(model_pack_dir.glob("*.onnx")):
        pytest.skip(f"BLOCKED: {base_settings.FACE_MODEL_NAME} ONNX weights not found in {model_pack_dir}")
    return model_pack_dir


@pytest.mark.model
def test_u1_real_model_multisource_recorded_direct_quickstart_and_library(app_ctx, tmp_path: Path) -> None:
    base_settings = get_settings()
    _require_model_pack(base_settings)

    fixtures_dir = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "faces"
    patch_a = _load_face_patch(fixtures_dir / "person_a_front.jpg", size=(160, 190))
    patch_b = _load_face_patch(fixtures_dir / "person_b_front.JPG", size=(160, 190))

    # Build a synthetic clip where enrolled Person A appears on frames 2..9 (continuous dedup),
    # and unenrolled Person B appears on frames 11..13 (must NOT create any Detection).
    frames: list[np.ndarray] = []
    for i in range(16):
        bg = _blank_background(640, 480, "U1-SYNTH-CAM", seed=500 + i)
        if 2 <= i <= 9:
            frames.append(_paste_patch(bg, patch_a, 180 + (i - 2) * 8, 130))
        elif 11 <= i <= 13:
            frames.append(_paste_patch(bg, patch_b, 240, 135))
        else:
            frames.append(bg)
    clip_path = tmp_path / "u1_multisource.mp4"
    _write_clip(clip_path, frames, fps=4.0)

    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    real_engine = FaceEngineClient(
        FaceEngineConfig(
            model_name=base_settings.FACE_MODEL_NAME,
            model_dir=str(base_settings.face_model_dir_path),
            device=base_settings.FACE_DEVICE,
            det_size=640,
            min_det_score=0.40,
            job_timeout_seconds=max(60.0, float(base_settings.FACE_JOB_TIMEOUT_SECONDS)),
            max_pending_jobs=4,
            preload=False,
            ort_intra_op_threads=4,
            ort_inter_op_threads=1,
        )
    )
    orig_engine = rt.face_engine
    orig_sched_engine = rt.analysis_scheduler._face_engine if rt.analysis_scheduler is not None else None
    rt.face_engine = real_engine
    if rt.analysis_scheduler is not None:
        rt.analysis_scheduler._face_engine = real_engine

    try:
        real_engine.warmup()

        enroll_img = fixtures_dir / "person_a_front_enroll.jpg"
        with enroll_img.open("rb") as fh_a:
            reg = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": ("person_a.jpg", fh_a, "image/jpeg")},
                data={
                    "case_ref": "CASE-U1-REAL-A",
                    "display_name": "U1 Real Subject A",
                    "case_type": "missing_child",
                    "authorization_confirmed": "true",
                    "acknowledge_warnings": "true",
                },
            )
            assert reg.status_code == 201, reg.text
            person_a_id = int(reg.json()["person"]["id"])

        # Path 1: Direct camera upload + start processing (Unknown timestamp default)
        _, _, cam_direct = _setup_site_and_camera(client, admin_hdr, code="CAM-U1-DIRECT", source_mode="RECORDED")
        with clip_path.open("rb") as c_fh:
            up_direct = client.post(
                f"/api/cameras/{cam_direct['id']}/source-upload",
                headers=admin_hdr,
                files={"file": (clip_path.name, c_fh, "video/mp4")},
            )
            assert up_direct.status_code == 200, up_direct.text
        st_direct = client.post(
            f"/api/cameras/{cam_direct['id']}/processing/start",
            headers=admin_hdr,
            json={"sample_fps": 4.0, "max_frame_side": 960, "playback_speed": "as_fast_as_possible", "recording_time_unknown": True, "analysis_enabled": True},
        )
        assert st_direct.status_code == 200, st_direct.text
        sid_direct = st_direct.json()["id"]

        # Path 2: Offline virtual video upload + process (replaces removed quick-video)
        with clip_path.open("rb") as c_fh:
            up_off = client.post(
                "/api/videos/upload",
                headers=admin_hdr,
                files={"file": ("quick_u1.mp4", c_fh, "video/mp4")},
                data={"title": "Offline Virtual Clip"},
            )
            assert up_off.status_code == 201, up_off.text
            off_media_id = int(up_off.json()["id"])

        proc_off = client.post(
            f"/api/videos/{off_media_id}/process",
            headers=admin_hdr,
            json={"camera_id": None, "session_mode": "batch", "sample_fps": 4.0, "playback_speed": "as_fast_as_possible", "recording_time_unknown": True},
        )
        assert proc_off.status_code == 200, proc_off.text
        cam_qs_id = int(proc_off.json()["camera_id"])
        sid_qs = proc_off.json()["id"]

        # Path 3: Video Processing library upload + process
        _, _, cam_lib = _setup_site_and_camera(client, admin_hdr, code="CAM-U1-LIB", source_mode="RECORDED")
        with clip_path.open("rb") as c_fh:
            up_lib = client.post(
                "/api/videos/upload",
                headers=admin_hdr,
                files={"file": ("library_u1.mp4", c_fh, "video/mp4")},
                data={"title": "Library Synth Clip"},
            )
            assert up_lib.status_code == 201, up_lib.text
            lib_media_id = int(up_lib.json()["id"])

        proc_lib = client.post(
            f"/api/videos/{lib_media_id}/process",
            headers=admin_hdr,
            json={
                "camera_id": cam_lib["id"],
                "sample_fps": 4.0,
                "playback_speed": "as_fast_as_possible",
                "recording_time_unknown": True,
            },
        )
        assert proc_lib.status_code == 200, proc_lib.text
        sid_lib = proc_lib.json()["id"]

        assert client.patch("/api/settings/review-policy", headers=admin_hdr, json={"review_policy": "required"}).status_code == 200
        # Wait for all 3 sessions to complete before inspecting detections & alerts
        target_sids = {sid_direct, sid_qs, sid_lib}
        deadline = time.monotonic() + 90.0
        while time.monotonic() < deadline:
            sessions = client.get("/api/processing/sessions?limit=20", headers=op_hdr).json()
            rel = [s for s in sessions if s["id"] in target_sids]
            if len(rel) == 3 and all(s["status"] in {"completed", "completed_with_errors", "failed"} for s in rel):
                if rt.event_writer is None or rt.event_writer.queue_depth() == 0:
                    time.sleep(0.4)
                    break
            time.sleep(0.25)

        sessions_final = {s["id"]: s for s in client.get("/api/processing/sessions?limit=20", headers=op_hdr).json()}
        for sid in target_sids:
            assert sessions_final[sid]["status"] in {"completed", "completed_with_errors"}, sessions_final[sid]

        # Each of the 3 paths must produce at least 1 deduped Detection for Person A with exact source label
        dets = client.get("/api/dashboard/latest-detections?limit=20", headers=op_hdr).json()["items"]
        assert len(dets) >= 3
        cam_ids_with_det = {int(d["camera_id"]) for d in dets}
        assert {int(cam_direct["id"]), cam_qs_id, int(cam_lib["id"])}.issubset(cam_ids_with_det)
        for d in dets:
            assert int(d["person_id"]) == person_a_id
            assert d["source_label"] == "Offline video (uploaded file)"
            assert d["source"]["video"]["available"] is True
            assert float(d["similarity_score"]) >= float(d["threshold_used"])

        # Persisted DetectionSamples exist for the Video Processing library clip
        ov = client.get(f"/api/videos/{lib_media_id}/overlay?session_id={sid_lib}", headers=op_hdr).json()
        assert ov["source"] == "database", ov
        assert int(ov["session"]["sample_count"]) >= 1, ov
        kinds_seen = {f["kind"] for fr in ov["frames"] for f in fr["faces"]}
        assert "candidate" in kinds_seen or "uncertain" in kinds_seen
        assert "no_match" in kinds_seen  # Unknown Person B frames flagged no_match & NEVER stored as Detection

        # Alerts exist in DB and carry suppress_live_toast=True for RECORDED paths
        alerts_res = client.get("/api/alerts?page_size=20", headers=op_hdr).json()["items"]
        assert len(alerts_res) >= 3
        assert all(al["suppress_live_toast"] is True for al in alerts_res if al["alert_type"] == "potential_match")
    finally:
        rt.face_engine = orig_engine
        if rt.analysis_scheduler is not None:
            rt.analysis_scheduler._face_engine = orig_sched_engine
        real_engine.close()


@pytest.mark.model
@pytest.mark.webrtc
def test_u1_real_model_aiortc_live_mobile_publisher(tmp_path: Path) -> None:
    base_settings = get_settings()
    _require_model_pack(base_settings)
    RTCPeerConnection, RTCSessionDescription, VideoStreamTrack, VideoFrame = _require_webrtc_imports()

    fixtures_dir = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "faces"
    patch_a = _load_face_patch(fixtures_dir / "person_a_front.jpg", size=(160, 190))

    async def scenario() -> None:
        db_file = tmp_path / "u1_model_rtc.db"
        storage_dir = tmp_path / "storage"
        storage_dir.mkdir(parents=True, exist_ok=True)
        settings = Settings(
            DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
            JWT_SECRET="u1-model-rtc-jwt-secret-min-32-chars",
            SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
            BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
            STORAGE_ROOT=str(storage_dir),
            SEED_ADMIN_PASSWORD="admin123",
            SEED_OPERATOR_PASSWORD="operator123",
            SEED_EXAMPLE_FACILITIES=False,
            FACE_MODEL_DIR=str(base_settings.face_model_dir_path),
            FACE_DEVICE=base_settings.FACE_DEVICE,
            FACE_MIN_DET_SCORE=0.40,
            PROBE_MIN_DET_SCORE=0.40,
            DEFAULT_SAMPLE_FPS=2.0,
        )
        engine = build_engine(settings.DATABASE_URL, settings=settings)
        Base.metadata.create_all(bind=engine)
        SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        with SessionLocal() as seed_db:
            seed_initial_data(seed_db, settings)
            clear_test_must_change_password(seed_db)

        app = create_app(custom_settings=settings)

        def _override_db():
            db = SessionLocal()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = _override_db

        class _FaceVideoTrack(VideoStreamTrack):
            kind = "video"

            def __init__(self) -> None:
                super().__init__()
                self._bg = _blank_background(640, 480, "U1-MOB-LIVE", seed=77)
                self._frame_bgr = _paste_patch(self._bg, patch_a, 220, 130)
                self._frame_rgb = cv2.cvtColor(self._frame_bgr, cv2.COLOR_BGR2RGB)
                self._counter = 0
                self._start: float | None = None

            async def recv(self) -> Any:
                loop = asyncio.get_running_loop()
                if self._start is None:
                    self._start = loop.time()
                target = self._start + self._counter * (1.0 / 6.0)
                delay = target - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                frame = VideoFrame.from_ndarray(self._frame_rgb, format="rgb24")
                frame.pts = self._counter * 15000
                frame.time_base = Fraction(1, 90000)
                self._counter += 1
                return frame

        pub_pc = RTCPeerConnection()
        pub_track = _FaceVideoTrack()

        async with app.router.lifespan_context(app):
            rt = app.state.mobile_runtime
            rt.face_engine.warmup()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                admin_tok = (await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})).json()["access_token"]
                op_tok = (await client.post("/api/auth/login", json={"username": "operator", "password": "operator123"})).json()["access_token"]
                admin_hdr = {"Authorization": f"Bearer {admin_tok}"}
                op_hdr = {"Authorization": f"Bearer {op_tok}"}

                fac_id = (await client.post("/api/facilities", headers=admin_hdr, json={"name": "Mob Site", "facility_type": "custom"})).json()["id"]
                loc_id = (await client.post(f"/api/facilities/{fac_id}/locations", headers=admin_hdr, json={"name": "Mob Zone", "location_type": "zone"})).json()["id"]
                cam_id = (
                    await client.post(
                        "/api/cameras",
                        headers=admin_hdr,
                        json={"camera_code": "CAM-U1-MOB", "name": "Live Phone", "source_type": "MOBILE", "source_mode": "LIVE", "facility_id": fac_id, "location_id": loc_id},
                    )
                ).json()["id"]
                users = (await client.get("/api/users", headers=admin_hdr)).json()
                op_id = next(u["id"] for u in users if u["username"] == "operator")
                await client.put(f"/api/cameras/{cam_id}/operators", headers=admin_hdr, json={"user_ids": [op_id]})

                with (fixtures_dir / "person_a_front_enroll.jpg").open("rb") as fh_a:
                    reg = await client.post(
                        "/api/persons/register",
                        headers=op_hdr,
                        files={"photo": ("person_a.jpg", fh_a, "image/jpeg")},
                        data={
                            "case_ref": "CASE-U1-MOB-A",
                            "display_name": "Mobile Subject A",
                            "case_type": "missing_child",
                            "authorization_confirmed": "true",
                            "acknowledge_warnings": "true",
                        },
                    )
                    assert reg.status_code == 201, reg.text
                    person_id = int(reg.json()["person"]["id"])

                # Enable required review before mobile/offer (which auto-starts processing) so fast U5 frames generate alerts deterministically
                assert (
                    await client.patch("/api/settings/review-policy", headers=admin_hdr, json={"review_policy": "required"})
                ).status_code == 200

                pub_pc.addTransceiver(pub_track, direction="sendonly")
                pub_offer = await pub_pc.createOffer()
                await pub_pc.setLocalDescription(pub_offer)
                await _gather_complete(pub_pc)

                pub_resp = await client.post(
                    f"/api/cameras/{cam_id}/mobile/offer",
                    headers=op_hdr,
                    json={"sdp": pub_pc.localDescription.sdp, "type": pub_pc.localDescription.type, "facing_mode": "environment"},
                )
                assert pub_resp.status_code == 200, pub_resp.text
                pub_ans = pub_resp.json()
                await pub_pc.setRemoteDescription(RTCSessionDescription(sdp=pub_ans["sdp"], type=pub_ans["type"]))

                for _ in range(100):
                    if rt.gateway.get_camera_summary(cam_id)["frames_received"] >= 3:
                        break
                    await asyncio.sleep(0.1)
                assert rt.gateway.get_camera_summary(cam_id)["frames_received"] >= 1, rt.gateway.get_camera_summary(cam_id)

                st_mob = await client.post(
                    f"/api/cameras/{cam_id}/processing/start",
                    headers=op_hdr,
                    json={"sample_fps": 2.0, "max_frame_side": 960, "analysis_enabled": True},
                )
                assert st_mob.status_code == 200, st_mob.text

                deadline = time.monotonic() + 35.0
                latest_dets = []
                while time.monotonic() < deadline:
                    latest_dets = (await client.get("/api/dashboard/latest-detections?limit=10", headers=op_hdr)).json()["items"]
                    if latest_dets:
                        break
                    await asyncio.sleep(0.3)

                if not latest_dets:
                    proc_st = (await client.get(f"/api/cameras/{cam_id}/processing/status", headers=op_hdr)).json()
                    gw_st = rt.gateway.get_camera_summary(cam_id)
                    raise AssertionError(f"Expected live aiortc mobile frames to match enrolled Person A; proc={proc_st}; gw={gw_st}")
                mob_det = latest_dets[0]
                assert int(mob_det["person_id"]) == person_id
                assert mob_det["source_label"] == "Live mobile camera"
                assert mob_det["source"]["video"] is None

                alerts = (await client.get("/api/alerts?page_size=10", headers=op_hdr)).json()["items"]
                assert len(alerts) >= 1
                assert alerts[0]["source_label"] == "Live mobile camera"
                assert alerts[0]["suppress_live_toast"] is False
        await pub_pc.close()
        engine.dispose()

    asyncio.run(scenario())
