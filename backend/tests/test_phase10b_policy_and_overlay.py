from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time
from typing import Any

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import numpy as np
import pytest
from sqlalchemy import select

from ai_engine.worker import FakeFaceEngine, FaceEngineClient, FaceEngineConfig
from app.auth.security import hash_password
from app.config import Settings, validate_security_settings
from app.api.auth import DEMO_BANNER_TEXT
from app.models.audit import AuditLog
from app.models.camera import Camera
from app.models.detection import Detection, SystemSetting
from app.models.facility import Facility, Location
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.models.user import User, UserCameraAccess, UserPermission
from app.services.analysis.settings_store import MATCHING_CALIBRATION_KEY, REVIEW_POLICY_KEY
from app.services.authorization_service import validate_operational_startup_gates
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.seed_service import seed_initial_data
from app.storage import build_media_store
from tests.conftest import auth_header, make_client_for_settings
from tests.test_phase6_api_review_and_privacy import _assert_no_forbidden_fields, _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec
from tests.test_processing_api_and_security import _make_sample_mp4


def test_review_policy_and_live_overlay_defaults_audit_and_operational_gate(tmp_path: Path) -> None:
    # 1) Demo defaults (U2): review_policy=off, live_overlay names+uncertain_shows_name ON, score/no_match/landmarks OFF
    demo_settings = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'demo10b.db').as_posix()}",
        JWT_SECRET="demo-10b-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage_demo"),
        LOG_DIR=str(tmp_path / "logs_demo"),
        DEPLOYMENT_MODE="demo",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=True,
    )
    app_d, eng_d, SL_d = make_client_for_settings(demo_settings)
    with TestClient(app_d) as client_d:
        h_d = client_d.get("/api/system/health").json()
        assert h_d["phase"] == "10B"
        assert h_d["deployment_mode"] == "demo"
        assert h_d["review_policy"] == "off"
        assert h_d["demo_banner_text"] == DEMO_BANNER_TEXT
        assert h_d["live_overlay"] == {
            "show_names": True,
            "uncertain_shows_name": True,
            "show_score": False,
            "show_no_match_label": False,
            "show_landmarks": False,
            "overlay_style": "reference",
            "name_bar_size": "standard",
            "show_unregistered_boxes": False,
            "show_case_type_tag": False,
            "snapshot_draw_box": False,
        }

        admin_hdr = auth_header(client_d, "admin", "admin123")
        op_hdr = auth_header(client_d, "operator", "operator123")

        me_d = client_d.get("/api/auth/me", headers=admin_hdr).json()
        assert me_d["review_policy"] == "off"
        assert me_d["live_overlay"]["show_names"] is True

        # Demo default sensitivity profile keeps U6 safe identity threshold (0.55)
        m_get = client_d.get("/api/settings/matching", headers=admin_hdr)
        assert m_get.status_code == 200
        assert m_get.json()["settings"]["match_threshold"] == pytest.approx(0.55)
        assert m_get.json()["settings"]["review_policy"] == "off"

        # Operator forbidden from settings
        assert client_d.get("/api/settings/review-policy", headers=op_hdr).status_code == 403
        assert client_d.patch("/api/settings/live-overlay", headers=op_hdr, json={"show_names": False}).status_code == 403

        # Admin toggles review_policy -> required -> optional, and toggles live-overlay
        r_rp = client_d.patch("/api/settings/review-policy", headers=admin_hdr, json={"review_policy": "required"})
        assert r_rp.status_code == 200
        assert r_rp.json()["review_policy"] == "required"
        assert client_d.get("/api/system/health").json()["review_policy"] == "required"

        r_rp2 = client_d.patch("/api/settings/matching", headers=admin_hdr, json={"review_policy": "optional"})
        assert r_rp2.status_code == 200
        assert r_rp2.json()["settings"]["review_policy"] == "optional"

        r_ov = client_d.patch(
            "/api/settings/live-overlay",
            headers=admin_hdr,
            json={"show_names": False, "show_landmarks": True},
        )
        assert r_ov.status_code == 200
        assert r_ov.json()["show_names"] is False
        assert r_ov.json()["show_landmarks"] is True

        with SL_d() as db:
            actions = [a.action for a in db.scalars(select(AuditLog)).all()]
            assert "review_policy_changed" in actions
            assert "live_overlay_settings_changed" in actions
    eng_d.dispose()

    # 2) Operational mode locks review_policy=required, defaults show_names=False, refuses startup if DB left 'optional'
    op_settings = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'op10b.db').as_posix()}",
        JWT_SECRET="op-10b-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage_op"),
        LOG_DIR=str(tmp_path / "logs_op"),
        DEPLOYMENT_MODE="operational",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
    )
    validate_security_settings(op_settings)
    from app.database.base import Base
    from app.database.session import build_engine, get_db
    from app.main import create_app
    from sqlalchemy.orm import sessionmaker as _sm

    eng_o = build_engine(op_settings.DATABASE_URL)
    Base.metadata.create_all(bind=eng_o)
    SL_o = _sm(bind=eng_o, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL_o() as db:
        seed_initial_data(db, op_settings)
        # Rotate seeded passwords and add matching_calibration so operational startup passes cleanly
        for u in db.scalars(select(User)).all():
            u.password_hash = hash_password(f"StrongOp#{u.username}99")
            u.must_change_password = False
        db.add(
            SystemSetting(
                key=MATCHING_CALIBRATION_KEY,
                value_json={"calibrated": True, "genuine_comparisons": 10, "zero_fa_threshold": 0.6},
            )
        )
        db.commit()
        validate_operational_startup_gates(db, op_settings)

    app_o = create_app(custom_settings=op_settings)

    def _override_op_db():
        with SL_o() as session:
            yield session

    app_o.dependency_overrides[get_db] = _override_op_db

    with TestClient(app_o) as client_o:
        h_o = client_o.get("/api/system/health").json()
        assert h_o["review_policy"] == "required"
        assert h_o["live_overlay"]["show_names"] is False
        assert h_o["live_overlay"]["show_no_match_label"] is False

        adm_op_hdr = auth_header(client_o, "admin", "StrongOp#admin99")
        r_lock = client_o.patch("/api/settings/review-policy", headers=adm_op_hdr, json={"review_policy": "optional"})
        assert r_lock.status_code == 409 and r_lock.json()["error"]["code"] == "REVIEW_POLICY_LOCKED"
        r_lock2 = client_o.patch("/api/settings/matching", headers=adm_op_hdr, json={"review_policy": "optional"})
        assert r_lock2.status_code == 409 and r_lock2.json()["error"]["code"] == "REVIEW_POLICY_LOCKED"

    # Leftover DB row review_policy='optional' or 'off' refuses operational startup
    with SL_o() as db:
        db.add(SystemSetting(key=REVIEW_POLICY_KEY, value_json={"policy": "optional"}))
        db.commit()
        gate_errs = validate_operational_startup_gates(db, op_settings)
        assert any("review_policy" in e and "required" in e for e in gate_errs)
    app_o_bad = create_app(custom_settings=op_settings)
    with pytest.raises(RuntimeError, match="review_policy"):
        with TestClient(app_o_bad):
            pass
    eng_o.dispose()


def test_per_client_biometric_ws_filtering_mixed_face_kinds_and_alerts_ack_all(
    app_ctx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESTING", "1")
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    op_bio_hdr = auth_header(client, "operator", "operator123")

    # Create operator WITHOUT biometric_view permission
    r_nobio = client.post(
        "/api/users",
        headers=admin_hdr,
        json={
            "username": "nobio_op",
            "display_name": "No Bio Op",
            "role": "operator",
            "camera_scope": "all",
            "permissions": ["review", "processing_control"],
        },
    )
    assert r_nobio.status_code == 201, r_nobio.text
    temp_pw = r_nobio.json()["temporary_password"]
    tmp_hdr = auth_header(client, "nobio_op", temp_pw)
    assert (
        client.post(
            "/api/auth/change-password",
            headers=tmp_hdr,
            json={"current_password": temp_pw, "new_password": "StrongNoBio#2026"},
        ).status_code
        == 200
    )
    op_nobio_hdr = auth_header(client, "nobio_op", "StrongNoBio#2026")

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-WS-10B", source_mode="RECORDED")
    clip = _make_sample_mp4(tmp_path / "p10b_clip.mp4", duration=2.5, fps=10, width=640, height=360)
    with clip.open("rb") as fh:
        assert client.post(
            f"/api/cameras/{cam['id']}/source-upload",
            headers=admin_hdr,
            files={"file": ("clip.mp4", fh, "video/mp4")},
        ).status_code == 200

    v_alice = _unit_vec(0)
    with SessionLocal() as db:
        _seed_person_with_embedding(
            db,
            settings,
            case_ref="CASE-10B-ALICE",
            display_name="Alice Hidden Name",
            vector=v_alice,
        )
        db.commit()

    def _mixed_faces(_bgr: np.ndarray) -> dict[str, Any]:
        return {
            "faces": [
                {
                    "bbox": [40, 40, 200, 200],
                    "det_score": 0.94,
                    "landmarks": [[80, 90], [160, 90], [120, 130], [95, 165], [145, 165]],
                    "embedding": v_alice.tolist(),
                },
                {
                    "bbox": [250, 40, 410, 200],
                    "det_score": 0.91,
                    "landmarks": [[290, 90], [370, 90], [330, 130], [305, 165], [355, 165]],
                    "embedding": _unit_vec(99).tolist(),
                },
                {
                    "bbox": [450, 40, 470, 60],  # 20px < 50px -> low_quality
                    "det_score": 0.90,
                    "landmarks": [[454, 46], [466, 46], [460, 52], [456, 56], [464, 56]],
                    "embedding": _unit_vec(98).tolist(),
                },
            ]
        }

    orig_engine = rt.face_engine
    rt.face_engine = FaceEngineClient(FaceEngineConfig(), testing_fake=FakeFaceEngine(handler=_mixed_faces))
    if rt.analysis_scheduler is not None:
        rt.analysis_scheduler._face_engine = rt.face_engine

    try:
        tk_bio = client.post(
            "/api/auth/ws-ticket",
            headers=op_bio_hdr,
            json={"purpose": "frames", "camera_id": cam["id"]},
        ).json()["ticket"]
        tk_nobio = client.post(
            "/api/auth/ws-ticket",
            headers=op_nobio_hdr,
            json={"purpose": "frames", "camera_id": cam["id"]},
        ).json()["ticket"]

        bio_msgs: list[dict[str, Any]] = []
        nobio_msgs: list[dict[str, Any]] = []

        def _consume_ws(ws_obj: Any, out_list: list[dict[str, Any]]) -> None:
            t_end = time.monotonic() + 12.0
            while time.monotonic() < t_end:
                msg = ws_obj.receive_json()
                mtype = msg.get("type")
                if mtype == "frame_meta":
                    _ = ws_obj.receive_bytes()
                elif mtype == "analysis_result":
                    out_list.append(msg)
                    if len(out_list) >= 1:
                        break
                elif mtype == "processing_status":
                    st_val = msg.get("processing", {}).get("state")
                    if st_val in {"completed", "completed_with_errors", "failed", "stopped"}:
                        break

        import concurrent.futures

        with client.websocket_connect(f"/ws/frames/{cam['id']}?ticket={tk_bio}") as ws_bio:
            with client.websocket_connect(f"/ws/frames/{cam['id']}?ticket={tk_nobio}") as ws_nobio:
                _ = ws_bio.receive_json()
                _ = ws_nobio.receive_json()

                r_st = client.post(
                    f"/api/cameras/{cam['id']}/processing/start",
                    headers=admin_hdr,
                    json={"recording_time_unknown": True, "sample_fps": 2.0, "analysis_enabled": True},
                )
                assert r_st.status_code == 200, r_st.text

                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    f1 = pool.submit(_consume_ws, ws_bio, bio_msgs)
                    f2 = pool.submit(_consume_ws, ws_nobio, nobio_msgs)
                    f1.result(timeout=15.0)
                    f2.result(timeout=15.0)

                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    st_chk = client.get(f"/api/cameras/{cam['id']}/processing/status", headers=admin_hdr).json()
                    if st_chk["processing"]["state"] == "idle":
                        break
                    time.sleep(0.05)

        assert bio_msgs and nobio_msgs
        b_faces = bio_msgs[0]["faces"]
        nb_faces = nobio_msgs[0]["faces"]
        kinds = [f["kind"] for f in b_faces]
        assert kinds == ["candidate", "no_match", "low_quality"]
        assert bio_msgs[0]["video_time_ms"] is not None
        assert bio_msgs[0]["frame_width"] > 0 and bio_msgs[0]["frame_height"] > 0
        # Authorized user gets display label; non-biometric user has label & person_ref stripped server-side!
        assert b_faces[0]["label"] == "Alice Hidden Name"
        assert b_faces[0]["person_ref"] == "CASE-10B-ALICE"
        assert nb_faces[0]["label"] is None
        assert nb_faces[0]["person_ref"] is None
        assert "Alice Hidden Name" not in json.dumps(nobio_msgs[0])
        # Landmarks omitted by default when show_landmarks=False
        assert "landmarks" not in b_faces[0]

        # Recorded overlays endpoint enforces the exact same per-user biometric privacy gate
        ov_bio = client.get(f"/api/cameras/{cam['id']}/recorded-overlays", headers=op_bio_hdr)
        ov_nobio = client.get(f"/api/cameras/{cam['id']}/recorded-overlays", headers=op_nobio_hdr)
        assert ov_bio.status_code == 200 and ov_nobio.status_code == 200
        assert len(ov_bio.json()["frames"]) >= 1
        assert "Alice Hidden Name" in json.dumps(ov_bio.json())
        assert "Alice Hidden Name" not in json.dumps(ov_nobio.json())

        # Verify DB detection stayed pending (never auto-verified in optional demo mode!)
        with SessionLocal() as db:
            dets = list(db.scalars(select(Detection)).all())
            assert len(dets) >= 1
            assert all(d.review_status == "pending" for d in dets)
            det_id = dets[0].id
            person_id = dets[0].person_id
            # Create a second camera alert out of restricted operator's scope
            fac = db.scalar(select(Facility))
            loc = db.scalar(select(Location))
            cam2 = Camera(
                camera_code="CAM-OTHER-10B",
                name="Other Cam",
                source_type="CCTV",
                source_mode="LIVE",
                location_id=loc.id,
                is_enabled=False,
                status="disabled",
            )
            db.add(cam2)
            db.flush()
            al_in = Alert(
                alert_type="camera_offline",
                camera_id=cam["id"],
                status="open",
                priority="normal",
                dedup_key="cam_offline:10b_in",
                occurrence_count=1,
            )
            al_out = Alert(
                alert_type="camera_offline",
                camera_id=cam2.id,
                status="open",
                priority="normal",
                dedup_key="cam_offline:10b_out",
                occurrence_count=1,
            )
            db.add_all([al_in, al_out])
            # Also add a timestamped detection so timeline/reports include placed milestones
            db.add(
                Detection(
                    person_id=person_id,
                    camera_id=cam["id"],
                    processing_session_id=dets[0].processing_session_id,
                    similarity_score=0.77,
                    threshold_used=0.55,
                    det_score=0.92,
                    face_px=110,
                    event_time=datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc),
                    ingested_at=datetime.now(timezone.utc),
                    timestamp_source="recording_start",
                    camera_code_snapshot=cam["camera_id"],
                    camera_name_snapshot=cam["name"],
                    facility_snapshot="Hub",
                    location_path_snapshot="Hub / Room",
                    case_ref_snapshot="CASE-10B-ALICE",
                    review_status="pending",
                    evidence_state="missing",
                    model_name="buffalo_l/w600k_r50",
                    model_version="buffalo_l-fake00000001",
                    detector_version="scrfd-fake",
                    alignment_spec="5pt_arcface_112",
                    bbox_json={"x1": 40, "y1": 40, "x2": 180, "y2": 180},
                )
            )
            db.commit()

        # Restricted operator mark-all-seen only touches cam[id], leaving cam2 alert open for admin
        nobio_u = next(u for u in client.get("/api/users", headers=admin_hdr).json() if u["username"] == "nobio_op")
        assert (
            client.patch(
                f"/api/users/{nobio_u['id']}",
                headers=admin_hdr,
                json={"camera_scope": "restricted", "camera_ids": [cam["id"]]},
            ).status_code
            == 200
        )
        op_scoped_hdr = auth_header(client, "nobio_op", "StrongNoBio#2026")
        r_ack_scoped = client.post("/api/alerts/acknowledge-all", headers=op_scoped_hdr)
        assert r_ack_scoped.status_code == 200
        assert r_ack_scoped.json()["acknowledged_count"] >= 1
        # Admin still sees the out-of-scope open alert and acknowledges it cleanly
        r_ack_admin = client.post("/api/alerts/acknowledge-all", headers=admin_hdr)
        assert r_ack_admin.status_code == 200
        assert r_ack_admin.json()["acknowledged_count"] == 1
        assert r_ack_admin.json()["summary"]["open_total"] == 0

        # Check timeline and first-last report distinguish machine-matched vs verified cleanly under U2 'off' default;
        # U3 removes /timeline/map completely (returns 404).
        tl = client.get(f"/api/persons/{person_id}/timeline", headers=admin_hdr).json()
        assert tl["review_policy"] == "off"
        assert tl["last_confirmed_sighting"] is None
        assert "off" in tl["last_confirmed_caption"].lower()
        assert tl["last_machine_matched_event"] is not None
        assert tl["last_machine_matched_event"]["review_status"] == "pending"
        _assert_no_forbidden_fields(tl)

        assert client.get(f"/api/persons/{person_id}/timeline/map", headers=admin_hdr).status_code == 404

        fl = client.get("/api/reports/first-last", headers=admin_hdr).json()
        assert fl["header"]["review_policy"] == "off"
        row_a = next(r for r in fl["rows"] if r["person_id"] == person_id)
        assert row_a["last_confirmed_sighting"] is None
        assert row_a["last_machine_matched_event"] is not None
        assert "off" in row_a["last_confirmed_caption"].lower()
        _assert_no_forbidden_fields(fl)

        csv_r = client.post(
            "/api/reports/export",
            headers=admin_hdr,
            json={"report_type": "first_last", "format": "csv", "reason_category": "audit"},
        )
        assert csv_r.status_code == 200
        assert "Review Policy: off" in csv_r.text

        with SessionLocal() as db:
            aud = list(db.scalars(select(AuditLog).where(AuditLog.action == "alerts_acknowledged_all")).all())
            assert len(aud) == 2
            assert "Alice Hidden Name" not in json.dumps([a.details for a in aud])
    finally:
        rt.face_engine.close()
        rt.face_engine = orig_engine
        if rt.analysis_scheduler is not None:
            rt.analysis_scheduler._face_engine = orig_engine
