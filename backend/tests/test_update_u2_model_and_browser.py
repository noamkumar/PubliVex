from __future__ import annotations

from datetime import datetime, timezone
import io
from pathlib import Path
import socket
import subprocess
import sys
import time
import os

from alembic import command as alembic_cmd
from alembic.config import Config as AlembicConfig
import cv2
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from datetime import timedelta
from fastapi.testclient import TestClient
import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader
import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker

from ai_engine.ocr import clock_reader
from ai_engine.worker import FaceEngineClient, FaceEngineConfig
from app.api.auth import DEMO_BANNER_TEXT
from app.config import Settings, get_settings
from app.database.base import utc_now
from app.database.session import build_engine
from app.models.biometric import FaceEmbedding
from app.models.detection import Detection
from app.models.user import User
from app.services.seed_service import seed_initial_data
from camera_engine.common import find_executable
from tests.conftest import auth_header
from tests.test_update_u1_model_multisource import _load_face_patch, _paste_patch, _require_model_pack, _write_clip
from tools.make_synthetic_multicam import _blank_background, generate_synthetic_multicam

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _load_font(size: int = 24) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for cand in (
        Path(r"C:\Windows\Fonts\arialbd.ttf"),
        Path(r"C:\Windows\Fonts\arial.ttf"),
    ):
        if cand.is_file():
            try:
                return ImageFont.truetype(str(cand), size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _shrink_jpeg_bytes(path: Path, max_side: int = 1024) -> bytes:
    with Image.open(path) as im:
        rgb = im.convert("RGB")
        rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=92)
        return buf.getvalue()


def _overlay_clock_banner(bgr: np.ndarray, clock_text: str) -> np.ndarray:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    img = Image.fromarray(rgb)
    draw = ImageDraw.Draw(img)
    draw.rectangle((10, 8, 320, 72), fill=(8, 10, 12))
    draw.multiline_text((18, 14), clock_text, fill=(255, 255, 255), font=_load_font(22), spacing=4)
    return cv2.cvtColor(np.asarray(img, dtype=np.uint8), cv2.COLOR_RGB2BGR)


def _write_self_signed_cert(cert_path: Path, key_path: Path) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = utc_now()
    subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subj)
        .issuer_name(subj)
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


@pytest.mark.model
def test_u2_real_model_and_ocr_multiphoto_context_crops_and_profiles(app_ctx, tmp_path: Path) -> None:
    """Real InsightFace + RapidOCR E2E: multi-photo enrollment, OCR clock session, context crop PDF, and relaxed profile."""
    base_settings = get_settings()
    _require_model_pack(base_settings)
    if not clock_reader.is_ocr_available():
        pytest.fail("rapidocr-onnxruntime is required for U2 model E2E test")

    fixtures = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "faces"
    patch_a = _load_face_patch(fixtures / "person_a_front.jpg", size=(160, 190))

    # Clip 1 (5s @ 1fps): crisp top-left advancing clock + clear Person A face on frames 1..3
    frames_ocr: list[np.ndarray] = []
    for sec in range(5):
        bg = _blank_background(640, 480, "U2-OCR-CAM", seed=900 + sec)
        if 1 <= sec <= 3:
            bg = _paste_patch(bg, patch_a, 240, 140)
        bg = _overlay_clock_banner(bg, f"2026-07-02\n14:00:0{sec}")
        frames_ocr.append(bg)
    ocr_clip = tmp_path / "u2_real_ocr_face.mp4"
    _write_clip(ocr_clip, frames_ocr, fps=1.0)

    # Clip 2 (3s @ 2fps): unclear downscaled + blurred smaller face (~47px face height) to contrast strict (>=50px) vs cctv_relaxed (>=32px/0.45)
    small_patch = _load_face_patch(fixtures / "person_a_front.jpg", size=(130, 156))
    frames_unclear: list[np.ndarray] = []
    for i in range(6):
        bg = _blank_background(640, 480, "U2-UNCLEAR", seed=950 + i)
        if 1 <= i <= 4:
            bg = _paste_patch(bg, small_patch, 260, 170)
        dark = np.clip(bg.astype(np.float32) * 0.78, 0, 255).astype(np.uint8)
        small = cv2.resize(dark, (360, 270), interpolation=cv2.INTER_AREA)
        blur = cv2.GaussianBlur(small, (3, 3), 0.7)
        up = cv2.resize(blur, (640, 480), interpolation=cv2.INTER_LINEAR)
        frames_unclear.append(up)
    unclear_clip = tmp_path / "u2_real_unclear.mp4"
    _write_clip(unclear_clip, frames_unclear, fps=2.0)

    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")

    real_engine = FaceEngineClient(
        FaceEngineConfig(
            model_name=base_settings.FACE_MODEL_NAME,
            model_dir=str(base_settings.face_model_dir_path),
            device=base_settings.FACE_DEVICE,
            det_size=800,
            min_det_score=0.40,
            job_timeout_seconds=max(60.0, float(base_settings.FACE_JOB_TIMEOUT_SECONDS)),
            max_pending_jobs=4,
            preload=False,
            ort_intra_op_threads=4,
            ort_inter_op_threads=1,
        )
    )
    orig_eng = rt.face_engine
    orig_sched = rt.analysis_scheduler._face_engine
    rt.face_engine = real_engine
    rt.analysis_scheduler._face_engine = real_engine
    try:
        real_engine.warmup()

        # Enroll Person A with 3 distinct reference photos
        with (fixtures / "person_a_front_enroll.jpg").open("rb") as fh1:
            reg = client.post(
                "/api/persons/register",
                headers=admin_hdr,
                files={"photo": ("p1.jpg", fh1, "image/jpeg")},
                data={
                    "case_ref": "CASE-U2-REAL",
                    "display_name": "U2 Real Subject",
                    "case_type": "missing_child",
                    "authorization_confirmed": "true",
                    "acknowledge_warnings": "true",
                },
            )
        assert reg.status_code == 201, reg.text
        person_id = int(reg.json()["person"]["id"])

        for extra_name in ("person_a_front_2.jpg", "person_a_side.jpg"):
            jb = _shrink_jpeg_bytes(fixtures / extra_name, max_side=1024)
            add_r = client.post(
                f"/api/persons/{person_id}/embeddings",
                headers=admin_hdr,
                files={"photo": (extra_name, io.BytesIO(jb), "image/jpeg")},
                data={"authorization_confirmed": "true", "acknowledge_warnings": "true"},
            )
            assert add_r.status_code == 201, add_r.text

        detail = client.get(f"/api/persons/{person_id}", headers=admin_hdr).json()
        assert detail["active_photo_count"] == 3

        # Upload & OCR-detect Clip 1
        with ocr_clip.open("rb") as fh_clip:
            up1 = client.post(
                "/api/videos/upload",
                headers=admin_hdr,
                files={"file": ("u2_ocr_real.mp4", fh_clip, "video/mp4")},
                data={"title": "U2 Real OCR Clip"},
            )
        assert up1.status_code == 201, up1.text
        mid1 = int(up1.json()["id"])

        ocr_res = client.post(
            f"/api/videos/{mid1}/time-overlay/detect",
            headers=admin_hdr,
            json={"date_format": "auto", "timezone": "UTC"},
        )
        assert ocr_res.status_code == 200, ocr_res.text
        ocr_body = ocr_res.json()
        assert ocr_body["verdict"] == "verified", ocr_body

        # Start Offline video processing (virtual OFFLINE-VIDEO-*) with OCR timestamps
        proc1 = client.post(
            f"/api/videos/{mid1}/process",
            headers=admin_hdr,
            json={
                "camera_id": None,
                "session_mode": "batch",
                "sample_fps": 1.0,
                "playback_speed": "as_fast_as_possible",
                "match_profile": "balanced",
                "ocr_enabled": True,
                "ocr_roi_json": ocr_body["detected_roi_norm"],
                "ocr_date_format": ocr_body.get("detected_format") or "auto",
                "ocr_timezone": "UTC",
                "ocr_verdict": ocr_body["verdict"],
                "ocr_fit_json": {"base_utc": ocr_body["base_utc"], "slope": ocr_body["slope"]},
            },
        )
        assert proc1.status_code == 200, proc1.text
        sid1 = proc1.json()["id"]

        for _ in range(120):
            s_map = {s["id"]: s for s in client.get("/api/processing/sessions?limit=20", headers=admin_hdr).json()}
            if sid1 in s_map and s_map[sid1]["status"] in {"completed", "completed_with_errors", "failed"}:
                if rt.event_writer.queue_depth() == 0:
                    time.sleep(0.3)
                    break
            time.sleep(0.2)

        with SessionLocal() as db:
            det = db.scalar(select(Detection).where(Detection.processing_session_id == sid1, Detection.person_id == person_id))
            assert det is not None
            assert det.timestamp_source == "video_overlay_ocr"
            assert det.event_time is not None and det.event_time.year == 2026 and det.event_time.month == 7 and det.event_time.day == 2
            assert isinstance(det.bbox_json, dict) and "crop_bbox_norm" in det.bbox_json

        # Check database replay overlays + PDF export with context crop
        ov1 = client.get(f"/api/videos/{mid1}/overlay?session_id={sid1}", headers=admin_hdr).json()
        assert ov1["source"] == "database" and int(ov1["session"]["sample_count"]) >= 1
        assert any(f["label"] == "U2 Real Subject" for fr in ov1["frames"] for f in fr["faces"])

        pdf_r = client.post(
            "/api/reports/export",
            headers=admin_hdr,
            json={
                "report_type": "person",
                "filters": {"person_id": person_id, "policy": "confirmed_and_pending"},
                "format": "pdf",
                "reason_category": "case_investigation",
                "include_photos": True,
                "include_names": True,
            },
        )
        assert pdf_r.status_code == 200 and b"/Subtype /Image" in pdf_r.content
        txt = "\n".join(pg.extract_text() or "" for pg in PdfReader(io.BytesIO(pdf_r.content)).pages)
        assert "U2 Real Subject" in txt

        # Unclear degraded CCTV clip: cctv_relaxed recovers >= strict detections
        with unclear_clip.open("rb") as fh_u:
            up2 = client.post(
                "/api/videos/upload",
                headers=admin_hdr,
                files={"file": ("u2_unclear.mp4", fh_u, "video/mp4")},
                data={"title": "Unclear Degraded Clip"},
            )
        mid2 = int(up2.json()["id"])

        counts_by_profile: dict[str, int] = {}
        for prof_name in ("strict", "cctv_relaxed"):
            pr = client.post(
                f"/api/videos/{mid2}/process",
                headers=admin_hdr,
                json={
                    "camera_id": None,
                    "session_mode": "batch",
                    "sample_fps": 2.0,
                    "playback_speed": "as_fast_as_possible",
                    "match_profile": prof_name,
                    "recording_time_unknown": True,
                    "confirm_reprocess": True,
                },
            )
            assert pr.status_code == 200, pr.text
            sid_p = pr.json()["id"]
            for _ in range(120):
                sm = {s["id"]: s for s in client.get("/api/processing/sessions?limit=20", headers=admin_hdr).json()}
                if sid_p in sm and sm[sid_p]["status"] in {"completed", "completed_with_errors", "failed"}:
                    if rt.event_writer.queue_depth() == 0:
                        time.sleep(0.3)
                        break
                time.sleep(0.2)
            with SessionLocal() as db:
                dets_p = list(db.scalars(select(Detection).where(Detection.processing_session_id == sid_p)).all())
                counts_by_profile[prof_name] = len(dets_p)

        assert counts_by_profile["strict"] == 0, counts_by_profile
        assert counts_by_profile["cctv_relaxed"] >= 1, counts_by_profile
    finally:
        rt.face_engine = orig_eng
        rt.analysis_scheduler._face_engine = orig_sched
        real_engine.close()


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="Playwright package is not installed in backend .venv")
def test_u2_real_browser_chromium_workflows(tmp_path: Path) -> None:
    """Real Chromium Playwright verification of U2 Dashboard 4 panels, Offline video, Batch OCR workspace, History, and Multi-Photo."""
    repo_root = Path(__file__).resolve().parents[2]
    backend_dir = repo_root / "backend"
    dist_dir = repo_root / "frontend" / "dist"
    if not (dist_dir / "index.html").is_file():
        pytest.fail("frontend/dist/index.html missing; run npm run build before Playwright browser test")

    base_settings = get_settings()
    model_pack_dir = base_settings.face_model_dir_path / "models" / base_settings.FACE_MODEL_NAME
    has_real_model = model_pack_dir.is_dir() and bool(list(model_pack_dir.glob("*.onnx")))

    db_file = tmp_path / "pwu2.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cmd.upgrade(alembic_cfg, "head")

    jwt_secret = "pw-u2-browser-jwt-secret-32-chars-min"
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

    cert_file = tmp_path / "pwu2_cert.pem"
    key_file = tmp_path / "pwu2_key.pem"
    _write_self_signed_cert(cert_file, key_file)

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

    srv_out = (tmp_path / "pwu2_stdout.log").open("w", encoding="utf-8")
    srv_err_path = tmp_path / "pwu2_stderr.log"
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
    server_500s: list[str] = []

    try:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            assert proc.poll() is None, "app.serve exited early"
            try:
                if httpx.get(f"{base_url}/api/system/health", verify=False, timeout=2.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.2)

        fixtures = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "faces"
        patch_a = _load_face_patch(fixtures / "person_a_front.jpg", size=(160, 190))
        raw_frames = []
        for sec in range(4):
            bg = _blank_background(640, 480, "PW-U2-OCR", seed=120 + sec)
            if 1 <= sec <= 2:
                bg = _paste_patch(bg, patch_a, 240, 140)
            raw_frames.append(_overlay_clock_banner(bg, f"2026-08-10\n11:20:0{sec}"))
        raw_mp4 = tmp_path / "pwu2_raw.mp4"
        _write_clip(raw_mp4, raw_frames, fps=1.0)
        ffmpeg_bin = find_executable("ffmpeg")
        if ffmpeg_bin:
            play_mp4 = tmp_path / "pwu2_h264.mp4"
            subprocess.run(
                [ffmpeg_bin, "-y", "-i", str(raw_mp4), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(play_mp4)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            play_mp4 = raw_mp4

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(ignore_https_errors=True)
            page = context.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("response", lambda res: server_500s.append(f"{res.status} {res.url}") if res.status >= 500 else None)

            try:
                page.goto(f"{base_url}/login", wait_until="domcontentloaded")
                page.get_by_test_id("demo-mode-banner").wait_for(state="visible", timeout=15000)
                page.get_by_label("Username").fill("admin")
                page.get_by_label("Password").fill("admin123")
                page.get_by_role("button", name="Sign In").click()
                page.wait_for_url(f"{base_url}/", wait_until="commit", timeout=15000)

                # Dashboard renders 4 LivePanels & review_policy='off' hides Pending Reviews KPI
                for n in range(1, 5):
                    page.get_by_test_id(f"live-panel-{n}").wait_for(state="visible", timeout=15000)
                assert page.get_by_text("Pending Reviews", exact=True).count() == 0

                if has_real_model:
                    # Enroll Person A first
                    page.goto(f"{base_url}/register", wait_until="domcontentloaded")
                    page.locator("#face-photo").set_input_files(str(fixtures / "person_a_front_enroll.jpg"))
                    page.get_by_role("button", name="Check photo and extract features").click()
                    page.get_by_text("Features extracted:", exact=False).wait_for(state="visible", timeout=25000)
                    page.locator("#face-authorized").check()
                    page.locator("#face-ref-id").fill("CASE-U2-PW")
                    page.locator("#face-name").fill("Priya Playwright")
                    if page.locator("#face-ack-warnings").count() > 0:
                        page.locator("#face-ack-warnings").check()
                    page.wait_for_function("() => !document.querySelector('button[type=submit]')?.disabled", timeout=15000)
                    page.get_by_role("button", name="Save profile").click()
                    page.get_by_text("Enrolled profile CASE-U2-PW.", exact=False).wait_for(state="visible", timeout=15000)

                    # Registered Faces: click View button -> Add Another Photo modal flow -> count 1 -> 2
                    extra_a2 = tmp_path / "extra_a2.jpg"
                    extra_a2.write_bytes(_shrink_jpeg_bytes(fixtures / "person_a_front_2.jpg", max_side=1024))
                    page.goto(f"{base_url}/faces", wait_until="domcontentloaded")
                    priya_row = page.locator("tr", has_text="Priya Playwright").first
                    priya_row.wait_for(state="visible", timeout=15000)
                    priya_row.get_by_role("button", name="View").click()
                    page.get_by_test_id("person-reference-photos-section").wait_for(state="visible", timeout=15000)
                    page.get_by_test_id("detail-add-photo-btn").click()
                    page.locator("#reenroll-photo-input").set_input_files(str(extra_a2))
                    page.wait_for_function(
                        "() => document.querySelectorAll(\"div[role='dialog'] input[type='checkbox']\").length >= 1",
                        timeout=25000,
                    )
                    cbs = page.locator("div[role='dialog'] input[type='checkbox']")
                    for idx in range(cbs.count()):
                        cb = cbs.nth(idx)
                        if not cb.is_checked():
                            cb.check()
                    page.get_by_role("button", name="Add Reference Photo").click()
                    page.wait_for_function(
                        "() => document.querySelectorAll(\"[data-testid^='detail-ref-photo-card-']\").length >= 2",
                        timeout=20000,
                    )

                # Dashboard Panel 1 Offline Video mode
                page.goto(f"{base_url}/", wait_until="domcontentloaded")
                page.locator("#panel-select-1").select_option("__OFFLINE_VIDEO__")
                page.get_by_test_id("panel-offline-upload-1").set_input_files(str(play_mp4))
                page.get_by_test_id("panel-offline-video-1").wait_for(state="visible", timeout=20000)
                assert "Offline video (uploaded file)" in page.get_by_test_id("live-panel-1").inner_text()
                if page.get_by_test_id("panel-stop-processing-1").count() > 0:
                    page.get_by_test_id("panel-stop-processing-1").click()
                    page.wait_for_timeout(500)

                # Video Processing 4-slot Batch Workspace + OCR + Profile + Start + View results
                page.goto(f"{base_url}/video-processing", wait_until="domcontentloaded")
                page.get_by_test_id("vp-batch-slots-section").wait_for(state="visible", timeout=15000)
                for n in range(1, 5):
                    page.get_by_test_id(f"vp-slot-{n}").wait_for(state="visible", timeout=15000)
                page.get_by_test_id("vp-slot-file-input-1").set_input_files(str(play_mp4))
                page.get_by_test_id("vp-slot-detect-ocr-1").wait_for(state="visible", timeout=20000)
                page.get_by_test_id("vp-slot-detect-ocr-1").click()
                page.get_by_test_id("vp-slot-ocr-verdict-1").wait_for(state="visible", timeout=25000)
                verdict_txt = page.get_by_test_id("vp-slot-ocr-verdict-1").inner_text().lower()
                assert "clock ok" in verdict_txt or "verified" in verdict_txt

                page.get_by_test_id("vp-slot-custom-roi-toggle-1").click()
                page.locator("[data-testid^='ocr-roi-canvas-']").first.wait_for(state="visible", timeout=10000)
                page.get_by_test_id("vp-slot-profile-1").select_option("cctv_relaxed")
                page.get_by_text("Threshold values are provisional estimates pending site calibration", exact=False).wait_for(
                    state="visible", timeout=10000
                )

                page.get_by_test_id("vp-slot-start-1").click()
                page.get_by_test_id("vp-slot-results-1").wait_for(state="visible", timeout=30000)
                page.get_by_test_id("vp-slot-1").get_by_text("completed", exact=False).wait_for(state="visible", timeout=30000)
                page.get_by_test_id("vp-slot-results-1").click()
                page.wait_for_url("**/history?session_id=*", timeout=15000)
                page.get_by_role("heading", name="Detection History").wait_for(state="visible", timeout=15000)
                assert page.get_by_text("Review Status", exact=True).count() == 0

                assert console_errors == [], f"Console errors: {console_errors}"
                assert page_errors == [], f"Page errors: {page_errors}"
                assert server_500s == [], f"HTTP 500s: {server_500s}"
            finally:
                context.close()
                browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        srv_out.close()
        srv_err.close()
