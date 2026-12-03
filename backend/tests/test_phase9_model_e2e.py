from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import time

from fastapi.testclient import TestClient
from pypdf import PdfReader
import pytest
from sqlalchemy import func, select

from ai_engine.worker import FaceEngineClient, FaceEngineConfig
from app.config import get_settings
from app.models.retention import Alert
from app.services.floorplan_service import draw_sample_floorplan_png, SAMPLE_STATION_SPEC
from app.services.timeline_service import reset_timeline_audit_throttle
from tests.conftest import auth_header
from tools.make_synthetic_multicam import generate_synthetic_multicam


@pytest.mark.model
def test_phase9_real_model_synthetic_multicam_dashboard_alerts_map_and_reports(app_ctx, tmp_path: Path) -> None:
    """SYNTHETIC E2E with real ONNX Buffalo_L engine: enroll A, process 4 clips at 10:30/10:34/10:41/10:48."""
    base_settings = get_settings()
    model_pack_dir = base_settings.face_model_dir_path / "models" / base_settings.FACE_MODEL_NAME
    if not model_pack_dir.is_dir() or not list(model_pack_dir.glob("*.onnx")):
        pytest.skip(f"BLOCKED: {base_settings.FACE_MODEL_NAME} ONNX weights not found in {model_pack_dir}")

    reset_timeline_audit_throttle()
    t_1030 = datetime(2026, 6, 1, 10, 30, 0, tzinfo=timezone.utc)
    manifest = generate_synthetic_multicam(tmp_path / "synth_p9", base_time_utc=t_1030, fps=4.0)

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

        with Path(manifest["person_a_enroll"]).open("rb") as fh_a:
            reg_a = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": ("person_a.jpg", fh_a, "image/jpeg")},
                data={
                    "case_ref": "CASE-P9-SYNTH-A",
                    "display_name": "Synthetic Volunteer A",
                    "case_type": "missing_child",
                    "authorization_confirmed": "true",
                    "acknowledge_warnings": "true",
                },
            )
            assert reg_a.status_code == 201, reg_a.text
            person_a_id = reg_a.json()["person"]["id"]

        fac = client.post("/api/facilities", headers=admin_hdr, json={"name": "Synth Station", "facility_type": "railway_station"}).json()
        start_times = {
            "CAM-M1": "2026-06-01T10:30:00Z",
            "CAM-M2": "2026-06-01T10:34:00Z",
            "CAM-M3": "2026-06-01T10:41:00Z",
            "CAM-M4": "2026-06-01T10:48:00Z",
        }
        cam_ids: dict[str, int] = {}
        plan_ids: dict[str, int] = {}
        for idx, cam_spec in enumerate(manifest["cameras"]):
            code = cam_spec["camera_code"]
            floor_spec = SAMPLE_STATION_SPEC["floors"][idx]
            loc_type = floor_spec["location_type"] if floor_spec["location_type"] in {"building", "floor", "zone", "platform", "room", "area"} else "zone"
            loc = client.post(f"/api/facilities/{fac['id']}/locations", headers=admin_hdr, json={"name": floor_spec["location_name"], "location_type": loc_type}).json()
            cam = client.post("/api/cameras", headers=admin_hdr, json={"camera_code": code, "name": f"SYNTH {code}", "source_type": "CCTV", "source_mode": "RECORDED", "facility_id": fac["id"], "location_id": loc["id"], "is_enabled": True, "protocol": "UPLOAD"}).json()
            cam_ids[code] = cam["id"]

            png_bytes = draw_sample_floorplan_png(floor_spec["plan_name"], floor_spec["boxes"])
            fp = client.post(
                "/api/floor-plans",
                headers=admin_hdr,
                data={"facility_id": str(fac["id"]), "location_id": str(loc["id"]), "name": floor_spec["plan_name"]},
                files={"file": (floor_spec["filename"], png_bytes, "image/png")},
            ).json()
            plan_ids[code] = fp["id"]
            assert client.put(
                f"/api/cameras/{cam['id']}/placement",
                headers=admin_hdr,
                json={"floor_plan_id": fp["id"], "x_norm": 0.3 + idx * 0.15, "y_norm": 0.5},
            ).status_code == 200

            clip_path = Path(cam_spec["file"])
            with clip_path.open("rb") as c_fh:
                assert client.post(f"/api/cameras/{cam['id']}/source-upload", headers=admin_hdr, files={"file": (clip_path.name, c_fh, "video/mp4")}).status_code == 200

            assert client.post(
                f"/api/cameras/{cam['id']}/processing/start",
                headers=admin_hdr,
                json={
                    "sample_fps": 4.0,
                    "max_frame_side": 960,
                    "playback_speed": "as_fast_as_possible",
                    "recording_started_at": start_times[code],
                    "analysis_enabled": True,
                },
            ).status_code == 200

        deadline = time.monotonic() + 90.0
        while time.monotonic() < deadline:
            sessions = client.get("/api/processing/sessions?limit=20", headers=op_hdr).json()
            rel = [s for s in sessions if s["camera_id"] in cam_ids.values()]
            if len(rel) == 4 and all(s["status"] in {"completed", "completed_with_errors", "failed"} for s in rel):
                if rt.event_writer is None or rt.event_writer.queue_depth() == 0:
                    time.sleep(0.3)
                    break
            time.sleep(0.25)

        dets = client.get(f"/api/detections?person={person_a_id}", headers=op_hdr).json()["items"]
        assert {"CAM-M1", "CAM-M2", "CAM-M4"}.issubset({d["camera_code_snapshot"] for d in dets})

        # Alerts generated (with cooldown grouping inside 10:30..10:48 -> distinct cameras -> >=3 alerts; every detection covered!)
        alerts_resp = client.get("/api/alerts?alert_type=potential_match", headers=op_hdr).json()
        assert alerts_resp["total"] == len(dets)

        # Dashboard matches database
        dash = client.get("/api/dashboard/summary?tz=UTC", headers=op_hdr).json()
        assert dash["kpis"]["total_detections"] == len(dets)
        assert dash["kpis"]["open_alerts"] == alerts_resp["total"]

        # Verify first alert's detection via review API -> resolves that alert
        first_det = min(dets, key=lambda x: x["event_time"])
        first_al = next(a for a in alerts_resp["items"] if a["detection_id"] == first_det["id"])
        assert client.post(
            f"/api/detections/{first_det['id']}/review",
            headers=op_hdr,
            json={"decision": "verified", "reason": "Confirmed synthetic E2E", "expected_review_status": "pending"},
        ).status_code == 200
        assert client.get(f"/api/alerts/{first_al['id']}", headers=op_hdr).json()["status"] == "resolved"

        # Timeline map shows numbered markers in visit order matching timeline
        tl = client.get(f"/api/persons/{person_a_id}/timeline", headers=op_hdr).json()
        tl_map = client.get(f"/api/persons/{person_a_id}/timeline/map", headers=op_hdr).json()
        placed_visit_nums = sorted(
            v["order"]
            for fp in tl_map["plans"]
            for mk in fp["markers"]
            for v in mk["visits"]
        )
        assert placed_visit_nums == list(range(1, len(tl["visits"]) + 1))

        # Reports match timeline
        rep_p = client.get(f"/api/reports/person?person_id={person_a_id}", headers=op_hdr).json()
        rep_fl = client.get("/api/reports/first-last", headers=op_hdr).json()
        assert len(rep_p["sections"][0]["visits"]) == len(tl["visits"])
        assert rep_fl["rows"][0]["first_sighting"]["camera_code"] == tl["first_sighting"]["camera_code_snapshot"]

        # CSV and PDF exports succeed & parse cleanly
        r_csv = client.post("/api/reports/export", headers=admin_hdr, json={"report_type": "person", "filters": {"person_id": person_a_id}, "format": "csv", "reason_category": "audit"})
        assert r_csv.status_code == 200 and r_csv.content.startswith(b"\xef\xbb\xbf")
        r_pdf = client.post("/api/reports/export", headers=admin_hdr, json={"report_type": "person", "filters": {"person_id": person_a_id}, "format": "pdf", "reason_category": "audit", "include_photos": True})
        assert r_pdf.status_code == 200
        pdf_r = PdfReader(io.BytesIO(r_pdf.content))
        assert "CASE-P9-SYNTH-A" in "\n".join(pg.extract_text() for pg in pdf_r.pages)

        print(
            "[PHASE9-MODEL-E2E]",
            json.dumps(
                {
                    "detections": len(dets),
                    "alerts_created": alerts_resp["total"],
                    "visits": [v["camera_code"] for v in tl["visits"]],
                    "placed_visit_nums": placed_visit_nums,
                    "first_sighting": tl["first_sighting"]["camera_code_snapshot"],
                    "last_confirmed": tl["last_confirmed_sighting"]["camera_code_snapshot"],
                    "csv_bytes": len(r_csv.content),
                    "pdf_pages": len(pdf_r.pages),
                    "pdf_bytes": len(r_pdf.content),
                }
            ),
        )
    finally:
        rt.face_engine = orig_engine
        if rt.analysis_scheduler is not None:
            rt.analysis_scheduler._face_engine = orig_sched_engine
        real_engine.close()
