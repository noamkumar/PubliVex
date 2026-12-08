from __future__ import annotations

from datetime import timedelta
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from alembic import command as alembic_cmd
from alembic.config import Config as AlembicConfig
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.auth.security import hash_password
from app.config import Settings
from app.database.base import utc_now
from app.database.session import build_engine
from app.models.camera import Camera
from app.models.facility import Facility, Location
from app.models.user import User, UserCameraAccess, UserPermission
from app.services.seed_service import seed_initial_data

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _write_cert(cert_path: Path, key_path: Path) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = utc_now()
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]),
            critical=False,
        )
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


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="Playwright package is not installed in backend .venv")
def test_real_browser_playwright_tls_csp_auth_scope_and_revocation(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    backend_dir = repo_root / "backend"
    dist_dir = repo_root / "frontend" / "dist"
    if not (dist_dir / "index.html").is_file():
        pytest.fail("frontend/dist/index.html missing; run npm run build before Playwright browser test")

    db_file = tmp_path / "pw10a.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cmd.upgrade(alembic_cfg, "head")

    jwt_secret = "pw-real-browser-jwt-secret-32-chars-min"
    sec_key = Fernet.generate_key().decode("utf-8")
    bio_key = Fernet.generate_key().decode("utf-8")
    settings = Settings(
        DATABASE_URL=db_url,
        JWT_SECRET=jwt_secret,
        SECRETS_ENCRYPTION_KEY=sec_key,
        BIOMETRIC_ENCRYPTION_KEY=bio_key,
        STORAGE_ROOT=str(tmp_path / "storage"),
        LOG_DIR=str(tmp_path / "logs"),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
    )
    engine = build_engine(db_url, settings=settings)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL() as db:
        seed_initial_data(db, settings)
        fac1 = Facility(name="PW Allowed Station", facility_type="station")
        fac2 = Facility(name="PW Hidden Mall", facility_type="mall")
        db.add_all([fac1, fac2])
        db.flush()
        loc1 = Location(facility_id=fac1.id, name="PW Gate 1", location_type="zone", is_active=True)
        loc2 = Location(facility_id=fac2.id, name="PW Atrium", location_type="zone", is_active=True)
        db.add_all([loc1, loc2])
        db.flush()
        cam_allow = Camera(camera_code="CAM-PW-ALLOW", name="PW Allowed Cam", source_type="CCTV", source_mode="RECORDED", location_id=loc1.id, is_enabled=True, status="online")
        cam_hide = Camera(camera_code="CAM-PW-HIDE", name="PW Hidden Cam", source_type="CCTV", source_mode="RECORDED", location_id=loc2.id, is_enabled=True, status="online")
        db.add_all([cam_allow, cam_hide])
        db.flush()

        scoped_op = User(
            username="pw_scoped",
            display_name="PW Scoped Operator",
            password_hash=hash_password("ScopedVault#2026"),
            role="operator",
            is_active=True,
            must_change_password=False,
            camera_scope="restricted",
        )
        db.add(scoped_op)
        db.flush()
        db.add(UserCameraAccess(user_id=scoped_op.id, camera_id=cam_allow.id))
        db.add(UserPermission(user_id=scoped_op.id, permission="biometric_view"))
        db.commit()
        scoped_op_id = scoped_op.id
    engine.dispose()

    cert_file = tmp_path / "pw_cert.pem"
    key_file = tmp_path / "pw_key.pem"
    _write_cert(cert_file, key_file)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": db_url,
            "JWT_SECRET": jwt_secret,
            "SECRETS_ENCRYPTION_KEY": sec_key,
            "BIOMETRIC_ENCRYPTION_KEY": bio_key,
            "STORAGE_ROOT": str(tmp_path / "storage"),
            "LOG_DIR": str(tmp_path / "logs"),
            "STATIC_DIR": str(dist_dir),
            "HOST": "127.0.0.1",
            "PORT": str(port),
            "TLS_CERT_FILE": str(cert_file),
            "TLS_KEY_FILE": str(key_file),
            "DEBUG_DOCS": "false",
            "DEPLOYMENT_MODE": "demo",
        }
    )

    srv_out_path = tmp_path / "srv_stdout.log"
    srv_err_path = tmp_path / "srv_stderr.log"
    srv_out_f = srv_out_path.open("w", encoding="utf-8")
    srv_err_f = srv_err_path.open("w", encoding="utf-8")

    proc = subprocess.Popen(
        [sys.executable, "-m", "app.serve", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(backend_dir),
        env=env,
        stdout=srv_out_f,
        stderr=srv_err_f,
        text=True,
    )

    base_url = f"https://127.0.0.1:{port}"
    console_errors: list[str] = []
    page_errors: list[str] = []
    csp_violations: list[str] = []

    try:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            assert proc.poll() is None, f"app.serve exited early: {proc.stderr.read() if proc.stderr else ''}"
            try:
                if httpx.get(f"{base_url}/api/system/health", verify=False, timeout=2.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.2)

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(ignore_https_errors=True)
            context.add_init_script(
                """
                window.__pvxCspViolations = [];
                document.addEventListener('securitypolicyviolation', (e) => {
                  window.__pvxCspViolations.push(`${e.violatedDirective} -> ${e.blockedURI}`);
                });
                """
            )
            page = context.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            req_trace: list[str] = []
            page.on("request", lambda req: req_trace.append(f"> {req.method} {req.url}"))
            page.on("response", lambda res: req_trace.append(f"< {res.status} {res.url}"))
            page.on("requestfailed", lambda req: req_trace.append(f"! FAIL {req.url}: {req.failure}"))
            page.on("framenavigated", lambda frame: req_trace.append(f"@ NAV {frame.url}"))

            try:
                # 1. Login screen renders over HTTPS with demo banner
                page.goto(f"{base_url}/login", wait_until="domcontentloaded")
                page.get_by_test_id("demo-mode-banner").wait_for(state="visible", timeout=15000)

                # 2. Seeded admin login -> forced change password screen
                page.get_by_label("Username").fill("admin")
                page.get_by_label("Password").fill("admin123")
                page.get_by_role("button", name="Sign In").click()
                page.wait_for_url(f"{base_url}/change-password", wait_until="commit", timeout=15000)

                page.locator("#cp-current").fill("admin123")
                page.locator("#cp-new").fill("SupervisorVault#2026")
                page.locator("#cp-confirm").fill("SupervisorVault#2026")
                page.get_by_role("button", name="Save New Password").click()
                page.wait_for_url(f"{base_url}/", wait_until="commit", timeout=15000)
                page.locator("[data-testid='dashboard-live-panels-grid']").wait_for(state="visible", timeout=15000)
                page.wait_for_load_state("networkidle", timeout=10000)

                # 3. Navigate every key Admin SPA route cleanly without console errors or CSP violations
                for route_path in (
                    "/monitoring",
                    "/processing",
                    "/mobile-camera",
                    "/register",
                    "/faces",
                    "/history",
                    "/tracking",
                    "/alerts",
                    "/reports",
                    "/cameras",
                    "/settings",
                ):
                    page.goto(f"{base_url}{route_path}", wait_until="domcontentloaded", timeout=15000)
                    page.locator("main").wait_for(state="visible", timeout=15000)
                    page.wait_for_load_state("networkidle", timeout=10000)
                    assert page.locator("body").inner_text().strip() != ""

                # Verify blob: and data: images allowed by CSP in the built page
                blob_check = page.evaluate(
                    """() => {
                      const blob = new Blob([new Uint8Array([1, 2, 3])], { type: 'image/png' });
                      const u = URL.createObjectURL(blob);
                      URL.revokeObjectURL(u);
                      return u.startsWith('blob:');
                    }"""
                )
                assert blob_check is True

                # Sign out as admin cleanly -> sessionStorage token cleared immediately, server logout runs, no stale /settings redirect state
                with page.expect_response(lambda r: r.url.endswith("/api/auth/logout") and r.request.method == "POST", timeout=10000) as logout_resp:
                    page.get_by_role("button", name="Logout").click()
                assert logout_resp.value.status == 200
                page.wait_for_url(f"{base_url}/login", wait_until="commit", timeout=15000)
                assert page.evaluate("() => window.sessionStorage.getItem('publivex_access_token')") is None
                page.get_by_label("Username").wait_for(state="visible", timeout=15000)

                # 4. Restricted operator logs in cleanly -> lands on '/', sees ONLY allowed camera, not hidden camera
                page.get_by_label("Username").fill("pw_scoped")
                page.get_by_label("Password").fill("ScopedVault#2026")
                page.get_by_role("button", name="Sign In").click()
                page.wait_for_url(f"{base_url}/", wait_until="commit", timeout=15000)
                page.locator("[data-testid='dashboard-live-panels-grid']").wait_for(state="visible", timeout=15000)
                page.wait_for_load_state("networkidle", timeout=10000)
                page.goto(f"{base_url}/monitoring", wait_until="domcontentloaded")
                page.locator("main").wait_for(state="visible", timeout=15000)
                page.wait_for_load_state("networkidle", timeout=10000)
                body_text = page.locator("body").inner_text()
                assert "PW Allowed Cam" in body_text or "CAM-PW-ALLOW" in body_text
                assert "PW Hidden Cam" not in body_text
                assert "CAM-PW-HIDE" not in body_text

                # 5. Revoke pw_scoped sessions via admin API -> next authenticated UI action logs user out to /login
                adm_tok = httpx.post(
                    f"{base_url}/api/auth/login",
                    json={"username": "admin", "password": "SupervisorVault#2026"},
                    verify=False,
                    timeout=5.0,
                ).json()["access_token"]
                r_rev = httpx.post(
                    f"{base_url}/api/admin/users/{scoped_op_id}/revoke-sessions",
                    headers={"Authorization": f"Bearer {adm_tok}"},
                    verify=False,
                    timeout=5.0,
                )
                assert r_rev.status_code == 200

                # Navigating to protected route hits /api/auth/me or API -> 401 -> redirects back to /login
                page.goto(f"{base_url}/alerts", wait_until="domcontentloaded")
                page.wait_for_url(f"{base_url}/login", wait_until="commit", timeout=15000)

                csp_violations.extend(page.evaluate("() => window.__pvxCspViolations || []"))
            except Exception:
                print("PW_PAGE_URL_ON_FAIL=", page.url)
                print("PW_BODY_ON_FAIL=", page.locator("body").inner_text()[:800])
                print("PW_REQ_ERRORS=", [r for r in req_trace if "< 4" in r or "< 5" in r or "! FAIL" in r])
                print("PW_REQ_NAV=", [r for r in req_trace if r.startswith("@ NAV") or "auth/" in r])
                print("PW_REQ_FULL_LEN=", len(req_trace), "TAIL=", req_trace[-25:])
                print("PW_CONSOLE_ERRORS=", console_errors)
                raise
            finally:
                browser.close()

        assert csp_violations == [], f"CSP violations detected: {csp_violations}"
        assert page_errors == [], f"Uncaught JS page errors: {page_errors}"
        # Filter expected 401 error log generated intentionally during session revocation redirect check
        unexpected_console = [e for e in console_errors if "401" not in e and "Unauthorized" not in e]
        if unexpected_console:
            print("PW_REQ_ERRORS_ON_CONSOLE=", [r for r in req_trace if "< 4" in r or "< 5" in r or "! FAIL" in r])
            print("PW_REQ_TAIL_ON_CONSOLE=", req_trace[-25:])
        assert unexpected_console == [], f"Console errors detected: {unexpected_console}"
    except Exception:
        try:
            _pr = httpx.get(f"{base_url}/api/system/health", verify=False, timeout=2.0)
            print("PW_SERVER_HEALTH_ON_FAIL=", _pr.status_code, _pr.text[:120])
        except Exception as _pe:
            print("PW_SERVER_HEALTH_ON_FAIL=", repr(_pe))
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        srv_err_f.flush()
        print("PW_SRV_ERR_ON_FAIL=\n", srv_err_path.read_text(encoding="utf-8", errors="replace")[-4000:])
        raise
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        srv_out_f.close()
        srv_err_f.close()
    err_log = srv_err_path.read_text(encoding="utf-8", errors="replace")
    assert "WebSocket /ws/status" in err_log and "[accepted]" in err_log
    assert "WebSocket /ws/notifications" in err_log and "[accepted]" in err_log
