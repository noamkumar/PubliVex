from __future__ import annotations

import getpass
import json
import logging
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from starlette.websockets import WebSocketDisconnect

from app import cli
from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine, get_db
from app.main import create_app, warn_if_multiple_workers
from app.models.audit import AuditLog
from app.models.camera import Camera
from app.models.mobile import StreamSession
from app.models.user import User
from app.services.seed_service import seed_initial_data
from tests.conftest import auth_header
from tests.test_mobile_gateway import FakeFrame, FakePeerConnection


def _valid_sdp(*, direction: str = "sendonly", extra: str = "", secret_marker: str = "") -> str:
    return (
        "v=0\r\n"
        "o=- 555 2 IN IP4 127.0.0.1\r\n"
        "s=-\r\n"
        "t=0 0\r\n"
        "m=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
        "c=IN IP4 0.0.0.0\r\n"
        f"a=ice-ufrag:ufrag{secret_marker}\r\n"
        f"a=ice-pwd:supersecreticepwd{secret_marker}1234\r\n"
        "a=candidate:1 1 udp 2122260223 127.0.0.1 50000 typ host\r\n"
        f"a={direction}\r\n"
        + extra
    )


def _setup_facility_and_mobile_camera(
    client: TestClient,
    admin_hdr: dict[str, str],
    *,
    code: str = "CAM-M01",
    source_type: str = "MOBILE",
    source_mode: str = "LIVE",
) -> tuple[int, int, int]:
    fac_resp = client.post(
        "/api/facilities",
        headers=admin_hdr,
        json={"name": f"Mobile Hub {code}", "facility_type": "custom"},
    )
    assert fac_resp.status_code in (200, 201), fac_resp.text
    fac_id = fac_resp.json()["id"]

    loc_resp = client.post(
        f"/api/facilities/{fac_id}/locations",
        headers=admin_hdr,
        json={"name": "Patrol Zone", "location_type": "zone"},
    )
    assert loc_resp.status_code in (200, 201), loc_resp.text
    loc_id = loc_resp.json()["id"]

    cam_payload: dict[str, Any] = {
        "camera_code": code,
        "name": f"Camera {code}",
        "source_type": source_type,
        "source_mode": source_mode,
        "facility_id": fac_id,
        "location_id": loc_id,
    }
    if source_type == "CCTV" and source_mode == "LIVE":
        cam_payload["protocol"] = "RTSP"
        cam_payload["stream_url"] = "rtsp://127.0.0.1:8554/stream"
    cam_resp = client.post("/api/cameras", headers=admin_hdr, json=cam_payload)
    assert cam_resp.status_code == 201, cam_resp.text
    return fac_id, loc_id, cam_resp.json()["id"]


def _patch_fake_gateway_pcs(app_ctx: dict[str, Any]) -> None:
    runtime = app_ctx["app"].state.mobile_runtime
    runtime.gateway._pc_factory = lambda ice_servers: FakePeerConnection(ice_servers)  # noqa: SLF001


def test_mobile_authorization_assignment_stream_active_and_release(app_ctx, caplog) -> None:
    _patch_fake_gateway_pcs(app_ctx)
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    runtime = app_ctx["app"].state.mobile_runtime

    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    _fac_id, _loc_id, cam_id = _setup_facility_and_mobile_camera(client, admin_hdr, code="CAM-M01")
    _, _, cctv_id = _setup_facility_and_mobile_camera(
        client, admin_hdr, code="CAM-C01", source_type="CCTV", source_mode="LIVE"
    )

    # RBAC: operator cannot list users, read/write operators, or release stream
    assert client.get("/api/users", headers=op_hdr).status_code == 403
    assert client.get(f"/api/cameras/{cam_id}/operators", headers=op_hdr).status_code == 403
    assert client.put(f"/api/cameras/{cam_id}/operators", headers=op_hdr, json={"user_ids": [2]}).status_code == 403
    assert client.post(f"/api/cameras/{cam_id}/release-stream", headers=op_hdr).status_code == 403

    # Unassigned operator rejected on offer + audit log has reason only, no SDP
    secret_sdp_marker = "TOPSECRET_SDP_MARKER_9911"
    unassigned = client.post(
        f"/api/cameras/{cam_id}/mobile/offer",
        headers=op_hdr,
        json={"sdp": _valid_sdp(secret_marker=secret_sdp_marker), "type": "offer"},
    )
    assert unassigned.status_code == 403
    assert unassigned.json()["error"]["code"] == "NOT_ASSIGNED"

    # CCTV camera rejected for mobile publish
    assert (
        client.post(
            f"/api/cameras/{cctv_id}/mobile/offer",
            headers=admin_hdr,
            json={"sdp": _valid_sdp(), "type": "offer"},
        ).status_code
        == 409
    )

    # Look up operator user ID via admin
    users = client.get("/api/users", headers=admin_hdr).json()
    op_user = next(u for u in users if u["username"] == "operator")
    admin_user = next(u for u in users if u["username"] == "admin")

    # Non-admin camera listing hides assigned_operators list, shows is_assigned_to_me
    op_list_before = client.get("/api/cameras", headers=op_hdr).json()
    m_before = next(c for c in op_list_before if c["id"] == cam_id)
    assert m_before["assigned_operators"] is None
    assert m_before["is_assigned_to_me"] is False

    # Assign operator
    assign_resp = client.put(
        f"/api/cameras/{cam_id}/operators",
        headers=admin_hdr,
        json={"user_ids": [op_user["id"]]},
    )
    assert assign_resp.status_code == 200
    assert [o["user_id"] for o in assign_resp.json()["operators"]] == [op_user["id"]]

    # Admin sees assigned_operators; operator sees /api/mobile/cameras and is_assigned_to_me
    admin_cam = client.get(f"/api/cameras/{cam_id}", headers=admin_hdr).json()
    assert len(admin_cam["assigned_operators"]) == 1
    my_mobile = client.get("/api/mobile/cameras", headers=op_hdr).json()
    assert [c["id"] for c in my_mobile] == [cam_id]

    # Audio SDP rejected cleanly without leaking SDP in error or logs
    with caplog.at_level(logging.DEBUG):
        audio_rej = client.post(
            f"/api/cameras/{cam_id}/mobile/offer",
            headers=op_hdr,
            json={
                "sdp": _valid_sdp(
                    extra="m=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=sendonly\r\n",
                    secret_marker=secret_sdp_marker,
                ),
                "type": "offer",
            },
        )
    assert audio_rej.status_code == 400
    assert audio_rej.json()["error"]["code"] == "AUDIO_NOT_ALLOWED"
    assert secret_sdp_marker not in audio_rej.text
    assert all(secret_sdp_marker not in rec.getMessage() for rec in caplog.records)

    # Assigned operator publishes offer -> starts connecting (not online until real frames!)
    offer_ok = client.post(
        f"/api/cameras/{cam_id}/mobile/offer",
        headers=op_hdr,
        json={"sdp": _valid_sdp(secret_marker=secret_sdp_marker), "type": "offer", "facing_mode": "environment"},
    )
    assert offer_ok.status_code == 200, offer_ok.text
    session_id = offer_ok.json()["session_id"]

    # Before frames arrive, test endpoint must NOT claim online
    test_conn = client.post(f"/api/cameras/{cam_id}/test", headers=admin_hdr)
    assert test_conn.status_code == 200
    assert test_conn.json()["status"] == "connecting"

    # Ingest real frames via app portal loop -> camera transitions to online
    async def _feed_two_frames() -> None:
        await runtime.gateway.ingest_frame(cam_id, FakeFrame(width=640, height=480, pts=100))
        await runtime.gateway.ingest_frame(cam_id, FakeFrame(width=640, height=480, pts=3100))

    client.portal.call(_feed_two_frames)

    live_cam = client.get(f"/api/cameras/{cam_id}", headers=op_hdr).json()
    assert live_cam["status"] == "online"
    assert live_cam["stream"]["state"] == "connected"
    assert live_cam["stream"]["frames_received"] == 2

    test_live = client.post(f"/api/cameras/{cam_id}/test", headers=admin_hdr)
    assert test_live.status_code == 200
    assert test_live.json()["status"] == "online"
    assert test_live.json()["details"]["width"] == 640

    # Changing source_type/mode while active returns 409 STREAM_ACTIVE
    patch_conflict = client.patch(
        f"/api/cameras/{cam_id}",
        headers=admin_hdr,
        json={"source_mode": "RECORDED"},
    )
    assert patch_conflict.status_code == 409
    assert patch_conflict.json()["error"]["code"] == "STREAM_ACTIVE"

    # Admin also assigned -> tries second concurrent publish -> 409 CAMERA_IN_USE
    client.put(
        f"/api/cameras/{cam_id}/operators",
        headers=admin_hdr,
        json={"user_ids": [op_user["id"], admin_user["id"]]},
    )
    second_pub = client.post(
        f"/api/cameras/{cam_id}/mobile/offer",
        headers=admin_hdr,
        json={"sdp": _valid_sdp(), "type": "offer"},
    )
    assert second_pub.status_code == 409
    assert second_pub.json()["error"]["code"] == "CAMERA_IN_USE"

    # Mobile WS control channel receives session_ended when admin releases stream
    t_resp = client.post(
        "/api/ws-ticket",
        headers=op_hdr,
        json={"purpose": "mobile", "session_id": session_id},
    )
    assert t_resp.status_code == 200
    ticket = t_resp.json()["ticket"]
    assert all(ticket not in rec.getMessage() for rec in caplog.records)

    with client.websocket_connect(f"/ws/mobile/{session_id}?ticket={ticket}") as mws:
        connected_msg = mws.receive_json()
        assert connected_msg["type"] == "connected"

        # Heartbeat is acknowledged but informational only
        mws.send_text(json.dumps({"type": "heartbeat"}))
        hb_ack = mws.receive_json()
        assert hb_ack["type"] == "heartbeat_ack"

        # Ticket replay must fail
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(f"/ws/mobile/{session_id}?ticket={ticket}"):
                pass

        # Admin releases active stream -> WS receives session_ended
        rel = client.post(f"/api/cameras/{cam_id}/release-stream", headers=admin_hdr)
        assert rel.status_code == 200
        assert rel.json()["released"] is True
        end_msg = mws.receive_json()
        assert end_msg["type"] == "session_ended"
        assert end_msg["reason"] == "admin_release"

    # Verify DB session and sanitized audit log
    with SessionLocal() as db:
        sess = db.scalar(select(StreamSession).where(StreamSession.id == session_id))
        assert sess is not None
        assert sess.status == "ended"
        assert sess.end_reason == "admin_release"

        audits = list(db.scalars(select(AuditLog)).all())
        serialized_audits = json.dumps([a.details for a in audits])
        assert secret_sdp_marker not in serialized_audits
        assert ticket not in serialized_audits


def _recv_camera_status_event(ws: Any, expected_event: str, *, max_messages: int = 12) -> dict[str, Any]:
    for _ in range(max_messages):
        msg = ws.receive_json()
        if msg.get("type") == "camera_status" and msg.get("event") == expected_event:
            return msg
    raise AssertionError(f"Expected camera_status event={expected_event!r}, timed out after {max_messages} messages")


def test_ws_origin_rejection_status_stream_disable_revoke_and_session_guard(app_ctx) -> None:
    _patch_fake_gateway_pcs(app_ctx)
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    runtime = app_ctx["app"].state.mobile_runtime

    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")
    _fac_id, _loc_id, cam_id = _setup_facility_and_mobile_camera(client, admin_hdr, code="CAM-M02")
    op_user = next(u for u in client.get("/api/users", headers=admin_hdr).json() if u["username"] == "operator")
    client.put(f"/api/cameras/{cam_id}/operators", headers=admin_hdr, json={"user_ids": [op_user["id"]]})

    # Disallowed Origin rejected before accept on /ws/status
    st_ticket = client.post("/api/ws-ticket", headers=op_hdr, json={"purpose": "status"}).json()["ticket"]
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/ws/status?ticket={st_ticket}",
            headers={"origin": "https://evil.example"},
        ):
            pass

    # Valid /ws/status ticket works cleanly (note: even failed disallowed-origin check happens before consume or after? Wait: origin check runs BEFORE consume_ticket!)
    with client.websocket_connect(f"/ws/status?ticket={st_ticket}") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot"
        assert any(c["camera_id"] == cam_id for c in snap["cameras"])

        # Publish -> frame -> status WS sees connecting then online
        s1 = client.post(
            f"/api/cameras/{cam_id}/mobile/offer",
            headers=op_hdr,
            json={"sdp": _valid_sdp(), "type": "offer"},
        ).json()["session_id"]
        msg_conn = ws.receive_json()
        assert msg_conn["status"] == "connecting"

        client.portal.call(lambda: runtime.gateway.ingest_frame(cam_id, FakeFrame(width=640, height=480, pts=1)))
        msg_live = ws.receive_json()
        assert msg_live["status"] == "online"

        # Disable camera -> stream ends with camera_disabled
        dis = client.post(f"/api/cameras/{cam_id}/disable", headers=admin_hdr)
        assert dis.status_code == 200
        assert dis.json()["status"] == "disabled"
        msg_dis = _recv_camera_status_event(ws, "session_ended")
        assert msg_dis["event"] == "session_ended"
        assert msg_dis["reason"] == "camera_disabled"

    with SessionLocal() as db:
        row1 = db.scalar(select(StreamSession).where(StreamSession.id == s1))
        assert row1 is not None and row1.end_reason == "camera_disabled"

    # Re-enable camera, start session 2, test removing assignment ends stream immediately
    assert client.post(f"/api/cameras/{cam_id}/enable", headers=admin_hdr).status_code == 200
    s2 = client.post(
        f"/api/cameras/{cam_id}/mobile/offer",
        headers=op_hdr,
        json={"sdp": _valid_sdp(), "type": "offer"},
    ).json()["session_id"]
    client.put(f"/api/cameras/{cam_id}/operators", headers=admin_hdr, json={"user_ids": []})
    with SessionLocal() as db:
        row2 = db.scalar(select(StreamSession).where(StreamSession.id == s2))
        assert row2 is not None and row2.end_reason == "assignment_revoked"

    # Re-assign, start session 3, deactivate user directly in DB -> SessionGuard ends it
    client.put(f"/api/cameras/{cam_id}/operators", headers=admin_hdr, json={"user_ids": [op_user["id"]]})
    s3 = client.post(
        f"/api/cameras/{cam_id}/mobile/offer",
        headers=op_hdr,
        json={"sdp": _valid_sdp(), "type": "offer"},
    ).json()["session_id"]
    with SessionLocal() as db:
        usr = db.scalar(select(User).where(User.id == op_user["id"]))
        assert usr is not None
        usr.is_active = False
        db.commit()

    ended_count = client.portal.call(runtime.session_guard.check_once)
    assert ended_count == 1
    with SessionLocal() as db:
        row3 = db.scalar(select(StreamSession).where(StreamSession.id == s3))
        assert row3 is not None and row3.end_reason == "operator_deactivated"


def test_rate_limit_startup_reconcile_shutdown_and_multiworker_warning(tmp_path: Path, caplog, monkeypatch) -> None:
    db_file = tmp_path / "reconcile.db"
    storage_dir = tmp_path / "storage"
    storage_dir.mkdir()
    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_DIR=str(storage_dir),
        SIGNALING_RATE_LIMIT_PER_MIN=3,
    )
    engine = build_engine(settings.DATABASE_URL)
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    with SessionLocal() as db:
        from tests.conftest import clear_test_must_change_password

        seed_initial_data(db, settings)
        clear_test_must_change_password(db)

    # First boot: create mobile camera & assign operator
    app1 = create_app(custom_settings=settings)
    app1.state.mobile_runtime.gateway._pc_factory = lambda ice: FakePeerConnection(ice)  # noqa: SLF001

    def override_get_db():
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    app1.dependency_overrides[get_db] = override_get_db

    with TestClient(app1) as client1:
        admin_hdr = auth_header(client1, "admin", "admin123")
        op_hdr = auth_header(client1, "operator", "operator123")
        _fac, _loc, cam_id = _setup_facility_and_mobile_camera(client1, admin_hdr, code="CAM-R01")
        op_user = next(u for u in client1.get("/api/users", headers=admin_hdr).json() if u["username"] == "operator")
        client1.put(f"/api/cameras/{cam_id}/operators", headers=admin_hdr, json={"user_ids": [op_user["id"]]})

        # Trigger active stream and keep running when TestClient exits -> server_shutdown
        s_shutdown = client1.post(
            f"/api/cameras/{cam_id}/mobile/offer",
            headers=op_hdr,
            json={"sdp": _valid_sdp(), "type": "offer"},
        ).json()["session_id"]

    with SessionLocal() as db:
        row_sd = db.scalar(select(StreamSession).where(StreamSession.id == s_shutdown))
        assert row_sd is not None and row_sd.end_reason == "server_shutdown"

        # Simulate stale unclosed crash row before next startup
        stale = StreamSession(
            id="stale-crash-session-1",
            camera_id=cam_id,
            user_id=op_user["id"],
            status="connected",
            frames_received=42,
            reconnect_count=0,
        )
        cam = db.scalar(select(Camera).where(Camera.id == cam_id))
        assert cam is not None
        cam.status = "online"
        db.add(stale)
        db.commit()

    # Multi-worker warning check + startup reconcile check
    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    app2 = create_app(custom_settings=settings)
    app2.state.mobile_runtime.gateway._pc_factory = lambda ice: FakePeerConnection(ice)  # noqa: SLF001
    app2.dependency_overrides[get_db] = override_get_db

    with caplog.at_level(logging.WARNING, logger="app.main"):
        with TestClient(app2) as client2:
            assert any("Multiple Uvicorn/ASGI workers" in r.getMessage() for r in caplog.records)
            with SessionLocal() as db:
                reconciled = db.scalar(select(StreamSession).where(StreamSession.id == "stale-crash-session-1"))
                assert reconciled is not None
                assert reconciled.status == "ended"
                assert reconciled.end_reason == "server_restart"
                cam_after = db.scalar(select(Camera).where(Camera.id == cam_id))
                assert cam_after is not None and cam_after.status == "offline"

            # Rate limit test (limit = 3 per min)
            op_hdr2 = auth_header(client2, "operator", "operator123")
            for idx in range(3):
                r = client2.post(
                    f"/api/cameras/{cam_id}/mobile/offer",
                    headers=op_hdr2,
                    json={"sdp": _valid_sdp(extra="m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"), "type": "offer"},
                )
                assert r.status_code == 400, f"call {idx} unexpected: {r.text}"
            limited = client2.post(
                f"/api/cameras/{cam_id}/mobile/offer",
                headers=op_hdr2,
                json={"sdp": _valid_sdp(), "type": "offer"},
            )
            assert limited.status_code == 429
            assert limited.json()["error"]["code"] == "RATE_LIMITED"

    assert warn_if_multiple_workers() == 4
    engine.dispose()


def test_cli_user_management_commands(tmp_path: Path, monkeypatch, capsys) -> None:
    db_file = tmp_path / "cli_users.db"
    engine = build_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    monkeypatch.setattr(cli, "get_session_factory", lambda: SessionLocal)

    passwords = iter(["short", "ValidPass123!", "ValidPass123!", "UpdatedPass123!", "UpdatedPass123!"])
    monkeypatch.setattr(getpass, "getpass", lambda _prompt="": next(passwords))

    # Too short rejected
    assert cli.main(["create-user", "--username", "field_op1", "--role", "operator"]) == 2
    # Valid create succeeds
    assert cli.main(["create-user", "--username", "field_op1", "--role", "operator"]) == 0
    assert cli.main(["list-users"]) == 0
    out = capsys.readouterr().out
    assert "field_op1" in out

    assert cli.main(["reset-password", "--username", "field_op1"]) == 0
    assert cli.main(["deactivate-user", "--username", "field_op1"]) == 0
    with SessionLocal() as db:
        usr = db.scalar(select(User).where(User.username == "field_op1"))
        assert usr is not None and usr.is_active is False
    engine.dispose()
