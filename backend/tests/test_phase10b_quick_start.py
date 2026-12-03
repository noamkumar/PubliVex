from __future__ import annotations

import json
from pathlib import Path
import time

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ai_engine.worker import FakeFaceEngine, FaceEngineClient, FaceEngineConfig
from app.auth.security import hash_password
from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine, get_db
from app.main import create_app
from app.models.audit import AuditLog
from app.models.camera import Camera, MediaObject
from app.models.detection import Detection, SystemSetting
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.analysis.settings_store import MATCHING_CALIBRATION_KEY
from app.services.seed_service import seed_initial_data
from app.storage import build_media_store
from tests.conftest import auth_header
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec
from tests.test_processing_api_and_security import _create_facility_and_location, _make_sample_mp4


def test_quick_video_quick_phone_gates_range_streaming_and_cleanup(
    app_ctx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESTING", "1")
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    rt = app_ctx["app"].state.mobile_runtime
    store = rt.media_store or build_media_store(settings)
    admin_hdr = auth_header(client, "admin", "admin123")

    # Swap fake engine with deterministic candidate detector
    v_a = _unit_vec(0)
    with SessionLocal() as db:
        _seed_person_with_embedding(db, settings, case_ref="CASE-QV-A", display_name="Bob Quick Demo", vector=v_a)
        db.commit()

    def _det_bob(_bgr: np.ndarray) -> dict:
        return {
            "faces": [
                {
                    "bbox": [60, 40, 220, 200],
                    "det_score": 0.95,
                    "landmarks": [[100, 90], [180, 90], [140, 130], [115, 165], [165, 165]],
                    "embedding": v_a.tolist(),
                }
            ]
        }

    orig_engine = rt.face_engine
    rt.face_engine = FaceEngineClient(FaceEngineConfig(), testing_fake=FakeFaceEngine(handler=_det_bob))
    if rt.analysis_scheduler is not None:
        rt.analysis_scheduler._face_engine = rt.face_engine

    try:
        # 1) Create restricted operator & operator without processing_control -> both denied 403
        fac_id, loc_id = _create_facility_and_location(client, admin_hdr, "Scope Check")
        cam_other_resp = client.post(
            "/api/cameras",
            headers=admin_hdr,
            json={
                "camera_code": "CAM-SC-1",
                "name": "Scoped Cam",
                "source_type": "CCTV",
                "source_mode": "RECORDED",
                "facility_id": fac_id,
                "location_id": loc_id,
                "is_enabled": False,
                "protocol": "UPLOAD",
            },
        )
        assert cam_other_resp.status_code == 201, cam_other_resp.text
        cam_other = cam_other_resp.json()

        r_u = client.post(
            "/api/users",
            headers=admin_hdr,
            json={
                "username": "restr_qv",
                "role": "operator",
                "camera_scope": "restricted",
                "camera_ids": [cam_other["id"]],
                "permissions": ["biometric_view", "processing_control"],
            },
        )
        tp = r_u.json()["temporary_password"]
        h0 = auth_header(client, "restr_qv", tp)
        client.post("/api/auth/change-password", headers=h0, json={"current_password": tp, "new_password": "StrongRestr#2026"})
        restr_hdr = auth_header(client, "restr_qv", "StrongRestr#2026")

        clip1 = _make_sample_mp4(tmp_path / "bob_secret_name_video.mp4", duration=2.0, fps=10, width=320, height=180)
        with clip1.open("rb") as fh:
            r_403 = client.post(
                "/api/demo/quick-video",
                headers=restr_hdr,
                files={"file": ("bob_secret_name_video.mp4", fh, "video/mp4")},
            )
            assert r_403.status_code == 403 and r_403.json()["error"]["code"] == "CAMERA_SCOPE_RESTRICTED"

        # 2) Non-video / bad extension rejected 422 cleanly without orphan files
        r_bad_ext = client.post(
            "/api/demo/quick-video",
            headers=admin_hdr,
            files={"file": ("not_video.png", b"\x89PNG\r\n\x1a\n1234", "image/png")},
        )
        assert r_bad_ext.status_code == 422

        r_fake_mp4 = client.post(
            "/api/demo/quick-video",
            headers=admin_hdr,
            files={"file": ("corrupt.mp4", b"not really an mp4", "video/mp4")},
        )
        assert r_fake_mp4.status_code == 422

        # 3) Happy path: single-call Quick Video creates Demo/Demo Room/DEMO-VIDEO and runs analysis
        with clip1.open("rb") as fh:
            r_qv = client.post(
                "/api/demo/quick-video",
                headers=admin_hdr,
                files={"file": ("bob_secret_name_video.mp4", fh, "video/mp4")},
            )
        assert r_qv.status_code == 200, r_qv.text
        qv = r_qv.json()
        assert qv["camera_code"] == "DEMO-VIDEO"
        cam_vid_id = qv["camera_id"]
        assert qv["enrolled_person_count"] == 1
        assert qv["stream_video_url"] == f"/api/cameras/{cam_vid_id}/video"

        # Wait for session to finish and cache recorded overlays
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            st = client.get(f"/api/cameras/{cam_vid_id}/processing/status", headers=admin_hdr).json()
            if st["processing"]["state"] == "idle":
                break
            time.sleep(0.05)

        # HTTP 200 + HTTP 206 Partial Content + 416 + 404 scope checks on /video
        r_full = client.get(f"/api/cameras/{cam_vid_id}/video", headers=admin_hdr)
        assert r_full.status_code == 200
        assert r_full.headers.get("accept-ranges") == "bytes"
        assert len(r_full.content) == clip1.stat().st_size

        r_part = client.get(
            f"/api/cameras/{cam_vid_id}/video",
            headers={**admin_hdr, "Range": "bytes=0-1023"},
        )
        assert r_part.status_code == 206
        assert r_part.headers.get("content-range", "").startswith("bytes 0-1023/")
        assert len(r_part.content) == 1024

        r_416 = client.get(
            f"/api/cameras/{cam_vid_id}/video",
            headers={**admin_hdr, "Range": f"bytes={clip1.stat().st_size + 500}-"},
        )
        assert r_416.status_code == 416

        assert client.get(f"/api/cameras/{cam_vid_id}/video", headers=restr_hdr).status_code == 404

        # Cached recorded overlays contain video_time_ms & label
        ov = client.get(f"/api/cameras/{cam_vid_id}/recorded-overlays", headers=admin_hdr).json()
        assert len(ov["frames"]) >= 1
        assert any(f.get("video_time_ms") is not None for f in ov["frames"])

        # Audit log must never contain client filename!
        with SessionLocal() as db:
            logs = [
                json.dumps(a.details or {})
                for a in db.scalars(select(AuditLog).where(AuditLog.action == "demo_quick_video_started")).all()
            ]
            assert logs and all("bob_secret_name_video" not in line for line in logs)
            old_mo = db.scalar(select(MediaObject).where(MediaObject.media_type == "video", MediaObject.is_active.is_(True)))
            assert old_mo is not None
            old_key = old_mo.storage_key
            assert store.exists("video", old_key)

        # 4) Quick Phone creates DEMO-PHONE in waiting_for_source with LAN URLs and stays idempotent
        r_qp = client.post("/api/demo/quick-phone", headers=admin_hdr)
        assert r_qp.status_code == 200, r_qp.text
        qp = r_qp.json()
        assert qp["camera_code"] == "DEMO-PHONE"
        assert qp["status"] == "waiting_for_source"
        assert qp["qr_url"].endswith("/mobile-camera?camera=DEMO-PHONE")
        assert len(qp["urls"]) >= 1

        r_qp2 = client.post("/api/demo/quick-phone", headers=admin_hdr)
        assert r_qp2.status_code == 200 and r_qp2.json()["session_id"] == qp["session_id"]

        r_status = client.get("/api/demo/status", headers=admin_hdr)
        assert r_status.status_code == 200 and r_status.json()["quick_video_camera"]["camera_id"] == "DEMO-VIDEO"
        assert r_status.json()["quick_phone_camera"]["camera_id"] == "DEMO-PHONE"

        # 5) Stop phone & clear quick video -> deletes media file cleanly from storage
        client.post(f"/api/cameras/{qp['camera_id']}/processing/stop", headers=admin_hdr)
        r_del = client.delete("/api/demo/quick-video", headers=admin_hdr)
        assert r_del.status_code == 200 and r_del.json()["cleared"] is True
        assert r_del.json()["media_purged"] >= 1
        assert not store.exists("video", old_key)
        assert client.get(f"/api/cameras/{cam_vid_id}/video", headers=admin_hdr).status_code == 404

        # 6) Active source limit (4 cameras max) enforced cleanly (DEMO-PHONE already counts as 1 enabled source)
        cur_active = client.get("/api/demo/status", headers=admin_hdr).json()["active_camera_count"]
        remaining = max(0, 4 - int(cur_active))
        for i in range(remaining):
            assert (
                client.post(
                    "/api/cameras",
                    headers=admin_hdr,
                    json={
                        "camera_code": f"CAM-CAP-{i}",
                        "name": f"Cap {i}",
                        "source_type": "CCTV",
                        "source_mode": "RECORDED",
                        "facility_id": fac_id,
                        "location_id": loc_id,
                        "is_enabled": True,
                        "protocol": "UPLOAD",
                    },
                ).status_code
                == 201
            )
        with clip1.open("rb") as fh:
            r_cap = client.post(
                "/api/demo/quick-video",
                headers=admin_hdr,
                files={"file": ("cap.mp4", fh, "video/mp4")},
            )
            assert r_cap.status_code == 409 and r_cap.json()["error"]["code"] == "ACTIVE_SOURCE_LIMIT"
    finally:
        rt.face_engine.close()
        rt.face_engine = orig_engine
        if rt.analysis_scheduler is not None:
            rt.analysis_scheduler._face_engine = orig_engine


def test_quick_start_endpoints_blocked_in_operational_mode(tmp_path: Path) -> None:
    op_settings = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'op_demo_block.db').as_posix()}",
        JWT_SECRET="op-block-10b-jwt-secret-key-at-least-32",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        LOG_DIR=str(tmp_path / "logs"),
        DEPLOYMENT_MODE="operational",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
    )
    eng_o = build_engine(op_settings.DATABASE_URL, settings=op_settings)
    Base.metadata.create_all(bind=eng_o)
    SL_o = sessionmaker(bind=eng_o, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL_o() as db:
        seed_initial_data(db, op_settings)
        for u in db.scalars(select(User)).all():
            u.password_hash = hash_password(f"StrongOp#{u.username}2026")
            u.must_change_password = False
        db.add(
            SystemSetting(
                key=MATCHING_CALIBRATION_KEY,
                value_json={"calibrated": True, "genuine_comparisons": 10, "zero_fa_threshold": 0.6},
            )
        )
        db.commit()

    app_o = create_app(custom_settings=op_settings)

    def _override_op_db():
        with SL_o() as session:
            yield session

    app_o.dependency_overrides[get_db] = _override_op_db

    with TestClient(app_o) as client:
        hdr = auth_header(client, "admin", "StrongOp#admin2026")
        r1 = client.get("/api/demo/status", headers=hdr)
        r2 = client.post("/api/demo/quick-video", headers=hdr, files={"file": ("x.mp4", b"abc", "video/mp4")})
        r3 = client.delete("/api/demo/quick-video", headers=hdr)
        r4 = client.post("/api/demo/quick-phone", headers=hdr)
        for r in (r1, r2, r3, r4):
            assert r.status_code == 403 and r.json()["error"]["code"] == "DEMO_ONLY"
        with SL_o() as db:
            refusals = list(db.scalars(select(AuditLog).where(AuditLog.action == "OPERATIONAL_MODE_GATE_REFUSED")).all())
            assert len(refusals) >= 4
    eng_o.dispose()
