from __future__ import annotations

from datetime import datetime, timedelta, timezone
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
from sqlalchemy import update
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.database.session import build_engine
from app.models.user import User
from app.services.seed_service import seed_initial_data

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _write_cert(cert_path: Path, key_path: Path) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=7))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(__import__("ipaddress").ip_address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="Playwright package is not installed in backend .venv")
def test_u3_real_browser_simpler_camera_delete_reuse_and_no_floorplans(tmp_path: Path) -> None:
    """Real Chromium E2E: simpler Camera add/edit/delete/reuse/erase + Dashboard/Tracking without floor plans."""
    repo_root = Path(__file__).resolve().parents[2]
    backend_dir = repo_root / "backend"
    dist_dir = repo_root / "frontend" / "dist"
    if not (dist_dir / "index.html").is_file():
        pytest.fail("frontend/dist/index.html missing; run npm run build before Playwright browser test")

    base_settings = get_settings()
    db_file = tmp_path / "pw_u3.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cmd.upgrade(alembic_cfg, "head")

    jwt_secret = "pw-u3-browser-jwt-secret-min-32-chars"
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
        SEED_EXAMPLE_FACILITIES=True,
    )
    engine = build_engine(db_url, settings=settings)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SL() as db:
        seed_initial_data(db, settings)
        db.execute(update(User).values(must_change_password=False))
        db.commit()
    engine.dispose()

    cert_file = tmp_path / "pw_u3_cert.pem"
    key_file = tmp_path / "pw_u3_key.pem"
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
            "FACE_MODEL_DIR": str(base_settings.face_model_dir_path),
        }
    )

    srv_out = (tmp_path / "pw_u3_out.log").open("w", encoding="utf-8")
    srv_err = (tmp_path / "pw_u3_err.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.serve", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(backend_dir),
        env=env,
        stdout=srv_out,
        stderr=srv_err,
        text=True,
    )

    base_url = f"https://127.0.0.1:{port}"
    console_errors: list[str] = []
    page_errors: list[str] = []
    server_5xx: list[str] = []

    try:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            assert proc.poll() is None, "app.serve exited early"
            try:
                if httpx.get(f"{base_url}/api/system/health", verify=False, timeout=2.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.2)

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(ignore_https_errors=True)
            page = context.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("response", lambda res: server_5xx.append(f"{res.status} {res.url}") if res.status >= 500 else None)

            try:
                page.goto(f"{base_url}/login", wait_until="domcontentloaded")
                page.get_by_label("Username").fill("admin")
                page.get_by_label("Password").fill("admin123")
                page.get_by_role("button", name="Sign In").click()
                page.wait_for_url(f"{base_url}/", timeout=15000)
                page.locator("[data-testid='dashboard-live-panels-grid']").wait_for(state="visible", timeout=15000)

                # Dashboard has no Floor Plans nav link and no compact floor plan mini-map
                assert page.get_by_role("link", name="Floor Plans").count() == 0
                assert page.locator("[data-testid='dashboard-compact-floorplan']").count() == 0
                assert page.locator("text=Floor Plan Status").count() == 0

                # /floor-plans renders 404 Page not found
                page.goto(f"{base_url}/floor-plans", wait_until="domcontentloaded")
                page.get_by_role("heading", name="Page not found").wait_for(state="visible", timeout=15000)

                # /cameras: simpler form (no Video source, no upload, no Placement column)
                page.goto(f"{base_url}/cameras", wait_until="domcontentloaded")
                page.get_by_label("Camera name").wait_for(state="visible", timeout=15000)
                assert page.get_by_label("Video source").count() == 0
                assert page.get_by_text("Floor Plan Placement").count() == 0

                # Create streamless CCTV CAM-PW-OFF -> shows "No live stream (offline videos only)"
                page.get_by_label("Camera name").fill("PW Offline Gate")
                page.get_by_label("Camera ID").fill("CAM-PW-OFF")
                page.get_by_role("button", name="Save Camera").click()
                page.locator("table").get_by_text("PW Offline Gate").wait_for(state="visible", timeout=15000)
                assert page.locator("table").get_by_text("No live stream (offline videos only)").count() >= 1

                # Test connection works cleanly on streamless camera
                page.get_by_role("button", name="Test CAM-PW-OFF").click()
                page.get_by_text("Connectivity Test Result: CAM-PW-OFF").wait_for(state="visible", timeout=15000)

                # Archive delete CAM-PW-OFF via modal -> frees CAM-PW-OFF for reuse
                page.get_by_role("button", name="Delete CAM-PW-OFF").click()
                dlg = page.locator("[role='dialog']")
                dlg.get_by_text("Records linked to this camera").wait_for(state="visible", timeout=15000)
                dlg.get_by_role("button", name="Delete Camera", exact=True).click()
                page.locator("table").get_by_text("PW Offline Gate").wait_for(state="detached", timeout=15000)

                # Re-create camera reusing freed CAM-PW-OFF -> succeeds, then Permanently Erase it
                page.get_by_label("Camera name").fill("PW Reused Gate")
                page.get_by_label("Camera ID").fill("CAM-PW-OFF")
                page.get_by_role("button", name="Save Camera").click()
                page.locator("table").get_by_text("PW Reused Gate").wait_for(state="visible", timeout=15000)

                page.get_by_role("button", name="Delete CAM-PW-OFF").click()
                dlg2 = page.locator("[role='dialog']")
                dlg2.get_by_label("Also permanently delete", exact=False).click()
                dlg2.get_by_label("Confirm Camera ID", exact=False).fill("CAM-PW-OFF")
                dlg2.get_by_label("Reason (min 10 characters", exact=False).fill("Permanent cleanup browser E2E test")
                dlg2.get_by_role("button", name="Permanently Erase Camera", exact=True).click()
                page.locator("table").get_by_text("PW Reused Gate").wait_for(state="detached", timeout=15000)

                # /tracking renders cleanly without Sighting Map
                page.goto(f"{base_url}/tracking", wait_until="domcontentloaded")
                page.locator("main").wait_for(state="visible", timeout=15000)
                assert page.locator("text=Sighting Map").count() == 0
                assert page.locator("[data-testid='tracking-map-summary-card']").count() == 0
            finally:
                browser.close()

        assert server_5xx == [], f"5xx responses: {server_5xx}"
        assert page_errors == [], f"Page errors: {page_errors}"
        fatal_console = [e for e in console_errors if "401" not in e and "404" not in e]
        assert fatal_console == [], f"Console errors: {fatal_console}"
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        srv_out.close()
        srv_err.close()
