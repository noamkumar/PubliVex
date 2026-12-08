from __future__ import annotations

import io
from datetime import datetime, timezone
import hashlib
import io
from pathlib import Path

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.database.base import utc_now
from app.models.audit import AuditLog
from app.models.camera import Camera, MediaObject as CamMediaObject
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.analysis.matcher import crop_face_context_jpeg, zoom_snapshot_to_margin
from app.services.analysis.settings_store import LiveOverlaySettingsManager
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.frame_hub import FramePreviewHub
from app.storage import build_media_store
from tests.conftest import auth_header, make_client_for_settings
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding
from tests.test_update_u2_core import _seed_detection


def test_part_a_overlay_defaults_audit_permissions_and_case_type_privacy(tmp_path: Path) -> None:
    """Verify U4 Part A overlay defaults, admin audit, validation, and biometric_view gate on case_type."""
    demo_settings = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'u4_ov.db').as_posix()}",
        JWT_SECRET="u4-part-a-overlay-jwt-secret-key-32",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        LOG_DIR=str(tmp_path / "logs"),
        DEPLOYMENT_MODE="demo",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
    )
    app, eng, SessionLocal = make_client_for_settings(demo_settings)
    try:
        with TestClient(app) as client:
            h = client.get("/api/system/health").json()
            assert h["live_overlay"] == {
                "show_names": True,
                "uncertain_shows_name": True,
                "show_score": False,
                "show_no_match_label": False,
                "show_landmarks": False,
                "overlay_style": "reference",
                "name_bar_size": "standard",
                "show_unregistered_boxes": False,
                "show_case_type_tag": False,
                "snapshot_draw_box": False,
            }

            admin_hdr = auth_header(client, "admin", "admin123")
            op_hdr = auth_header(client, "operator", "operator123")

            # Operator cannot edit overlay settings
            r_op = client.patch(
                "/api/settings/live-overlay",
                headers=op_hdr,
                json={"overlay_style": "green"},
            )
            assert r_op.status_code == 403

            # Invalid overlay_style or name_bar_size fails validation cleanly (422)
            assert (
                client.patch(
                    "/api/settings/live-overlay",
                    headers=admin_hdr,
                    json={"overlay_style": "purple"},
                ).status_code
                == 422
            )
            assert (
                client.patch(
                    "/api/settings/live-overlay",
                    headers=admin_hdr,
                    json={"name_bar_size": "giant"},
                ).status_code
                == 422
            )

            # Admin updates new Part A settings -> audited & returned in /me + health
            r_patch = client.patch(
                "/api/settings/live-overlay",
                headers=admin_hdr,
                json={
                    "overlay_style": "green",
                    "name_bar_size": "large",
                    "show_unregistered_boxes": True,
                    "show_case_type_tag": True,
                    "snapshot_draw_box": True,
                },
            )
            assert r_patch.status_code == 200, r_patch.text
            ov = r_patch.json()
            assert ov["overlay_style"] == "green"
            assert ov["name_bar_size"] == "large"
            assert ov["show_unregistered_boxes"] is True
            assert ov["show_case_type_tag"] is True
            assert ov["snapshot_draw_box"] is True

            me = client.get("/api/auth/me", headers=admin_hdr).json()
            assert me["live_overlay"]["overlay_style"] == "green"
            assert me["live_overlay"]["name_bar_size"] == "large"

        with SessionLocal() as db:
            logs = list(
                db.scalars(
                    select(AuditLog).where(AuditLog.action == "live_overlay_settings_changed")
                ).all()
            )
            assert len(logs) == 1
            assert logs[0].details["new"]["overlay_style"] == "green"
    finally:
        eng.dispose()

    # Verify _personalize_analysis_payload gates case_type cleanly on permission + toggle + never exposes 'suspect'
    raw_payload = {
        "type": "analysis_result",
        "seq": 1,
        "faces": [
            {
                "bbox_norm": [0.1, 0.1, 0.3, 0.4],
                "kind": "candidate",
                "score": 0.85,
                "_candidate_display_name": "Aarav",
                "_candidate_person_ref": "CASE-MC-1",
                "_candidate_case_type": "missing_child",
            },
            {
                "bbox_norm": [0.5, 0.1, 0.7, 0.4],
                "kind": "candidate",
                "score": 0.77,
                "_candidate_display_name": "Invalid Role",
                "_candidate_person_ref": "CASE-SUS",
                "_candidate_case_type": "suspect",
            },
        ],
    }
    off_res = FramePreviewHub._personalize_analysis_payload(
        raw_payload,
        can_view_biometric=True,
        overlay_cfg={"show_names": True, "show_case_type_tag": False},
    )
    assert "case_type" not in off_res["faces"][0]

    on_bio = FramePreviewHub._personalize_analysis_payload(
        raw_payload,
        can_view_biometric=True,
        overlay_cfg={"show_names": True, "show_case_type_tag": True},
    )
    assert on_bio["faces"][0]["case_type"] == "missing_child"
    assert "case_type" not in on_bio["faces"][1]  # 'suspect' always stripped!

    on_nobio = FramePreviewHub._personalize_analysis_payload(
        raw_payload,
        can_view_biometric=False,
        overlay_cfg={"show_names": True, "show_case_type_tag": True},
    )
    assert "case_type" not in on_nobio["faces"][0]
    assert on_nobio["faces"][0]["label"] is None


def test_part_b_plain_centered_snapshots_and_opt_in_pdf_boxes(tmp_path: Path) -> None:
    """Verify U4 Part B snapshots are plain centered context crops (~60-70% height) and box-free by default."""
    settings = Settings(
        DATABASE_URL=f"sqlite:///{(tmp_path / 'u4_snap.db').as_posix()}",
        JWT_SECRET="u4-part-b-snapshot-jwt-secret-32",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage_snap"),
        LOG_DIR=str(tmp_path / "logs_snap"),
        DEPLOYMENT_MODE="demo",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
    )
    assert settings.EVIDENCE_CONTEXT_MARGIN == 0.4
    assert settings.SNAPSHOT_DRAW_BOX is False

    # Construct a frame with solid dark background and bright green box test check:
    # crop_face_context_jpeg MUST NOT draw any colored rectangle onto the JPEG bytes.
    frame_bgr = np.full((360, 640, 3), (45, 50, 55), dtype=np.uint8)
    # Paint distinctive face area at center [270..370, 120..240] (100x120)
    frame_bgr[120:240, 270:370] = (180, 190, 200)

    jpeg_bytes, meta = crop_face_context_jpeg(
        frame_bgr,
        [270.0, 120.0, 370.0, 240.0],
        margin=settings.EVIDENCE_CONTEXT_MARGIN,
    )
    with Image.open(io.BytesIO(jpeg_bytes)) as im:
        arr = np.asarray(im.convert("RGB"))
    # With 0.4 margin above & below -> face height = 1.0 / (1 + 2*0.4) = 0.556..0.60 of crop height
    cb = meta["crop_bbox_norm"]
    face_h_frac = cb["y2"] - cb["y1"]
    assert 0.50 <= face_h_frac <= 0.72
    assert abs(((cb["x1"] + cb["x2"]) / 2.0) - 0.5) < 0.03
    assert abs(((cb["y1"] + cb["y2"]) / 2.0) - 0.5) < 0.03
    # Assert zero bright red (#ef4444) or bright green (#22c55e) rectangle pixels were drawn on snapshot!
    bright_green = (arr[:, :, 1] > 180) & (arr[:, :, 0] < 80)
    bright_red = (arr[:, :, 0] > 210) & (arr[:, :, 1] < 90)
    assert int(bright_green.sum()) == 0
    assert int(bright_red.sum()) == 0

    # Verify zoom_snapshot_to_margin tightens legacy wider crops cleanly
    wide_jpeg, wide_meta = crop_face_context_jpeg(frame_bgr, [270.0, 120.0, 370.0, 240.0], margin=1.2)
    tight_jpeg, tight_meta = zoom_snapshot_to_margin(wide_jpeg, wide_meta, margin=0.4)
    assert tight_meta["context_margin"] == 0.4
    tight_face_h = tight_meta["crop_bbox_norm"]["y2"] - tight_meta["crop_bbox_norm"]["y1"]
    assert tight_face_h > (wide_meta["crop_bbox_norm"]["y2"] - wide_meta["crop_bbox_norm"]["y1"])

    # Verify DB-backed plain vs opt-in snapshot_draw_box in PDF reports
    app, eng, SessionLocal = make_client_for_settings(settings)
    try:
        with TestClient(app) as client:
            admin_hdr = auth_header(client, "admin", "admin123")
            _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-SNAP-U4", source_mode="LIVE")
            with SessionLocal() as db:
                admin_u = db.scalar(select(User).where(User.username == "admin"))
                assert admin_u is not None
                person = _seed_person_with_embedding(
                    db,
                    settings,
                    case_ref="CASE-SNAP-1",
                    display_name="Snap Subject",
                )
                sess_pdf = ProcessingSession(
                    id="sess-snap-u4",
                    camera_id=cam["id"],
                    source_type="CCTV",
                    source_mode="LIVE",
                    session_mode="live_paced",
                    sample_fps=2.0,
                    max_frame_side=960,
                    playback_speed=1.0,
                    recording_time_unknown=False,
                    status="completed",
                    analysis_enabled=True,
                    started_at=utc_now(),
                    started_by=admin_u.id,
                )
                db.add(sess_pdf)
                store = build_media_store(settings)
                enc_bytes = encrypt_biometric_bytes(jpeg_bytes, settings)
                stored_ev = store.put_bytes("detected_face_crop", enc_bytes, ext="bin")
                ev_mo = CamMediaObject(
                    storage_key=stored_ev.storage_key,
                    media_type="detected_face_crop",
                    mime_type="image/jpeg",
                    size_bytes=stored_ev.size_bytes,
                    checksum=hashlib.sha256(enc_bytes).hexdigest(),
                    original_filename="ev.jpg",
                    is_encrypted=True,
                    is_active=True,
                    created_at=utc_now(),
                )
                db.add(ev_mo)
                db.flush()
                det = _seed_detection(
                    db,
                    person_id=person.id,
                    case_ref=person.case_ref,
                    cam=cam,
                    session_id="sess-snap-u4",
                    event_time=datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc),
                    score=0.82,
                    review_status="pending",
                )
                det.media_id = ev_mo.id
                det.bbox_json = {"bbox_norm": {"x1": 0.25, "y1": 0.2, "x2": 0.35, "y2": 0.35}, **meta}
                db.commit()
                p_id = int(person.id)

            res_plain = client.post(
                "/api/reports/export",
                headers=admin_hdr,
                json={
                    "report_type": "person",
                    "filters": {"person_id": p_id, "policy": "confirmed_and_pending"},
                    "format": "pdf",
                    "reason_category": "audit",
                    "include_photos": True,
                    "include_names": True,
                },
            )
            assert res_plain.status_code == 200, res_plain.text
            assert b"/Subtype /Image" in res_plain.content

            r_box = client.patch(
                "/api/settings/live-overlay",
                headers=admin_hdr,
                json={"snapshot_draw_box": True},
            )
            assert r_box.status_code == 200

            res_boxed = client.post(
                "/api/reports/export",
                headers=admin_hdr,
                json={
                    "report_type": "person",
                    "filters": {"person_id": p_id, "policy": "confirmed_and_pending"},
                    "format": "pdf",
                    "reason_category": "audit",
                    "include_photos": True,
                    "include_names": True,
                },
            )
            assert res_boxed.status_code == 200, res_boxed.text
            assert b"/Subtype /Image" in res_boxed.content
            assert res_plain.content != res_boxed.content
    finally:
        eng.dispose()
