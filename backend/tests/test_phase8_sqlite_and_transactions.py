from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import func, select, text

from app.config import Settings
from app.database.base import UTCTimestamp, Base, utc_now
from app.database.session import (
    build_engine,
    get_sqlite_stats,
    immediate_transaction,
    reset_sqlite_stats,
    run_with_sqlite_retry,
)
from app.errors import AppError
from app.models.biometric import Person
from app.models.detection import Detection
from app.models.processing import ProcessingSession
from app.models.user import User
from app.schemas.detection import DetectionReviewRequest
from app.services.analysis.event_writer import CandidateWriteTask, EventWriter
from app.services.detection_service import review_detection_sync
from app.storage import build_media_store
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec
from tests.test_phase7_timeline_and_api import _seed_detection


def _jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (100, 140, 180)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def test_sqlite_pragmas_and_utc_timestamp_microseconds(app_ctx) -> None:
    db_file: Path = app_ctx["db_file"]
    SessionLocal = app_ctx["SessionLocal"]
    client: TestClient = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-P8-TS")

    conn = sqlite3.connect(db_file)
    try:
        # Per-connection PRAGMAs via app engine vs persistent DB journal_mode=wal
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()

    with SessionLocal() as db:
        assert db.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert db.execute(text("PRAGMA journal_mode")).scalar().lower() == "wal"
        assert db.execute(text("PRAGMA synchronous")).scalar() in (1, 2, 3)  # NORMAL=1, FULL=2
        assert db.execute(text("PRAGMA busy_timeout")).scalar() >= 5000
        assert db.execute(text("PRAGMA wal_autocheckpoint")).scalar() == 1000
        assert db.execute(text("PRAGMA secure_delete")).scalar() == 1

        admin_user = db.scalar(select(User).where(User.username == "admin"))
        p = _seed_person_with_embedding(db, app_ctx["settings"], case_ref="CASE-TS-1")
        db.add(
            ProcessingSession(
                id="s-ts-1",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="RECORDED",
                status="completed",
                sample_fps=2.0,
                max_frame_side=960,
                started_by=admin_user.id,
            )
        )
        # Non-UTC offset (+05:30) and microsecond precision preserved cleanly
        ist = timezone(timedelta(hours=5, minutes=30))
        t_ist = datetime(2026, 12, 2, 6, 30, 15, 654321, tzinfo=ist)
        t_utc_expected = t_ist.astimezone(timezone.utc)
        det = _seed_detection(db, person_id=p.id, case_ref=p.case_ref, cam=cam, session_id="s-ts-1", event_time=t_ist)
        db.commit()
        det_id = det.id

    with SessionLocal() as db_read:
        reloaded = db_read.get(Detection, det_id)
        assert reloaded is not None
        assert reloaded.event_time.tzinfo == timezone.utc
        assert reloaded.event_time == t_utc_expected
        assert reloaded.event_time.microsecond == 654321

    # Verify exact 27-char ISO UTC string in raw SQLite column
    raw_conn = sqlite3.connect(db_file)
    try:
        raw_str = raw_conn.execute("SELECT event_time FROM detections WHERE id = ?", (det_id,)).fetchone()[0]
        assert raw_str == "2026-12-02T01:00:15.654321Z"
    finally:
        raw_conn.close()


def test_unicode_casefold_search_and_det_ref_lookup(app_ctx) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    fac = client.post("/api/facilities", headers=admin_hdr, json={"name": "München Hub", "facility_type": "custom"}).json()
    loc = client.post(
        f"/api/facilities/{fac['id']}/locations",
        headers=admin_hdr,
        json={"name": "Süd Gate", "location_type": "zone"},
    ).json()
    cam = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-GER-01",
            "name": "Straße Camera",
            "source_type": "CCTV",
            "source_mode": "RECORDED",
            "facility_id": fac["id"],
            "location_id": loc["id"],
        },
    ).json()

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        p_tel = _seed_person_with_embedding(db, settings, case_ref="CASE-UNI-TEL", display_name="అనన్య రావు")
        p_ger = _seed_person_with_embedding(db, settings, case_ref="CASE-UNI-GER", display_name="Max Weißstraße")
        db.add(
            ProcessingSession(
                id="s-uni-1",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="RECORDED",
                status="completed",
                sample_fps=2.0,
                max_frame_side=960,
                started_by=admin_user.id,
            )
        )
        det = _seed_detection(
            db,
            person_id=p_ger.id,
            case_ref=p_ger.case_ref,
            cam=cam,
            session_id="s-uni-1",
            event_time=utc_now(),
        )
        db.commit()
        det_id = det.id

    # Unicode casefold search (STRASSE <-> Straße, white-ß) across cameras, persons, detections, timeline
    res_cam = client.get("/api/cameras", headers=op_hdr, params={"q": "STRASSE"})
    assert res_cam.status_code == 200
    assert any(c["camera_id"] == "CAM-GER-01" for c in res_cam.json())

    res_p1 = client.get("/api/persons", headers=op_hdr, params={"q": "WEISSSTRASSE"})
    assert res_p1.status_code == 200
    assert [x["case_ref"] for x in res_p1.json()["items"]] == ["CASE-UNI-GER"]

    res_tl = client.get("/api/timeline/persons", headers=op_hdr, params={"q": "అనన్య"})
    assert res_tl.status_code == 200
    assert [x["case_ref"] for x in res_tl.json()["items"]] == ["CASE-UNI-TEL"]

    det_ref = f"DET-{det_id:06d}"
    res_det = client.get("/api/detections", headers=op_hdr, params={"q": det_ref.lower()})
    assert res_det.status_code == 200
    assert [x["id"] for x in res_det.json()["items"]] == [det_id]

    res_det_cam = client.get("/api/detections", headers=op_hdr, params={"q": "STRASSE"})
    assert res_det_cam.status_code == 200
    assert [x["id"] for x in res_det_cam.json()["items"]] == [det_id]


def test_immediate_transaction_retry_busy_and_cas_review_conflict(app_ctx, tmp_path: Path) -> None:
    db_file: Path = app_ctx["db_file"]
    SessionLocal = app_ctx["SessionLocal"]
    client: TestClient = app_ctx["client"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-CAS")

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-CAS-1")
        db.add(
            ProcessingSession(
                id="s-cas-1",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="RECORDED",
                status="completed",
                sample_fps=2.0,
                max_frame_side=960,
                started_by=admin_user.id,
            )
        )
        det = _seed_detection(
            db, person_id=p.id, case_ref=p.case_ref, cam=cam, session_id="s-cas-1", event_time=utc_now()
        )
        db.commit()
        det_id = det.id

    # Simulate auth middleware read before write inside the SAME session -> immediate_transaction resets snapshot cleanly
    with SessionLocal() as db:
        _ = db.scalar(select(User).where(User.username == "admin"))
        assert db.in_transaction()
        with immediate_transaction(db):
            raw_sql_tx = db.execute(text("PRAGMA lock_status")).all() if False else None
            _ = raw_sql_tx
            det_row = db.get(Detection, det_id)
            det_row.review_reason = "Atomic immediate update"

    # Two independent sessions race to review the same detection -> exactly one wins, second gets 409 REVIEW_CONFLICT
    def _try_review(decision: str) -> str:
        with SessionLocal() as s:
            actor = s.scalar(select(User).where(User.username == "admin"))
            try:
                review_detection_sync(
                    s,
                    detection_id=det_id,
                    payload=DetectionReviewRequest(
                        decision=decision,
                        reason="Concurrent CAS review check",
                        expected_review_status="pending",
                    ),
                    actor=actor,
                )
                return "ok"
            except AppError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_try_review, "verified")
        f2 = pool.submit(_try_review, "rejected")
        outcomes = sorted([f1.result(), f2.result()])
    assert outcomes == ["REVIEW_CONFLICT", "ok"]

    # Retry + 503 DB_BUSY telemetry when an external connection holds an exclusive lock
    reset_sqlite_stats()
    low_timeout_cfg = settings.model_copy(update={"SQLITE_BUSY_TIMEOUT_MS": 500, "SQLITE_WRITE_RETRIES": 2})
    eng2 = build_engine(settings.DATABASE_URL, settings=low_timeout_cfg)
    raw_blocker = sqlite3.connect(db_file, isolation_level=None, timeout=0.1)
    try:
        raw_blocker.execute("BEGIN EXCLUSIVE")
        from sqlalchemy.orm import sessionmaker as _sm

        Local2 = _sm(bind=eng2, autoflush=False, autocommit=False, expire_on_commit=False)
        with Local2() as db_blocked:
            with pytest.raises(AppError) as exc_info:
                run_with_sqlite_retry(
                    db_blocked,
                    lambda s: s.execute(text("UPDATE system_settings SET key = key")),
                    max_retries=1,
                    immediate=True,
                )
            assert exc_info.value.status_code == 503
            assert exc_info.value.code == "DB_BUSY"
        raw_blocker.execute("ROLLBACK")
        stats = get_sqlite_stats()
        assert stats["busy_errors_total"] >= 2
        assert stats["write_retries_total"] >= 1
    finally:
        raw_blocker.close()
        eng2.dispose()


def test_event_writer_dedup_across_restart_and_inactive_guard(app_ctx) -> None:
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    client: TestClient = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-RST")

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-RST-1")
        db.add(
            ProcessingSession(
                id="s-rst-1",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="LIVE",
                status="running",
                sample_fps=2.0,
                max_frame_side=960,
                started_by=admin_user.id,
            )
        )
        db.commit()
        p_id = p.id

    t0 = utc_now()
    jpeg = _jpeg_bytes()

    async def _run_before_restart() -> None:
        w1 = EventWriter(settings=settings, session_factory=SessionLocal)
        w1.start()
        try:
            await w1.enqueue(
                CandidateWriteTask(
                    session_id="s-rst-1",
                    camera_id=cam["id"],
                    person_id=p_id,
                    case_ref="CASE-RST-1",
                    event_time=t0,
                    first_seen_at=t0,
                    last_seen_at=t0,
                    video_pts_ms=1000.0,
                    timestamp_source="server_receive",
                    ingested_at=t0,
                    similarity_score=0.80,
                    threshold_used=0.55,
                    second_best_score=0.30,
                    ambiguous=False,
                    uncertain=False,
                    ambiguity_margin=0.05,
                    uncertain_margin=0.05,
                    dedup_window_seconds=30.0,
                    model_name="buffalo_l/w600k_r50",
                    model_version="v1",
                    detector_version="det",
                    alignment_spec="arcface",
                    face_px=120.0,
                    det_score=0.92,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                    evidence_jpeg=jpeg,
                    seen_mono=10.0,
                )
            )
            await w1.drain(timeout=5.0)
        finally:
            await w1.stop()

    asyncio.run(_run_before_restart())

    # Fresh EventWriter (simulates server restart -> empty _dedup dict!) within 5s (<30s window) -> folds in DB!
    async def _run_after_restart() -> None:
        w2 = EventWriter(settings=settings, session_factory=SessionLocal)
        w2.start()
        try:
            await w2.enqueue(
                CandidateWriteTask(
                    session_id="s-rst-2",
                    camera_id=cam["id"],
                    person_id=p_id,
                    case_ref="CASE-RST-1",
                    event_time=t0 + timedelta(seconds=5),
                    first_seen_at=t0 + timedelta(seconds=5),
                    last_seen_at=t0 + timedelta(seconds=5),
                    video_pts_ms=5000.0,
                    timestamp_source="server_receive",
                    ingested_at=t0 + timedelta(seconds=5),
                    similarity_score=0.81,
                    threshold_used=0.55,
                    second_best_score=0.29,
                    ambiguous=False,
                    uncertain=False,
                    ambiguity_margin=0.05,
                    uncertain_margin=0.05,
                    dedup_window_seconds=30.0,
                    model_name="buffalo_l/w600k_r50",
                    model_version="v1",
                    detector_version="det",
                    alignment_spec="arcface",
                    face_px=120.0,
                    det_score=0.92,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                    evidence_jpeg=jpeg,
                    seen_mono=100.0,
                )
            )
            await w2.drain(timeout=5.0)
        finally:
            await w2.stop()

    asyncio.run(_run_after_restart())

    with SessionLocal() as db:
        dets = list(db.scalars(select(Detection).where(Detection.person_id == p_id)).all())
        assert len(dets) == 1
        assert dets[0].sighting_count == 2

        # Deactivate person -> queued write aborts cleanly leaving zero extra files or rows
        person_row = db.get(Person, p_id)
        person_row.status = "inactive"
        db.commit()

    store = build_media_store(settings)
    files_before = set(store.list_keys("detection_evidence"))

    async def _run_while_inactive() -> None:
        w3 = EventWriter(settings=settings, session_factory=SessionLocal)
        w3.start()
        try:
            await w3.enqueue(
                CandidateWriteTask(
                    session_id="s-rst-3",
                    camera_id=cam["id"],
                    person_id=p_id,
                    case_ref="CASE-RST-1",
                    event_time=t0 + timedelta(seconds=120),
                    first_seen_at=t0 + timedelta(seconds=120),
                    last_seen_at=t0 + timedelta(seconds=120),
                    video_pts_ms=1000.0,
                    timestamp_source="server_receive",
                    ingested_at=t0 + timedelta(seconds=120),
                    similarity_score=0.88,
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
                    face_px=120.0,
                    det_score=0.92,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                    evidence_jpeg=jpeg,
                    seen_mono=200.0,
                )
            )
            await w3.drain(timeout=5.0)
        finally:
            await w3.stop()

    asyncio.run(_run_while_inactive())
    assert set(store.list_keys("detection_evidence")) == files_before
    with SessionLocal() as db:
        assert db.scalar(select(func.count(Detection.id)).where(Detection.person_id == p_id)) == 1
