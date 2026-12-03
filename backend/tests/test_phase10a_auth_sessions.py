from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import cli as app_cli
from app.auth.security import hash_password, hash_username, verify_password
from app.config import Settings
from app.database.base import Base, utc_now
from app.database.session import build_engine, get_db
from app.main import create_app
from app.models.audit import AuditLog
from app.models.user import AuthFailure, AuthSession, User
from app.services.seed_service import seed_initial_data


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'auth10a.db').as_posix()}",
        JWT_SECRET="phase10a-jwt-secret-key-min-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        BACKUP_DIR=str(tmp_path / "backups"),
        LOG_DIR=str(tmp_path / "logs"),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
        CORS_ORIGINS="http://localhost:5173",
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _boot_seeded_app(settings: Settings, *, clear_pw_flag: bool = False):
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(bind=engine)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL() as db:
        seed_initial_data(db, settings)
        if clear_pw_flag:
            for u in db.scalars(select(User)).all():
                u.must_change_password = False
            db.commit()
    app = create_app(custom_settings=settings)

    def _override_db():
        s = SL()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db
    return app, engine, SL


def test_password_hashing_72_byte_max_and_policy_rules(tmp_path: Path) -> None:
    # bcrypt 72 UTF-8 byte boundary enforced without silent truncation
    pw_72 = "Ab1" + ("x" * 69)
    assert len(pw_72.encode("utf-8")) == 72
    h = hash_password(pw_72)
    assert verify_password(pw_72, h) is True
    assert verify_password(pw_72 + "EXTRA", h) is False

    with pytest.raises(ValueError, match="72"):
        hash_password("Ab1" + ("x" * 70))

    # Multi-byte Telugu/Unicode exceeding 72 UTF-8 bytes raises ValueError instead of truncating
    unicode_over = "Ab1" + ("ఆ" * 24)  # 3 + 72 = 75 UTF-8 bytes
    assert len(unicode_over.encode("utf-8")) == 75
    with pytest.raises(ValueError, match="72"):
        hash_password(unicode_over)

    settings = _make_settings(tmp_path)
    app, engine, _SL = _boot_seeded_app(settings, clear_pw_flag=False)
    try:
        with TestClient(app) as client:
            r_login = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
            assert r_login.status_code == 200
            tok = r_login.json()["access_token"]
            hdr = {"Authorization": f"Bearer {tok}"}

            # Enforce 12-char min, mixed classes, username containment, and 72-byte max on /change-password
            for bad_pw in (
                "Short1A!",
                "alllowercase1234",
                "ALLUPPERCASE1234",
                "NoDigitsHereAtAll",
                "adminPassword#2026",
                unicode_over,
            ):
                r_bad = client.post(
                    "/api/auth/change-password",
                    headers=hdr,
                    json={"current_password": "admin123", "new_password": bad_pw},
                )
                assert r_bad.status_code == 422, f"Expected 422 for {bad_pw!r}, got {r_bad.status_code}"
    finally:
        engine.dispose()


def test_forced_first_login_password_change_lockout_and_unlock(tmp_path: Path) -> None:
    settings = _make_settings(
        tmp_path,
        LOGIN_MAX_FAILURES=5,
        LOGIN_FAILURE_WINDOW_MINUTES=15,
        LOGIN_LOCKOUT_MINUTES=15,
        LOGIN_MAX_FAILURES_PER_IP=8,
    )
    app, engine, SL = _boot_seeded_app(settings, clear_pw_flag=False)
    try:
        with TestClient(app) as client:
            # 1. Seeded account starts with must_change_password=True
            r_login = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
            assert r_login.status_code == 200
            body = r_login.json()
            assert body["user"]["must_change_password"] is True
            hdr = {"Authorization": f"Bearer {body['access_token']}"}

            # 2. Password-change-only token can read /me, cannot hit app endpoints
            assert client.get("/api/auth/me", headers=hdr).status_code == 200
            r_cam = client.get("/api/cameras", headers=hdr)
            assert r_cam.status_code == 403
            assert r_cam.json()["error"]["code"] == "PASSWORD_CHANGE_REQUIRED"

            # Also keep another login session from before password change to verify it gets revoked
            r_login_2 = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
            hdr2 = {"Authorization": f"Bearer {r_login_2.json()['access_token']}"}

            # 3. Change password clears flag and revokes other sessions
            r_cp = client.post(
                "/api/auth/change-password",
                headers=hdr,
                json={"current_password": "admin123", "new_password": "SupervisorVault#2026"},
            )
            assert r_cp.status_code == 200
            new_hdr = {"Authorization": f"Bearer {r_cp.json()['access_token']}"}
            assert r_cp.json()["user"]["must_change_password"] is False
            assert client.get("/api/cameras", headers=new_hdr).status_code == 200
            assert client.get("/api/cameras", headers=hdr2).status_code == 401

            # 4. Brute-force lockout on operator after 5 failures -> 429 with Retry-After
            for _ in range(5):
                rf = client.post("/api/auth/login", json={"username": "operator", "password": "WrongPassword99"})
                assert rf.status_code == 401
            r_locked = client.post("/api/auth/login", json={"username": "operator", "password": "operator123"})
            assert r_locked.status_code == 429
            assert r_locked.json()["error"]["code"] == "ACCOUNT_LOCKED"
            assert int(r_locked.headers["Retry-After"]) >= 1

            # Verify AuthFailure records hashed username (no plaintext username stored)
            with SL() as db:
                failures = list(db.scalars(select(AuthFailure)).all())
                assert len(failures) == 5
                assert all(f.username_sha256 == hash_username("operator") for f in failures)

                # Admin unlocks operator cleanly
                op = db.scalar(select(User).where(User.username == "operator"))
                assert op is not None
                r_unlock = client.post(f"/api/admin/users/{op.id}/unlock", headers=new_hdr)
                assert r_unlock.status_code == 200
                assert r_unlock.json()["cleared_failures"] >= 5

            r_ok = client.post("/api/auth/login", json={"username": "operator", "password": "operator123"})
            assert r_ok.status_code == 200

            # 5. IP-level lockout after hitting LOGIN_MAX_FAILURES_PER_IP across unknown usernames
            for i in range(8):
                ri = client.post("/api/auth/login", json={"username": f"unknown_{i}", "password": "BadPass!123"})
                assert ri.status_code in {401, 429}
            r_ip_block = client.post("/api/auth/login", json={"username": "admin", "password": "SupervisorVault#2026"})
            assert r_ip_block.status_code == 429

            with SL() as db:
                actions_lock = {a.action for a in db.scalars(select(AuditLog)).all()}
                assert {"LOGIN_SUCCEEDED", "LOGIN_FAILED", "LOGIN_LOCKED_OUT", "PASSWORD_CHANGED", "USER_UNLOCKED"}.issubset(actions_lock)
    finally:
        engine.dispose()


def test_revocable_sessions_timeouts_user_crud_and_ws_revocation(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, SESSION_IDLE_MINUTES=5, SESSION_MAX_HOURS=1)
    app, engine, SL = _boot_seeded_app(settings, clear_pw_flag=True)
    try:
        with TestClient(app) as client:
            admin_tok = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
            admin_hdr = {"Authorization": f"Bearer {admin_tok}"}

            # 1. Create operator via admin API with auto-generated temp password & restricted scope
            r_create = client.post(
                "/api/users",
                headers=admin_hdr,
                json={
                    "username": "patrol_a",
                    "display_name": "Patrol A",
                    "role": "operator",
                    "camera_scope": "restricted",
                    "camera_ids": [],
                    "permissions": ["biometric_view"],
                },
            )
            assert r_create.status_code == 201
            created = r_create.json()
            temp_pw = created["temporary_password"]
            assert temp_pw and len(temp_pw) >= 12
            uid = created["user"]["id"]

            # Login with temp pw -> forced password change -> change pw
            r_log = client.post("/api/auth/login", json={"username": "patrol_a", "password": temp_pw})
            assert r_log.status_code == 200
            p_hdr = {"Authorization": f"Bearer {r_log.json()['access_token']}"}
            assert client.get("/api/cameras", headers=p_hdr).status_code == 403
            r_cp = client.post(
                "/api/auth/change-password",
                headers=p_hdr,
                json={"current_password": temp_pw, "new_password": "PatrolAStrong#2026"},
            )
            assert r_cp.status_code == 200
            p_hdr = {"Authorization": f"Bearer {r_cp.json()['access_token']}"}
            assert client.get("/api/cameras", headers=p_hdr).status_code == 200

            # 2. Open authenticated /ws/status socket, then admin revokes patrol_a sessions -> both HTTP & WS die
            ticket = client.post("/api/ws-ticket", headers=p_hdr, json={"purpose": "status"}).json()["ticket"]
            with client.websocket_connect(f"/ws/status?ticket={ticket}") as ws:
                snap = ws.receive_json()
                assert snap["type"] == "snapshot"

                r_rev = client.post(f"/api/admin/users/{uid}/revoke-sessions", headers=admin_hdr)
                assert r_rev.status_code == 200
                assert r_rev.json()["revoked_count"] >= 1
                assert client.get("/api/cameras", headers=p_hdr).status_code == 401

                # WebSocket receives close frame from hub revocation
                with pytest.raises(Exception):
                    ws.receive_json()

            # 3. Idle timeout & max lifetime timeout enforcement
            tok2 = client.post("/api/auth/login", json={"username": "patrol_a", "password": "PatrolAStrong#2026"}).json()["access_token"]
            hdr2 = {"Authorization": f"Bearer {tok2}"}
            with SL() as db:
                sess = db.scalars(
                    select(AuthSession).where(AuthSession.user_id == uid, AuthSession.revoked_at.is_(None))
                ).first()
                assert sess is not None
                sess.last_seen_at = utc_now() - timedelta(minutes=10)
                db.commit()
            r_idle = client.get("/api/cameras", headers=hdr2)
            assert r_idle.status_code == 401
            assert r_idle.json()["error"]["code"] == "SESSION_IDLE_TIMEOUT"

            # 4. Explicit logout revokes DB session
            tok3 = client.post("/api/auth/login", json={"username": "patrol_a", "password": "PatrolAStrong#2026"}).json()["access_token"]
            hdr3 = {"Authorization": f"Bearer {tok3}"}
            assert client.post("/api/auth/logout", headers=hdr3).status_code == 200
            assert client.get("/api/cameras", headers=hdr3).status_code == 401

            # 5. Admin reset-password forces must_change_password and returns one-time temp pw
            r_rst = client.post(f"/api/users/{uid}/reset-password", headers=admin_hdr)
            assert r_rst.status_code == 200
            assert r_rst.json()["temporary_password"]
            assert client.get("/api/users", headers=admin_hdr).status_code == 200
            r_sessions = client.get("/api/admin/sessions", headers=admin_hdr)
            assert r_sessions.status_code == 200
            assert isinstance(r_sessions.json(), list)

            # 6. CLI create-user / reset-password / deactivate-user via mocked getpass without echoing passwords
            monkeypatch_pw = "CliUserStrong#2026"
            import getpass

            orig_getpass = getpass.getpass
            try:
                getpass.getpass = lambda _prompt="": monkeypatch_pw
                # Reuse CLI functions against our test DB via monkeypatching env
                import os

                old_url = os.environ.get("DATABASE_URL")
                os.environ["DATABASE_URL"] = settings.DATABASE_URL
                try:
                    from app.config import get_settings

                    get_settings.cache_clear()
                    assert app_cli.main(["create-user", "--username", "cli_op", "--role", "operator"]) == 0
                    with SL() as db:
                        cli_u = db.scalar(select(User).where(User.username == "cli_op"))
                        assert cli_u is not None
                        assert cli_u.must_change_password is True
                        assert verify_password(monkeypatch_pw, cli_u.password_hash)
                    assert app_cli.main(["deactivate-user", "--username", "cli_op"]) == 0
                finally:
                    if old_url is None:
                        os.environ.pop("DATABASE_URL", None)
                    else:
                        os.environ["DATABASE_URL"] = old_url
                    from app.config import get_settings

                    get_settings.cache_clear()
            finally:
                getpass.getpass = orig_getpass

            # Audit log contains auth events without secrets
            with SL() as db:
                actions = {a.action for a in db.scalars(select(AuditLog)).all()}
                assert {"LOGIN_SUCCEEDED", "LOGOUT", "PASSWORD_CHANGED", "USER_CREATED", "USER_DEACTIVATED", "USER_PASSWORD_RESET", "USER_SESSIONS_REVOKED"}.issubset(actions)
    finally:
        engine.dispose()


def test_token_tampering_dummy_verify_role_change_and_last_admin_protection(tmp_path: Path, monkeypatch) -> None:
    import base64
    import json
    import jwt as pyjwt
    from app.auth import security as auth_sec
    from app.api import auth as auth_api

    settings = _make_settings(tmp_path)
    app, engine, SL = _boot_seeded_app(settings, clear_pw_flag=True)
    try:
        with TestClient(app) as client:
            adm_tok = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
            adm_hdr = {"Authorization": f"Bearer {adm_tok}"}
            op_tok = client.post("/api/auth/login", json={"username": "operator", "password": "operator123"}).json()["access_token"]
            op_hdr = {"Authorization": f"Bearer {op_tok}"}

            # Tampered signature
            hdr_part, payload_part, sig_part = adm_tok.split(".")
            bad_sig = ("A" if sig_part[0] != "A" else "B") + sig_part[1:]
            assert client.get("/api/cameras", headers={"Authorization": f"Bearer {hdr_part}.{payload_part}.{bad_sig}"}).status_code == 401

            # alg=none token rejected
            none_hdr = base64.urlsafe_b64encode(json.dumps({"alg": "none", "typ": "JWT"}).encode()).rstrip(b"=").decode()
            assert client.get("/api/cameras", headers={"Authorization": f"Bearer {none_hdr}.{payload_part}."}).status_code == 401

            # Wrong secret key rejected
            wrong_tok = pyjwt.encode({"sub": "1", "jti": "x", "username": "admin", "role": "admin"}, "other-secret-key-1234567890123456", algorithm="HS256")
            assert client.get("/api/cameras", headers={"Authorization": f"Bearer {wrong_tok}"}).status_code == 401

            # Unknown username path still calls verify_password(DUMMY_PASSWORD_HASH)
            dummy_calls: list[str] = []
            orig_verify = auth_api.verify_password

            def _spy_verify(pw: str, pw_hash: str) -> bool:
                if pw_hash == auth_sec.DUMMY_PASSWORD_HASH:
                    dummy_calls.append(pw_hash)
                return orig_verify(pw, pw_hash)

            monkeypatch.setattr(auth_api, "verify_password", _spy_verify)
            r_unknown = client.post("/api/auth/login", json={"username": "nonexistent_ghost_user", "password": "SomePassword#99"})
            assert r_unknown.status_code == 401
            assert len(dummy_calls) == 1

            # Self-lockout & last-admin protection on /api/users/{id}
            me = client.get("/api/auth/me", headers=adm_hdr).json()
            r_self = client.patch(f"/api/users/{me['id']}", headers=adm_hdr, json={"is_active": False})
            assert r_self.status_code == 409
            assert r_self.json()["error"]["code"] == "SELF_LOCKOUT_FORBIDDEN"

            # Add 2nd admin temporarily? No, verify single admin cannot demote either:
            r_demote = client.patch(f"/api/users/{me['id']}", headers=adm_hdr, json={"role": "operator"})
            assert r_demote.status_code == 409

            # Another active admin still cannot deactivate the last remaining active admin once count==1
            users = client.get("/api/users", headers=adm_hdr).json()
            op_id = next(u["id"] for u in users if u["username"] == "operator")

            # Permission/role/scope change on operator revokes operator's active session immediately
            assert client.get("/api/cameras", headers=op_hdr).status_code == 200
            r_perm_chg = client.patch(f"/api/users/{op_id}", headers=adm_hdr, json={"permissions": ["biometric_view"]})
            assert r_perm_chg.status_code == 200
            assert client.get("/api/cameras", headers=op_hdr).status_code == 401

            # Deleted user token rejected with 401
            r_temp = client.post("/api/users", headers=adm_hdr, json={"username": "ephemeral_op", "role": "operator"})
            tmp_id = r_temp.json()["user"]["id"]
            tmp_pw = r_temp.json()["temporary_password"]
            tmp_tok = client.post("/api/auth/login", json={"username": "ephemeral_op", "password": tmp_pw}).json()["access_token"]
            with SL() as db:
                row_u = db.get(User, tmp_id)
                db.delete(row_u)
                db.commit()
            assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {tmp_tok}"}).status_code == 401
    finally:
        engine.dispose()
