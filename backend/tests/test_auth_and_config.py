from __future__ import annotations

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.config import Settings, validate_security_settings
from app.main import create_app
from app.models.audit import AuditLog
from tests.conftest import auth_header


def test_startup_refuses_placeholder_secrets():
    bad_jwt = Settings(JWT_SECRET="change-me", SECRETS_ENCRYPTION_KEY="")
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        validate_security_settings(bad_jwt)

    bad_fernet = Settings(
        JWT_SECRET="a-very-long-valid-jwt-secret-key-123",
        SECRETS_ENCRYPTION_KEY="not-a-valid-fernet-key",
    )
    with pytest.raises(RuntimeError, match="SECRETS_ENCRYPTION_KEY"):
        validate_security_settings(bad_fernet)

    with pytest.raises(RuntimeError):
        with TestClient(create_app(bad_jwt)):
            pass

    from cryptography.fernet import Fernet

    k1 = Fernet.generate_key().decode()
    k2 = Fernet.generate_key().decode()
    bad_fps = Settings(
        JWT_SECRET="a-very-long-valid-jwt-secret-key-123",
        SECRETS_ENCRYPTION_KEY=k1,
        BIOMETRIC_ENCRYPTION_KEY=k2,
        DEFAULT_SAMPLE_FPS=30.0,
    )
    with pytest.raises(RuntimeError, match="DEFAULT_SAMPLE_FPS"):
        validate_security_settings(bad_fps)

    bad_transport = Settings(
        JWT_SECRET="a-very-long-valid-jwt-secret-key-123",
        SECRETS_ENCRYPTION_KEY=k1,
        BIOMETRIC_ENCRYPTION_KEY=k2,
        RTSP_TRANSPORT="quic",
    )
    with pytest.raises(RuntimeError, match="RTSP_TRANSPORT"):
        validate_security_settings(bad_transport)


def test_auth_login_and_rbac_enforcement(app_ctx):
    client = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]

    # Unauthenticated -> 401
    assert client.get("/api/cameras").status_code == 401
    assert client.get("/api/auth/me").status_code == 401

    # Login failure -> 401 generic error + audit row
    bad = client.post("/api/auth/login", json={"username": "admin", "password": "wrong-password"})
    assert bad.status_code == 401
    body = bad.json()
    assert body["error"]["code"] == "INVALID_CREDENTIALS"
    assert "password" not in str(body).lower() or "invalid username or password" in body["error"]["message"].lower()

    # Login ok for operator and admin
    op_hdr = auth_header(client, "operator", "operator123")
    admin_hdr = auth_header(client, "admin", "admin123")

    me_op = client.get("/api/auth/me", headers=op_hdr)
    assert me_op.status_code == 200
    me_data = me_op.json()
    assert me_data["username"] == "operator"
    assert me_data["role"] == "operator"
    assert sorted(me_data["permissions"]) == ["biometric_view", "enroll", "processing_control", "review"]
    assert me_data["camera_scope"]["type"] == "all"
    assert me_data["must_change_password"] is False
    assert me_data["deployment_mode"] == "demo"

    # Operator can GET cameras & facilities
    assert client.get("/api/cameras", headers=op_hdr).status_code == 200
    facs = client.get("/api/facilities", headers=op_hdr)
    assert facs.status_code == 200
    loc_id = facs.json()[0]["locations"][0]["id"]
    fac_id = facs.json()[0]["id"]

    # Operator gets 403 on write & test endpoints
    assert (
        client.post(
            "/api/cameras",
            headers=op_hdr,
            json={
                "camera_code": "CAM-901",
                "name": "Operator Attempt",
                "source_type": "MOBILE",
                "source_mode": "LIVE",
                "facility_id": fac_id,
                "location_id": loc_id,
            },
        ).status_code
        == 403
    )
    assert client.post("/api/facilities", headers=op_hdr, json={"name": "X", "facility_type": "mall"}).status_code == 403

    # Admin creates a camera -> operator still cannot PATCH/test/upload/enable/disable
    created = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-902",
            "name": "Admin Mobile Cam",
            "source_type": "MOBILE",
            "source_mode": "RECORDED",
            "facility_id": fac_id,
            "location_id": loc_id,
        },
    )
    assert created.status_code == 201
    cam_id = created.json()["id"]

    assert client.patch(f"/api/cameras/{cam_id}", headers=op_hdr, json={"name": "Hack"}).status_code == 403
    assert client.post(f"/api/cameras/{cam_id}/test", headers=op_hdr).status_code == 403
    assert client.post(f"/api/cameras/{cam_id}/disable", headers=op_hdr).status_code == 403
    assert (
        client.post(
            f"/api/cameras/{cam_id}/source-upload",
            headers=op_hdr,
            files={"file": ("clip.mp4", b"123", "video/mp4")},
        ).status_code
        == 403
    )

    with SessionLocal() as db:
        actions = [row.action for row in db.scalars(select(AuditLog)).all()]
        assert "LOGIN_FAILED" in actions
        assert "LOGIN_SUCCEEDED" in actions
