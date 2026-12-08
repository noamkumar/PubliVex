from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import io
import json

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import select

from app.database.base import utc_now
from app.models.audit import AuditLog
from app.models.detection import Detection
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.models.user import User
from app.services import alert_service
from app.services.analysis.event_writer import CandidateWriteTask, EventWriter
from app.services.detection_service import review_detection_sync
from app.schemas.detection import DetectionReviewRequest
from tests.conftest import auth_header, make_client_for_settings
from tests.test_phase6_api_review_and_privacy import _assert_no_forbidden_fields, _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding
from tests.test_phase7_timeline_and_api import _seed_detection


def _jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (110, 130, 150)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _assert_ws_or_alert_no_pii(payload: object, *, forbidden_strings: list[str] = ()) -> None:
    _assert_no_forbidden_fields(payload)
    dumped = json.dumps(payload)
    for bad_key in ('"display_name"', '"case_ref"', '"case_ref_snapshot"', '"similarity_score"', '"threshold_used"', '"vector"'):
        assert bad_key not in dumped, f"Sensitive key {bad_key} leaked in notification/alert payload: {dumped}"
    for s in forbidden_strings:
        assert s not in dumped, f"PII value {s!r} leaked in notification/alert payload: {dumped}"


def test_potential_match_alerts_lifecycle_cooldown_reconcile_and_concurrency(app_ctx) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")
    assert client.patch("/api/settings/review-policy", headers=admin_hdr, json={"review_policy": "required"}).status_code == 200

    assert client.get("/api/alerts").status_code == 401
    assert client.get("/api/alerts/summary").status_code == 401

    _, _, cam1 = _setup_site_and_camera(client, admin_hdr, code="CAM-AL-1")
    _, _, cam2 = _setup_site_and_camera(client, admin_hdr, code="CAM-AL-2")

    with SessionLocal() as db:
        p1 = _seed_person_with_embedding(db, settings, case_ref="CASE-AL-001", display_name="Secret Name One")
        p2 = _seed_person_with_embedding(db, settings, case_ref="CASE-AL-002", display_name="Secret Name Two")
        p1_id, p2_id = p1.id, p2.id
        for sess_id, cid in (("sess-al-1", cam1["id"]), ("sess-al-2", cam2["id"])):
            db.add(
                ProcessingSession(
                    id=sess_id,
                    camera_id=cid,
                    source_type="CCTV",
                    source_mode="RECORDED",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=960,
                    started_by=1,
                    started_at=utc_now(),
                    ended_at=utc_now(),
                )
            )
        db.commit()

    base_t = utc_now() - timedelta(minutes=20)
    ev_writer_msgs: list[dict] = []

    def _on_candidate(summary: dict) -> None:
        if summary.get("detection_ws_payload"):
            ev_writer_msgs.append(summary["detection_ws_payload"])
        if summary.get("alert_ws_payload"):
            ev_writer_msgs.append(summary["alert_ws_payload"])

    async def _write_events() -> None:
        w = EventWriter(settings=settings, session_factory=SessionLocal, on_candidate_persisted=_on_candidate)
        w.start()
        try:
            # 1. Normal detection -> 1 potential_match alert (normal priority)
            await w.enqueue(
                CandidateWriteTask(
                    session_id="sess-al-1",
                    camera_id=cam1["id"],
                    person_id=p1_id,
                    case_ref="CASE-AL-001",
                    event_time=base_t,
                    first_seen_at=base_t,
                    last_seen_at=base_t,
                    video_pts_ms=100.0,
                    timestamp_source="recording_start_plus_pts",
                    ingested_at=base_t,
                    similarity_score=0.80,
                    threshold_used=0.55,
                    second_best_score=0.30,
                    ambiguous=False,
                    uncertain=False,
                    ambiguity_margin=0.05,
                    uncertain_margin=0.05,
                    dedup_window_seconds=30.0,
                    model_name="buffalo_l",
                    model_version="v1",
                    detector_version="scrfd",
                    alignment_spec="arcface_112",
                    face_px=120.0,
                    det_score=0.95,
                    bbox_json={"x1": 10, "y1": 10, "x2": 90, "y2": 100},
                    evidence_jpeg=_jpeg_bytes(),
                    seen_mono=100.0,
                )
            )
            # 2. Sighting update inside dedup window (5s < 30s) -> SAME detection, NO second alert or occurrence bump
            await w.enqueue(
                CandidateWriteTask(
                    session_id="sess-al-1",
                    camera_id=cam1["id"],
                    person_id=p1_id,
                    case_ref="CASE-AL-001",
                    event_time=base_t + timedelta(seconds=5),
                    first_seen_at=base_t + timedelta(seconds=5),
                    last_seen_at=base_t + timedelta(seconds=5),
                    video_pts_ms=5100.0,
                    timestamp_source="recording_start_plus_pts",
                    ingested_at=base_t + timedelta(seconds=5),
                    similarity_score=0.82,
                    threshold_used=0.55,
                    second_best_score=0.30,
                    ambiguous=False,
                    uncertain=False,
                    ambiguity_margin=0.05,
                    uncertain_margin=0.05,
                    dedup_window_seconds=30.0,
                    model_name="buffalo_l",
                    model_version="v1",
                    detector_version="scrfd",
                    alignment_spec="arcface_112",
                    face_px=120.0,
                    det_score=0.95,
                    bbox_json={"x1": 10, "y1": 10, "x2": 90, "y2": 100},
                    evidence_jpeg=_jpeg_bytes(),
                    seen_mono=105.0,
                )
            )
            await w.drain()
        finally:
            await w.stop()

    asyncio.run(_write_events())

    assert len(ev_writer_msgs) == 2  # detection_created + alert_created ONLY (none on sighting update)
    assert [m["type"] for m in ev_writer_msgs] == ["detection_created", "alert_created"]
    for m in ev_writer_msgs:
        _assert_ws_or_alert_no_pii(m, forbidden_strings=["Secret Name One", "CASE-AL-001"])

    with SessionLocal() as db:
        alerts = list(db.scalars(select(Alert).order_by(Alert.id.asc())).all())
        assert len(alerts) == 1
        al1 = alerts[0]
        assert al1.alert_type == "potential_match"
        assert al1.priority == "normal"
        assert al1.occurrence_count == 1
        det1_id = int(al1.detection_id)

        # 3. New detection within cooldown (now vs base_t: use fake clock!) for same person & camera + uncertain -> groups & elevates!
        det2 = _seed_detection(
            db,
            person_id=p1_id,
            case_ref="CASE-AL-001",
            cam=cam1,
            session_id="sess-al-1",
            event_time=base_t + timedelta(seconds=45),
            score=0.57,
        )
        det2.uncertain = True
        db.commit()
        action2, al2, _ = alert_service.create_or_group_potential_match_alert_sync(
            db,
            detection_id=det2.id,
            settings=settings,
            now=al1.created_at + timedelta(seconds=45),
        )
        assert action2 == "updated"
        assert al2.id == al1.id
        assert al2.occurrence_count == 2
        assert al2.priority == "elevated"
        assert det2.id in (al2.payload_json or {}).get("grouped_detection_ids", [])

        # 4. Different person & same camera -> separate alert
        det_p2 = _seed_detection(
            db,
            person_id=p2_id,
            case_ref="CASE-AL-002",
            cam=cam1,
            session_id="sess-al-1",
            event_time=base_t + timedelta(seconds=50),
            score=0.81,
        )
        det_p2.track_conflict = True
        db.commit()
        act_p2, al_p2, _ = alert_service.create_or_group_potential_match_alert_sync(
            db,
            detection_id=det_p2.id,
            settings=settings,
            now=al1.created_at + timedelta(seconds=50),
        )
        assert act_p2 == "created"
        assert al_p2.id != al1.id
        assert al_p2.priority == "elevated"

        # 5. Same person on different camera -> separate alert
        det_c2 = _seed_detection(
            db,
            person_id=p1_id,
            case_ref="CASE-AL-001",
            cam=cam2,
            session_id="sess-al-2",
            event_time=base_t + timedelta(seconds=55),
            score=0.84,
        )
        db.commit()
        act_c2, al_c2, _ = alert_service.create_or_group_potential_match_alert_sync(
            db,
            detection_id=det_c2.id,
            settings=settings,
            now=al1.created_at + timedelta(seconds=55),
        )
        assert act_c2 == "created"
        assert al_c2.camera_id == cam2["id"]
        al1_id, det2_id, det_c2_id = al1.id, det2.id, det_c2.id

    # Operator & Admin list/detail/acknowledge
    r_list = client.get("/api/alerts?alert_type=potential_match", headers=op_hdr)
    assert r_list.status_code == 200
    body_list = r_list.json()
    _assert_ws_or_alert_no_pii(body_list, forbidden_strings=["Secret Name One", "Secret Name Two"])
    assert body_list["total"] == 3

    # Reject det1 through review API -> resolves alert1 cleanly inside same transaction
    r_rev_rej = client.post(
        f"/api/detections/{det1_id}/review",
        headers=op_hdr,
        json={"decision": "rejected", "reason": "false_match", "note": "Not matching", "expected_review_status": "pending"},
    )
    assert r_rev_rej.status_code == 200
    with SessionLocal() as db:
        al1_after = db.get(Alert, al1_id)
        assert al1_after.status == "resolved"
        assert al1_after.resolution == "reviewed_rejected"

        # New detection inside cooldown after rejection must NOT reopen rejected alert!
        det3 = _seed_detection(
            db,
            person_id=p1_id,
            case_ref="CASE-AL-001",
            cam=cam1,
            session_id="sess-al-1",
            event_time=base_t + timedelta(seconds=90),
            score=0.77,
        )
        db.commit()
        act3, al3, _ = alert_service.create_or_group_potential_match_alert_sync(
            db,
            detection_id=det3.id,
            settings=settings,
            now=al1_after.created_at + timedelta(seconds=60),
        )
        assert act3 == "updated"
        assert al3.id == al1_id
        assert al3.status == "resolved" and al3.resolution == "reviewed_rejected"

        # New detection AFTER cooldown creates a NEW open alert
        det4 = _seed_detection(
            db,
            person_id=p1_id,
            case_ref="CASE-AL-001",
            cam=cam1,
            session_id="sess-al-1",
            event_time=base_t + timedelta(minutes=12),
            score=0.78,
        )
        det4.created_at = al1_after.created_at + timedelta(seconds=int(settings.ALERT_COOLDOWN_SECONDS) + 45)
        db.commit()
        act4, al4, _ = alert_service.create_or_group_potential_match_alert_sync(
            db,
            detection_id=det4.id,
            settings=settings,
            now=det4.created_at,
        )
        assert act4 == "created"
        assert al4.id != al1_id
        assert al4.status == "open"
        det3_id, al4_id = det3.id, al4.id

    # Overturn det1 from rejected -> verified updates alert1 resolution to verified
    r_rev_overturn = client.post(
        f"/api/detections/{det1_id}/review",
        headers=admin_hdr,
        json={"decision": "verified", "reason": "overturned", "expected_review_status": "rejected"},
    )
    assert r_rev_overturn.status_code == 200
    with SessionLocal() as db:
        al1_ov = db.get(Alert, al1_id)
        assert al1_ov.status == "resolved"
        assert al1_ov.resolution == "reviewed_verified"

    # Acknowledge is idempotent + CAS; cannot manually resolve potential_match
    r_ack1 = client.post(f"/api/alerts/{al4_id}/acknowledge", headers=op_hdr, json={"note": "Investigating"})
    assert r_ack1.status_code == 200 and r_ack1.json()["status"] == "acknowledged"
    r_ack2 = client.post(f"/api/alerts/{al4_id}/acknowledge", headers=admin_hdr, json={"note": "Retry"})
    assert r_ack2.status_code == 200 and r_ack2.json()["status"] == "acknowledged"
    assert client.post(f"/api/alerts/{al4_id}/resolve", headers=op_hdr, json={"note": "Close"}).status_code in (409, 422)

    # Reconcile handles orphan detection committed without alert (<24h) AND idempotent
    with SessionLocal() as db:
        det_orphan = _seed_detection(
            db,
            person_id=p2_id,
            case_ref="CASE-AL-002",
            cam=cam2,
            session_id="sess-al-2",
            event_time=utc_now() - timedelta(minutes=2),
            score=0.82,
        )
        # Seed a >24h old orphan that MUST NOT be alerted by reconcile
        det_old = _seed_detection(
            db,
            person_id=p2_id,
            case_ref="CASE-AL-002",
            cam=cam2,
            session_id="sess-al-2",
            event_time=utc_now() - timedelta(hours=30),
            score=0.82,
        )
        det_old.created_at = utc_now() - timedelta(hours=30)
        det_old.ingested_at = utc_now() - timedelta(hours=30)
        db.commit()
        created_cnt, _ = alert_service.reconcile_potential_match_alerts_sync(db, settings=settings)
        assert created_cnt == 1
        created_again, _ = alert_service.reconcile_potential_match_alerts_sync(db, settings=settings)
        assert created_again == 0
        orphan_alert = db.scalar(select(Alert).where(Alert.detection_id == det_orphan.id))
        assert orphan_alert is not None
        assert db.scalar(select(Alert).where(Alert.detection_id == det_old.id)) is None

    # Concurrent ack & review race cleanly with one CAS winner / valid final state
    def _ack_worker():
        with SessionLocal() as db_t:
            usr = db_t.scalar(select(User).where(User.username == "operator"))
            return alert_service.acknowledge_alert_sync(
                db_t,
                alert_id=orphan_alert.id,
                note="concurrent-ack",
                actor=usr,
                zi=timezone.utc,
                tz_name="UTC",
                unacked_warn_seconds=300,
            )

    def _review_worker():
        with SessionLocal() as db_t:
            usr = db_t.scalar(select(User).where(User.username == "admin"))
            return review_detection_sync(
                db_t,
                detection_id=det_orphan.id,
                payload=DetectionReviewRequest(
                    decision="verified",
                    reason="concurrent-verify",
                    expected_review_status="pending",
                ),
                actor=usr,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_ack_worker)
        f2 = pool.submit(_review_worker)
        # Either ack wins before resolve (409 on resolved) or resolve completes & ack sees resolved cleanly
        outcomes = []
        for f in (f1, f2):
            try:
                f.result()
                outcomes.append("ok")
            except Exception as exc:
                outcomes.append(type(exc).__name__)
        assert "ok" in outcomes
    with SessionLocal() as db:
        final_al = db.get(Alert, orphan_alert.id)
        assert final_al.status == "resolved" and final_al.resolution == "reviewed_verified"
        # Audit rows contain zero personal names
        audits = list(db.scalars(select(AuditLog).order_by(AuditLog.id.asc())).all())
        for au in audits:
            dumped = json.dumps(au.details or {})
            assert "Secret Name One" not in dumped and "Secret Name Two" not in dumped


def test_camera_offline_grace_flapping_auto_resolve_intentional_stop_and_ws_notifications(tmp_path) -> None:
    db_file = tmp_path / "offline_ws.db"
    from cryptography.fernet import Fernet
    from app.config import Settings

    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        JWT_EXPIRE_MINUTES=60,
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        BACKUP_DIR=str(tmp_path / "backups"),
        CORS_ORIGINS="http://localhost:5173",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=True,
        OFFLINE_ALERT_GRACE_SECONDS=30.0,
        ALERT_COOLDOWN_SECONDS=300.0,
        NOTIFY_MAX_CLIENTS=2,
    )
    app, engine, SessionLocal = make_client_for_settings(settings)
    with TestClient(app) as client:
        admin_hdr = auth_header(client, "admin", "admin123")
        op_hdr = auth_header(client, "operator", "operator123")
        _, _, live_cam = _setup_site_and_camera(client, admin_hdr, code="CAM-LIVE-1", source_type="CCTV", source_mode="LIVE")
        _, _, rec_cam = _setup_site_and_camera(client, admin_hdr, code="CAM-REC-1", source_type="CCTV", source_mode="RECORDED")
        _, _, idle_mob = _setup_site_and_camera(client, admin_hdr, code="CAM-MOB-IDLE", source_type="MOBILE", source_mode="LIVE")
        _, _, stopped_cam = _setup_site_and_camera(client, admin_hdr, code="CAM-STOP-1", source_type="CCTV", source_mode="LIVE")

        # Seed: live_cam failing unexpectedly; stopped_cam stopped intentionally; rec_cam recorded failed; idle_mob idle
        with SessionLocal() as db:
            db.add(ProcessingSession(id="ps-live-fail", camera_id=live_cam["id"], source_type="CCTV", source_mode="LIVE", status="failed", sample_fps=2.0, max_frame_side=960, started_by=1, end_reason="stream_timeout", started_at=utc_now() - timedelta(minutes=2), ended_at=utc_now()))
            db.add(ProcessingSession(id="ps-stop-ok", camera_id=stopped_cam["id"], source_type="CCTV", source_mode="LIVE", status="stopped", sample_fps=2.0, max_frame_side=960, started_by=1, end_reason="user_stopped", started_at=utc_now() - timedelta(minutes=2), ended_at=utc_now()))
            db.add(ProcessingSession(id="ps-rec-fail", camera_id=rec_cam["id"], source_type="CCTV", source_mode="RECORDED", status="failed", sample_fps=2.0, max_frame_side=960, started_by=1, end_reason="decode_error", started_at=utc_now() - timedelta(minutes=2), ended_at=utc_now()))
            db.commit()

        fake_mono = [1000.0]
        fake_utc = [datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc)]
        monitor = alert_service.CameraHealthMonitor(
            settings=settings,
            session_factory=SessionLocal,
            runtime=app.state.mobile_runtime,
            clock=lambda: fake_mono[0],
            utc_clock=lambda: fake_utc[0],
        )

        # Before grace period (t=0s, t=20s < 30s): NO alert
        asyncio.run(monitor.step_once())
        fake_mono[0] += 20.0
        fake_utc[0] += timedelta(seconds=20)
        asyncio.run(monitor.step_once())
        assert client.get("/api/alerts?alert_type=camera_offline", headers=admin_hdr).json()["total"] == 0

        # After grace period (t=35s >= 30s): alert created ONLY for live_cam
        fake_mono[0] += 15.0
        fake_utc[0] += timedelta(seconds=15)
        msgs = asyncio.run(monitor.step_once())
        assert len(msgs) == 1 and msgs[0]["type"] == "alert_created"
        off_list = client.get("/api/alerts?alert_type=camera_offline", headers=admin_hdr).json()
        assert off_list["total"] == 1
        off_al = off_list["items"][0]
        assert off_al["camera_id"] == live_cam["id"]
        assert off_al["occurrence_count"] == 1

        # Recovery auto-resolves alert
        with SessionLocal() as db:
            ps = db.get(ProcessingSession, "ps-live-fail")
            ps.status = "running"
            ps.end_reason = None
            ps.ended_at = None
            db.commit()
        fake_mono[0] += 5.0
        fake_utc[0] += timedelta(seconds=5)
        rec_msgs = asyncio.run(monitor.step_once())
        assert any(m["type"] == "alert_updated" for m in rec_msgs)
        assert client.get(f"/api/alerts/{off_al['id']}", headers=op_hdr).json()["status"] == "resolved"
        assert client.get(f"/api/alerts/{off_al['id']}", headers=op_hdr).json()["resolution"] == "recovered"

        # Flapping inside cooldown reopens SAME alert and increments occurrence_count
        with SessionLocal() as db:
            ps = db.get(ProcessingSession, "ps-live-fail")
            ps.status = "failed"
            ps.end_reason = "reconnect_exhausted"
            ps.ended_at = fake_utc[0]
            db.commit()
        fake_mono[0] += 5.0
        fake_utc[0] += timedelta(seconds=5)
        asyncio.run(monitor.step_once())  # starts outage grace timer
        fake_mono[0] += 35.0
        fake_utc[0] += timedelta(seconds=35)
        asyncio.run(monitor.step_once())
        flapped = client.get("/api/alerts?alert_type=camera_offline", headers=admin_hdr).json()
        assert flapped["total"] == 1
        assert flapped["items"][0]["id"] == off_al["id"]
        assert flapped["items"][0]["status"] == "open"
        assert flapped["items"][0]["occurrence_count"] == 2

        # Manual resolve with note succeeds on camera_offline
        r_res = client.post(f"/api/alerts/{off_al['id']}/resolve", headers=op_hdr, json={"note": "Checked cable"})
        assert r_res.status_code == 200 and r_res.json()["status"] == "resolved"

        # Re-open offline alert and verify startup reconcile resolves stale alert when no session active
        with SessionLocal() as db:
            al = db.get(Alert, off_al["id"])
            al.status = "open"
            al.resolution = None
            al.resolved_at = None
            db.commit()
            resolved_cnt = alert_service.reconcile_camera_offline_alerts_on_startup_sync(db)
            assert resolved_cnt == 1

        # WebSocket /ws/notifications: wrong purpose / disallowed Origin / reuse / max_clients / snapshot
        t_wrong = client.post("/api/ws-ticket", headers=admin_hdr, json={"purpose": "status"}).json()["ticket"]
        with pytest.raises(Exception):
            with client.websocket_connect(f"/ws/notifications?ticket={t_wrong}"):
                pass

        t1 = client.post("/api/ws-ticket", headers=admin_hdr, json={"purpose": "notifications"}).json()["ticket"]
        with pytest.raises(Exception):
            with client.websocket_connect(f"/ws/notifications?ticket={t1}", headers={"Origin": "https://evil.example"}):
                pass
        # Valid connection consumes t1 and receives snapshot
        t1_ok = client.post("/api/ws-ticket", headers=admin_hdr, json={"purpose": "notifications"}).json()["ticket"]
        t2_ok = client.post("/api/ws-ticket", headers=op_hdr, json={"purpose": "notifications"}).json()["ticket"]
        with client.websocket_connect(f"/ws/notifications?ticket={t1_ok}") as ws1:
            snap = ws1.receive_json()
            assert snap["type"] == "snapshot"
            assert "summary" in snap and "latest_alerts" in snap
            _assert_ws_or_alert_no_pii(snap)
            ws1.send_json({"type": "ping"})
            assert ws1.receive_json()["type"] == "pong"

            with client.websocket_connect(f"/ws/notifications?ticket={t2_ok}") as ws2:
                assert ws2.receive_json()["type"] == "snapshot"
                # 3rd client hits NOTIFY_MAX_CLIENTS=2 cap at ticket issuance!
                r_cap = client.post("/api/ws-ticket", headers=admin_hdr, json={"purpose": "notifications"})
                assert r_cap.status_code == 429

        # Reuse consumed ticket must fail
        with pytest.raises(Exception):
            with client.websocket_connect(f"/ws/notifications?ticket={t1_ok}"):
                pass
    engine.dispose()


def test_event_writer_alert_savepoint_failure_keeps_detection_and_reconcile_recovers(app_ctx) -> None:
    """Injected alert failure inside SAVEPOINT rolls back only the alert while Detection/Track commit."""
    from sqlalchemy import event, func
    from app.models.detection import Track, TrackEvent

    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    engine = app_ctx["engine"]
    client: TestClient = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")
    assert client.patch("/api/settings/review-policy", headers=admin_hdr, json={"review_policy": "required"}).status_code == 200
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-SAVEPT")

    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-SVPT-1", display_name="Savepoint User")
        db.add(
            ProcessingSession(
                id="ps-svpt-1",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="LIVE",
                status="running",
                sample_fps=2.0,
                max_frame_side=640,
                started_by=admin.id,
            )
        )
        db.commit()
        p_id = p.id

    executed_sql: list[str] = []

    def _trace_sql(_conn, _cursor, statement, _params, _ctx, _many) -> None:
        executed_sql.append(str(statement))

    event.listen(engine, "before_cursor_execute", _trace_sql)
    try:
        def _boom_alert(_db, _det) -> None:
            _db.add(
                AuditLog(
                    user_id=None,
                    action="savepoint_rollback_canary",
                    entity_type="system",
                    entity_id="0",
                    details={},
                )
            )
            _db.flush()
            raise RuntimeError("Simulated alert failure inside SAVEPOINT")

        async def _run_write() -> None:
            writer = EventWriter(settings=settings, session_factory=SessionLocal, before_alert_hook=_boom_alert)
            writer.start()
            try:
                await writer.enqueue(
                    CandidateWriteTask(
                        session_id="ps-svpt-1",
                        camera_id=cam["id"],
                        person_id=p_id,
                        case_ref="CASE-SVPT-1",
                        event_time=utc_now(),
                        first_seen_at=utc_now(),
                        last_seen_at=utc_now(),
                        video_pts_ms=100.0,
                        timestamp_source="server_receive",
                        ingested_at=utc_now(),
                        similarity_score=0.91,
                        threshold_used=0.55,
                        second_best_score=0.20,
                        ambiguous=False,
                        uncertain=False,
                        ambiguity_margin=0.05,
                        uncertain_margin=0.05,
                        dedup_window_seconds=30.0,
                        model_name="buffalo_l/w600k_r50",
                        model_version="v1",
                        detector_version="det",
                        alignment_spec="arcface",
                        face_px=112.0,
                        det_score=0.92,
                        bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                        evidence_jpeg=_jpeg_bytes(),
                        seen_mono=1.0,
                        local_track_id=1,
                    )
                )
                await writer.drain(timeout=5.0)
            finally:
                await writer.stop()

        asyncio.run(_run_write())
    finally:
        event.remove(engine, "before_cursor_execute", _trace_sql)

    assert any("SAVEPOINT" in s.upper() for s in executed_sql)
    assert any("ROLLBACK TO SAVEPOINT" in s.upper() for s in executed_sql)

    with SessionLocal() as db:
        assert db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "savepoint_rollback_canary")) == 0
        dets = list(db.scalars(select(Detection).where(Detection.person_id == p_id)).all())
        assert len(dets) == 1
        det_id = dets[0].id
        assert db.scalar(select(func.count(Track.id)).where(Track.processing_session_id == "ps-svpt-1")) == 1
        assert db.scalar(select(func.count(TrackEvent.id)).where(TrackEvent.detection_id == det_id)) == 1
        assert db.scalar(select(func.count(Alert.id)).where(Alert.detection_id == det_id)) == 0

        # Reconciliation recovers the missing potential_match alert idempotently
        cnt1, ws1 = alert_service.reconcile_potential_match_alerts_sync(db, settings=settings)
        cnt2, ws2 = alert_service.reconcile_potential_match_alerts_sync(db, settings=settings)
        assert cnt1 == 1 and len(ws1) == 1
        assert cnt2 == 0 and len(ws2) == 0
        alerts = list(db.scalars(select(Alert).where(Alert.detection_id == det_id)).all())
        assert len(alerts) == 1
        assert alerts[0].alert_type == "potential_match"
