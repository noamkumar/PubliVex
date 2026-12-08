from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import time

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from ai_engine.worker import FaceEngineClient, FaceEngineConfig
from app.config import get_settings
from app.models.detection import Detection
from tests.conftest import auth_header
from tools.make_synthetic_multicam import generate_synthetic_multicam


@pytest.mark.model
def test_phase10b_real_model_quick_video_live_overlay_names_and_optional_review_flow(
    app_ctx, tmp_path: Path
) -> None:
    base_settings = get_settings()
    model_pack_dir = base_settings.face_model_dir_path / "models" / base_settings.FACE_MODEL_NAME
    if not model_pack_dir.is_dir() or not list(model_pack_dir.glob("*.onnx")):
        pytest.skip(f"BLOCKED: {base_settings.FACE_MODEL_NAME} ONNX weights not found in {model_pack_dir}")

    t_base = datetime(2026, 6, 1, 10, 30, 0, tzinfo=timezone.utc)
    manifest = generate_synthetic_multicam(tmp_path / "synth_p10b", base_time_utc=t_base, fps=4.0)

    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")

    # Non-biometric operator to assert live overlay name filtering with real model detections
    r_nb = client.post(
        "/api/users",
        headers=admin_hdr,
        json={
            "username": "model_nobio",
            "role": "operator",
            "camera_scope": "all",
            "permissions": ["review", "processing_control"],
        },
    )
    tp = r_nb.json()["temporary_password"]
    h0 = auth_header(client, "model_nobio", tp)
    client.post("/api/auth/change-password", headers=h0, json={"current_password": tp, "new_password": "ModelNoBio#2026"})
    nobio_hdr = auth_header(client, "model_nobio", "ModelNoBio#2026")

    real_engine = FaceEngineClient(
        FaceEngineConfig(
            model_name=base_settings.FACE_MODEL_NAME,
            model_dir=str(base_settings.face_model_dir_path),
            device=base_settings.FACE_DEVICE,
            det_size=640,
            min_det_score=0.40,
            job_timeout_seconds=max(60.0, float(base_settings.FACE_JOB_TIMEOUT_SECONDS)),
            max_pending_jobs=4,
            preload=False,
            ort_intra_op_threads=4,
            ort_inter_op_threads=1,
        )
    )
    orig_engine = rt.face_engine
    orig_sched_engine = rt.analysis_scheduler._face_engine if rt.analysis_scheduler is not None else None
    rt.face_engine = real_engine
    if rt.analysis_scheduler is not None:
        rt.analysis_scheduler._face_engine = real_engine

    try:
        real_engine.warmup()

        with Path(manifest["person_a_enroll"]).open("rb") as fh_a:
            reg_a = client.post(
                "/api/persons/register",
                headers=admin_hdr,
                files={"photo": ("person_a.jpg", fh_a, "image/jpeg")},
                data={
                    "case_ref": "CASE-10B-SYNTH",
                    "display_name": "Volunteer Synthetic A",
                    "case_type": "missing_child",
                    "authorization_confirmed": "true",
                    "acknowledge_warnings": "true",
                },
            )
            assert reg_a.status_code == 201, reg_a.text
            person_a_id = reg_a.json()["person"]["id"]

        clip_path = Path(manifest["cameras"][0]["file"])
        with clip_path.open("rb") as c_fh:
            r_up = client.post(
                "/api/videos/upload",
                headers=admin_hdr,
                files={"file": (clip_path.name, c_fh, "video/mp4")},
            )
        assert r_up.status_code == 201, r_up.text
        vid_id = int(r_up.json()["id"])

        r_proc = client.post(
            f"/api/videos/{vid_id}/process",
            headers=admin_hdr,
            json={"camera_id": None, "session_mode": "batch", "sample_fps": 3.0, "playback_speed": "as_fast_as_possible"},
        )
        assert r_proc.status_code == 200, r_proc.text
        sess_id = r_proc.json()["id"]
        cam_id = int(r_proc.json()["camera_id"])

        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            st = client.get(f"/api/processing/sessions/{sess_id}", headers=admin_hdr).json()
            if st["status"] in {"completed", "completed_with_errors", "failed", "stopped"}:
                break
            time.sleep(0.1)

        with SessionLocal() as db:
            dets = list(db.scalars(select(Detection).where(Detection.person_id == person_a_id)).all())
            assert len(dets) >= 1
            assert all(d.review_status == "pending" for d in dets)

        # Recorded overlays include Volunteer Synthetic A for admin, stripped for non-biometric operator
        ov_adm = client.get(f"/api/videos/{vid_id}/overlay?session_id={sess_id}", headers=admin_hdr).json()
        ov_nb = client.get(f"/api/videos/{vid_id}/overlay?session_id={sess_id}", headers=nobio_hdr).json()
        assert any(
            f.get("kind") == "candidate" and f.get("label") == "Volunteer Synthetic A"
            for fr in ov_adm["frames"]
            for f in fr.get("faces", [])
        )
        assert "Volunteer Synthetic A" not in json.dumps(ov_nb)

        # Timeline in U2 default demo 'off' mode leaves last_confirmed_sighting None cleanly
        tl = client.get(f"/api/persons/{person_a_id}/timeline", headers=admin_hdr).json()
        assert tl["review_policy"] == "off"
        assert tl["last_confirmed_sighting"] is None
        assert tl["total_matching_events"] >= 1

        r_del = client.delete(f"/api/videos/{vid_id}", headers=admin_hdr)
        assert r_del.status_code == 200
    finally:
        real_engine.close()
        rt.face_engine = orig_engine
        if rt.analysis_scheduler is not None:
            rt.analysis_scheduler._face_engine = orig_sched_engine
