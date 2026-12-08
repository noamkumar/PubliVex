from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models.audit import AuditLog
from app.models.biometric import Person
from app.models.camera import MediaObject as CamMediaObject
from app.models.detection import Detection
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.timeline_service import reset_timeline_audit_throttle
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _assert_no_forbidden_fields, _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec


FORBIDDEN_TIMELINE_WORDS_RE = re.compile(
    r"\b(route|travelled|moved to|heading|current location|currently at|next camera|predicted|tracked person)\b",
    re.IGNORECASE,
)


def _seed_detection(
    db,
    *,
    person_id: int,
    case_ref: str,
    cam: dict,
    session_id: str,
    event_time: datetime | None,
    pts_ms: float | None = 0.0,
    score: float = 0.78,
    review_status: str = "pending",
    timestamp_source: str = "recording_start_plus_pts",
) -> Detection:
    now = datetime.now(timezone.utc)
    media = CamMediaObject(
        storage_key=f"ev-{uuid.uuid4().hex}.bin",
        media_type="detected_face_crop",
        mime_type="image/jpeg",
        size_bytes=64,
        checksum="a" * 64,
        original_filename="crop.jpg",
        is_encrypted=True,
        is_active=True,
        created_at=now,
    )
    db.add(media)
    db.flush()
    det = Detection(
        person_id=person_id,
        case_ref_snapshot=case_ref,
        camera_id=cam["id"],
        location_id=cam["location"]["id"],
        camera_code_snapshot=cam["camera_id"],
        camera_name_snapshot=cam["name"],
        facility_snapshot=cam["facility"]["name"],
        location_path_snapshot=cam["location"]["path"],
        processing_session_id=session_id,
        event_time=event_time,
        first_seen_at=event_time,
        last_seen_at=event_time,
        video_pts_ms_first=pts_ms,
        video_pts_ms_last=pts_ms,
        timestamp_source=timestamp_source,
        ingested_at=event_time or now,
        similarity_score=score,
        threshold_used=0.55,
        second_best_score=0.25,
        ambiguous=False,
        uncertain=False,
        model_name="buffalo_l/w600k_r50",
        model_version="buffalo_l@v1",
        detector_version="det_10g@v1",
        alignment_spec="arcface_112",
        face_px=112.0,
        det_score=0.91,
        bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
        media_id=media.id,
        sighting_count=1,
        evidence_replacements=0,
        review_status=review_status,
        created_at=now,
        updated_at=now,
    )
    db.add(det)
    db.flush()
    return det


def test_camera_clock_offset_validation_persistence_audit_and_rbac(app_ctx) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-CLK", source_mode="RECORDED")

    # Operator forbidden
    r_op = client.patch(
        f"/api/cameras/{cam['id']}/clock",
        headers=op_hdr,
        json={"clock_offset_seconds": 60, "clock_note": "no"},
    )
    assert r_op.status_code == 403

    # Bounds [-86400, 86400]
    assert (
        client.patch(
            f"/api/cameras/{cam['id']}/clock",
            headers=admin_hdr,
            json={"clock_offset_seconds": 86401},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/cameras/{cam['id']}/clock",
            headers=admin_hdr,
            json={"clock_offset_seconds": -86401},
        ).status_code
        == 422
    )

    ok = client.patch(
        f"/api/cameras/{cam['id']}/clock",
        headers=admin_hdr,
        json={"clock_offset_seconds": -180, "clock_note": "NVR runs 3m fast"},
    )
    assert ok.status_code == 200
    assert ok.json()["clock_offset_seconds"] == -180
    assert ok.json()["clock_note"] == "NVR runs 3m fast"

    fetched = client.get(f"/api/cameras/{cam['id']}", headers=admin_hdr)
    assert fetched.status_code == 200
    assert fetched.json()["clock_offset_seconds"] == -180
    assert fetched.json()["clock_note"] == "NVR runs 3m fast"

    with SessionLocal() as db:
        logs = list(db.scalars(select(AuditLog).where(AuditLog.action == "camera_clock_updated")).all())
        assert len(logs) == 1
        assert logs[0].details["new_offset_seconds"] == -180


def test_timeline_ordering_last_confirmed_clock_offset_uncertainty_and_unplaced(app_ctx) -> None:
    reset_timeline_audit_throttle()
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    _, _, cam1 = _setup_site_and_camera(client, admin_hdr, code="CAM-T1", source_type="CCTV", source_mode="RECORDED")
    _, _, cam2 = _setup_site_and_camera(client, admin_hdr, code="CAM-T2", source_type="CCTV", source_mode="LIVE")
    _, _, cam3 = _setup_site_and_camera(client, admin_hdr, code="CAM-T3", source_type="CCTV", source_mode="RECORDED")

    # Apply +300s offset to CAM-T1 (raw T+02:00 becomes adjusted T+07:00 -> after CAM-T2 at T+06:50, overlapping within uncertainty!)
    assert (
        client.patch(
            f"/api/cameras/{cam1['id']}/clock",
            headers=admin_hdr,
            json={"clock_offset_seconds": 300, "clock_note": "5 min slow"},
        ).status_code
        == 200
    )

    t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        person = _seed_person_with_embedding(db, settings, case_ref="CASE-TL-1", vector=_unit_vec(0))
        db.add_all(
            [
                    ProcessingSession(
                        id="s-t1",
                        camera_id=cam1["id"],
                        source_type="CCTV",
                        source_mode="RECORDED",
                        status="completed",
                        sample_fps=2.0,
                        max_frame_side=960,
                        recording_started_at=t0,
                        started_at=t0,
                        ended_at=t0 + timedelta(minutes=10),
                        started_by=admin_user.id,
                        analysis_enabled=True,
                        frames_sampled=100,
                        frames_analyzed=90,
                    ),
                    ProcessingSession(
                        id="s-t2",
                        camera_id=cam2["id"],
                        source_type="CCTV",
                        source_mode="LIVE",
                        status="running",
                        sample_fps=2.0,
                        max_frame_side=960,
                        started_at=t0,
                        ended_at=t0 + timedelta(minutes=10),
                        started_by=admin_user.id,
                        analysis_enabled=True,
                        frames_sampled=100,
                        frames_analyzed=25,  # low coverage (< 0.5)!
                    ),
                    ProcessingSession(
                        id="s-t3",
                        camera_id=cam3["id"],
                        source_type="CCTV",
                        source_mode="RECORDED",
                        status="completed",
                        sample_fps=2.0,
                        max_frame_side=960,
                        recording_time_unknown=True,
                        started_at=t0,
                        ended_at=t0 + timedelta(minutes=10),
                        started_by=admin_user.id,
                        analysis_enabled=True,
                        frames_sampled=50,
                        frames_analyzed=50,
                    ),
            ]
        )
        d1 = _seed_detection(
            db,
            person_id=person.id,
            case_ref=person.case_ref,
            cam=cam1,
            session_id="s-t1",
            event_time=t0 + timedelta(seconds=120),  # raw 10:02 -> adjusted 10:07
            review_status="pending",
        )
        d2 = _seed_detection(
            db,
            person_id=person.id,
            case_ref=person.case_ref,
            cam=cam2,
            session_id="s-t2",
            event_time=t0 + timedelta(seconds=415),  # 10:06:55 +/-2s [53..57] overlaps CAM-T1 10:07:00 +/-5s [55..05]
            timestamp_source="server_receive",
            review_status="pending",
        )
        d3 = _seed_detection(
            db,
            person_id=person.id,
            case_ref=person.case_ref,
            cam=cam1,
            session_id="s-t1",
            event_time=t0 + timedelta(seconds=1200),  # adjusted 10:25:00
            review_status="rejected",
        )
        d4 = _seed_detection(
            db,
            person_id=person.id,
            case_ref=person.case_ref,
            cam=cam3,
            session_id="s-t3",
            event_time=None,
            pts_ms=42_000.0,
            timestamp_source="recording_clock_unknown",
            review_status="pending",
        )
        db.commit()
        pid, d1_id, d2_id = person.id, d1.id, d2.id

    # Before verification: first_sighting exists, last_confirmed_sighting is NONE
    tl1 = client.get(f"/api/persons/{pid}/timeline", headers=op_hdr)
    assert tl1.status_code == 200
    body1 = tl1.json()
    assert body1["status_filter"] == "confirmed_and_pending"
    assert body1["first_sighting"]["id"] == d2_id  # 10:06:50 < adjusted 10:07:00!
    assert body1["last_confirmed_sighting"] is None
    assert body1["has_order_uncertainty"] is True
    assert len(body1["unplaced_events"]) == 1
    assert body1["unplaced_events"][0]["video_pts_ms_first"] == 42_000.0
    assert [v["camera_code"] for v in body1["visits"]] == ["CAM-T2", "CAM-T1"]
    assert body1["visits"][1]["clock_adjusted"] is True
    assert body1["visits"][1]["clock_offset_seconds"] == 300
    assert len(body1["gaps"]) == 1
    assert body1["gaps"][0]["label"] == "Unknown"
    assert body1["gaps"][0]["unknown_clock_sessions_count"] == 1
    assert body1["gaps"][0]["low_coverage_count"] == 1
    # Rejected d3 excluded under confirmed_and_pending, included under all
    assert body1["total_matching_events"] == 3  # d1, d2, d4
    tl_all = client.get(f"/api/persons/{pid}/timeline?status_filter=all", headers=op_hdr)
    assert tl_all.json()["total_matching_events"] == 4

    # Verify d2 only (while d1 stays pending) -> last_confirmed_sighting points ONLY to d2!
    assert client.patch("/api/settings/review-policy", headers=admin_hdr, json={"review_policy": "required"}).status_code == 200
    rev = client.post(
        f"/api/detections/{d2_id}/review",
        headers=op_hdr,
        json={"decision": "verified", "reason": "Confirmed hairline and coat", "expected_review_status": "pending"},
    )
    assert rev.status_code == 200
    tl2 = client.get(f"/api/persons/{pid}/timeline?status_filter=confirmed_only", headers=op_hdr)
    assert tl2.status_code == 200
    body2 = tl2.json()
    assert body2["last_confirmed_sighting"]["id"] == d2_id
    assert body2["total_matching_events"] == 1
    assert body1["visits"][1]["detections"][0]["adjusted_event_time"] != body1["visits"][1]["detections"][0]["event_time"]

    # Check raw event_time untouched in DB despite +300s offset
    with SessionLocal() as db:
        raw_d1 = db.get(Detection, d1_id)
        assert raw_d1.event_time.replace(tzinfo=timezone.utc) == t0 + timedelta(seconds=120)

    _assert_no_forbidden_fields(body2)
    assert not FORBIDDEN_TIMELINE_WORDS_RE.search(json.dumps(body2))


def test_timeline_lists_inactive_person_audit_throttle_rbac_and_health(app_ctx) -> None:
    reset_timeline_audit_throttle()
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-INACT")
    t0 = datetime(2026, 12, 1, 11, 0, 0, tzinfo=timezone.utc)
    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        person = _seed_person_with_embedding(db, settings, case_ref="CASE-ARCH", vector=_unit_vec(2), status="archived")
        db.add(
            ProcessingSession(
                id="s-arch",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="RECORDED",
                status="completed",
                sample_fps=2.0,
                max_frame_side=960,
                started_by=admin_user.id,
            )
        )
        _seed_detection(db, person_id=person.id, case_ref=person.case_ref, cam=cam, session_id="s-arch", event_time=t0)
        db.commit()
        pid = person.id

    # Health check reflects phase 10B and tracking_enabled
    health = client.get("/api/system/health")
    assert health.status_code == 200
    assert health.json()["phase"] == "10B"
    assert health.json()["analysis"]["tracking_enabled"] is True

    # Unauthenticated fails
    assert client.get("/api/timeline/persons").status_code == 401
    assert client.get(f"/api/persons/{pid}/timeline").status_code == 401
    assert client.get("/api/timeline/cameras").status_code == 401

    # Archived person readable via timeline endpoints with is_read_only=True
    p_list = client.get("/api/timeline/persons?with_events_only=true", headers=op_hdr)
    assert p_list.status_code == 200
    arch_item = next(x for x in p_list.json()["items"] if x["person_id"] == pid)
    assert arch_item["is_read_only"] is True
    assert arch_item["status"] == "archived"

    cams_tl = client.get("/api/timeline/cameras", headers=op_hdr)
    assert cams_tl.status_code == 200
    assert cams_tl.json()["total"] >= 1

    # Audit throttle: 2 rapid requests -> only 1 person_timeline_viewed log within 60s
    assert client.get(f"/api/persons/{pid}/timeline", headers=op_hdr).status_code == 200
    assert client.get(f"/api/persons/{pid}/timeline", headers=op_hdr).status_code == 200
    with SessionLocal() as db:
        logs = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.action == "person_timeline_viewed",
                    AuditLog.entity_id == "CASE-ARCH",
                )
            ).all()
        )
        assert len(logs) == 1


def test_p3_p4_clock_offset_live_vs_recorded_truncation_relocated_and_fragment_safety(
    app_ctx,
    monkeypatch,
) -> None:
    """P3 & P4: clock offset skips live server_receive, timeline truncation, relocated camera, same-person overlap."""
    reset_timeline_audit_throttle()
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    fac1, loc1, cam1 = _setup_site_and_camera(client, admin_hdr, code="CAM-MIXED")
    # Second location & second camera for relocation and overlap checks
    loc2_res = client.post(
        f"/api/facilities/{fac1['id']}/locations",
        headers=admin_hdr,
        json={"name": "Gate B", "location_type": "zone"},
    )
    assert loc2_res.status_code == 201, loc2_res.text
    loc2_id = loc2_res.json()["id"]
    _, _, cam2 = _setup_site_and_camera(client, admin_hdr, code="CAM-OVLP")

    # Apply +300s clock offset on CAM-MIXED (RECORDED DVR runs 5 min behind; live server_receive must NOT shift)
    patch_clk = client.patch(
        f"/api/cameras/{cam1['id']}/clock",
        headers=admin_hdr,
        json={"clock_offset_seconds": 300, "clock_note": "DVR clock -5m"},
    )
    assert patch_clk.status_code == 200, patch_clk.text

    t0 = datetime(2026, 12, 1, 14, 0, 0, tzinfo=timezone.utc)
    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        pa = _seed_person_with_embedding(db, settings, case_ref="CASE-P3P4-A", vector=_unit_vec(1))
        pb = _seed_person_with_embedding(db, settings, case_ref="CASE-P3P4-B", vector=_unit_vec(2))
        db.add_all(
            [
                ProcessingSession(
                    id="s-rec-mixed",
                    camera_id=cam1["id"],
                    source_type="CCTV",
                    source_mode="RECORDED",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=960,
                    started_at=t0,
                    ended_at=t0 + timedelta(minutes=15),
                    started_by=admin_user.id,
                    recording_started_at=t0,
                ),
                ProcessingSession(
                    id="s-live-mixed",
                    camera_id=cam1["id"],
                    source_type="CCTV",
                    source_mode="LIVE",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=960,
                    started_at=t0,
                    ended_at=t0 + timedelta(minutes=15),
                    started_by=admin_user.id,
                ),
                ProcessingSession(
                    id="s-ovlp-2",
                    camera_id=cam2["id"],
                    source_type="CCTV",
                    source_mode="LIVE",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=960,
                    started_at=t0,
                    ended_at=t0 + timedelta(minutes=15),
                    started_by=admin_user.id,
                ),
            ]
        )
        # 1) RECORDED detection on CAM-MIXED at raw 14:01:00 -> offset +300s => 14:06:00 (clock_adjusted=True)
        d_rec = _seed_detection(
            db,
            person_id=pa.id,
            case_ref=pa.case_ref,
            cam=cam1,
            session_id="s-rec-mixed",
            event_time=t0 + timedelta(seconds=60),
            timestamp_source="recording_start",
        )
        # 2) LIVE detection on SAME CAM-MIXED spanning 14:02:00..14:02:10 with server_receive -> MUST NOT shift (clock_adjusted=False)
        d_live = _seed_detection(
            db,
            person_id=pa.id,
            case_ref=pa.case_ref,
            cam=cam1,
            session_id="s-live-mixed",
            event_time=t0 + timedelta(seconds=120),
            timestamp_source="server_receive",
        )
        d_live.last_seen_at = t0 + timedelta(seconds=130)
        # 3) LIVE detection on CAM-OVLP at 14:02:01 -> overlaps CAM-MIXED 14:02:00 within +/-2s -> same_person_overlap=True!
        _seed_detection(
            db,
            person_id=pa.id,
            case_ref=pa.case_ref,
            cam=cam2,
            session_id="s-ovlp-2",
            event_time=t0 + timedelta(seconds=121),
            timestamp_source="server_receive",
        )
        # 4) Extra detection for Person A to exercise truncation when TIMELINE_MAX_EVENTS=2
        _seed_detection(
            db,
            person_id=pa.id,
            case_ref=pa.case_ref,
            cam=cam2,
            session_id="s-ovlp-2",
            event_time=t0 + timedelta(minutes=10),
            timestamp_source="server_receive",
        )
        # 5) Detection for Person B on CAM-MIXED (confirm fragmented tracks never cross-merge identities)
        _seed_detection(
            db,
            person_id=pb.id,
            case_ref=pb.case_ref,
            cam=cam1,
            session_id="s-live-mixed",
            event_time=t0 + timedelta(seconds=125),
            timestamp_source="server_receive",
        )
        db.commit()
        pa_id = pa.id
        d_rec_id = d_rec.id
        d_live_id = d_live.id

    # Move CAM-MIXED to Gate B AFTER capture -> snapshot stays old location, camera_relocated=True
    reloc = client.patch(
        f"/api/cameras/{cam1['id']}",
        headers=admin_hdr,
        json={"location_id": loc2_id},
    )
    assert reloc.status_code == 200, reloc.text
    assert loc1["id"] != loc2_id

    tl_res = client.get(f"/api/persons/{pa_id}/timeline", headers=op_hdr)
    assert tl_res.status_code == 200, tl_res.text
    body = tl_res.json()

    all_dets = [d for v in body["visits"] for d in v["detections"]]
    det_rec_out = next(d for d in all_dets if d["id"] == d_rec_id)
    det_live_out = next(d for d in all_dets if d["id"] == d_live_id)

    # P4: RECORDED shifted (+300s), LIVE untouched!
    assert det_rec_out["clock_adjusted"] is True
    assert det_rec_out["clock_offset_seconds"] == 300
    assert det_rec_out["adjusted_event_time"] != det_rec_out["event_time"]
    assert det_live_out["clock_adjusted"] is False
    assert det_live_out["clock_offset_seconds"] == 0
    assert det_live_out["adjusted_event_time"] == det_live_out["event_time"]

    # P3: Camera relocation badge + same-person overlap across CAM-MIXED & CAM-OVLP
    relocated_visits = [v for v in body["visits"] if v["camera_id"] == cam1["id"]]
    assert relocated_visits and all(v["camera_relocated"] is True for v in relocated_visits)
    assert any("Gate B" in (v["current_camera_location_path"] or "") for v in relocated_visits)
    assert body["has_same_person_overlap"] is True
    assert body["has_order_uncertainty"] is True
    assert body["truncated"] is False

    # P3: TIMELINE_MAX_EVENTS truncation check
    monkeypatch.setattr(settings, "TIMELINE_MAX_EVENTS", 2)
    tl_trunc = client.get(f"/api/persons/{pa_id}/timeline", headers=op_hdr)
    assert tl_trunc.status_code == 200
    t_body = tl_trunc.json()
    assert t_body["truncated"] is True
    assert "2" in (t_body["truncation_message"] or "")
    assert sum(len(v["detections"]) for v in t_body["visits"]) + len(t_body["unplaced_events"]) == 2
    assert not FORBIDDEN_TIMELINE_WORDS_RE.search(json.dumps(body))
    assert not FORBIDDEN_TIMELINE_WORDS_RE.search(json.dumps(t_body))
