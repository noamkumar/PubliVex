from __future__ import annotations

from datetime import timedelta
import os
from pathlib import Path
import re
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
from app.api.auth import DEMO_BANNER_TEXT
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

FORBIDDEN_UI_RE = re.compile(r"\b(identified|match found|match confidence|accuracy|certified)\b", re.I)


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
def test_phase10b_real_browser_quick_start_names_in_boxes_and_policy_flows(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    backend_dir = repo_root / "backend"
    dist_dir = repo_root / "frontend" / "dist"
    if not (dist_dir / "index.html").is_file():
        pytest.fail("frontend/dist/index.html missing; run npm run build before Playwright browser test")

    base_settings = get_settings()
    model_pack_dir = base_settings.face_model_dir_path / "models" / base_settings.FACE_MODEL_NAME
    has_real_model = model_pack_dir.is_dir() and bool(list(model_pack_dir.glob("*.onnx")))

    db_file = tmp_path / "pw10b.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cmd.upgrade(alembic_cfg, "head")

    jwt_secret = "pw-10b-browser-jwt-secret-32-chars-min"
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
        db.execute(update(User).values(must_change_password=False))
        db.commit()
    engine.dispose()

    cert_file = tmp_path / "pw10b_cert.pem"
    key_file = tmp_path / "pw10b_key.pem"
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

    srv_out = (tmp_path / "pw10b_stdout.log").open("w", encoding="utf-8")
    srv_err_path = tmp_path / "pw10b_stderr.log"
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
    csp_violations: list[str] = []

    try:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            assert proc.poll() is None, "app.serve exited early"
            try:
                if httpx.get(f"{base_url}/api/system/health", verify=False, timeout=2.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.2)

        manifest = None
        h264_clip: Path | None = None
        if has_real_model:
            manifest = generate_synthetic_multicam(tmp_path / "synth_pw10b", fps=4.0)
            raw_clip = Path(manifest["cameras"][0]["file"])
            ffmpeg_bin = find_executable("ffmpeg")
            if ffmpeg_bin:
                h264_clip = tmp_path / "pw10b_h264.mp4"
                subprocess.run(
                    [
                        ffmpeg_bin,
                        "-y",
                        "-i",
                        str(raw_clip),
                        "-c:v",
                        "libx264",
                        "-pix_fmt",
                        "yuv420p",
                        str(h264_clip),
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                h264_clip = raw_clip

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
            server_500s: list[str] = []
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("response", lambda res: server_500s.append(f"{res.status} {res.url}") if res.status >= 500 else None)

            try:
                page.goto(f"{base_url}/login", wait_until="domcontentloaded")
                banner = page.get_by_test_id("demo-mode-banner")
                banner.wait_for(state="visible", timeout=15000)
                assert banner.inner_text().strip() == DEMO_BANNER_TEXT

                page.get_by_label("Username").fill("admin")
                page.get_by_label("Password").fill("admin123")
                page.get_by_role("button", name="Sign In").click()
                page.wait_for_url(f"{base_url}/", wait_until="commit", timeout=15000)

                page.get_by_test_id("getting-started-card").wait_for(state="visible", timeout=15000)
                page.get_by_test_id("quick-start-card").wait_for(state="visible", timeout=15000)

                # Connect Phone tab renders QR cleanly & MobileCamera preselects ?camera=DEMO-PHONE
                page.get_by_role("tab", name="Connect Phone").click()
                page.get_by_test_id("quick-phone-btn").click()
                page.get_by_test_id("quick-phone-qr").wait_for(state="visible", timeout=15000)
                page.goto(f"{base_url}/mobile-camera?camera=DEMO-PHONE", wait_until="domcontentloaded")
                page.locator("select").first.wait_for(state="visible", timeout=15000)

                # Settings shows Review Policy (optional, unlocked) and Live Overlay Preferences
                page.goto(f"{base_url}/settings", wait_until="domcontentloaded")
                rp_sel = page.get_by_test_id("settings-review-policy")
                rp_sel.wait_for(state="visible", timeout=15000)
                assert rp_sel.input_value() == "optional"
                assert not rp_sel.is_disabled()
                page.get_by_test_id("live-overlay-settings-form").wait_for(state="visible", timeout=15000)

                if has_real_model and manifest is not None and h264_clip is not None:
                    # Enroll synthetic participant A on /register
                    page.goto(f"{base_url}/register", wait_until="domcontentloaded")
                    page.locator("#face-photo").set_input_files(str(manifest["person_a_enroll"]))
                    page.get_by_role("button", name="Check photo and extract features").click()
                    page.get_by_text("Features extracted:", exact=False).wait_for(state="visible", timeout=25000)
                    page.locator("#face-authorized").check()
                    page.locator("#face-ref-id").fill("CASE-PW-10B")
                    page.locator("#face-name").fill("Alice Playwright")
                    if page.locator("#face-ack-warnings").count() > 0:
                        page.locator("#face-ack-warnings").check()
                    save_btn = page.get_by_role("button", name="Save profile")
                    save_btn.wait_for(state="visible", timeout=15000)
                    page.wait_for_function(
                        "() => !document.querySelector('button[type=submit]')?.disabled",
                        timeout=15000,
                    )
                    save_btn.click()
                    page.get_by_text("Enrolled profile CASE-PW-10B.", exact=False).wait_for(timeout=15000)

                    # Return to Dashboard and run Local Video Quick Start
                    page.goto(f"{base_url}/", wait_until="domcontentloaded")
                    page.get_by_test_id("quick-start-card").wait_for(state="visible", timeout=15000)
                    page.get_by_test_id("quick-video-input").set_input_files(str(h264_clip))

                    # Observe green candidate box & exact machine-match tag (retrying Replay once if clip completed fast)
                    lbl = page.get_by_test_id("face-label-candidate").first
                    try:
                        lbl.wait_for(state="visible", timeout=25000)
                    except Exception as first_exc:
                        replay_btn = page.get_by_role("button", name="Replay").first
                        if replay_btn.is_visible():
                            replay_btn.click()
                        try:
                            lbl.wait_for(state="visible", timeout=15000)
                        except Exception as second_exc:
                            srv_err.flush()
                            srv_out.flush()
                            diag = page.evaluate(
                                """async () => {
                                    const p1 = document.querySelector('section[aria-label="Monitoring panel 1"]');
                                    const qs = document.querySelector('[data-testid="quick-start-card"]');
                                    const vid = p1 ? p1.querySelector('video') : null;
                                    const ov = document.querySelector('[data-testid="synced-face-overlay-1"]');
                                    const tok = sessionStorage.getItem('publivex_access_token') || '';
                                    let demoRes = null;
                                    let ovRes = null;
                                    let detRes = null;
                                    try {
                                        const r1 = await fetch('/api/demo/status', { headers: tok ? { Authorization: 'Bearer ' + tok } : {} });
                                        demoRes = await r1.json();
                                        const cid = demoRes?.quick_video_camera?.id;
                                        if (cid) {
                                            const r2 = await fetch('/api/cameras/' + cid + '/recorded-overlays', { headers: tok ? { Authorization: 'Bearer ' + tok } : {} });
                                            ovRes = await r2.json();
                                        }
                                        const r3 = await fetch('/api/detections', { headers: tok ? { Authorization: 'Bearer ' + tok } : {} });
                                        detRes = await r3.json();
                                    } catch (e) { demoRes = String(e); }
                                    return {
                                        p1Text: p1 ? p1.innerText : null,
                                        qsText: qs ? qs.innerText : null,
                                        vid: vid ? { paused: vid.paused, ended: vid.ended, currentTime: vid.currentTime, readyState: vid.readyState, error: vid.error ? vid.error.message : null, src: Boolean(vid.src) } : null,
                                        ovHtml: ov ? ov.innerHTML : null,
                                        demoQuickVideoProc: demoRes?.quick_video_processing,
                                        ovFramesCount: ovRes?.frames?.length,
                                        ovSample: ovRes?.frames?.slice(0, 4),
                                        detTotal: detRes?.total,
                                    };
                                }"""
                            )
                            stderr_tail = srv_err_path.read_text(encoding="utf-8", errors="replace")[-3000:]
                            raise AssertionError(f"Overlay label not visible: {diag}; stderr_tail={stderr_tail}; console={console_errors}") from second_exc

                    lbl_txt = lbl.inner_text()
                    assert "Alice Playwright" in lbl_txt
                    assert "machine match - sim" in lbl_txt
                    assert "(not a probability)" in lbl_txt
                    assert "%" not in lbl_txt

                    body_txt = page.locator("main").inner_text()
                    assert "Names are machine matches from enrolled faces, not human-verified." in body_txt
                    assert not FORBIDDEN_UI_RE.search(body_txt), f"Forbidden UI word found: {body_txt}"

                    # Visit /tracking -> confirm optional-mode caption when unreviewed
                    page.goto(f"{base_url}/tracking", wait_until="domcontentloaded")
                    page.get_by_text("No human-verified sighting (review is optional in demo mode)", exact=False).wait_for(
                        state="visible", timeout=15000
                    )

                    # Clean up Quick Video via UI button
                    page.goto(f"{base_url}/", wait_until="domcontentloaded")
                    clear_btn = page.get_by_test_id("quick-video-clear-btn")
                    clear_btn.wait_for(state="visible", timeout=15000)
                    clear_btn.click()
                    clear_btn.wait_for(state="hidden", timeout=15000)

                csp_violations.extend(page.evaluate("() => window.__pvxCspViolations || []"))
            finally:
                browser.close()

        srv_err.flush()
        srv_out.flush()
        stderr_tail = srv_err_path.read_text(encoding="utf-8", errors="replace")[-4000:]
        assert csp_violations == [], f"CSP violations: {csp_violations}"
        assert page_errors == [], f"Page errors: {page_errors}"
        assert console_errors == [], f"Console errors: {console_errors}; server_500s={server_500s}; stderr={stderr_tail}"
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
