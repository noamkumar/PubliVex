from __future__ import annotations

import ast
import io
from pathlib import Path

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.auth.matrix import verify_route_policies
from app.auth.security import hash_password
from app.config import Settings
from app.database.base import Base, utc_now
from app.database.session import build_engine, get_db
from app.main import create_app
from app.models.audit import AuditLog
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, MediaObject
from app.models.detection import Detection
from app.models.facility import Facility, Location
from app.models.floor_plan import FloorPlan
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.models.user import ALL_USER_PERMISSIONS, User, UserCameraAccess, UserPermission
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.seed_service import seed_initial_data
from app.storage import build_media_store


def _tiny_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 120), color=(60, 120, 180)).save(buf, format="JPEG")
    return buf.getvalue()


def test_live_route_matrix_matches_fastapi_dependencies(tmp_path: Path) -> None:
    """Every registered FastAPI HTTP & WebSocket route matches canonical ROUTE_POLICIES and docs/authorization-matrix.md."""
    settings = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'matrix.db').as_posix()}",
        JWT_SECRET="phase10a-matrix-jwt-secret-key-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
    )
    app = create_app(custom_settings=settings)
    mismatches = verify_route_policies(app)
    assert mismatches == [], f"Authorization matrix drift detected: {mismatches}"

    from app.auth.matrix import render_authorization_matrix_markdown

    doc_path = Path(__file__).resolve().parents[2] / "docs" / "authorization-matrix.md"
    assert doc_path.is_file()
    assert doc_path.read_text(encoding="utf-8").strip() == render_authorization_matrix_markdown(app).strip()


def test_camera_scope_and_granular_biometric_permissions_end_to_end(tmp_path: Path) -> None:
    settings = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'scope10a.db').as_posix()}",
        JWT_SECRET="phase10a-scope-jwt-secret-key-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
    )
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(bind=engine)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    store = build_media_store(settings)
    store.ensure_dirs()
    jpg = _tiny_jpeg_bytes()

    with SL() as db:
        seed_initial_data(db, settings)
        for u in db.scalars(select(User)).all():
            u.must_change_password = False

        # Facility 1 + Cam 1 (Allowed), Facility 2 + Cam 2 (Out-of-scope)
        fac1 = Facility(name="Allowed Station", facility_type="station")
        fac2 = Facility(name="Restricted Mall", facility_type="mall")
        db.add_all([fac1, fac2])
        db.flush()
        loc1 = Location(facility_id=fac1.id, name="Gate 1", location_type="zone", is_active=True)
        loc2 = Location(facility_id=fac2.id, name="Atrium", location_type="zone", is_active=True)
        db.add_all([loc1, loc2])
        db.flush()
        cam1 = Camera(camera_code="CAM-ALLOW-1", name="Cam Allowed", source_type="CCTV", source_mode="RECORDED", location_id=loc1.id, is_enabled=True, status="online")
        cam2 = Camera(camera_code="CAM-HIDE-2", name="Cam Hidden", source_type="CCTV", source_mode="RECORDED", location_id=loc2.id, is_enabled=True, status="online")
        db.add_all([cam1, cam2])
        db.flush()

        # Floor plans on both facilities
        admin = db.scalar(select(User).where(User.username == "admin"))
        fp1_stored = store.put_bytes("floor_plan", b"png1", ext="png")
        fp2_stored = store.put_bytes("floor_plan", b"png2", ext="png")
        fp1_m = MediaObject(storage_key=fp1_stored.storage_key, media_type="floor_plan", mime_type="image/png", size_bytes=4, checksum=fp1_stored.checksum, is_encrypted=False, is_active=True)
        fp2_m = MediaObject(storage_key=fp2_stored.storage_key, media_type="floor_plan", mime_type="image/png", size_bytes=4, checksum=fp2_stored.checksum, is_encrypted=False, is_active=True)
        db.add_all([fp1_m, fp2_m])
        db.flush()
        fp1 = FloorPlan(facility_id=fac1.id, location_id=loc1.id, name="Plan Fac1", media_id=fp1_m.id, width_px=800, height_px=600, is_active=True, created_by=admin.id)
        fp2 = FloorPlan(facility_id=fac2.id, location_id=loc2.id, name="Plan Fac2", media_id=fp2_m.id, width_px=800, height_px=600, is_active=True, created_by=admin.id)
        db.add_all([fp1, fp2])
        db.flush()

        # Enrolled person with encrypted reference face & detections on Cam 1 and Cam 2
        ref_stored = store.put_bytes("reference_face", encrypt_biometric_bytes(jpg, settings), ext="bin")
        ref_m = MediaObject(storage_key=ref_stored.storage_key, media_type="reference_face", mime_type="image/jpeg", size_bytes=ref_stored.size_bytes, checksum=ref_stored.checksum, is_encrypted=True, is_active=True)
        ev1_stored = store.put_bytes("detection_evidence", encrypt_biometric_bytes(jpg, settings), ext="bin")
        ev1_m = MediaObject(storage_key=ev1_stored.storage_key, media_type="detection_evidence", mime_type="image/jpeg", size_bytes=ev1_stored.size_bytes, checksum=ev1_stored.checksum, is_encrypted=True, is_active=True)
        ev2_stored = store.put_bytes("detection_evidence", encrypt_biometric_bytes(jpg, settings), ext="bin")
        ev2_m = MediaObject(storage_key=ev2_stored.storage_key, media_type="detection_evidence", mime_type="image/jpeg", size_bytes=ev2_stored.size_bytes, checksum=ev2_stored.checksum, is_encrypted=True, is_active=True)
        db.add_all([ref_m, ev1_m, ev2_m])
        db.flush()

        person = Person(case_ref="CASE-SCOPE-1", display_name="Scoped Person", case_type="other", status="active", created_by=admin.id)
        db.add(person)
        db.flush()
        emb = FaceEmbedding(
            person_id=person.id,
            model_name="buffalo_l",
            model_version="buffalo_l:w600k_r50",
            dimension=512,
            detector_name="scrfd",
            detector_version="det_10g",
            alignment_spec="arcface_112_v1",
            embedding_normalization="l2",
            similarity_metric="cosine",
            det_score=0.95,
            source_media_id=ref_m.id,
            bbox_json={"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2},
            quality_json={"det_score": 0.95},
            vector_data=encrypt_biometric_bytes(b"\x00" * 16, settings),
            is_active=True,
            authorization_confirmed=True,
            enrolled_by=admin.id,
        )
        db.add(emb)
        ps1 = ProcessingSession(
            id="sess_allow",
            camera_id=cam1.id,
            source_type="CCTV",
            source_mode="RECORDED",
            status="completed",
            sample_fps=2.0,
            max_frame_side=960,
            started_by=admin.id,
        )
        ps2 = ProcessingSession(
            id="sess_hide",
            camera_id=cam2.id,
            source_type="CCTV",
            source_mode="RECORDED",
            status="completed",
            sample_fps=2.0,
            max_frame_side=960,
            started_by=admin.id,
        )
        db.add_all([ps1, ps2])
        db.flush()

        now = utc_now()
        det1 = Detection(
            person_id=person.id,
            case_ref_snapshot=person.case_ref,
            camera_id=cam1.id,
            location_id=loc1.id,
            camera_code_snapshot=cam1.camera_code,
            camera_name_snapshot=cam1.name,
            facility_snapshot=fac1.name,
            location_path_snapshot="Allowed Station / Gate 1",
            processing_session_id="sess_allow",
            event_time=now,
            first_seen_at=now,
            last_seen_at=now,
            timestamp_source="server_receive",
            ingested_at=now,
            similarity_score=0.72,
            threshold_used=0.55,
            model_name="buffalo_l",
            model_version="buffalo_l:w600k_r50",
            detector_version="det_10g",
            alignment_spec="arcface_112_v1",
            face_px=120.0,
            det_score=0.95,
            bbox_json={"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2},
            media_id=ev1_m.id,
            review_status="pending",
        )
        det2 = Detection(
            person_id=person.id,
            case_ref_snapshot=person.case_ref,
            camera_id=cam2.id,
            location_id=loc2.id,
            camera_code_snapshot=cam2.camera_code,
            camera_name_snapshot=cam2.name,
            facility_snapshot=fac2.name,
            location_path_snapshot="Restricted Mall / Atrium",
            processing_session_id="sess_hide",
            event_time=now,
            first_seen_at=now,
            last_seen_at=now,
            timestamp_source="server_receive",
            ingested_at=now,
            similarity_score=0.79,
            threshold_used=0.55,
            model_name="buffalo_l",
            model_version="buffalo_l:w600k_r50",
            detector_version="det_10g",
            alignment_spec="arcface_112_v1",
            face_px=120.0,
            det_score=0.95,
            bbox_json={"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2},
            media_id=ev2_m.id,
            review_status="verified",
        )
        db.add_all([det1, det2])
        db.flush()

        al1 = Alert(alert_type="potential_match", priority="elevated", status="open", camera_id=cam1.id, detection_id=det1.id)
        al2 = Alert(alert_type="potential_match", priority="elevated", status="open", camera_id=cam2.id, detection_id=det2.id)
        db.add_all([al1, al2])

        # Restricted operator allowed Cam 1 ONLY, stripped of all 4 granular permissions
        op_scoped = User(
            username="op_cam1_noperm",
            display_name="Scoped Zero Perms",
            password_hash=hash_password("ScopedStrong#2026"),
            role="operator",
            is_active=True,
            must_change_password=False,
            camera_scope="restricted",
        )
        # Restricted operator allowed Cam 1 ONLY, WITH all 4 permissions
        op_cam1_allperm = User(
            username="op_cam1_perm",
            display_name="Scoped Full Perms",
            password_hash=hash_password("ScopedStrong#2026"),
            role="operator",
            is_active=True,
            must_change_password=False,
            camera_scope="restricted",
        )
        db.add_all([op_scoped, op_cam1_allperm])
        db.flush()
        db.add_all([
            UserCameraAccess(user_id=op_scoped.id, camera_id=cam1.id),
            UserCameraAccess(user_id=op_cam1_allperm.id, camera_id=cam1.id),
            *[UserPermission(user_id=op_cam1_allperm.id, permission=p) for p in ALL_USER_PERMISSIONS],
        ])
        db.commit()
        ids = {
            "fac1": fac1.id,
            "fac2": fac2.id,
            "cam1": cam1.id,
            "cam2": cam2.id,
            "fp1": fp1.id,
            "fp2": fp2.id,
            "person": person.id,
            "det1": det1.id,
            "det2": det2.id,
            "al1": al1.id,
            "al2": al2.id,
            "op_noperm_id": op_scoped.id,
        }

    app = create_app(custom_settings=settings)
    app.dependency_overrides[get_db] = lambda: (yield from [SL()][0:])  # unused; override cleanly below

    def _override_db():
        s = SL()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db

    try:
        with TestClient(app) as client:
            tok_noperm = client.post("/api/auth/login", json={"username": "op_cam1_noperm", "password": "ScopedStrong#2026"}).json()["access_token"]
            hdr_noperm = {"Authorization": f"Bearer {tok_noperm}"}
            tok_perm = client.post("/api/auth/login", json={"username": "op_cam1_perm", "password": "ScopedStrong#2026"}).json()["access_token"]
            hdr_perm = {"Authorization": f"Bearer {tok_perm}"}

            # 1. Camera scope across REST: Cam 2 returns EXACT same 404 as 999999 (never 403)
            cams = client.get("/api/cameras", headers=hdr_perm).json()
            assert [c["id"] for c in cams] == [ids["cam1"]]
            assert client.get(f"/api/cameras/{ids['cam2']}", headers=hdr_perm).status_code == 404
            assert client.get("/api/cameras/999999", headers=hdr_perm).status_code == 404

            # Detections & review scoped
            dets = client.get("/api/detections", headers=hdr_perm).json()["items"]
            assert [d["id"] for d in dets] == [ids["det1"]]
            assert client.get(f"/api/detections/{ids['det2']}", headers=hdr_perm).status_code == 404
            assert client.post(f"/api/detections/{ids['det2']}/review", headers=hdr_perm, json={"decision": "rejected", "reason": "out of scope test"}).status_code == 404

            # Alerts scoped
            als = client.get("/api/alerts", headers=hdr_perm).json()["items"]
            assert [a["id"] for a in als] == [ids["al1"]]
            assert client.get(f"/api/alerts/{ids['al2']}", headers=hdr_perm).status_code == 404
            assert client.post(f"/api/alerts/{ids['al2']}/acknowledge", headers=hdr_perm, json={}).status_code == 404
            assert client.get("/api/alerts/summary", headers=hdr_perm).json()["open_total"] == 1

            # Facilities & Floor Plans scoped
            assert [f["id"] for f in client.get("/api/facilities", headers=hdr_perm).json()] == [ids["fac1"]]
            assert client.get(f"/api/facilities/{ids['fac2']}/locations", headers=hdr_perm).status_code == 404
            assert [p["id"] for p in client.get("/api/floor-plans", headers=hdr_perm).json()["plans"]] == [ids["fp1"]]
            assert client.get(f"/api/floor-plans/{ids['fp2']}/image", headers=hdr_perm).status_code == 404

            # Timeline & Map scoped + camera_scope_notice without hidden counts
            tl = client.get(f"/api/persons/{ids['person']}/timeline?status_filter=all", headers=hdr_perm).json()
            assert tl["total_matching_events"] == 1
            assert tl["camera_scope_notice"] == "Some results may be hidden by your camera access."
            assert "hidden_count" not in tl

            # Dashboard & Reports exclude Cam 2
            dash = client.get("/api/dashboard/summary", headers=hdr_perm).json()
            assert dash["kpis"]["cameras_total"] == 1
            assert dash["kpis"]["total_detections"] == 1
            rep_cam = client.get("/api/reports/camera", headers=hdr_perm).json()
            assert [r["camera_id"] for r in rep_cam["rows"]] == [ids["cam1"]]

            # Table-driven camera-scope HTTP + WebSocket sweep across every camera-scoped endpoint
            for scoped_method, allow_url, hide_url, missing_url, body in (
                ("GET", f"/api/cameras/{ids['cam1']}", f"/api/cameras/{ids['cam2']}", "/api/cameras/999999", None),
                ("GET", f"/api/cameras/{ids['cam1']}/processing/status", f"/api/cameras/{ids['cam2']}/processing/status", "/api/cameras/999999/processing/status", None),
                ("GET", f"/api/cameras/{ids['cam1']}/sessions", f"/api/cameras/{ids['cam2']}/sessions", "/api/cameras/999999/sessions", None),
                ("POST", f"/api/cameras/{ids['cam1']}/processing/stop", f"/api/cameras/{ids['cam2']}/processing/stop", "/api/cameras/999999/processing/stop", {}),
                ("POST", f"/api/cameras/{ids['cam1']}/viewer/offer", f"/api/cameras/{ids['cam2']}/viewer/offer", "/api/cameras/999999/viewer/offer", {"sdp": "v=0", "type": "offer"}),
                ("POST", f"/api/cameras/{ids['cam1']}/mobile/offer", f"/api/cameras/{ids['cam2']}/mobile/offer", "/api/cameras/999999/mobile/offer", {"sdp": "v=0", "type": "offer"}),
                ("GET", f"/api/detections/{ids['det1']}", f"/api/detections/{ids['det2']}", "/api/detections/999999", None),
                ("GET", f"/api/alerts/{ids['al1']}", f"/api/alerts/{ids['al2']}", "/api/alerts/999999", None),
                ("POST", f"/api/alerts/{ids['al1']}/resolve", f"/api/alerts/{ids['al2']}/resolve", "/api/alerts/999999/resolve", {"note": "resolved cleanly"}),
                ("GET", "/api/processing/sessions/sess_allow", "/api/processing/sessions/sess_hide", "/api/processing/sessions/sess_nonexistent", None),
                ("GET", f"/api/floor-plans/{ids['fp1']}/image", f"/api/floor-plans/{ids['fp2']}/image", "/api/floor-plans/999999/image", None),
            ):
                r_alw = client.request(scoped_method, allow_url, headers=hdr_perm, json=body)
                r_hid = client.request(scoped_method, hide_url, headers=hdr_perm, json=body)
                r_mis = client.request(scoped_method, missing_url, headers=hdr_perm, json=body)
                assert r_alw.status_code != 404, f"Allowed route returned 404: {scoped_method} {allow_url}"
                assert r_hid.status_code == 404, f"Hidden route leaked status {r_hid.status_code}: {scoped_method} {hide_url}"
                assert r_mis.status_code == 404
                assert r_hid.json() == r_mis.json(), f"404 body mismatch for {hide_url}"

            # Remaining scoped list/analytics/map/report/mobile endpoints exclude Cam 2
            assert client.get("/api/dashboard/series?hours=24", headers=hdr_perm).status_code == 200
            assert len(client.get("/api/processing/sessions", headers=hdr_perm).json()) == 1
            assert client.get("/api/processing/status", headers=hdr_perm).status_code == 200
            assert len(client.get("/api/detections/summary", headers=hdr_perm).json().get("by_camera", [])) <= 1
            assert client.get("/api/detections/review-stats", headers=hdr_perm).status_code == 200
            assert [c["camera_id"] for c in client.get("/api/timeline/cameras", headers=hdr_perm).json()["items"]] == [ids["cam1"]]
            assert client.get("/api/timeline/persons", headers=hdr_perm).status_code == 200
            assert len(client.get(f"/api/persons/{ids['person']}/timeline/map", headers=hdr_perm).json()["plans"]) == 1
            assert client.get("/api/reports/person", headers=hdr_perm).status_code == 200
            assert client.get("/api/reports/date", headers=hdr_perm).status_code == 200
            assert client.get("/api/reports/first-last", headers=hdr_perm).status_code == 200
            assert client.get("/api/mobile/cameras", headers=hdr_perm).json() == []  # cam1 is CCTV, cam2 is out-of-scope

            # WS notifications & status snapshot filtered by allowed_camera_ids
            ntk_perm = client.post("/api/ws-ticket", headers=hdr_perm, json={"purpose": "notifications"}).json()["ticket"]
            with client.websocket_connect(f"/ws/notifications?ticket={ntk_perm}") as ws_n:
                n_snap = ws_n.receive_json()
                assert n_snap["type"] == "snapshot"
                assert n_snap["summary"]["open_total"] == 1
                assert len(n_snap["latest_alerts"]) == 1
                assert n_snap["latest_alerts"][0]["camera_id"] == ids["cam1"]

            stk_perm = client.post("/api/ws-ticket", headers=hdr_perm, json={"purpose": "status"}).json()["ticket"]
            with client.websocket_connect(f"/ws/status?ticket={stk_perm}") as ws_s:
                s_snap = ws_s.receive_json()
                assert s_snap["type"] == "snapshot"
                assert ids["cam2"] not in {c["camera_id"] for c in s_snap["cameras"]}

            # Admin continues to see BOTH cameras & both alerts
            adm_tok = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
            adm_hdr = {"Authorization": f"Bearer {adm_tok}"}
            assert len(client.get("/api/cameras", headers=adm_hdr).json()) == 2
            assert client.get("/api/alerts/summary", headers=adm_hdr).json()["open_total"] == 2

            # WS ticket rejects out-of-scope frame/mobile tickets with 404
            assert client.post("/api/ws-ticket", headers=hdr_perm, json={"purpose": "frames", "camera_id": ids["cam2"]}).status_code == 404
            from types import SimpleNamespace

            op_perm_id = next(u["id"] for u in client.get("/api/users", headers=adm_hdr).json() if u["username"] == "op_cam1_perm")
            app.state.mobile_runtime.gateway._sessions["sess_mob_hide"] = SimpleNamespace(
                session_id="sess_mob_hide",
                user_id=op_perm_id,
                camera_id=ids["cam2"],
                state="active",
            )
            try:
                assert client.post("/api/ws-ticket", headers=hdr_perm, json={"purpose": "mobile", "session_id": "sess_mob_hide"}).status_code == 404
            finally:
                app.state.mobile_runtime.gateway._sessions.pop("sess_mob_hide", None)

            # 2. Granular permissions on op_noperm (403 PERMISSION_DENIED)
            r_ref = client.get(f"/api/persons/{ids['person']}/reference-image", headers=hdr_noperm)
            assert r_ref.status_code == 403 and r_ref.json()["error"]["code"] == "PERMISSION_DENIED"
            assert client.get(f"/api/persons/{ids['person']}/thumbnail", headers=hdr_noperm).status_code == 403
            r_ev = client.get(f"/api/detections/{ids['det1']}/evidence", headers=hdr_noperm)
            assert r_ev.status_code == 403
            # Second attempt throttled audit log (1 row per user+endpoint/5m)
            assert client.get(f"/api/detections/{ids['det1']}/evidence", headers=hdr_noperm).status_code == 403
            # Non-biometric metadata remains readable cleanly
            assert client.get("/api/persons", headers=hdr_noperm).status_code == 200
            assert client.get("/api/detections", headers=hdr_noperm).status_code == 200

            assert client.post("/api/persons", headers=hdr_noperm, json={"case_ref": "NO-PERM", "display_name": "N", "case_type": "other"}).status_code == 403
            assert client.patch(f"/api/persons/{ids['person']}", headers=hdr_noperm, json={"display_name": "Nope"}).status_code == 403
            assert client.post(f"/api/detections/{ids['det1']}/review", headers=hdr_noperm, json={"decision": "verified", "reason": "no perm"}).status_code == 403
            assert client.post(f"/api/cameras/{ids['cam1']}/processing/start", headers=hdr_noperm, json={}).status_code == 403

            with SL() as db:
                denied_audits = list(
                    db.scalars(
                        select(AuditLog).where(
                            AuditLog.user_id == ids["op_noperm_id"],
                            AuditLog.action == "PERMISSION_DENIED_BIOMETRIC_VIEW",
                        )
                    ).all()
                )
                assert len(denied_audits) == 3  # reference-image + thumbnail + 1 throttled detection/evidence (4 calls -> 3 rows)
    finally:
        engine.dispose()


def test_no_outbound_notification_channels_in_alerts_or_ws() -> None:
    """Prove alerts and notifications never import HTTP/SMTP client libraries and enforce human verification invariants."""
    from app.auth.access import HUMAN_VERIFICATION_NOTICE
    from app.services import alert_service, detection_service

    expected_notice = (
        "A candidate is not an identity decision and does not trigger police or security action. "
        "Follow your organisation's verification procedure."
    )
    assert alert_service.HUMAN_VERIFICATION_NOTICE == expected_notice
    assert detection_service.HUMAN_VERIFICATION_NOTICE == expected_notice
    assert HUMAN_VERIFICATION_NOTICE == expected_notice

    repo_root = Path(__file__).resolve().parents[2]
    for ui_rel in ("frontend/src/pages/AlertsPage.jsx", "frontend/src/components/DetectionDetailModal.jsx"):
        normalized_ui = " ".join((repo_root / ui_rel).read_text(encoding="utf-8").replace("&apos;", "'").split())
        assert expected_notice in normalized_ui, f"Human-verification disclaimer missing in {ui_rel}"

    backend_app = Path(__file__).resolve().parents[1] / "app"
    forbidden = {"requests", "httpx", "aiohttp", "smtplib", "urllib.request"}
    for rel in ("services/alert_service.py", "api/alerts.py", "services/status_hub.py", "api/ws.py"):
        tree = ast.parse((backend_app / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, f"{rel} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, f"{rel} imports {node.module}"

    # Only review_detection may assign verified/rejected outside tests
    ew_src = (backend_app / "services" / "analysis" / "event_writer.py").read_text(encoding="utf-8")
    assert 'review_status="verified"' not in ew_src and "review_status = 'verified'" not in ew_src
    assert 'review_status="rejected"' not in ew_src and "review_status = 'rejected'" not in ew_src
