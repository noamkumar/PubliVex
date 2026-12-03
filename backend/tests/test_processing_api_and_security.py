from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import time
from typing import Any

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.database.base import Base
from app.database.session import build_engine, get_db
from app.main import create_app
from app.models.audit import AuditLog
from app.models.camera import Camera
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.seed_service import seed_initial_data
from camera_engine.common import find_executable
from sqlalchemy.orm import sessionmaker
from tests.conftest import auth_header


def _ffmpeg_or_skip() -> str:
    ff = find_executable("ffmpeg")
    if not ff:
        pytest.skip("ffmpeg not installed")
    return ff


def _make_sample_mp4(dest: Path, *, duration: float = 2.0, fps: int = 10, width: int = 320, height: int = 180) -> Path:
    ff = _ffmpeg_or_skip()
    subprocess.run(
        [
            ff,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size={width}x{height}:rate={fps}",
            "-t",
            str(duration),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(dest),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return dest


def _create_facility_and_location(client: TestClient, admin_hdr: dict[str, str], label: str = "Hub") -> tuple[int, int]:
    fac = client.post("/api/facilities", headers=admin_hdr, json={"name": label, "facility_type": "custom"})
    assert fac.status_code in (200, 201), fac.text
    fac_id = fac.json()["id"]
    loc = client.post(
        f"/api/facilities/{fac_id}/locations",
        headers=admin_hdr,
        json={"name": "Zone A", "location_type": "zone"},
    )
    assert loc.status_code in (200, 201), loc.text
    return fac_id, loc.json()["id"]


def test_processing_rbac_validation_and_prereqs(app_ctx, tmp_path: Path) -> None:
    client: TestClient = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")
    fac_id, loc_id = _create_facility_and_location(client, admin_hdr)

    # Unauthenticated rejected
    assert client.post("/api/cameras/1/processing/start", json={}).status_code == 401
    assert client.post("/api/cameras/1/processing/stop").status_code == 401

    # Disabled camera rejected (409)
    dis_cam = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-DIS-1",
            "name": "Disabled CCTV",
            "source_type": "CCTV",
            "source_mode": "LIVE",
            "facility_id": fac_id,
            "location_id": loc_id,
            "protocol": "RTSP",
            "stream_url": "rtsp://127.0.0.1:8554/a",
            "is_enabled": False,
        },
    ).json()
    r_dis = client.post(f"/api/cameras/{dis_cam['id']}/processing/start", headers=admin_hdr, json={})
    assert r_dis.status_code == 409
    assert r_dis.json()["error"]["code"] == "CAMERA_DISABLED"

    # Unassigned operator blocked on MOBILE (403)
    mob_cam = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-MOB-P5",
            "name": "Mobile Recorded Cam",
            "source_type": "MOBILE",
            "source_mode": "RECORDED",
            "facility_id": fac_id,
            "location_id": loc_id,
            "sample_fps": 3.0,
            "max_frame_side": 720,
        },
    ).json()
    assert mob_cam["source"]["sample_fps"] == 3.0
    assert mob_cam["source"]["max_frame_side"] == 720

    r_unassigned = client.post(
        f"/api/cameras/{mob_cam['id']}/processing/start",
        headers=op_hdr,
        json={"recording_time_unknown": True},
    )
    assert r_unassigned.status_code == 403
    assert r_unassigned.json()["error"]["code"] == "NOT_ASSIGNED"

    # Naive timestamp without timezone rejected (422)
    r_naive = client.post(
        f"/api/cameras/{mob_cam['id']}/processing/start",
        headers=admin_hdr,
        json={"recording_started_at": "2026-11-30T10:00:00"},
    )
    assert r_naive.status_code == 422

    # Recorded without recording_started_at OR recording_time_unknown -> 422 RECORDING_START_REQUIRED
    r_missing_ts = client.post(
        f"/api/cameras/{mob_cam['id']}/processing/start",
        headers=admin_hdr,
        json={},
    )
    assert r_missing_ts.status_code == 422
    assert r_missing_ts.json()["error"]["code"] == "RECORDING_START_REQUIRED"

    # Recorded without uploaded file -> 409 NO_MEDIA_UPLOADED
    r_no_media = client.post(
        f"/api/cameras/{mob_cam['id']}/processing/start",
        headers=admin_hdr,
        json={"recording_time_unknown": True},
    )
    assert r_no_media.status_code == 409
    assert r_no_media.json()["error"]["code"] == "NO_MEDIA_UPLOADED"

    # MOBILE+LIVE without active phone stream -> 409 MOBILE_STREAM_OFFLINE
    mob_live = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-MOB-OFF",
            "name": "Mobile Live Offline",
            "source_type": "MOBILE",
            "source_mode": "LIVE",
            "facility_id": fac_id,
            "location_id": loc_id,
        },
    ).json()
    r_off = client.post(f"/api/cameras/{mob_live['id']}/processing/start", headers=admin_hdr, json={})
    assert r_off.status_code == 409
    assert r_off.json()["error"]["code"] == "MOBILE_STREAM_OFFLINE"


def test_end_to_end_recorded_processing_frames_ws_and_status_ws(app_ctx, tmp_path: Path, caplog) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    storage_dir: Path = app_ctx["storage_dir"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")
    fac_id, loc_id = _create_facility_and_location(client, admin_hdr, "Station E2E")

    cam = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-E2E-REC",
            "name": "Platform Clip",
            "source_type": "CCTV",
            "source_mode": "RECORDED",
            "facility_id": fac_id,
            "location_id": loc_id,
            "sample_fps": 2.0,
            "max_frame_side": 480,
        },
    ).json()
    cam_id = cam["id"]

    sample_mp4 = _make_sample_mp4(tmp_path / "e2e_clip.mp4", duration=3.0, fps=10, width=640, height=360)
    with sample_mp4.open("rb") as fh:
        up = client.post(
            f"/api/cameras/{cam_id}/source-upload",
            headers=admin_hdr,
            files={"file": ("e2e_clip.mp4", fh, "video/mp4")},
        )
    assert up.status_code == 200, up.text
    files_before = {p.name for p in storage_dir.rglob("*") if p.is_file()}

    # Ticket security tests for /api/auth/ws-ticket
    tk_frames = client.post(
        "/api/auth/ws-ticket",
        headers=op_hdr,
        json={"purpose": "frames", "camera_id": cam_id},
    )
    assert tk_frames.status_code == 200, tk_frames.text
    ticket_val = tk_frames.json()["ticket"]

    # Wrong origin rejected BEFORE consume_ticket
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/frames/{cam_id}?ticket={ticket_val}", headers={"origin": "https://evil.example"}):
            pass

    st_ticket = client.post("/api/ws-ticket", headers=op_hdr, json={"purpose": "status"}).json()["ticket"]

    with client.websocket_connect(f"/ws/status?ticket={st_ticket}") as sws:
        snap = sws.receive_json()
        assert snap["type"] == "snapshot"
        assert any(c["camera_id"] == cam_id and "processing" in c for c in snap["cameras"])

        with client.websocket_connect(f"/ws/frames/{cam_id}?ticket={ticket_val}") as fws:
            init_msg = fws.receive_json()
            assert init_msg["type"] == "processing_status"

            # Replay same single-use ticket fails cleanly
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect(f"/ws/frames/{cam_id}?ticket={ticket_val}"):
                    pass

            # Operator starts CCTV+RECORDED processing cleanly (omitting playback_speed -> defaults to 0.0)
            started = client.post(
                f"/api/cameras/{cam_id}/processing/start",
                headers=op_hdr,
                json={
                    "recording_started_at": "2026-11-30T10:00:00Z",
                },
            )
            assert started.status_code == 200, started.text
            assert started.json()["playback_speed"] == 0.0
            sess_id = started.json()["id"]

            received_frames: list[tuple[dict, bytes]] = []
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                msg = fws.receive_json()
                if msg.get("type") == "frame_meta":
                    jpg_bytes = fws.receive_bytes()
                    assert jpg_bytes[:2] == b"\xff\xd8"
                    received_frames.append((msg, jpg_bytes))
                elif msg.get("type") == "processing_status" and msg.get("processing", {}).get("state") == "completed":
                    break

            assert len(received_frames) >= 4
            f0, f0_bytes = received_frames[0]
            assert f0["camera_id"] == cam_id
            assert f0["camera_code"] == "CAM-E2E-REC"
            assert f0["width"] == 480 and f0["height"] == 270
            assert f0["timestamp_known"] is True
            assert f0["timestamp_source"] == "recording_start"
            assert len(f0_bytes) > 100
            # Phase 5 hard rule: never send boxes, matches, or scores
            assert "boxes" not in f0 and "matches" not in f0 and "score" not in f0

    # Verify DB session completed cleanly with 0 dropped frames & no extra files stored
    with SessionLocal() as db:
        row = db.scalar(select(ProcessingSession).where(ProcessingSession.id == sess_id))
        assert row is not None
        assert row.status == "completed"
        assert row.end_reason == "eof"
        assert row.frames_sampled >= 4
        assert row.frames_dropped == 0
        assert row.ended_at is not None

    files_after = {p.name for p in storage_dir.rglob("*") if p.is_file()}
    assert files_before == files_after

    # /api/system/health reflects phase 10A
    h = client.get("/api/system/health")
    assert h.status_code == 200 and h.json()["phase"] == "10A"


def test_concurrency_limit_of_four_and_stop_disable_revocation_and_reconcile(
    app_ctx, tmp_path: Path, monkeypatch
) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")
    op_user = next(u for u in client.get("/api/users", headers=admin_hdr).json() if u["username"] == "operator")
    fac_id, loc_id = _create_facility_and_location(client, admin_hdr, "Scale Hub")

    # Note: MAX_ACTIVE_SOURCES=4 in camera registry, plus test creating 4 enabled cameras + 5th check:
    # We'll register 4 enabled cameras + upload a long slow-playing MP4 to keep sessions running smoothly!
    # Also temporarily raise MAX_ACTIVE_SOURCES on test settings? No! MAX_ACTIVE_SOURCES is 4 by default,
    # Wait: test duplicate start on same camera AND 4th concurrent + check MAX_CONCURRENT_PROCESSING=4 by configuring
    # a 5th enabled camera via settings override OR testing with a dedicated app at MAX_ACTIVE_SOURCES=5, MAX_CONCURRENT_PROCESSING=4!
    sample_mp4 = _make_sample_mp4(tmp_path / "slow_loop.mp4", duration=4.0, fps=5, width=320, height=180)
    limit_db = tmp_path / "limit5.db"
    settings_5 = app_ctx["settings"].model_copy(
        update={
            "DATABASE_URL": f"sqlite:///{limit_db.as_posix()}",
            "MAX_ACTIVE_SOURCES": 6,
            "MAX_CONCURRENT_PROCESSING": 4,
        }
    )

    engine = build_engine(settings_5.DATABASE_URL)
    Base.metadata.create_all(bind=engine)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL() as sdb:
        from tests.conftest import clear_test_must_change_password

        seed_initial_data(sdb, settings_5)
        clear_test_must_change_password(sdb)
    app5 = create_app(custom_settings=settings_5)

    def _override():
        db = SL()
        try:
            yield db
        finally:
            db.close()

    app5.dependency_overrides[get_db] = _override

    with TestClient(app5) as c5:
        ah = auth_header(c5, "admin", "admin123")
        oh = auth_header(c5, "operator", "operator123")
        f_id, l_id = _create_facility_and_location(c5, ah, "Limit Hub")

        cam_ids: list[int] = []
        for idx in range(5):
            cam = c5.post(
                "/api/cameras",
                headers=ah,
                json={
                    "camera_code": f"CAM-LIM-{idx+1}",
                    "name": f"Limit Cam {idx+1}",
                    "source_type": "MOBILE" if idx == 3 else "CCTV",
                    "source_mode": "RECORDED",
                    "facility_id": f_id,
                    "location_id": l_id,
                },
            ).json()
            cam_ids.append(cam["id"])
            with sample_mp4.open("rb") as fh:
                assert (
                    c5.post(
                        f"/api/cameras/{cam['id']}/source-upload",
                        headers=ah,
                        files={"file": ("clip.mp4", fh, "video/mp4")},
                    ).status_code
                    == 200
                )

        # Assign operator to MOBILE camera index 3
        c5.put(f"/api/cameras/{cam_ids[3]}/operators", headers=ah, json={"user_ids": [op_user["id"]]})

        # Start 4 simultaneous sessions
        for idx in range(4):
            hdr = oh if idx == 3 else ah
            r = c5.post(
                f"/api/cameras/{cam_ids[idx]}/processing/start",
                headers=hdr,
                json={"playback_speed": 0.25, "recording_time_unknown": True},
            )
            assert r.status_code == 200, r.text

        # Duplicate on camera 0 -> 409 ALREADY_PROCESSING
        dup = c5.post(
            f"/api/cameras/{cam_ids[0]}/processing/start",
            headers=ah,
            json={"playback_speed": 1.0, "recording_time_unknown": True},
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "ALREADY_PROCESSING"

        # 5th simultaneous session -> 409 PROCESSING_LIMIT_REACHED
        over = c5.post(
            f"/api/cameras/{cam_ids[4]}/processing/start",
            headers=ah,
            json={"playback_speed": 1.0, "recording_time_unknown": True},
        )
        assert over.status_code == 409
        assert over.json()["error"]["code"] == "PROCESSING_LIMIT_REACHED"

        # Revoke operator from camera 3 -> stops camera 3 processing cleanly!
        c5.put(f"/api/cameras/{cam_ids[3]}/operators", headers=ah, json={"user_ids": []})
        # Now 5th camera CAN start because slot 4 freed!
        ok5 = c5.post(
            f"/api/cameras/{cam_ids[4]}/processing/start",
            headers=ah,
            json={"playback_speed": 0.5, "recording_time_unknown": True},
        )
        assert ok5.status_code == 200, ok5.text

        # Disabling camera 0 stops its active processing session immediately
        dis0 = c5.post(f"/api/cameras/{cam_ids[0]}/disable", headers=ah)
        assert dis0.status_code == 200
        assert dis0.json()["processing"]["state"] == "idle"

        # Deactivating user who started camera 1 -> SessionGuard revokes active processing cleanly
        with SL() as db:
            adm = db.scalar(select(User).where(User.username == "admin"))
            assert adm is not None
            adm.is_active = False
            db.commit()
        rt5 = app5.state.mobile_runtime
        revoked_count = c5.portal.call(rt5.session_guard.check_once)
        assert revoked_count >= 1
        with SL() as db:
            adm = db.scalar(select(User).where(User.username == "admin"))
            assert adm is not None
            adm.is_active = True
            db.commit()

        # Cleanly stop remaining on exit
        for cid in cam_ids:
            c5.post(f"/api/cameras/{cid}/processing/stop", headers=ah)

    engine.dispose()


def test_rtsp_secret_never_leaks_and_startup_reconcile(tmp_path: Path, caplog) -> None:
    from cryptography.fernet import Fernet
    from app.config import Settings

    db_file = tmp_path / "sec_reconcile.db"
    st_dir = tmp_path / "storage"
    st_dir.mkdir(parents=True, exist_ok=True)
    secret_pw = "UltraSecretCameraPassword99!"

    cfg = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        STORAGE_DIR=str(st_dir),
        LIVE_RECONNECT_MAX_SECONDS=1.2,
        RTSP_OPEN_TIMEOUT_MS=500,
        RTSP_READ_TIMEOUT_MS=500,
    )
    engine = build_engine(cfg.DATABASE_URL)
    Base.metadata.create_all(bind=engine)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL() as db:
        from tests.conftest import clear_test_must_change_password

        seed_initial_data(db, cfg)
        clear_test_must_change_password(db)
        # Seed a stale crashed processing session from a prior run to verify startup reconcile
        from app.models.facility import Facility, Location

        fac = db.scalar(select(Facility))
        loc = db.scalar(select(Location))
        usr = db.scalar(select(User).where(User.username == "admin"))
        cam = Camera(
            camera_code="CAM-STALE",
            name="Stale Cam",
            source_type="CCTV",
            source_mode="LIVE",
            location_id=loc.id,
            is_enabled=True,
            status="configured",
        )
        db.add(cam)
        db.flush()
        db.add(
            ProcessingSession(
                id="stale-sess-1",
                camera_id=cam.id,
                source_type="CCTV",
                source_mode="LIVE",
                status="running",
                sample_fps=2.0,
                max_frame_side=960,
                started_by=usr.id,
            )
        )
        db.commit()

    app = create_app(custom_settings=cfg)

    def _over():
        db = SL()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _over

    with TestClient(app) as client:
        with SL() as db:
            stale_row = db.scalar(select(ProcessingSession).where(ProcessingSession.id == "stale-sess-1"))
            assert stale_row is not None
            assert stale_row.status == "stopped"
            assert stale_row.end_reason == "server_restart"

        ah = auth_header(client, "admin", "admin123")
        f_id, l_id = _create_facility_and_location(client, ah, "Secret Hub")
        rtsp_cam = client.post(
            "/api/cameras",
            headers=ah,
            json={
                "camera_code": "CAM-SEC-RTSP",
                "name": "Secret RTSP",
                "source_type": "CCTV",
                "source_mode": "LIVE",
                "facility_id": f_id,
                "location_id": l_id,
                "protocol": "RTSP",
                "stream_url": f"rtsp://camroot:{secret_pw}@127.0.0.1:19996/ch1",
            },
        ).json()

        r = client.post(f"/api/cameras/{rtsp_cam['id']}/processing/start", headers=ah, json={})
        assert r.status_code == 200
        # Wait for bounded live reconnect timeout (1.2s) -> error state
        deadline = time.monotonic() + 8.0
        final_status = None
        while time.monotonic() < deadline:
            st = client.get(f"/api/cameras/{rtsp_cam['id']}/processing/status", headers=ah).json()
            if st["latest_session"]["status"] == "failed":
                final_status = st
                break
            time.sleep(0.25)

        assert final_status is not None
        dump = json.dumps(final_status)
        assert secret_pw not in dump
        assert "camroot:" not in dump

        with SL() as db:
            audits = json.dumps([a.details for a in db.scalars(select(AuditLog)).all()])
            sess_rows = json.dumps([s.error_message for s in db.scalars(select(ProcessingSession)).all()])
            assert secret_pw not in audits
            assert secret_pw not in sess_rows
            assert "camroot:" not in audits

    assert secret_pw not in caplog.text
    engine.dispose()


def test_api_conformance_and_processing_settings_locked_during_session(app_ctx, tmp_path: Path) -> None:
    client: TestClient = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")
    fac_id, loc_id = _create_facility_and_location(client, admin_hdr, "API Site")

    def _collect_routes(routes):
        out = []
        for r in routes:
            if hasattr(r, "path"):
                out.append(r)
            elif hasattr(r, "original_router") and hasattr(r.original_router, "routes"):
                out.extend(_collect_routes(r.original_router.routes))
            elif hasattr(r, "router") and hasattr(r.router, "routes"):
                out.extend(_collect_routes(r.router.routes))
        return out

    route_paths = sorted(
        {
            f"{','.join(sorted(r.methods or []))} {r.path}"
            for r in _collect_routes(app_ctx["app"].routes)
            if "/processing" in getattr(r, "path", "")
        }
    )
    print(f"\nOBS registered_processing_routes={route_paths}")
    assert any("GET /api/processing/status" in r for r in route_paths)
    assert any("GET /api/processing/sessions/{session_id}" in r for r in route_paths)
    assert any("GET /api/processing/sessions" in r for r in route_paths)
    assert any("POST /api/cameras/{camera_id}/processing/start" in r for r in route_paths)
    assert any("POST /api/cameras/{camera_id}/processing/stop" in r for r in route_paths)
    assert any("GET /api/cameras/{camera_id}/processing/status" in r for r in route_paths)
    assert any("PATCH /api/cameras/{camera_id}/processing-settings" in r for r in route_paths)

    cam = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-API-1",
            "name": "API Config Cam",
            "source_type": "CCTV",
            "source_mode": "RECORDED",
            "facility_id": fac_id,
            "location_id": loc_id,
        },
    ).json()
    cid = cam["id"]

    # Operator blocked on PATCH processing-settings; Admin succeeds when idle
    assert (
        client.patch(
            f"/api/cameras/{cid}/processing-settings",
            headers=op_hdr,
            json={"sample_fps": 4.0},
        ).status_code
        == 403
    )
    patched = client.patch(
        f"/api/cameras/{cid}/processing-settings",
        headers=admin_hdr,
        json={"sample_fps": 5.0, "max_frame_side": 720},
    )
    assert patched.status_code == 200
    assert patched.json()["source"]["sample_fps"] == 5.0
    assert patched.json()["source"]["max_frame_side"] == 720

    # Overview GET /api/processing/status
    all_st = client.get("/api/processing/status", headers=op_hdr)
    assert all_st.status_code == 200
    assert any(c["camera_id"] == cid for c in all_st.json()["cameras"])

    # Unknown session detail -> 404
    assert client.get("/api/processing/sessions/does-not-exist", headers=op_hdr).status_code == 404

    # Upload & start slowly so we test locking settings while session active
    mp4 = _make_sample_mp4(tmp_path / "lock_clip.mp4", duration=4.0, fps=5, width=320, height=180)
    with mp4.open("rb") as fh:
        assert (
            client.post(
                f"/api/cameras/{cid}/source-upload",
                headers=admin_hdr,
                files={"file": ("clip.mp4", fh, "video/mp4")},
            ).status_code
            == 200
        )

    st = client.post(
        f"/api/cameras/{cid}/processing/start",
        headers=admin_hdr,
        json={"playback_speed": 0.25, "recording_time_unknown": True},
    )
    assert st.status_code == 200
    sess_id = st.json()["id"]

    # Settings locked with 409 PROCESSING_ACTIVE on both PATCH processing-settings and PATCH camera
    locked1 = client.patch(
        f"/api/cameras/{cid}/processing-settings",
        headers=admin_hdr,
        json={"sample_fps": 2.0},
    )
    assert locked1.status_code == 409
    assert locked1.json()["error"]["code"] == "PROCESSING_ACTIVE"

    locked2 = client.patch(f"/api/cameras/{cid}", headers=admin_hdr, json={"max_frame_side": 640})
    assert locked2.status_code == 409
    assert locked2.json()["error"]["code"] == "PROCESSING_ACTIVE"

    # Session detail lookup returns active session
    detail = client.get(f"/api/processing/sessions/{sess_id}", headers=op_hdr)
    assert detail.status_code == 200
    assert detail.json()["id"] == sess_id

    client.post(f"/api/cameras/{cid}/processing/stop", headers=admin_hdr)


def test_rtsp_credential_isolation_across_cmdline_env_logs_stdio_db_and_api(tmp_path: Path, caplog) -> None:
    import logging
    from cryptography.fernet import Fernet
    import psutil
    from app.config import Settings

    fake_pwd = "TopSecretRtspPassword_7788!"
    fake_usr = "secret_operator_usr"
    db_file = tmp_path / "cred_audit.db"
    st_dir = tmp_path / "storage"
    st_dir.mkdir(parents=True, exist_ok=True)

    cfg = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        STORAGE_DIR=str(st_dir),
        LIVE_RECONNECT_MAX_SECONDS=3.0,
        RTSP_OPEN_TIMEOUT_MS=800,
        RTSP_READ_TIMEOUT_MS=800,
    )
    engine = build_engine(cfg.DATABASE_URL)
    Base.metadata.create_all(bind=engine)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL() as sdb:
        from tests.conftest import clear_test_must_change_password

        seed_initial_data(sdb, cfg)
        clear_test_must_change_password(sdb)
    app = create_app(custom_settings=cfg)

    def _over():
        db = SL()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _over
    caplog.set_level(logging.DEBUG)

    observed_cmdline: list[str] = []
    observed_env: dict[str, str] = {}

    with TestClient(app) as client:
        ah = auth_header(client, "admin", "admin123")
        f_id, l_id = _create_facility_and_location(client, ah, "Cred Site")
        cam = client.post(
            "/api/cameras",
            headers=ah,
            json={
                "camera_code": "CAM-CRED-ISO",
                "name": "Credential Isolated RTSP",
                "source_type": "CCTV",
                "source_mode": "LIVE",
                "facility_id": f_id,
                "location_id": l_id,
                "protocol": "RTSP",
                "stream_url": f"rtsp://{fake_usr}:{fake_pwd}@127.0.0.1:19995/secretpath",
            },
        ).json()

        r_start = client.post(f"/api/cameras/{cam['id']}/processing/start", headers=ah, json={})
        assert r_start.status_code == 200
        sess_id = r_start.json()["id"]

        # Inspect running child cmdline & environ while child worker is alive
        st = client.get(f"/api/cameras/{cam['id']}/processing/status", headers=ah).json()
        wpid = st["processing"].get("worker_pid")
        if wpid and psutil.pid_exists(wpid):
            p = psutil.Process(wpid)
            observed_cmdline = p.cmdline()
            observed_env = dict(p.environ())

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            cur = client.get(f"/api/processing/sessions/{sess_id}", headers=ah).json()
            if cur["status"] in {"failed", "stopped"}:
                break
            time.sleep(0.2)

        api_dumps = json.dumps(
            [
                r_start.json(),
                client.get(f"/api/cameras/{cam['id']}", headers=ah).json(),
                client.get("/api/processing/status", headers=ah).json(),
                client.get(f"/api/processing/sessions/{sess_id}", headers=ah).json(),
            ]
        )

        with SL() as db:
            audits_dump = json.dumps([a.details for a in db.scalars(select(AuditLog)).all()])
            sessions_dump = json.dumps(
                [
                    {"error": s.error_message, "reason": s.end_reason}
                    for s in db.scalars(select(ProcessingSession)).all()
                ]
            )

    # Also verify direct spawned ingest_worker stdio capture produces 0 bytes with secret
    child_stdio = subprocess.run(
        [
            find_executable("python") or str((Path(__file__).resolve().parents[1] / ".venv" / "Scripts" / "python.exe")),
            "-c",
            "from multiprocessing import Pipe; import threading; "
            "from camera_engine.ingest_worker import ingest_worker_main; "
            "p, c = Pipe(); "
            "p.send({'cmd':'start','camera_id':1,'camera_code':'X','source_type':'CCTV','source_mode':'LIVE',"
            f"'session_id':'x','sample_fps':2.0,'max_frame_side':320,'protocol':'RTSP','url':'rtsp://{fake_usr}:{fake_pwd}@127.0.0.1:19995/s',"
            f"'username':'{fake_usr}','password':'{fake_pwd}','open_timeout_ms':500,'read_timeout_ms':500,'rtsp_transport':'tcp','live_reconnect_max_seconds':0.6}}); "
            "ingest_worker_main(c)",
        ],
        cwd=str(Path(__file__).resolve().parents[2]),
        capture_output=True,
        text=True,
    )

    for haystack_name, haystack in (
        ("cmdline", " ".join(observed_cmdline)),
        ("environ", json.dumps(observed_env)),
        ("caplog", caplog.text),
        ("child_stdout", child_stdio.stdout),
        ("child_stderr", child_stdio.stderr),
        ("audit_logs", audits_dump),
        ("processing_sessions", sessions_dump),
        ("api_responses", api_dumps),
    ):
        assert fake_pwd not in haystack, f"Password leaked in {haystack_name}"
        assert fake_usr not in haystack, f"Username leaked in {haystack_name}"

    engine.dispose()


def test_recording_start_timestamp_validation_future_pre1990_and_timezone_utc(app_ctx, tmp_path: Path) -> None:
    from datetime import timedelta

    client: TestClient = app_ctx["client"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    fac_id, loc_id = _create_facility_and_location(client, admin_hdr, "TS Validation Hub")

    cam = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-TS-VAL",
            "name": "TS Validation Cam",
            "source_type": "CCTV",
            "source_mode": "RECORDED",
            "facility_id": fac_id,
            "location_id": loc_id,
        },
    ).json()
    cid = cam["id"]

    clip = _make_sample_mp4(tmp_path / "ts_val.mp4", duration=2.0, fps=5, width=320, height=180)
    with clip.open("rb") as fh:
        assert (
            client.post(
                f"/api/cameras/{cid}/source-upload",
                headers=admin_hdr,
                files={"file": ("ts_val.mp4", fh, "video/mp4")},
            ).status_code
            == 200
        )

    # 1) Pre-1990 rejected (422)
    r_pre = client.post(
        f"/api/cameras/{cid}/processing/start",
        headers=admin_hdr,
        json={"recording_started_at": "1989-12-31T23:59:59Z"},
    )
    assert r_pre.status_code == 422

    # 2) More than RECORDING_START_MAX_FUTURE_MINUTES in future rejected (422 RECORDING_TIME_FUTURE)
    too_future = (datetime.now(timezone.utc) + timedelta(minutes=settings.RECORDING_START_MAX_FUTURE_MINUTES + 10)).isoformat()
    r_fut = client.post(
        f"/api/cameras/{cid}/processing/start",
        headers=admin_hdr,
        json={"recording_started_at": too_future},
    )
    assert r_fut.status_code == 422
    assert r_fut.json()["error"]["code"] == "RECORDING_TIME_FUTURE"

    # 3) Timezone offset (+05:30) converted to UTC cleanly
    r_tz = client.post(
        f"/api/cameras/{cid}/processing/start",
        headers=admin_hdr,
        json={"recording_started_at": "2026-11-30T10:00:00+05:30", "playback_speed": 4.0},
    )
    assert r_tz.status_code == 200, r_tz.text
    assert r_tz.json()["recording_started_at"] == "2026-11-30T04:30:00Z"
    client.post(f"/api/cameras/{cid}/processing/stop", headers=admin_hdr)

    # 4) Missing file on disk (deleted after upload) -> 409 VIDEO_FILE_MISSING
    for p in app_ctx["storage_dir"].glob("*"):
        if p.is_file():
            p.unlink()
    r_missing_disk = client.post(
        f"/api/cameras/{cid}/processing/start",
        headers=admin_hdr,
        json={"recording_time_unknown": True},
    )
    assert r_missing_disk.status_code == 409
    assert r_missing_disk.json()["error"]["code"] == "VIDEO_FILE_MISSING"


def test_ws_frames_ticket_errors_wrong_purpose_wrong_camera_expired_and_viewer_cap_429(app_ctx) -> None:
    client: TestClient = app_ctx["client"]
    runtime = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")
    fac_id, loc_id = _create_facility_and_location(client, admin_hdr, "WS Security Hub")

    cam1 = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-WS-1",
            "name": "WS Cam 1",
            "source_type": "CCTV",
            "source_mode": "LIVE",
            "facility_id": fac_id,
            "location_id": loc_id,
            "protocol": "RTSP",
            "stream_url": "rtsp://127.0.0.1:8554/ws1",
        },
    ).json()["id"]
    cam2 = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-WS-2",
            "name": "WS Cam 2",
            "source_type": "CCTV",
            "source_mode": "LIVE",
            "facility_id": fac_id,
            "location_id": loc_id,
            "protocol": "RTSP",
            "stream_url": "rtsp://127.0.0.1:8554/ws2",
        },
    ).json()["id"]

    # Wrong purpose: status ticket on /ws/frames -> rejected; frames ticket on /ws/status -> rejected
    st_tk = client.post("/api/auth/ws-ticket", headers=op_hdr, json={"purpose": "status"}).json()["ticket"]
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/frames/{cam1}?ticket={st_tk}"):
            pass

    fr_tk = client.post("/api/auth/ws-ticket", headers=op_hdr, json={"purpose": "frames", "camera_id": cam1}).json()[
        "ticket"
    ]
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/status?ticket={fr_tk}"):
            pass

    # Wrong camera_id on /ws/frames -> rejected
    fr_tk2 = client.post("/api/auth/ws-ticket", headers=op_hdr, json={"purpose": "frames", "camera_id": cam1}).json()[
        "ticket"
    ]
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/frames/{cam2}?ticket={fr_tk2}"):
            pass

    # Expired frames ticket -> rejected
    now_clock = {"t": 100.0}
    orig_clock = runtime.frame_hub._clock  # noqa: SLF001
    runtime.frame_hub._clock = lambda: now_clock["t"]  # noqa: SLF001
    try:
        exp_tk = client.post(
            "/api/auth/ws-ticket",
            headers=op_hdr,
            json={"purpose": "frames", "camera_id": cam1},
        ).json()["ticket"]
        now_clock["t"] = 100.0 + runtime.settings.WS_TICKET_TTL_SECONDS + 5.0
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(f"/ws/frames/{cam1}?ticket={exp_tk}"):
                pass
    finally:
        runtime.frame_hub._clock = orig_clock  # noqa: SLF001

    # Viewer cap reached -> /api/auth/ws-ticket returns 429 TOO_MANY_VIEWERS
    orig_max = runtime.settings.MAX_VIEWER_CONNECTIONS
    runtime.settings.MAX_VIEWER_CONNECTIONS = 2
    try:
        tk_a = client.post("/api/auth/ws-ticket", headers=op_hdr, json={"purpose": "frames", "camera_id": cam1}).json()["ticket"]
        tk_b = client.post("/api/auth/ws-ticket", headers=op_hdr, json={"purpose": "frames", "camera_id": cam1}).json()["ticket"]
        with client.websocket_connect(f"/ws/frames/{cam1}?ticket={tk_a}"):
            with client.websocket_connect(f"/ws/frames/{cam1}?ticket={tk_b}"):
                over = client.post(
                    "/api/auth/ws-ticket",
                    headers=op_hdr,
                    json={"purpose": "frames", "camera_id": cam1},
                )
                assert over.status_code == 429
                assert over.json()["error"]["code"] == "TOO_MANY_VIEWERS"
    finally:
        runtime.settings.MAX_VIEWER_CONNECTIONS = orig_max


