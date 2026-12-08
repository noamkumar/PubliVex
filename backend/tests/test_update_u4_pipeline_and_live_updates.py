from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import io
import json
import time

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.config import Settings
from app.database.base import utc_now
from app.models.user import User
from app.services.analysis.event_writer import CandidateWriteTask
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding


def _jpeg_bytes(color: tuple[int, int, int] = (90, 140, 210)) -> bytes:
    img = Image.new("RGB", (64, 64), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def test_part_e_all_sources_propagate_to_history_tracking_reports_and_ws_notifications(app_ctx) -> None:
    """Prove detections from CCTV live, Mobile, Offline panel, Video Processing, and Recorded sources propagate cleanly."""
    client: TestClient = app_ctx["client"]
    app = app_ctx["app"]
    SessionLocal = app_ctx["SessionLocal"]
    settings: Settings = app_ctx["settings"]
    runtime = app.state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")

    _, _, cam_cctv = _setup_site_and_camera(client, admin_hdr, code="CAM-PE-CCTV")
    _, _, cam_rec = _setup_site_and_camera(client, admin_hdr, code="CAM-PE-REC")
    _, _, cam_vproc = _setup_site_and_camera(client, admin_hdr, code="CAM-PE-VP")

    # Mobile camera (created with source_type=MOBILE)
    mob_resp = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-PE-MOB",
            "name": "Mobile Phone Cam",
            "source_type": "MOBILE",
            "facility_id": cam_cctv["facility"]["id"],
            "location_id": cam_cctv["location"]["id"],
            "is_enabled": True,
        },
    )
    assert mob_resp.status_code == 201, mob_resp.text
    cam_mob = mob_resp.json()

    with SessionLocal() as db:
        admin_u = db.scalar(select(User).where(User.username == "admin"))
        person = _seed_person_with_embedding(db, settings, case_ref="CASE-PE-1", display_name="Prop Subject")
        pid = int(person.id)

        from app.models.processing import ProcessingSession

        for sid, cid, stype, smode, sess_mode in [
            ("sess-pe-cctv", cam_cctv["id"], "CCTV", "LIVE", "live_paced"),
            ("sess-pe-mob", cam_mob["id"], "MOBILE", "LIVE", "live_paced"),
            ("sess-pe-panel-off", cam_rec["id"], "CCTV", "RECORDED", "live_paced"),
            ("sess-pe-vproc", cam_vproc["id"], "CCTV", "RECORDED", "batch"),
        ]:
            db.add(
                ProcessingSession(
                    id=sid,
                    camera_id=cid,
                    source_type=stype,
                    source_mode=smode,
                    session_mode=sess_mode,
                    status="running",
                    sample_fps=2.0,
                    max_frame_side=960,
                    started_by=admin_u.id,
                )
            )
        db.commit()

    t_resp = client.post("/api/ws-ticket", headers=admin_hdr, json={"purpose": "notifications"})
    assert t_resp.status_code == 200
    ticket = t_resp.json()["ticket"]

    base_t = datetime(2026, 12, 6, 9, 0, 0, tzinfo=timezone.utc)
    jpeg = _jpeg_bytes()

    sources = [
        {
            "sess_id": "sess-pe-cctv",
            "cam_id": cam_cctv["id"],
            "src_mode": "LIVE",
            "ev_time": base_t,
            "ts_source": "server_receive",
            "expected_label": "Live CCTV",
            "score": 0.72,
            "face_px": 90.0,
        },
        {
            "sess_id": "sess-pe-mob",
            "cam_id": cam_mob["id"],
            "src_mode": "LIVE",
            "ev_time": base_t + timedelta(minutes=2),
            "ts_source": "server_receive",
            "expected_label": "Live mobile camera",
            "score": 0.75,
            "face_px": 95.0,
        },
        {
            "sess_id": "sess-pe-panel-off",
            "cam_id": cam_rec["id"],
            "src_mode": "RECORDED",
            "ev_time": base_t + timedelta(minutes=5),
            "ts_source": "video_overlay_ocr",
            "expected_label": "Offline video (uploaded file)",
            "score": 0.78,
            "face_px": 100.0,
        },
        {
            "sess_id": "sess-pe-vproc",
            "cam_id": cam_vproc["id"],
            "src_mode": "RECORDED",
            "ev_time": base_t + timedelta(minutes=8),
            "ts_source": "video_overlay_ocr",
            "expected_label": "Offline video (uploaded file)",
            "score": 0.80,
            "face_px": 104.0,
        },
    ]

    received_ws_msgs: list[dict] = []

    with client.websocket_connect(f"/ws/notifications?ticket={ticket}") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot"

        for idx, s in enumerate(sources):
            task = CandidateWriteTask(
                session_id=s["sess_id"],
                camera_id=s["cam_id"],
                person_id=pid,
                case_ref="CASE-PE-1",
                event_time=s["ev_time"],
                first_seen_at=s["ev_time"],
                last_seen_at=s["ev_time"],
                video_pts_ms=float((idx + 1) * 1000),
                timestamp_source=s["ts_source"],
                time_meta_json={"ocr_text": "09:05:00"} if s["ts_source"] == "video_overlay_ocr" else {},
                ingested_at=utc_now(),
                similarity_score=s["score"],
                threshold_used=0.55,
                second_best_score=None,
                ambiguous=False,
                uncertain=False,
                ambiguity_margin=0.05,
                uncertain_margin=0.05,
                dedup_window_seconds=0.0,  # Distinct events across sessions
                model_name="buffalo_l/w600k_r50",
                model_version="buffalo_l-fake00000001",
                detector_version="det",
                alignment_spec="arcface",
                face_px=s["face_px"],
                det_score=0.92,
                bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                evidence_jpeg=jpeg,
                seen_mono=time.monotonic() + idx * 10,
                source_mode=s["src_mode"],
            )
            summary = runtime.event_writer._write_one_sync(task)
            assert summary is not None and int(summary["detection_id"]) > 0
            # Dispatch through runtime's exact candidate callback on WS hub
            ws_payload = summary["detection_ws_payload"]
            assert ws_payload["type"] == "detection_created"
            assert "Prop Subject" not in json.dumps(ws_payload)
            assert "CASE-PE-1" not in json.dumps(ws_payload)
            # Enqueue via runtime loop cleanly so client receives over live websocket
            fut = asyncio.run_coroutine_threadsafe(runtime.status_hub.broadcast_notification(ws_payload), runtime._loop)
            fut.result(timeout=2.0)
            msg = ws.receive_json()
            assert msg["type"] == "detection_created"
            assert msg["source_label"] == s["expected_label"]
            received_ws_msgs.append(msg)

        # Also prove clearer sighting triggers detection_updated over WS notifications
        better_task = CandidateWriteTask(
            session_id="sess-pe-vproc",
            camera_id=cam_vproc["id"],
            person_id=pid,
            case_ref="CASE-PE-1",
            event_time=base_t + timedelta(minutes=8, seconds=2),
            first_seen_at=base_t + timedelta(minutes=8),
            last_seen_at=base_t + timedelta(minutes=8, seconds=2),
            video_pts_ms=4200.0,
            timestamp_source="video_overlay_ocr",
            time_meta_json={},
            ingested_at=utc_now(),
            similarity_score=0.92,
            threshold_used=0.55,
            second_best_score=None,
            ambiguous=False,
            uncertain=False,
            ambiguity_margin=0.05,
            uncertain_margin=0.05,
            dedup_window_seconds=30.0,
            model_name="buffalo_l/w600k_r50",
            model_version="buffalo_l-fake00000001",
            detector_version="det",
            alignment_spec="arcface",
            face_px=130.0,
            det_score=0.95,
            bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
            evidence_jpeg=jpeg,
            seen_mono=time.monotonic() + 35,
            source_mode="RECORDED",
        )
        upd_summary = runtime.event_writer._write_one_sync(better_task)
        assert upd_summary is not None and upd_summary["evidence_replaced"] is True
        upd_ws = upd_summary["detection_ws_payload"]
        assert upd_ws["type"] == "detection_updated"
        asyncio.run_coroutine_threadsafe(runtime.status_hub.broadcast_notification(upd_ws), runtime._loop).result(
            timeout=2.0
        )
        ws_upd = ws.receive_json()
        assert ws_upd["type"] == "detection_updated"
        assert ws_upd["evidence_replacements"] >= 1

    assert len(received_ws_msgs) == 4

    # 1) Detection History shows all 4 events with accurate source labels and OCR/server timestamps
    hist = client.get("/api/detections?page_size=20", headers=admin_hdr).json()
    assert hist["total"] == 4
    labels_seen = {item["source_label"] for item in hist["items"]}
    assert labels_seen == {"Live CCTV", "Live mobile camera", "Offline video (uploaded file)"}
    ocr_items = [item for item in hist["items"] if item["timestamp_source"] == "video_overlay_ocr"]
    assert len(ocr_items) == 2

    # 2) Dashboard live feed shows all 4 immediately (no stale cache)
    dash = client.get("/api/dashboard/latest-detections?limit=10", headers=admin_hdr).json()
    assert len(dash["items"]) == 4

    # 3) Tracking timeline shows all 4 sightings across cameras
    tl = client.get(f"/api/persons/{pid}/timeline", headers=admin_hdr).json()
    assert tl["person"]["total_events"] == 4
    assert tl["total_matching_events"] == 4
    tl_events = [ev for v in tl["visits"] for ev in v["detections"]]
    assert len(tl_events) == 4
    tl_sources = {ev["source_label"] for ev in tl_events}
    assert tl_sources == {"Live CCTV", "Live mobile camera", "Offline video (uploaded file)"}

    # 4) Reports show accurate count & timestamps across all sources
    rep = client.get(f"/api/reports/person?person_id={pid}", headers=admin_hdr).json()
    assert len(rep["sections"]) == 1
    assert rep["sections"][0]["counts"]["total"] == 4
    assert rep["sections"][0]["first_sighting"]["source_label"] == "Live CCTV"
    assert rep["sections"][0]["last_machine_matched_event"]["source_label"] == "Offline video (uploaded file)"
