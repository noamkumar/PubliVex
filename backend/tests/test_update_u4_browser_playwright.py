from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import ipaddress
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
import numpy as np
from PIL import Image, ImageDraw
import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.database.session import build_engine
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, MediaObject
from app.models.detection import Detection
from app.models.facility import Facility, Location
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.biometric_crypto import encrypt_biometric_bytes, encrypt_embedding_vector
from app.services.seed_service import seed_initial_data
from app.storage import build_media_store


REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"
SCREENSHOT_DIR = REPO_ROOT / "docs" / "screenshots"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _write_self_signed_cert(cert_path: Path, key_path: Path) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=7))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _synthetic_avatar_jpeg(size: tuple[int, int] = (320, 320)) -> bytes:
    """Create a purely geometric synthetic avatar image (no real person) for UI screenshots."""
    im = Image.new("RGB", size, (24, 40, 68))
    dr = ImageDraw.Draw(im)
    w, h = size
    dr.rectangle((0, int(h * 0.65), w, h), fill=(36, 56, 88))
    dr.ellipse((int(w * 0.28), int(h * 0.16), int(w * 0.72), int(h * 0.62)), fill=(224, 188, 160))
    dr.ellipse((int(w * 0.38), int(h * 0.30), int(w * 0.44), int(h * 0.36)), fill=(30, 41, 59))
    dr.ellipse((int(w * 0.56), int(h * 0.30), int(w * 0.62), int(h * 0.36)), fill=(30, 41, 59))
    dr.arc((int(w * 0.42), int(h * 0.42), int(w * 0.58), int(h * 0.52)), start=10, end=170, fill=(140, 65, 60), width=3)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def test_update_u4_real_browser_e2e_and_screenshots(tmp_path: Path) -> None:
    """Real Playwright Chromium E2E tour against live HTTPS app.serve + built frontend/dist."""
    assert (FRONTEND_DIST / "index.html").exists(), "Run `npm run build` in frontend/ before browser E2E."
    from playwright.sync_api import sync_playwright

    db_file = tmp_path / "u4_browser.db"
    storage_root = tmp_path / "storage"
    backup_dir = tmp_path / "backups"
    log_dir = tmp_path / "logs"
    cert_dir = tmp_path / "certs"
    for d in (storage_root, backup_dir, log_dir, cert_dir):
        d.mkdir(parents=True, exist_ok=True)
    cert_path = cert_dir / "dev-cert.pem"
    key_path = cert_dir / "dev-key.pem"
    _write_self_signed_cert(cert_path, key_path)

    sec_key = Fernet.generate_key().decode("utf-8")
    bio_key = Fernet.generate_key().decode("utf-8")
    jwt_secret = "playwright-u4-jwt-secret-key-min-32-chars"

    cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "app" / "database" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file.as_posix()}")
    alembic_cmd.upgrade(cfg, "head")

    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET=jwt_secret,
        SECRETS_ENCRYPTION_KEY=sec_key,
        BIOMETRIC_ENCRYPTION_KEY=bio_key,
        STORAGE_ROOT=str(storage_root),
        BACKUP_DIR=str(backup_dir),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
    )
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    try:
        with sf() as db:
            seed_initial_data(db, settings)
            db.execute(update(User).values(must_change_password=False))
            adm = db.scalar(select(User).where(User.username == "admin"))
            fac = Facility(name="North Hub", facility_type="transit")
            db.add(fac)
            db.flush()
            loc = Location(facility_id=fac.id, name="Main Concourse", location_type="zone", is_active=True)
            db.add(loc)
            db.flush()
            cam = Camera(
                camera_code="CAM-U4-1",
                name="North Entry Cam",
                source_type="CCTV",
                source_mode="LIVE",
                location_id=loc.id,
                is_enabled=True,
                status="configured",
                clock_offset_seconds=0,
                is_system=False,
            )
            db.add(cam)
            db.flush()
            sess = ProcessingSession(
                id="00000000-0000-0000-0000-00000000e2e1",
                camera_id=cam.id,
                source_type="CCTV",
                source_mode="LIVE",
                status="completed",
                sample_fps=2.0,
                max_frame_side=960,
                session_mode="live_paced",
                started_by=adm.id,
            )
            db.add(sess)
            db.flush()

            store = build_media_store(settings)
            jpg = _synthetic_avatar_jpeg()
            enc_ref = encrypt_biometric_bytes(jpg, settings)
            enc_ev = encrypt_biometric_bytes(jpg, settings)
            put_ref = store.put_bytes("reference_face", enc_ref, ext="bin")
            put_ev = store.put_bytes("detection_evidence", enc_ev, ext="bin")
            mo_ref = MediaObject(
                storage_key=put_ref.storage_key,
                media_type="reference_face",
                mime_type="image/jpeg",
                size_bytes=len(enc_ref),
                checksum="a" * 64,
                is_encrypted=True,
            )
            mo_ev = MediaObject(
                storage_key=put_ev.storage_key,
                media_type="detection_evidence",
                mime_type="image/jpeg",
                size_bytes=len(enc_ev),
                checksum="b" * 64,
                is_encrypted=True,
            )
            db.add_all([mo_ref, mo_ev])
            db.flush()

            person = Person(
                case_ref="CASE-SYN-01",
                display_name="Synthetic Sample",
                case_type="missing_child",
                status="active",
                created_by=adm.id,
            )
            db.add(person)
            db.flush()
            vec = np.zeros(512, dtype=np.float32)
            vec[0] = 1.0
            db.add(
                FaceEmbedding(
                    person_id=person.id,
                    is_active=True,
                    model_name="buffalo_l/w600k_r50",
                    model_version="buffalo_l-synth",
                    dimension=512,
                    detector_name="buffalo_l/det_10g",
                    detector_version="buffalo_l-det",
                    alignment_spec="arcface_112_5pt_similarity",
                    embedding_normalization="l2",
                    det_score=0.95,
                    bbox_json={"x": 0.25, "y": 0.16, "w": 0.45, "h": 0.45},
                    quality_json={"ok": True},
                    source_media_id=mo_ref.id,
                    enrolled_by=adm.id,
                    authorization_confirmed=True,
                    vector_data=encrypt_embedding_vector(vec.tobytes(), 512, settings),
                )
            )
            now_utc = datetime.now(timezone.utc)
            det = Detection(
                person_id=person.id,
                case_ref_snapshot="CASE-SYN-01",
                camera_id=cam.id,
                location_id=loc.id,
                camera_code_snapshot="CAM-U4-1",
                camera_name_snapshot="North Entry Cam",
                facility_snapshot="North Hub",
                location_path_snapshot="North Hub / Main Concourse",
                processing_session_id=sess.id,
                media_id=mo_ev.id,
                evidence_state="active",
                event_time=now_utc,
                timestamp_source="server_receive",
                ingested_at=now_utc,
                similarity_score=0.84,
                threshold_used=0.55,
                model_name="buffalo_l/w600k_r50",
                model_version="buffalo_l-synth",
                detector_version="buffalo_l-det",
                alignment_spec="arcface_112_5pt_similarity",
                face_px=112.0,
                det_score=0.94,
                bbox_json={
                    "x": 0.25,
                    "y": 0.16,
                    "w": 0.45,
                    "h": 0.45,
                    "context_margin": 0.4,
                    "crop_bbox_norm": {"x1": 0.25, "y1": 0.16, "x2": 0.70, "y2": 0.62},
                },
                review_status="pending",
            )
            db.add(det)
            db.commit()
    finally:
        engine.dispose()

    port = _free_port()
    env = os.environ.copy()
    env.pop("TESTING", None)
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["DATABASE_URL"] = f"sqlite:///{db_file.as_posix()}"
    env["STORAGE_ROOT"] = str(storage_root)
    env["BACKUP_DIR"] = str(backup_dir)
    env["LOG_DIR"] = str(log_dir)
    env["STATIC_DIR"] = str(FRONTEND_DIST)
    env["JWT_SECRET"] = jwt_secret
    env["SECRETS_ENCRYPTION_KEY"] = sec_key
    env["BIOMETRIC_ENCRYPTION_KEY"] = bio_key
    env["FACE_MODEL_DIR"] = str(BACKEND_ROOT / "models")
    env["DEPLOYMENT_MODE"] = "demo"
    env["FACE_ENGINE_PRELOAD"] = "false"
    env["TLS_CERT_FILE"] = str(cert_path)
    env["TLS_KEY_FILE"] = str(key_path)
    env["HOST"] = "127.0.0.1"
    env["PORT"] = str(port)
    env["DEBUG_DOCS"] = "false"
    env["LOG_LEVEL"] = "WARNING"

    out_log = tmp_path / "pw_srv_out.log"
    err_log = tmp_path / "pw_srv_err.log"
    fout = out_log.open("w", encoding="utf-8")
    ferr = err_log.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.serve", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_ROOT),
        env=env,
        stdout=fout,
        stderr=ferr,
        text=True,
    )
    base_url = f"https://127.0.0.1:{port}"
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

    try:
        deadline = time.monotonic() + 30.0
        ready = False
        with httpx.Client(base_url=base_url, verify=False, timeout=5.0) as hc:
            while time.monotonic() < deadline:
                assert proc.poll() is None, f"app.serve exited early: {err_log.read_text()}"
                try:
                    if hc.get("/api/system/health").status_code == 200:
                        ready = True
                        break
                except Exception:
                    pass
                time.sleep(0.25)
        assert ready, f"Server not healthy in time: {err_log.read_text()}"

        page_errors: list[str] = []
        server_5xx: list[str] = []

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(ignore_https_errors=True, viewport={"width": 1440, "height": 900})
            page = context.new_page()
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("response", lambda r: server_5xx.append(f"{r.status} {r.url}") if r.status >= 500 else None)

            # 1) Login -> Dashboard (dark default)
            page.goto(f"{base_url}/login", wait_until="domcontentloaded")
            page.get_by_label("Username").fill("admin")
            page.get_by_label("Password").fill("admin123")
            page.get_by_role("button", name="Sign In").click()
            page.wait_for_url(f"{base_url}/", timeout=15000)
            page.get_by_test_id("dashboard-live-panels-grid").wait_for(state="visible", timeout=15000)
            assert page.evaluate("document.documentElement.dataset.theme") == "dark"

            # 2x2 -> 1+3 spotlight & back -> tour shortcut -> screenshot dark
            page.get_by_test_id("layout-1plus3-btn").click()
            assert page.get_by_test_id("panels-grid-container").get_attribute("data-layout-mode") == "1+3"
            page.get_by_test_id("layout-2x2-btn").click()
            assert page.get_by_test_id("panels-grid-container").get_attribute("data-layout-mode") == "2x2"
            page.keyboard.press("Shift+?")
            page.get_by_test_id("shortcuts-tour-modal").wait_for(state="visible", timeout=5000)
            page.keyboard.press("Escape")
            page.get_by_test_id("shortcuts-tour-modal").wait_for(state="hidden", timeout=5000)
            page.wait_for_timeout(300)
            page.screenshot(path=str(SCREENSHOT_DIR / "dashboard-dark.png"))

            # Toggle Light mode -> screenshot light -> restore dark
            page.get_by_test_id("theme-toggle-btn").click()
            assert page.evaluate("document.documentElement.dataset.theme") == "light"
            assert page.evaluate("window.localStorage.getItem('publivex_theme')") == "light"
            page.wait_for_timeout(200)
            page.screenshot(path=str(SCREENSHOT_DIR / "dashboard-light.png"))
            page.get_by_test_id("theme-toggle-btn").click()
            assert page.evaluate("document.documentElement.dataset.theme") == "dark"

            # 2) Video Processing page
            page.locator('nav a[href="/video-processing"]').first.click()
            page.wait_for_url(f"{base_url}/video-processing", timeout=10000)
            page.locator("main").first.wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(300)
            page.screenshot(path=str(SCREENSHOT_DIR / "video-processing.png"))

            # 3) Detection History -> Plain box-free snapshot + Lightbox modal
            page.locator('nav a[href="/history"]').first.click()
            page.wait_for_url(f"{base_url}/history", timeout=10000)
            page.get_by_text("DET-").first.wait_for(state="visible", timeout=10000)
            page.get_by_test_id("snapshot-plain").first.wait_for(state="visible", timeout=8000)
            assert page.get_by_test_id("snapshot-plain").count() >= 1
            assert page.get_by_test_id("snapshot-with-context-box").count() == 0
            page.get_by_text("DET-").first.click()
            page.get_by_test_id("evidence-lightbox-btn").wait_for(state="visible", timeout=8000)
            page.get_by_test_id("evidence-lightbox-btn").click()
            page.get_by_test_id("snapshot-lightbox-overlay").wait_for(state="visible", timeout=5000)
            page.wait_for_timeout(250)
            page.screenshot(path=str(SCREENSHOT_DIR / "history-lightbox.png"))
            page.keyboard.press("Escape")
            page.keyboard.press("Escape")

            # 4) Tracking Live page
            page.locator('nav a[href="/tracking"]').first.click()
            page.wait_for_url(f"{base_url}/tracking", timeout=10000)
            page.get_by_test_id("tracking-live-badge").wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(300)
            page.screenshot(path=str(SCREENSHOT_DIR / "tracking-live.png"))

            # 5) Settings Model Status & Live Display controls
            page.locator('nav a[href="/settings"]').first.click()
            page.wait_for_url(f"{base_url}/settings", timeout=10000)
            page.get_by_test_id("reextract-embeddings-btn").wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(250)
            page.screenshot(path=str(SCREENSHOT_DIR / "settings-models.png"))
            page.get_by_role("tab", name="Live display").click()
            page.get_by_test_id("live-display-preview").first.wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(200)
            page.screenshot(path=str(SCREENSHOT_DIR / "settings-live-display.png"))

            # 6) Mobile responsive viewport
            page.set_viewport_size({"width": 390, "height": 844})
            page.locator('header button[aria-label="Open navigation menu"]').click()
            page.locator('aside a[href="/"]:visible').first.click()
            page.wait_for_url(f"{base_url}/", timeout=10000)
            page.get_by_test_id("dashboard-live-panels-grid").wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(250)
            page.screenshot(path=str(SCREENSHOT_DIR / "mobile-viewport.png"))

            browser.close()

        assert not page_errors, f"Unhandled pageerror in Chromium: {page_errors}"
        assert not server_5xx, f"HTTP 5xx errors during Playwright tour: {server_5xx}"
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
        fout.close()
        ferr.close()
