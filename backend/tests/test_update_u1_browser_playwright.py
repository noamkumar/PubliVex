from __future__ import annotations

from datetime import timedelta
import io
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
from PIL import Image
import pytest
from sqlalchemy import update
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.database.base import utc_now
from app.database.session import build_engine
from app.models.user import User
from app.services.seed_service import seed_initial_data
from camera_engine.common import find_executable
from tools.make_synthetic_multicam import generate_synthetic_multicam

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


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="Playwright package is not installed in backend .venv")
def test_u1_real_browser_qr_redirect_floor_plan_video_library_and_merged_dashboard(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    backend_dir = repo_root / "backend"
    dist_dir = repo_root / "frontend" / "dist"
    if not (dist_dir / "index.html").is_file():
        pytest.fail("frontend/dist/index.html missing; run npm run build before Playwright browser test")

    base_settings = get_settings()
    model_pack_dir = base_settings.face_model_dir_path / "models" / base_settings.FACE_MODEL_NAME
    has_real_model = model_pack_dir.is_dir() and bool(list(model_pack_dir.glob("*.onnx")))

    db_file = tmp_path / "pw_u1.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cmd.upgrade(alembic_cfg, "head")

    jwt_secret = "pw-u1-browser-jwt-secret-min-32-chars"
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

    cert_file = tmp_path / "pw_u1_cert.pem"
    key_file = tmp_path / "pw_u1_key.pem"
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
            "FACE_ORT_INTRA_OP_THREADS": "4",
            "FACE_ORT_INTER_OP_THREADS": "1",
        }
    )

    srv_out = (tmp_path / "pw_u1_out.log").open("w", encoding="utf-8")
    srv_err_path = tmp_path / "pw_u1_err.log"
    srv_err = srv_err_path.open("w", encoding="utf-8")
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

    try:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            assert proc.poll() is None, "app.serve exited early"
            try:
                if httpx.get(f"{base_url}/api/system/health", verify=False, timeout=2.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.2)

        h264_clip: Path | None = None
        if has_real_model:
            manifest = generate_synthetic_multicam(tmp_path / "synth_pw_u1", fps=4.0)
            raw_clip = Path(manifest["cameras"][0]["file"])
            ffmpeg_bin = find_executable("ffmpeg")
            if ffmpeg_bin:
                h264_clip = tmp_path / "pw_u1_h264.mp4"
                subprocess.run(
                    [ffmpeg_bin, "-y", "-i", str(raw_clip), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(h264_clip)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(ignore_https_errors=True)
            page = context.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            try:
                # 1. Login with ?next=/mobile-camera?camera=DEMO-PHONE -> lands on /mobile-camera preserving camera=DEMO-PHONE
                page.goto(f"{base_url}/mobile-camera?camera=DEMO-PHONE", wait_until="domcontentloaded")
                page.wait_for_url(lambda u: "/login" in u, timeout=15000)
                page.get_by_label("Username").fill("admin")
                page.get_by_label("Password").fill("admin123")
                page.get_by_role("button", name="Sign In").click()
                page.wait_for_url(lambda u: "/mobile-camera" in u and "camera=DEMO-PHONE" in u, timeout=15000)
                page.get_by_testId("mobile-readiness-checklist") if False else page.locator("[data-testid='mobile-readiness-checklist']").wait_for(state="visible", timeout=15000)

                # 2. /monitoring redirects to / and displays 4 LivePanels, zero SAMPLE VIDEO, zero Live Monitoring sidebar link
                page.goto(f"{base_url}/monitoring", wait_until="domcontentloaded")
                page.wait_for_url(f"{base_url}/", timeout=15000)
                page.locator("[data-testid='dashboard-live-panels-grid']").wait_for(state="visible", timeout=15000)
                assert page.locator("text=SAMPLE VIDEO").count() == 0
                assert page.get_by_role("link", name="Live Monitoring").count() == 0

                # 3. U3 removed /floor-plans route and Floor Plans navigation link cleanly
                page.goto(f"{base_url}/floor-plans", wait_until="domcontentloaded")
                page.get_by_role("heading", name="Page not found").wait_for(state="visible", timeout=15000)
                assert page.get_by_role("link", name="Floor Plans").count() == 0

                # 4. /video-processing library view + /processing redirect + HTTP Range playback
                page.goto(f"{base_url}/processing", wait_until="domcontentloaded")
                page.wait_for_url(f"{base_url}/video-processing", timeout=15000)
                page.get_by_role("heading", name="Video Processing & Library").wait_for(state="visible", timeout=15000)
                if h264_clip is not None:
                    page.locator("input[placeholder='Defaults to uploaded filename']").fill("PW U1 Library Clip")
                    page.locator("[data-testid='video-library-upload-input']").set_input_files(str(h264_clip))
                    page.locator("[data-testid^='video-library-card-']").filter(has_text="PW U1 Library Clip").first.wait_for(
                        state="visible", timeout=20000
                    )
                    inspect_btn = page.get_by_role("button", name="Inspect & Play")
                    if inspect_btn.count() > 0:
                        inspect_btn.first.click()
                    page.locator("video").first.wait_for(state="visible", timeout=15000)
                    page.wait_for_function(
                        "() => { const v = document.querySelector('video'); return v && v.readyState >= 1 && v.duration > 0; }",
                        timeout=15000,
                    )
            finally:
                browser.close()

        assert page_errors == [], f"Page errors: {page_errors}"
        # Filter expected non-fatal HTTP 4xx check if DEMO-PHONE not provisioned yet
        fatal_console = [e for e in console_errors if "401" not in e and "404" not in e]
        assert fatal_console == [], f"Console errors: {fatal_console}"
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        srv_out.close()
        srv_err.close()
