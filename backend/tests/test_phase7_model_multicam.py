from __future__ import annotations

import json
from pathlib import Path
import time

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from ai_engine.worker import FaceEngineClient, FaceEngineConfig
from app.config import get_settings
from app.models.detection import Detection, Track, TrackEvent
from app.services.timeline_service import reset_timeline_audit_throttle
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase7_timeline_and_api import FORBIDDEN_TIMELINE_WORDS_RE
from tools.make_synthetic_multicam import generate_synthetic_multicam


BACKEND_ROOT = Path(__file__).resolve().parents[1]
USER_MULTICAM_DIR = BACKEND_ROOT / "tests" / "fixtures" / "video" / "multicam"


@pytest.mark.model
def test_synthetic_multicam_real_buffalo_l_e2e_tracking_and_timeline(app_ctx, tmp_path: Path) -> None:
    base_settings = get_settings()
    model_pack_dir = base_settings.face_model_dir_path / "models" / base_settings.FACE_MODEL_NAME
    if not model_pack_dir.is_dir() or not list(model_pack_dir.glob("*.onnx")):
        pytest.skip(f"BLOCKED: {base_settings.FACE_MODEL_NAME} ONNX weights not found in {model_pack_dir}")

    reset_timeline_audit_throttle()
    manifest = generate_synthetic_multicam(tmp_path / "synth_multicam", fps=4.0)

    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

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

        # Enroll Person A and Person B via real HTTP registration endpoints
        with Path(manifest["person_a_enroll"]).open("rb") as fh_a:
            reg_a = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": ("person_a.jpg", fh_a, "image/jpeg")},
                data={
                    "case_ref": "CASE-P7-SYNTH-A",
                    "display_name": "Synthetic Person A",
                    "case_type": "missing_child",
                    "authorization_confirmed": "true",
                    "acknowledge_warnings": "true",
                },
            )
            assert reg_a.status_code == 201, reg_a.text
            person_a_id = reg_a.json()["person"]["id"]

        with Path(manifest["person_b_enroll"]).open("rb") as fh_b:
            reg_b = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": ("person_b.jpg", fh_b, "image/jpeg")},
                data={
                    "case_ref": "CASE-P7-SYNTH-B",
                    "display_name": "Synthetic Person B",
                    "case_type": "other",
                    "authorization_confirmed": "true",
                    "acknowledge_warnings": "true",
                },
            )
            assert reg_b.status_code == 201, reg_b.text

        # Configure cameras, upload clips, apply clock offset, and run real analysis sequentially (<=4 active)
        cam_ids: dict[str, int] = {}
        for cam_spec in manifest["cameras"]:
            code = cam_spec["camera_code"]
            _, _, cam = _setup_site_and_camera(client, admin_hdr, code=code, source_mode="RECORDED")
            cam_ids[code] = cam["id"]
            if cam_spec["clock_offset_seconds"] != 0:
                clk = client.patch(
                    f"/api/cameras/{cam['id']}/clock",
                    headers=admin_hdr,
                    json={
                        "clock_offset_seconds": cam_spec["clock_offset_seconds"],
                        "clock_note": "Synthetic clock skew",
                    },
                )
                assert clk.status_code == 200, clk.text

            clip_path = Path(cam_spec["file"])
            with clip_path.open("rb") as c_fh:
                up = client.post(
                    f"/api/cameras/{cam['id']}/source-upload",
                    headers=admin_hdr,
                    files={"file": (clip_path.name, c_fh, "video/mp4")},
                )
                assert up.status_code == 200, up.text

            st = client.post(
                f"/api/cameras/{cam['id']}/processing/start",
                headers=admin_hdr,
                json={
                    "sample_fps": 4.0,
                    "max_frame_side": 960,
                    "playback_speed": "as_fast_as_possible",
                    "recording_started_at": cam_spec["recording_started_at"],
                    "analysis_enabled": True,
                },
            )
            assert st.status_code == 200, st.text

        # Wait for all 4 recorded sessions to complete ingestion + analysis draining
        deadline = time.monotonic() + 90.0
        while time.monotonic() < deadline:
            sessions = client.get("/api/processing/sessions?limit=20", headers=op_hdr).json()
            relevant = [s for s in sessions if s["camera_id"] in cam_ids.values()]
            if len(relevant) == 4 and all(s["status"] in {"completed", "completed_with_errors", "failed"} for s in relevant):
                # Also wait for writer queue drain
                if rt.event_writer is None or rt.event_writer.queue_depth() == 0:
                    time.sleep(0.3)
                    break
            time.sleep(0.25)

        # Verify detections & lazy tracks
        dets_a = client.get(f"/api/detections?person={person_a_id}", headers=op_hdr).json()["items"]
        cam_codes_a = {d["camera_code_snapshot"] for d in dets_a}
        assert {"CAM-M1", "CAM-M2", "CAM-M4"}.issubset(cam_codes_a), f"Expected A on M1/M2/M4, got {cam_codes_a}"
        assert "CAM-M3" not in cam_codes_a  # CAM-M3 contains only Person B

        with SessionLocal() as db:
            tracks = list(db.scalars(select(Track)).all())
            links = list(db.scalars(select(TrackEvent)).all())
            assert len(tracks) >= 3
            assert all(t.had_candidate for t in tracks)
            assert len(links) >= 3

        # Before review: pending-only -> last_confirmed_sighting is None!
        tl_pre = client.get(f"/api/persons/{person_a_id}/timeline", headers=op_hdr).json()
        assert tl_pre["last_confirmed_sighting"] is None
        assert [v["camera_code"] for v in tl_pre["visits"]] == ["CAM-M1", "CAM-M2", "CAM-M4"]
        assert tl_pre["visits"][1]["clock_offset_seconds"] == 120
        assert len(tl_pre["gaps"]) == 2
        assert any(cov["camera_code"] == "CAM-M3" for cov in tl_pre["gaps"][1]["camera_coverage"])

        # Human verify CAM-M1 and CAM-M4 candidates
        assert client.patch("/api/settings/review-policy", headers=admin_hdr, json={"review_policy": "required"}).status_code == 200
        for code in ("CAM-M1", "CAM-M4"):
            ev = next(d for d in dets_a if d["camera_code_snapshot"] == code)
            rev = client.post(
                f"/api/detections/{ev['id']}/review",
                headers=op_hdr,
                json={"decision": "verified", "reason": f"Confirmed synthetic {code} match", "expected_review_status": "pending"},
            )
            assert rev.status_code == 200, rev.text

        tl_post = client.get(f"/api/persons/{person_a_id}/timeline", headers=op_hdr).json()
        assert tl_post["first_sighting"]["camera_code_snapshot"] == "CAM-M1"
        assert tl_post["last_confirmed_sighting"]["camera_code_snapshot"] == "CAM-M4"
        assert not FORBIDDEN_TIMELINE_WORDS_RE.search(json.dumps(tl_post))
        print(
            "P2_MULTICAM_OBSERVED="
            + json.dumps(
                {
                    "visits": [v["camera_code"] for v in tl_post["visits"]],
                    "scores_by_cam": {
                        v["camera_code"]: [round(float(d["similarity_score"]), 4) for d in v["detections"]]
                        for v in tl_post["visits"]
                    },
                    "tracks_count": len(tracks),
                    "links_count": len(links),
                    "gaps": [
                        {
                            "from": g.get("from_camera_code"),
                            "to": g.get("to_camera_code"),
                            "seconds": g.get("duration_seconds"),
                            "note": g.get("note"),
                        }
                        for g in tl_post["gaps"]
                    ],
                }
            )
        )
    finally:
        rt.face_engine = orig_engine
        if rt.analysis_scheduler is not None and orig_sched_engine is not None:
            rt.analysis_scheduler._face_engine = orig_sched_engine
        real_engine.close()


@pytest.mark.model
def test_user_provided_multicam_fixtures_e2e() -> None:
    if not USER_MULTICAM_DIR.is_dir():
        pytest.skip(f"BLOCKED: real multi-camera clips directory not present at {USER_MULTICAM_DIR}")
    clips = sorted(USER_MULTICAM_DIR.glob("*.mp4"))
    if len(clips) < 4:
        pytest.skip(f"BLOCKED: expected >=4 MP4 clips in {USER_MULTICAM_DIR}, found {len(clips)}")
    pytest.skip(f"BLOCKED: add ground-truth manifest in {USER_MULTICAM_DIR} to run user fixture assertion")
