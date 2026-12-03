from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models.detection import Detection, SystemSetting
from app.models.processing import ProcessingSession
from app.services import analytics_service
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _assert_no_forbidden_fields, _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding
from tests.test_phase7_timeline_and_api import _seed_detection


def test_dashboard_summary_series_tz_calibration_and_cross_endpoint_reconciliation(app_ctx) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    assert client.get("/api/dashboard/summary").status_code == 401
    assert client.get("/api/dashboard/summary?tz=Mars/Olympus", headers=admin_hdr).status_code == 422
    assert ZoneInfo("Asia/Kolkata").key == "Asia/Kolkata"

    _, _, cam1 = _setup_site_and_camera(client, admin_hdr, code="DASH-C1")
    _, _, cam2 = _setup_site_and_camera(client, admin_hdr, code="DASH-C2")

    # Test midnight boundary in Asia/Kolkata (+05:30):
    # 19:00 UTC = 00:30 NEXT day IST! 16:00 UTC = 21:30 SAME day IST!
    day_utc = datetime(2026, 6, 10, 16, 0, 0, tzinfo=timezone.utc)
    cross_utc = datetime(2026, 6, 10, 19, 0, 0, tzinfo=timezone.utc)

    with SessionLocal() as db:
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-DASH-1", display_name="Dash Person")
        pid = p.id
        db.add(ProcessingSession(id="s-d1", camera_id=cam1["id"], source_type="CCTV", source_mode="RECORDED", status="completed", sample_fps=2.0, max_frame_side=960, started_by=1, started_at=day_utc, ended_at=cross_utc, frames_sampled=100, frames_analyzed=40))
        db.add(ProcessingSession(id="s-d2", camera_id=cam2["id"], source_type="CCTV", source_mode="RECORDED", status="completed", sample_fps=2.0, max_frame_side=960, started_by=1, started_at=day_utc, ended_at=cross_utc, frames_sampled=100, frames_analyzed=90))

        _seed_detection(db, person_id=pid, case_ref="CASE-DASH-1", cam=cam1, session_id="s-d1", event_time=day_utc, review_status="verified", score=0.88)
        _seed_detection(db, person_id=pid, case_ref="CASE-DASH-1", cam=cam1, session_id="s-d1", event_time=cross_utc, review_status="pending", score=0.77)
        _seed_detection(db, person_id=pid, case_ref="CASE-DASH-1", cam=cam2, session_id="s-d2", event_time=cross_utc, review_status="rejected", score=0.61)
        # NULL event_time
        _seed_detection(db, person_id=pid, case_ref="CASE-DASH-1", cam=cam2, session_id="s-d2", event_time=None, review_status="pending", score=0.72)
        db.commit()

    # Brute-force DB reconciliation & invalid forbidden metric checks
    sum_resp = client.get("/api/dashboard/summary?tz=Asia/Kolkata", headers=op_hdr)
    assert sum_resp.status_code == 200
    summary = sum_resp.json()
    _assert_no_forbidden_fields(summary)
    dumped = json.dumps(summary).lower()
    for bad in ("accuracy", "detection_rate", "success_rate"):
        assert bad not in dumped
    assert summary["calibration"]["calibrated"] is False
    assert "NOT CALIBRATED" in summary["calibration"]["label"]

    with SessionLocal() as db:
        total_db = int(db.scalar(select(func.count(Detection.id))) or 0)
        pending_db = int(db.scalar(select(func.count(Detection.id)).where(Detection.review_status == "pending")) or 0)
        verified_db = int(db.scalar(select(func.count(Detection.id)).where(Detection.review_status == "verified")) or 0)
        rejected_db = int(db.scalar(select(func.count(Detection.id)).where(Detection.review_status == "rejected")) or 0)

    assert summary["kpis"]["total_detections"] == total_db == 4
    assert summary["kpis"]["pending_reviews"] == pending_db == 2
    assert summary["kpis"]["verified_total"] == verified_db == 1
    assert summary["kpis"]["rejected_total"] == rejected_db == 1
    assert summary["kpis"]["time_unknown_detections"] == 1

    # Reconcile with /api/detections/summary & /api/reports/date
    det_sum = client.get("/api/detections/summary", headers=op_hdr).json()
    assert det_sum["total_detections"] == total_db
    assert det_sum["pending_reviews"] == pending_db

    # Timezone series bucketing: UTC vs Asia/Kolkata for 2026-06-10..2026-06-11
    ser_utc = client.get(
        "/api/dashboard/series?bucket=day&from=2026-06-10&to=2026-06-11&tz=UTC&group=review_status",
        headers=op_hdr,
    ).json()
    ser_ist = client.get(
        "/api/dashboard/series?bucket=day&from=2026-06-10&to=2026-06-11&tz=Asia/Kolkata&group=review_status",
        headers=op_hdr,
    ).json()
    assert ser_utc["totals"]["placed_total"] == 3 and ser_utc["totals"]["time_unknown_count"] == 1
    assert sum(b["total"] for b in ser_utc["buckets"]) == 3
    by_utc = {b["bucket"]: b["total"] for b in ser_utc["buckets"]}
    by_ist = {b["bucket"]: b["total"] for b in ser_ist["buckets"]}
    assert by_utc == {"2026-06-10": 3, "2026-06-11": 0}
    assert by_ist == {"2026-06-10": 1, "2026-06-11": 2}

    # Camera grouping series
    ser_cam = client.get(
        "/api/dashboard/series?bucket=hour&from=2026-06-10T15:00:00Z&to=2026-06-10T20:00:00Z&tz=UTC&group=camera",
        headers=op_hdr,
    ).json()
    assert ser_cam["totals"]["placed_total"] == 3
    assert sum(b["total"] for b in ser_cam["buckets"]) == 3

    # Recording calibration updates calibration notice & auto-invalidates cache on commit
    with SessionLocal() as db:
        db.add(
            SystemSetting(
                key="matching_calibration",
                value_json={"genuine_comparisons": 12, "impostor_comparisons": 48, "recorded_at": "2026-06-11T00:00:00Z"},
            )
        )
        db.commit()

    sum_cal = client.get("/api/dashboard/summary?tz=UTC", headers=admin_hdr).json()
    assert sum_cal["calibration"]["calibrated"] is True
    assert "12 genuine / 48 impostor" in sum_cal["calibration"]["label"]
