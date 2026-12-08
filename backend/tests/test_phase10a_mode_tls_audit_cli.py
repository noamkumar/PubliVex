from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import threading
import time

from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
import uvicorn

from app import cli as app_cli
from app.auth.security import hash_password
from app.config import Settings, validate_security_settings
from app.database.base import Base, utc_now
from app.database.session import build_engine, get_db
from app.main import create_app
from app.models.audit import AuditLog
from app.models.camera import Camera
from app.models.detection import SystemSetting
from app.models.facility import Facility, Location
from app.models.processing import ProcessingSession
from app.models.user import User
from app.serve import validate_serve_environment
from app.services.analysis.settings_store import MATCHING_CALIBRATION_KEY
from app.services.audit_service import AUDIT_ACTION_CATALOG, sanitize_log_text
from app.services.seed_service import seed_initial_data


def _write_test_cert_pair(cert_path: Path, key_path: Path, *, days_offset: int = 90) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = utc_now()
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    not_before = now - timedelta(days=30 if days_offset < 0 else 1)
    not_after = now + timedelta(days=days_offset)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def test_operational_mode_gates_authorization_crud_and_cli_refusal(tmp_path: Path, monkeypatch) -> None:
    settings = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'op10a.db').as_posix()}",
        JWT_SECRET="phase10a-op-jwt-secret-key-at-least-32",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        LOG_DIR=str(tmp_path / "logs"),
        DEPLOYMENT_MODE="operational",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
    )
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(bind=engine)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    # 1. Refuses startup while default password or calibration missing
    with SL() as db:
        seed_initial_data(db, settings)
    app_bad = create_app(custom_settings=settings)
    with pytest.raises(RuntimeError, match="Operational mode startup refused"):
        with TestClient(app_bad):
            pass

    # Rotate passwords & record calibration -> startup succeeds
    with SL() as db:
        for u in db.scalars(select(User)).all():
            u.password_hash = hash_password(f"StrongOp#{u.username}2026")
            u.must_change_password = False
        fac = Facility(name="Op Station", facility_type="station")
        db.add(fac)
        db.flush()
        loc = Location(facility_id=fac.id, name="Platform 1", location_type="zone", is_active=True)
        db.add(loc)
        db.flush()
        cam = Camera(
            camera_code="CAM-OP-1",
            name="Op Cam",
            source_type="CCTV",
            source_mode="RECORDED",
            location_id=loc.id,
            is_enabled=True,
            status="configured",
        )
        db.add(cam)
        db.add(
            SystemSetting(
                key=MATCHING_CALIBRATION_KEY,
                value_json={"genuine_comparisons": 12, "impostor_comparisons": 24, "eer_threshold": 0.54},
            )
        )
        db.commit()
        fac_id, cam_id = fac.id, cam.id

    # Non-loopback without TLS refused in operational mode even with ALLOW_INSECURE_LAN=True
    op_non_loopback = settings.model_copy(update={"HOST": "0.0.0.0", "ALLOW_INSECURE_LAN": True})
    app_lan_bad = create_app(custom_settings=op_non_loopback)
    with pytest.raises(RuntimeError, match="non-loopback"):
        with TestClient(app_lan_bad):
            pass

    app = create_app(custom_settings=settings)

    def _override_db():
        s = SL()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db

    class _FakeStreamManager:
        def __init__(self) -> None:
            self.stopped: list[tuple[int, str]] = []
            self.active: dict[int, tuple[str, int]] = {}

        def active_camera_ids(self) -> list[int]:
            return list(self.active.keys())

        def get_session_owner(self, cid: int) -> tuple[str, int] | None:
            return self.active.get(cid)

        async def stop_session(self, cid: int, *, reason: str = "stopped"):
            self.stopped.append((cid, reason))
            info = self.active.pop(cid, None)
            return {"session_id": info[0] if info else "fake", "reason": reason}

        def health_snapshot(self) -> dict:
            return {"active_sessions": len(self.active)}

    try:
        with TestClient(app) as client:
            adm_tok = client.post("/api/auth/login", json={"username": "admin", "password": "StrongOp#admin2026"}).json()["access_token"]
            hdr = {"Authorization": f"Bearer {adm_tok}"}

            # Processing blocked without active authorization record
            r_proc = client.post(f"/api/cameras/{cam_id}/processing/start", headers=hdr, json={})
            assert r_proc.status_code == 403
            assert r_proc.json()["error"]["code"] == "AUTHORIZATION_RECORD_REQUIRED"

            # Create authorization > 365 days rejected
            t0 = utc_now() - timedelta(minutes=5)
            r_too_long = client.post(
                "/api/authorization-records",
                headers=hdr,
                json={
                    "facility_id": fac_id,
                    "purpose": "Extended unlawful window",
                    "legal_basis_ref": "AUTH-TOO-LONG",
                    "authorizing_organization": "Board",
                    "valid_from": t0.isoformat().replace("+00:00", "Z"),
                    "valid_until": (t0 + timedelta(days=366)).isoformat().replace("+00:00", "Z"),
                },
            )
            assert r_too_long.status_code == 422

            # Create valid 5-day authorization (flagged expiring_soon <= 7 days)
            r_authz = client.post(
                "/api/authorization-records",
                headers=hdr,
                json={
                    "facility_id": fac_id,
                    "purpose": "Authorized incident monitoring",
                    "legal_basis_ref": "AUTH-2026-VALID",
                    "authorizing_organization": "Oversight Authority",
                    "valid_from": t0.isoformat().replace("+00:00", "Z"),
                    "valid_until": (t0 + timedelta(days=5)).isoformat().replace("+00:00", "Z"),
                },
            )
            assert r_authz.status_code == 201
            rec = r_authz.json()
            assert rec["expiring_soon"] is True

            # Report header includes operational mode & authorization ref
            rep = client.get("/api/reports/camera", headers=hdr).json()
            assert rep["header"]["deployment_mode"] == "operational"
            assert rep["header"]["mode_banner"] is None
            assert rep["header"]["authorization_references"][0]["legal_basis_ref"] == "AUTH-2026-VALID"

            # Simulate running session then expire authorization -> SessionGuard stops with authorization_ended
            fake_sm = _FakeStreamManager()
            fake_sm.active[cam_id] = ("sess_exp", 1)
            app.state.mobile_runtime.session_guard.attach_stream_manager(fake_sm)
            with SL() as db:
                from app.models.authorization import AuthorizationRecord

                ar = db.get(AuthorizationRecord, rec["id"])
                ar.valid_until = utc_now() - timedelta(seconds=10)
                db.commit()

            ended = asyncio.run(app.state.mobile_runtime.session_guard.check_once())
            assert ended == 1
            assert fake_sm.stopped == [(cam_id, "authorization_ended")]

            # CLI demo-prepare refused in operational mode
            monkeypatch.setenv("DEPLOYMENT_MODE", "operational")
            monkeypatch.setenv("DATABASE_URL", settings.DATABASE_URL)
            monkeypatch.setenv("JWT_SECRET", settings.JWT_SECRET)
            monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", settings.SECRETS_ENCRYPTION_KEY)
            monkeypatch.setenv("BIOMETRIC_ENCRYPTION_KEY", settings.BIOMETRIC_ENCRYPTION_KEY)
            from app.config import get_settings

            get_settings.cache_clear()
            assert app_cli.main(["demo-prepare"]) == 1
            with SL() as db:
                refusals = [a for a in db.scalars(select(AuditLog)).all() if a.action == "OPERATIONAL_MODE_GATE_REFUSED"]
                assert len(refusals) >= 1
    finally:
        from app.config import get_settings

        get_settings.cache_clear()
        engine.dispose()


def test_serve_tls12_static_spa_headers_redaction_and_audit_viewer(tmp_path: Path) -> None:
    dist_dir = tmp_path / "dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>PubliVex SPA</body></html>", encoding="utf-8")
    (dist_dir / "assets" / "app.123abc.js").write_text("console.log('pvx');", encoding="utf-8")

    cert_file = tmp_path / "cert.pem"
    key_file = tmp_path / "key.pem"
    _write_test_cert_pair(cert_file, key_file, days_offset=60)

    settings = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'tls10a.db').as_posix()}",
        JWT_SECRET="phase10a-tls-jwt-secret-key-at-least-32",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        LOG_DIR=str(tmp_path / "logs"),
        STATIC_DIR=str(dist_dir),
        TLS_CERT_FILE=str(cert_file),
        TLS_KEY_FILE=str(key_file),
        DEBUG_DOCS=False,
        CORS_ORIGINS="https://127.0.0.1:8443",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
    )

    # Validate serve rules
    assert validate_serve_environment(settings, host="127.0.0.1", port=8443, workers=2, cert_file=cert_file, key_file=key_file)[0] is False
    assert validate_serve_environment(settings, host="0.0.0.0", port=8443, workers=1, cert_file=None, key_file=None)[0] is False
    assert validate_serve_environment(settings, host="127.0.0.1", port=8443, workers=1, cert_file=cert_file, key_file=key_file, require_static=True)[0] is True

    # Missing build dir fails clearly
    missing_dist = settings.model_copy(update={"STATIC_DIR": str(tmp_path / "missing_dist")})
    ok_missing, errs_missing = validate_serve_environment(
        missing_dist, host="127.0.0.1", port=8443, workers=1, cert_file=cert_file, key_file=key_file
    )
    assert ok_missing is False and any("npm run build" in e for e in errs_missing)

    # Duplicate keys rejected
    dup_settings = settings.model_copy(update={"JWT_SECRET": settings.SECRETS_ENCRYPTION_KEY})
    with pytest.raises(RuntimeError, match="distinct"):
        validate_security_settings(dup_settings)

    # Wildcard CORS rejected
    with pytest.raises(RuntimeError, match="wildcard"):
        validate_security_settings(settings.model_copy(update={"CORS_ORIGINS": "*"}))

    # Build app & check security headers, CSP, static SPA, disabled /docs, redaction logs & /api/admin/audit
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(bind=engine)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL() as db:
        seed_initial_data(db, settings)
        for u in db.scalars(select(User)).all():
            u.must_change_password = False
        db.commit()
    app = create_app(custom_settings=settings)
    app.dependency_overrides[get_db] = lambda: (_ for _ in ()).throw(RuntimeError("overridden below"))

    def _over():
        s = SL()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _over

    with TestClient(app) as client:
        # Docs disabled
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
        assert client.get("/redoc").status_code == 404

        # Security headers + CSP + Static SPA + Storage 404 preserved
        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert "PubliVex SPA" in r_idx.text
        assert "no-cache" in r_idx.headers.get("Cache-Control", "")
        assert "default-src 'self'" in r_idx.headers.get("Content-Security-Policy", "")
        assert r_idx.headers.get("X-Content-Type-Options") == "nosniff"
        assert r_idx.headers.get("Referrer-Policy") == "no-referrer"
        assert r_idx.headers.get("X-Frame-Options") == "DENY"

        r_js = client.get("/assets/app.123abc.js")
        assert r_js.status_code == 200
        assert "immutable" in r_js.headers.get("Cache-Control", "")

        assert client.get("/alerts").status_code == 200  # SPA fallback
        assert client.get("/storage/reference_faces/fake.bin").status_code == 404

        # Audit viewer + log redaction
        tok = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
        hdr = {"Authorization": f"Bearer {tok}"}

        # Emitting synthetic secret log must redact password, RTSP creds, Bearer, ticket, JWT, Fernet
        import logging

        test_logger = logging.getLogger("app.test_redact")
        test_logger.warning(
            "Err rtsp://camusr:SuperRtspPwd!@10.0.0.5/h264 Bearer eyJhbGciOi.payload123.sig456 ?ticket=SecTick99 password=MyLoginSecret!1"
        )
        # Hit query param ticket to confirm access log strips query
        client.get("/api/system/health?ticket=SecretTicketQueryParam1", headers=hdr)

        r_aud = client.get("/api/admin/audit?action=LOGIN_SUCCEEDED&tz=Asia/Kolkata", headers=hdr)
        assert r_aud.status_code == 200
        aud_json = r_aud.json()
        assert aud_json["total"] >= 1
        assert "Asia/Kolkata" in aud_json["items"][0]["event_time_local"]
        assert set(AUDIT_ACTION_CATALOG).issubset(set(aud_json["available_actions"]))

        log_text = (tmp_path / "logs" / "publivex.log").read_text(encoding="utf-8")
        assert "SuperRtspPwd" not in log_text
        assert "MyLoginSecret!1" not in log_text
        assert "SecretTicketQueryParam1" not in log_text
        assert "eyJhbGciOi" not in log_text

    # Real TLS 1.2+ socket handshake check on uvicorn server in background thread
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    free_port = sock.getsockname()[1]
    sock.close()

    from app.serve import _tls12_context_factory

    cfg = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=free_port,
        server_header=False,
        access_log=False,
        ssl_certfile=str(cert_file),
        ssl_keyfile=str(key_file),
        ssl_context_factory=_tls12_context_factory,
    )
    server = uvicorn.Server(cfg)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    try:
        ctx_ok = ssl.create_default_context()
        ctx_ok.check_hostname = False
        ctx_ok.verify_mode = ssl.CERT_NONE
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", free_port), timeout=1.0) as raw_s:
                    with ctx_ok.wrap_socket(raw_s, server_hostname="localhost") as tls_s:
                        assert tls_s.version() in {"TLSv1.2", "TLSv1.3"}
                        tls_s.sendall(b"GET /api/system/health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
                        resp_bytes = tls_s.recv(4096).decode("utf-8", errors="replace")
                        assert "200 OK" in resp_bytes
                        assert "Server: uvicorn" not in resp_bytes
                        break
            except OSError:
                time.sleep(0.1)
    finally:
        server.should_exit = True
        t.join(timeout=5)
        engine.dispose()


def test_security_check_cli_json_acls_certs_and_harden_ps1(tmp_path: Path, monkeypatch) -> None:
    from app.services.security_check_service import run_security_check_sync

    cert_exp = tmp_path / "exp_cert.pem"
    key_exp = tmp_path / "exp_key.pem"
    _write_test_cert_pair(cert_exp, key_exp, days_offset=-5)

    settings = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'sec10a.db').as_posix()}",
        JWT_SECRET="phase10a-sec-jwt-secret-key-at-least-32",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        LOG_DIR=str(tmp_path / "logs"),
        TLS_CERT_FILE=str(cert_exp),
        TLS_KEY_FILE=str(key_exp),
        DEBUG_DOCS=True,
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
    )
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(bind=engine)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with SL() as db:
        seed_initial_data(db, settings)
        rep = run_security_check_sync(db, settings=settings, check_host_acls=True)
        by_id = {c["id"]: c for c in rep["checks"]}
        assert by_id["default_passwords"]["status"] == "FAIL"
        assert by_id["tls_certificate"]["status"] == "FAIL"
        assert by_id["debug_and_cors"]["status"] == "FAIL"
        assert rep["overall_status"] == "FAIL"
    engine.dispose()

    # Verify weak ACL detection + deploy/harden-permissions.ps1 -Apply remediation on Windows
    if sys.platform == "win32":
        acl_dir = tmp_path / "weak_acl"
        acl_dir.mkdir()
        secret_file = acl_dir / "env_copy.txt"
        secret_file.write_text("ok", encoding="utf-8")
        subprocess.run(["icacls", str(secret_file), "/grant", "Everyone:R"], check=True, capture_output=True)
        from app.services.security_check_service import _check_windows_icacls

        is_ok_before, bad_before = _check_windows_icacls(secret_file)
        assert is_ok_before is False and "everyone" in bad_before

        harden_ps1 = Path(__file__).resolve().parents[2] / "deploy" / "harden-permissions.ps1"
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harden_ps1), "-RepoRoot", str(tmp_path), "-Paths", str(secret_file), "-Apply"],
            check=True,
            capture_output=True,
        )
        is_ok_after, bad_after = _check_windows_icacls(secret_file)
        assert is_ok_after is True and bad_after == []


def test_subprocess_serve_tls_wss_scan_secrets_and_powershell_scripts(tmp_path: Path) -> None:
    from alembic import command as alembic_cmd
    from alembic.config import Config as AlembicConfig
    import httpx
    from tools.scan_secrets import main as scan_secrets_main, scan_repo

    # 1. Verify docs/audit-actions.md covers AUDIT_ACTION_CATALOG and every record_audit_log call in app/
    import ast

    repo_root = Path(__file__).resolve().parents[2]
    backend_dir = repo_root / "backend"
    audit_doc = (repo_root / "docs" / "audit-actions.md").read_text(encoding="utf-8")
    for act in AUDIT_ACTION_CATALOG:
        assert act in audit_doc
    for py_path in (backend_dir / "app").rglob("*.py"):
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "record_audit_log":
                for kw in node.keywords:
                    if kw.arg == "action" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        assert kw.value.value in AUDIT_ACTION_CATALOG, f"Undocumented audit action: {kw.value.value}"

    # 2. Test scan_secrets on temporary git repo with planted Fernet key
    fake_repo = tmp_path / "fake_repo"
    fake_repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(fake_repo), check=True, capture_output=True)
    leaked_cfg = fake_repo / "prod.env.txt"
    leaked_cfg.write_text(f"SECRETS_ENCRYPTION_KEY={Fernet.generate_key().decode('utf-8')}\n", encoding="utf-8")
    subprocess.run(["git", "add", "prod.env.txt"], cwd=str(fake_repo), check=True, capture_output=True)
    cnt, findings = scan_repo(fake_repo)
    assert cnt == 1 and any("FERNET_KEY_LITERAL" in f for f in findings)
    assert scan_secrets_main(["--repo-root", str(fake_repo)]) == 1

    # 3. Verify deploy PowerShell scripts in temp repo (-WhatIf & safe temp execution)
    if sys.platform == "win32":
        ps_repo = tmp_path / "ps_repo"
        (ps_repo / "backend" / "logs").mkdir(parents=True)
        (ps_repo / "frontend").mkdir(parents=True)
        (ps_repo / "backend" / ".env.example").write_text("DEPLOYMENT_MODE=demo\n", encoding="utf-8")
        deploy_dir = repo_root / "deploy"
        for script_args in (
            [str(deploy_dir / "setup.ps1"), "-RepoRoot", str(ps_repo), "-WhatIf"],
            [str(deploy_dir / "make-certs.ps1"), "-OutDir", str(ps_repo / "certs"), "-SelfSigned"],
            [str(deploy_dir / "start.ps1"), "-RepoRoot", str(ps_repo), "-WhatIf"],
            [str(deploy_dir / "stop.ps1"), "-RepoRoot", str(ps_repo), "-WhatIf"],
            [str(deploy_dir / "backup.ps1"), "-RepoRoot", str(ps_repo), "-WhatIf"],
        ):
            r_ps = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", *script_args],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            assert r_ps.returncode == 0, f"PS script failed {script_args}: {r_ps.stderr}"

    # 4. Launch `python -m app.serve` in subprocess over TLS on random free port + verify plain HTTP rejected & HTTPS works
    db_file = tmp_path / "srv10a.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cmd.upgrade(alembic_cfg, "head")

    dist_dir = tmp_path / "spa_dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>PubliVex Subprocess SPA</body></html>", encoding="utf-8")
    cert_file = tmp_path / "srv_cert.pem"
    key_file = tmp_path / "srv_key.pem"
    _write_test_cert_pair(cert_file, key_file, days_offset=60)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    srv_port = sock.getsockname()[1]
    sock.close()

    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": db_url,
            "JWT_SECRET": "subprocess-serve-jwt-secret-min-32-chars",
            "SECRETS_ENCRYPTION_KEY": Fernet.generate_key().decode("utf-8"),
            "BIOMETRIC_ENCRYPTION_KEY": Fernet.generate_key().decode("utf-8"),
            "STORAGE_ROOT": str(tmp_path / "storage"),
            "LOG_DIR": str(tmp_path / "logs"),
            "STATIC_DIR": str(dist_dir),
            "HOST": "127.0.0.1",
            "PORT": str(srv_port),
            "TLS_CERT_FILE": str(cert_file),
            "TLS_KEY_FILE": str(key_file),
            "DEBUG_DOCS": "false",
        }
    )

    srv_out_f = (tmp_path / "sub_out.log").open("w", encoding="utf-8")
    srv_err_f = (tmp_path / "sub_err.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.serve", "--host", "127.0.0.1", "--port", str(srv_port)],
        cwd=str(backend_dir),
        env=env,
        stdout=srv_out_f,
        stderr=srv_err_f,
        text=True,
    )
    try:
        deadline = time.monotonic() + 20.0
        healthy = False
        while time.monotonic() < deadline:
            assert proc.poll() is None, f"app.serve exited early: {proc.stderr.read() if proc.stderr else ''}"
            try:
                r = httpx.get(f"https://127.0.0.1:{srv_port}/api/system/health", verify=False, timeout=2.0)
                if r.status_code == 200:
                    healthy = True
                    assert "server" not in {k.lower() for k in r.headers}
                    break
            except Exception:
                time.sleep(0.2)
        assert healthy, "Subprocess python -m app.serve failed to become ready over TLS"

        # Plain HTTP on TLS port must fail
        with pytest.raises(Exception):
            httpx.get(f"http://127.0.0.1:{srv_port}/api/system/health", timeout=2.0)

        # Static SPA & CSP served cleanly from subprocess
        r_spa = httpx.get(f"https://127.0.0.1:{srv_port}/", verify=False, timeout=2.0)
        assert r_spa.status_code == 200
        assert "PubliVex Subprocess SPA" in r_spa.text
        assert "default-src 'self'" in r_spa.headers.get("Content-Security-Policy", "")

        # Verify request bodies & WS tickets never hit logs, and wss:// over app.serve TLS works
        r_bad_body = httpx.post(
            f"https://127.0.0.1:{srv_port}/api/auth/login",
            json={"username": "admin", "password": "UniqueReqBodySecret#99"},
            verify=False,
            timeout=2.0,
        )
        assert r_bad_body.status_code == 401

        r_seed_login = httpx.post(
            f"https://127.0.0.1:{srv_port}/api/auth/login",
            json={"username": "admin", "password": "admin123"},
            verify=False,
            timeout=2.0,
        )
        assert r_seed_login.status_code == 200
        tmp_tok = r_seed_login.json()["access_token"]
        r_cp = httpx.post(
            f"https://127.0.0.1:{srv_port}/api/auth/change-password",
            headers={"Authorization": f"Bearer {tmp_tok}"},
            json={"current_password": "admin123", "new_password": "SubServeAdm#2026"},
            verify=False,
            timeout=2.0,
        )
        assert r_cp.status_code == 200
        adm_tok = r_cp.json()["access_token"]
        ws_tk = httpx.post(
            f"https://127.0.0.1:{srv_port}/api/ws-ticket",
            headers={"Authorization": f"Bearer {adm_tok}"},
            json={"purpose": "status"},
            verify=False,
            timeout=2.0,
        ).json()["ticket"]

        from websockets.sync.client import connect as ws_sync_connect

        wss_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        wss_ctx.check_hostname = False
        wss_ctx.verify_mode = ssl.CERT_NONE
        with ws_sync_connect(f"wss://127.0.0.1:{srv_port}/ws/status?ticket={ws_tk}", ssl=wss_ctx) as wss_conn:
            snap = json.loads(wss_conn.recv(timeout=5.0))
            assert snap["type"] == "snapshot"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        srv_out_f.close()
        srv_err_f.close()

    for log_p in (tmp_path / "sub_err.log", tmp_path / "sub_out.log", tmp_path / "logs" / "publivex.log"):
        if log_p.is_file():
            content = log_p.read_text(encoding="utf-8", errors="replace")
            assert "UniqueReqBodySecret#99" not in content
            assert ws_tk not in content


def test_table_driven_sensitive_actions_audit_and_log_hygiene(tmp_path: Path, monkeypatch) -> None:
    """Table-driven completeness test executing every sensitive action category and asserting 1 non-PII audit row."""
    import io

    import numpy as np
    from PIL import Image
    from sqlalchemy import func

    from ai_engine.worker import FakeFaceEngine
    from app.models.biometric import FaceEmbedding, Person
    from app.models.camera import MediaObject as CamMediaObject
    from app.models.detection import Detection
    from app.models.retention import Alert
    from app.ops import backup as backup_ops
    from app.services.biometric_crypto import encrypt_biometric_bytes
    from app.storage import build_media_store

    monkeypatch.setenv("TESTING", "1")
    settings = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'audit_complete.db').as_posix()}",
        JWT_SECRET="phase10a-audit-complete-jwt-key-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        BACKUP_DIR=str(tmp_path / "backups"),
        LOG_DIR=str(tmp_path / "logs"),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
        LOGIN_MAX_FAILURES=5,
        LOGIN_MAX_FAILURES_PER_IP=25,
        OFFLINE_ALERT_GRACE_SECONDS=600.0,
    )
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(bind=engine)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    pii_name = "AuditSensitiveFullName"
    pii_note = "AuditSensitivePersonalNote99"
    secret_pw = "AuditUserVault#2026"

    with SL() as db:
        seed_initial_data(db, settings)
        for u in db.scalars(select(User)).all():
            u.must_change_password = False
        admin = db.scalar(select(User).where(User.username == "admin"))
        op = db.scalar(select(User).where(User.username == "operator"))
        admin_id = admin.id
        op_id = op.id
        fac = Facility(name="Audit Facility", facility_type="station")
        db.add(fac)
        db.flush()
        loc = Location(facility_id=fac.id, name="Audit Zone", location_type="zone", is_active=True)
        db.add(loc)
        db.flush()
        db.commit()
        fac_id = fac.id
        loc_id = loc.id

    vec_seq = {"n": 0}

    def _audit_face_handler(_bgr):
        vec_seq["n"] += 1
        vec = np.zeros(512, dtype=np.float32)
        vec[vec_seq["n"] % 512] = 1.0
        return {
            "faces": [
                {
                    "bbox": (120.0, 60.0, 260.0, 200.0),
                    "det_score": 0.96,
                    "landmarks": [(150, 95), (210, 95), (180, 130), (155, 165), (205, 165)],
                    "embedding": vec,
                }
            ]
        }

    fake_face = FakeFaceEngine(handler=_audit_face_handler)

    async def _fake_start_session(**kwargs):
        from app.schemas.processing import ProcessingSummaryOut

        return ProcessingSummaryOut(state="running", session_id=kwargs.get("session_id")).model_dump()

    async def _fake_stop_session(camera_id: int, reason: str = "user_stopped"):
        _ = (camera_id, reason)
        return {"session_id": None}

    app = create_app(custom_settings=settings, testing_fake_face_engine=fake_face)
    monkeypatch.setattr(app.state.mobile_runtime.stream_manager, "start_session", _fake_start_session)
    monkeypatch.setattr(app.state.mobile_runtime.stream_manager, "stop_session", _fake_stop_session)

    def _override_db():
        s = SL()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db

    def _png_bytes(size: tuple[int, int]) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", size, (40, 120, 200)).save(buf, format="PNG")
        return buf.getvalue()

    from tests.test_face_api_and_biometrics import _textured_rgb_bytes

    def _jpg_bytes(size: tuple[int, int], *, seed_offset: int = 0) -> bytes:
        return _textured_rgb_bytes(width=size[0], height=size[1], fmt="JPEG", seed_offset=seed_offset)

    state: dict[str, int | str] = {}

    try:
        with TestClient(app) as client:
            adm_tok = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
            adm_hdr = {"Authorization": f"Bearer {adm_tok}"}

            # Seed 1 detection + 2 alerts so review / ack / resolve / evidence-view can execute deterministically
            def _seed_det_and_alerts() -> tuple[int, int, int]:
                store = build_media_store(settings)
                store.ensure_dirs()
                jpg = _jpg_bytes((120, 120))
                ev_st = store.put_bytes("detection_evidence", encrypt_biometric_bytes(jpg, settings), ext="bin")
                with SL() as db:
                    ev_m = CamMediaObject(
                        storage_key=ev_st.storage_key,
                        media_type="detection_evidence",
                        mime_type="image/jpeg",
                        size_bytes=ev_st.size_bytes,
                        checksum=ev_st.checksum,
                        is_encrypted=True,
                        is_active=True,
                    )
                    db.add(ev_m)
                    db.flush()
                    cam_id_val = int(state["cam_id"])
                    ps = ProcessingSession(
                        id="sess_aud_det",
                        camera_id=cam_id_val,
                        source_type="CCTV",
                        source_mode="RECORDED",
                        status="completed",
                        sample_fps=1.0,
                        max_frame_side=960,
                        started_by=admin_id,
                    )
                    db.add(ps)
                    db.flush()
                    now_dt = utc_now()
                    ps_offline = ProcessingSession(
                        id="sess_aud_offline",
                        camera_id=cam_id_val,
                        source_type="CCTV",
                        source_mode="LIVE",
                        status="failed",
                        end_reason="connection_lost",
                        started_at=now_dt + timedelta(seconds=1),
                        sample_fps=1.0,
                        max_frame_side=960,
                        started_by=admin_id,
                    )
                    db.add(ps_offline)
                    db.flush()
                    det = Detection(
                        person_id=int(state["person_id"]),
                        case_ref_snapshot="CASE-AUD-01",
                        camera_id=cam_id_val,
                        location_id=loc_id,
                        camera_code_snapshot="CAM-AUD-01",
                        camera_name_snapshot="Audit Cam",
                        facility_snapshot="Audit Facility",
                        location_path_snapshot="Audit Facility / Audit Zone",
                        processing_session_id=ps.id,
                        event_time=now_dt,
                        first_seen_at=now_dt,
                        last_seen_at=now_dt,
                        timestamp_source="server_receive",
                        ingested_at=now_dt,
                        similarity_score=0.80,
                        threshold_used=0.60,
                        model_name="buffalo_l",
                        model_version="buffalo_l:w600k_r50",
                        detector_version="det_10g",
                        alignment_spec="arcface_112_v1",
                        face_px=120.0,
                        det_score=0.95,
                        bbox_json={"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2},
                        media_id=ev_m.id,
                        review_status="pending",
                    )
                    db.add(det)
                    db.flush()
                    a1 = Alert(
                        alert_type="potential_match",
                        priority="elevated",
                        status="open",
                        camera_id=cam_id_val,
                        detection_id=det.id,
                    )
                    a2 = Alert(
                        alert_type="camera_offline",
                        priority="elevated",
                        status="open",
                        camera_id=cam_id_val,
                    )
                    db.add_all([a1, a2])
                    db.commit()
                    return det.id, a1.id, a2.id

            def _do_backup_create() -> int:
                res = backup_ops.create_backup(
                    passphrase="AuditBackupPassphrase#99",
                    settings=settings,
                    allow_active=True,
                )
                state["backup_path"] = res["backup_path"]
                return 200

            def _do_backup_restore() -> int:
                restored_url = f"sqlite:///{(tmp_path / 'restored_audit.db').as_posix()}"
                backup_ops.restore_backup(
                    Path(str(state["backup_path"])),
                    passphrase="AuditBackupPassphrase#99",
                    target_database_url=restored_url,
                    target_storage_root=tmp_path / "restored_storage",
                    settings=settings,
                )
                return 200

            def _do_op_mode_refusal() -> int:
                r = app_cli.main(
                    [
                        "demo-prepare",
                        "--database-url",
                        settings.DATABASE_URL,
                    ]
                )
                assert r == 1
                return 200

            def _action_counts(db) -> dict[str, int]:
                rows = db.execute(select(AuditLog.action, func.count(AuditLog.id)).group_by(AuditLog.action)).all()
                return {str(a): int(c) for a, c in rows}

            def _step_run(expected_action: str, expected_actor: int | None, fn) -> None:
                with SL() as db:
                    before = _action_counts(db)
                    max_id_before = int(db.scalar(select(func.coalesce(func.max(AuditLog.id), 0))) or 0)
                status_code = fn()
                assert 200 <= status_code < 500, f"Unexpected status {status_code} for {expected_action}"
                with SL() as db:
                    after = _action_counts(db)
                    delta = after.get(expected_action, 0) - before.get(expected_action, 0)
                    assert delta == 1, f"{expected_action}: expected +1 audit row, got {delta}"
                    new_rows = list(db.scalars(select(AuditLog).where(AuditLog.id > max_id_before, AuditLog.action == expected_action)).all())
                    assert len(new_rows) == 1
                    if expected_actor is not None:
                        assert new_rows[0].user_id == expected_actor, f"{expected_action}: actor mismatch {new_rows[0].user_id} != {expected_actor}"
                    for row in new_rows:
                        txt = json.dumps(row.details or {}, sort_keys=True)
                        assert pii_name not in txt
                        assert pii_note not in txt
                        assert secret_pw not in txt

            # Ordered sensitive action table exercising every single Phase 10A category
            _step_run(
                "LOGIN_FAILED",
                None,
                lambda: client.post("/api/auth/login", json={"username": "operator", "password": "WrongPassword!9"}).status_code,
            )
            # Trigger lockout (4 more failures -> 5th hits 429 LOGIN_LOCKED_OUT)
            for _ in range(3):
                assert client.post("/api/auth/login", json={"username": "operator", "password": "WrongPassword!9"}).status_code == 401
            _step_run(
                "LOGIN_LOCKED_OUT",
                None,
                lambda: client.post("/api/auth/login", json={"username": "operator", "password": "WrongPassword!9"}).status_code,
            )
            _step_run(
                "USER_UNLOCKED",
                admin_id,
                lambda: client.post(f"/api/admin/users/{op_id}/unlock", headers=adm_hdr).status_code,
            )
            _step_run(
                "LOGIN_SUCCEEDED",
                op_id,
                lambda: (
                    state.__setitem__(
                        "op_tok",
                        client.post("/api/auth/login", json={"username": "operator", "password": "operator123"}).json()["access_token"],
                    )
                    or 200
                ),
            )
            _step_run(
                "PASSWORD_CHANGED",
                op_id,
                lambda: (
                    state.__setitem__(
                        "op_tok",
                        client.post(
                            "/api/auth/change-password",
                            headers={"Authorization": f"Bearer {state['op_tok']}"},
                            json={"current_password": "operator123", "new_password": "VaultGuard#2026"},
                        ).json()["access_token"],
                    )
                    or 200
                ),
            )
            _step_run(
                "LOGOUT",
                op_id,
                lambda: client.post("/api/auth/logout", headers={"Authorization": f"Bearer {state['op_tok']}"}).status_code,
            )
            _step_run(
                "USER_CREATED",
                admin_id,
                lambda: (
                    state.__setitem__(
                        "new_uid",
                        client.post(
                            "/api/users",
                            headers=adm_hdr,
                            json={
                                "username": "aud_user",
                                "display_name": "Audit Op",
                                "role": "operator",
                                "password": secret_pw,
                                "camera_scope": "all",
                                "permissions": ["biometric_view"],
                            },
                        ).json()["user"]["id"],
                    )
                    or 201
                ),
            )
            _step_run(
                "USER_UPDATED",
                admin_id,
                lambda: client.patch(
                    f"/api/users/{state['new_uid']}",
                    headers=adm_hdr,
                    json={"permissions": ["biometric_view", "review"], "camera_scope": "restricted", "camera_ids": []},
                ).status_code,
            )
            _step_run(
                "USER_PASSWORD_RESET",
                admin_id,
                lambda: client.post(f"/api/users/{state['new_uid']}/reset-password", headers=adm_hdr).status_code,
            )
            _step_run(
                "USER_SESSIONS_REVOKED",
                admin_id,
                lambda: client.post(f"/api/admin/users/{state['new_uid']}/revoke-sessions", headers=adm_hdr).status_code,
            )
            _step_run(
                "USER_DEACTIVATED",
                admin_id,
                lambda: client.patch(f"/api/users/{state['new_uid']}", headers=adm_hdr, json={"is_active": False}).status_code,
            )
            _step_run(
                "CAMERA_CREATED",
                admin_id,
                lambda: (
                    state.__setitem__(
                        "cam_id",
                        client.post(
                            "/api/cameras",
                            headers=adm_hdr,
                            json={
                                "camera_code": "CAM-AUD-01",
                                "name": "Audit Cam",
                                "source_type": "CCTV",
                                "source_mode": "LIVE",
                                "protocol": "RTSP",
                                "stream_url": "rtsp://10.0.0.10/live",
                                "facility_id": fac_id,
                                "location_id": loc_id,
                            },
                        ).json()["id"],
                    )
                    or 201
                ),
            )
            _step_run(
                "CAMERA_UPDATED",
                admin_id,
                lambda: client.patch(f"/api/cameras/{state['cam_id']}", headers=adm_hdr, json={"name": "Audit Cam Renamed"}).status_code,
            )
            _step_run(
                "CAMERA_DISABLED",
                admin_id,
                lambda: client.post(f"/api/cameras/{state['cam_id']}/disable", headers=adm_hdr).status_code,
            )
            _step_run(
                "CAMERA_ENABLED",
                admin_id,
                lambda: client.post(f"/api/cameras/{state['cam_id']}/enable", headers=adm_hdr).status_code,
            )
            _step_run(
                "camera_clock_updated",
                admin_id,
                lambda: client.patch(f"/api/cameras/{state['cam_id']}/clock", headers=adm_hdr, json={"clock_offset_seconds": 30}).status_code,
            )
            _step_run(
                "person_created",
                admin_id,
                lambda: (
                    state.__setitem__(
                        "person_id",
                        client.post(
                            "/api/persons/register",
                            headers=adm_hdr,
                            data={
                                "case_ref": "CASE-AUD-01",
                                "display_name": pii_name,
                                "case_type": "other",
                                "notes": pii_note,
                                "authorization_confirmed": "true",
                                "acknowledge_warnings": "true",
                            },
                            files={"photo": ("face.jpg", _jpg_bytes((400, 400)), "image/jpeg")},
                        ).json()["person"]["id"],
                    )
                    or 201
                ),
            )
            _step_run(
                "person_reenrolled",
                admin_id,
                lambda: client.post(
                    f"/api/persons/{state['person_id']}/enroll",
                    headers=adm_hdr,
                    data={"authorization_confirmed": "true", "acknowledge_warnings": "true", "replace": "true", "replace_reason": pii_note},
                    files={"photo": ("face2.jpg", _jpg_bytes((400, 400), seed_offset=99), "image/jpeg")},
                ).status_code,
            )
            _step_run(
                "person_updated",
                admin_id,
                lambda: client.patch(f"/api/persons/{state['person_id']}", headers=adm_hdr, json={"notes": f"{pii_note} v2"}).status_code,
            )
            _step_run(
                "person_deactivated",
                admin_id,
                lambda: client.post(f"/api/persons/{state['person_id']}/deactivate", headers=adm_hdr, json={"reason": pii_note}).status_code,
            )
            _step_run(
                "person_reactivated",
                admin_id,
                lambda: client.post(f"/api/persons/{state['person_id']}/reactivate", headers=adm_hdr).status_code,
            )

            det_id, al1_id, al2_id = _seed_det_and_alerts()
            _step_run(
                "reference_image_viewed",
                admin_id,
                lambda: client.get(f"/api/persons/{state['person_id']}/reference-image", headers=adm_hdr).status_code,
            )

            _step_run(
                "detection_evidence_viewed",
                admin_id,
                lambda: client.get(f"/api/detections/{det_id}/evidence", headers=adm_hdr).status_code,
            )
            assert client.patch(
                "/api/settings/review-policy", headers=adm_hdr, json={"review_policy": "required"}
            ).status_code == 200
            _step_run(
                "detection_review",
                admin_id,
                lambda: client.post(f"/api/detections/{det_id}/review", headers=adm_hdr, json={"decision": "verified", "reason": "Confirmed in audit check"}).status_code,
            )
            _step_run(
                "alert_acknowledged",
                admin_id,
                lambda: client.post(f"/api/alerts/{al2_id}/acknowledge", headers=adm_hdr, json={"note": pii_note}).status_code,
            )
            _step_run(
                "alert_resolved",
                admin_id,
                lambda: client.post(f"/api/alerts/{al2_id}/resolve", headers=adm_hdr, json={"note": pii_note}).status_code,
            )
            _step_run(
                "report_exported",
                admin_id,
                lambda: client.post(
                    "/api/reports/export",
                    headers=adm_hdr,
                    json={"report_type": "person", "format": "csv", "reason_category": "audit", "note": pii_note},
                ).status_code,
            )
            _step_run(
                "matching_settings_changed",
                admin_id,
                lambda: client.patch("/api/settings/matching", headers=adm_hdr, json={"dedup_window_seconds": 6}).status_code,
            )
            _step_run(
                "retention_policy_updated",
                admin_id,
                lambda: client.put("/api/admin/retention", headers=adm_hdr, json={"alerts_days": 14}).status_code,
            )
            _step_run(
                "retention_dry_run",
                admin_id,
                lambda: client.post("/api/admin/retention/dry-run", headers=adm_hdr).status_code,
            )
            _step_run(
                "retention_executed",
                admin_id,
                lambda: client.post("/api/admin/retention/execute", headers=adm_hdr, json={"confirm_phrase": "RUN RETENTION"}).status_code,
            )
            _step_run(
                "integrity_checked",
                admin_id,
                lambda: client.post("/api/admin/integrity/check", headers=adm_hdr, json={"deep": False, "mark_missing": False}).status_code,
            )
            _step_run(
                "db_maintenance_executed",
                admin_id,
                lambda: client.post("/api/admin/db/maintenance", headers=adm_hdr, json={"checkpoint_only": True}).status_code,
            )
            _step_run(
                "PROCESSING_STARTED",
                admin_id,
                lambda: client.post(f"/api/cameras/{state['cam_id']}/processing/start", headers=adm_hdr, json={"analysis_enabled": False}).status_code,
            )
            _step_run(
                "PROCESSING_STOPPED",
                admin_id,
                lambda: client.post(f"/api/cameras/{state['cam_id']}/processing/stop", headers=adm_hdr, json={}).status_code,
            )
            t0 = utc_now()
            _step_run(
                "AUTHORIZATION_RECORD_CREATED",
                admin_id,
                lambda: (
                    state.__setitem__(
                        "authz_id",
                        client.post(
                            "/api/authorization-records",
                            headers=adm_hdr,
                            json={
                                "facility_id": fac_id,
                                "purpose": "Audit completeness check",
                                "legal_basis_ref": "AUTH-AUD-1",
                                "authorizing_organization": "Oversight",
                                "valid_from": t0.isoformat().replace("+00:00", "Z"),
                                "valid_until": (t0 + timedelta(days=30)).isoformat().replace("+00:00", "Z"),
                            },
                        ).json()["id"],
                    )
                    or 201
                ),
            )
            _step_run(
                "AUTHORIZATION_RECORD_REVOKED",
                admin_id,
                lambda: client.post(f"/api/authorization-records/{state['authz_id']}/revoke", headers=adm_hdr, json={}).status_code,
            )
            _step_run(
                "person_erased",
                admin_id,
                lambda: client.post(
                    f"/api/persons/{state['person_id']}/erase",
                    headers=adm_hdr,
                    json={"confirm_case_ref": "CASE-AUD-01", "reason_category": "request", "reason": pii_note},
                ).status_code,
            )
            _step_run(
                "CAMERA_PROCESSING_SETTINGS_UPDATED",
                admin_id,
                lambda: client.patch(
                    f"/api/cameras/{state['cam_id']}/processing-settings",
                    headers=adm_hdr,
                    json={"sample_fps": 3.0},
                ).status_code,
            )

            def _do_camera_delete() -> int:
                del_cam = client.post(
                    "/api/cameras",
                    headers=adm_hdr,
                    json={
                        "camera_code": "CAM-AUD-DEL",
                        "name": "Delete Audit Cam",
                        "source_type": "CCTV",
                        "facility_id": fac_id,
                        "location_id": loc_id,
                        "is_enabled": False,
                    },
                ).json()["id"]
                return client.delete(f"/api/cameras/{del_cam}", headers=adm_hdr).status_code

            def _do_camera_erase() -> int:
                er_cam = client.post(
                    "/api/cameras",
                    headers=adm_hdr,
                    json={
                        "camera_code": "CAM-AUD-ER",
                        "name": "Erase Audit Cam",
                        "source_type": "CCTV",
                        "facility_id": fac_id,
                        "location_id": loc_id,
                        "is_enabled": False,
                    },
                ).json()["id"]
                return client.post(
                    f"/api/cameras/{er_cam}/erase",
                    headers=adm_hdr,
                    json={
                        "confirm_camera_code": "CAM-AUD-ER",
                        "reason_category": "test_data",
                        "reason": pii_note,
                    },
                ).status_code

            _step_run("camera_deleted", admin_id, _do_camera_delete)
            _step_run("camera_erased", admin_id, _do_camera_erase)
            _step_run("backup_created", None, _do_backup_create)
            assert _do_backup_restore() == 200
            restored_eng = build_engine(f"sqlite:///{(tmp_path / 'restored_audit.db').as_posix()}", settings=settings)
            try:
                with sessionmaker(bind=restored_eng)() as r_db:
                    assert int(r_db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "backup_restored")) or 0) == 1
            finally:
                restored_eng.dispose()

            monkeypatch.setenv("DEPLOYMENT_MODE", "operational")
            monkeypatch.setenv("DATABASE_URL", settings.DATABASE_URL)
            monkeypatch.setenv("JWT_SECRET", settings.JWT_SECRET)
            monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", settings.SECRETS_ENCRYPTION_KEY)
            monkeypatch.setenv("BIOMETRIC_ENCRYPTION_KEY", settings.BIOMETRIC_ENCRYPTION_KEY)
            from app.config import get_settings

            get_settings.cache_clear()
            _step_run("OPERATIONAL_MODE_GATE_REFUSED", None, _do_op_mode_refusal)
            monkeypatch.setenv("DEPLOYMENT_MODE", "demo")
            get_settings.cache_clear()

            log_file = tmp_path / "logs" / "publivex.log"
            if log_file.is_file():
                log_txt = log_file.read_text(encoding="utf-8", errors="replace")
                for secret_val in (pii_name, pii_note, secret_pw, "AuditBackupPassphrase#99"):
                    assert secret_val not in log_txt
    finally:
        engine.dispose()
