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
    assert client.patch("/api/settings/review-policy", headers=admin_hdr, json={"review_policy": "required"}).status_code == 200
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


def test_sqlite_multithread_pragmas_health_match_and_begin_immediate_sql(app_ctx, tmp_path: Path) -> None:
    """Verify C2 configured PRAGMAs across threads & /api/system/health, plus BEGIN IMMEDIATE SQL emission."""
    import threading
    from sqlalchemy import event

    client: TestClient = app_ctx["client"]
    engine = app_ctx["engine"]
    SessionLocal = app_ctx["SessionLocal"]
    cfg = app_ctx["app"].state.mobile_runtime.settings

    # 1) Read PRAGMAs from fresh sessions across 4 worker threads
    sync_code_map = {0: "OFF", 1: "NORMAL", 2: "FULL", 3: "EXTRA"}

    def _read_thread_pragmas(_idx: int) -> dict[str, object]:
        with SessionLocal() as db:
            return {
                "foreign_keys": int(db.execute(text("PRAGMA foreign_keys")).scalar()),
                "journal_mode": str(db.execute(text("PRAGMA journal_mode")).scalar()).lower(),
                "synchronous": int(db.execute(text("PRAGMA synchronous")).scalar()),
                "busy_timeout": int(db.execute(text("PRAGMA busy_timeout")).scalar()),
                "secure_delete": int(db.execute(text("PRAGMA secure_delete")).scalar()),
            }

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_read_thread_pragmas, range(4)))

    for r in results:
        assert r["foreign_keys"] == 1
        assert r["journal_mode"] == "wal"
        assert sync_code_map[int(r["synchronous"])] == cfg.SQLITE_SYNCHRONOUS.upper()
        assert r["busy_timeout"] == cfg.SQLITE_BUSY_TIMEOUT_MS
        assert r["secure_delete"] == 1

    # 2) Verify /api/system/health reports live PRAGMAs matching configured defaults (FULL + 10000)
    health_resp = client.get("/api/system/health")
    assert health_resp.status_code == 200
    db_info = health_resp.json()["database"]
    assert db_info["journal_mode"] == "wal"
    assert db_info["synchronous"] == cfg.SQLITE_SYNCHRONOUS.upper() == "FULL"
    assert db_info["synchronous_raw"] == 2
    assert db_info["busy_timeout_ms"] == cfg.SQLITE_BUSY_TIMEOUT_MS == 10000
    assert db_info["secure_delete"] is True
    assert db_info["foreign_keys"] is True
    assert db_info["pragmas"] == {
        "synchronous": 2,
        "synchronous_name": "FULL",
        "busy_timeout": 10000,
        "journal_mode": "wal",
        "secure_delete": 1,
        "foreign_keys": 1,
    }

    # 3) Custom configured values also propagate cleanly into a dedicated app engine
    custom_db = tmp_path / "custom_pragma.db"
    custom_cfg = cfg.model_copy(
        update={
            "DATABASE_URL": f"sqlite:///{custom_db.as_posix()}",
            "SQLITE_SYNCHRONOUS": "NORMAL",
            "SQLITE_BUSY_TIMEOUT_MS": 6500,
        }
    )
    eng_custom = build_engine(custom_cfg.DATABASE_URL, settings=custom_cfg)
    sql_emitted: list[str] = []

    @event.listens_for(eng_custom, "before_cursor_execute")
    def _record_sql(_conn, _cursor, statement, _params, _ctx, _many) -> None:
        if statement.strip().upper().startswith("BEGIN"):
            sql_emitted.append(statement.strip().upper())

    try:
        Base.metadata.create_all(eng_custom)
        from sqlalchemy.orm import sessionmaker as _sm

        LocalCustom = _sm(bind=eng_custom, autoflush=False, autocommit=False, expire_on_commit=False)
        with LocalCustom() as s:
            assert s.execute(text("PRAGMA synchronous")).scalar() == 1
            assert s.execute(text("PRAGMA busy_timeout")).scalar() == 6500
            sql_emitted.clear()
            with immediate_transaction(s):
                s.execute(text("SELECT 1"))
            assert "BEGIN IMMEDIATE" in sql_emitted, sql_emitted

            sql_emitted.clear()
            run_with_sqlite_retry(s, lambda sess: sess.execute(text("SELECT 1")), immediate=True)
            assert "BEGIN IMMEDIATE" in sql_emitted, sql_emitted
    finally:
        eng_custom.dispose()


def test_sqlite_busy_retry_succeeds_within_budget_and_hindi_wildcards(app_ctx, tmp_path: Path) -> None:
    """Verify transient lock retry succeeds cleanly + Hindi/wildcard search escaping."""
    import threading
    import time
    from sqlalchemy.orm import sessionmaker as _sm

    db_file: Path = app_ctx["db_file"]
    settings = app_ctx["settings"]
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    # 1) Lock held briefly on another connection (< retry budget) -> succeeds after retry
    reset_sqlite_stats()
    low_cfg = settings.model_copy(update={"SQLITE_BUSY_TIMEOUT_MS": 500, "SQLITE_WRITE_RETRIES": 5})
    eng2 = build_engine(settings.DATABASE_URL, settings=low_cfg)
    lock_acquired = threading.Event()

    def _brief_locker() -> None:
        conn = sqlite3.connect(db_file, isolation_level=None, timeout=1.0)
        try:
            conn.execute("BEGIN EXCLUSIVE")
            lock_acquired.set()
            time.sleep(0.18)
            conn.execute("ROLLBACK")
        finally:
            conn.close()

    t = threading.Thread(target=_brief_locker, daemon=True)
    t.start()
    assert lock_acquired.wait(timeout=3.0)
    try:
        Local2 = _sm(bind=eng2, autoflush=False, autocommit=False, expire_on_commit=False)
        with Local2() as s2:
            res = run_with_sqlite_retry(s2, lambda sess: int(sess.execute(text("SELECT 42")).scalar() or 0), immediate=True)
            assert res == 42
    finally:
        t.join(timeout=3.0)
        eng2.dispose()

    # 2) Hindi search + LIKE wildcard escaping (% and _ and \)
    with SessionLocal() as db:
        _seed_person_with_embedding(db, settings, case_ref="CASE-HI-1", display_name="प्रिया शर्मा")
        _seed_person_with_embedding(db, settings, case_ref="CASE-WC_50%", display_name="Wild_Card%User\\Test")
        db.commit()

    r_hi = client.get("/api/persons", headers=op_hdr, params={"q": "प्रिया"})
    assert r_hi.status_code == 200
    assert [x["case_ref"] for x in r_hi.json()["items"]] == ["CASE-HI-1"]

    r_pct = client.get("/api/persons", headers=op_hdr, params={"q": "%"})
    assert r_pct.status_code == 200
    assert [x["case_ref"] for x in r_pct.json()["items"]] == ["CASE-WC_50%"]

    r_und = client.get("/api/persons", headers=op_hdr, params={"q": "WC_50"})
    assert r_und.status_code == 200
    assert [x["case_ref"] for x in r_und.json()["items"]] == ["CASE-WC_50%"]


def test_phase8_concurrent_8_requests_limits_and_duplicate_conflicts(app_ctx, tmp_path: Path) -> None:
    """8 concurrent enable-camera, 8 concurrent start-session, and 8 duplicate case_ref/camera_code races."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")

    fac = client.post("/api/facilities", headers=admin_hdr, json={"name": "ConcHub", "facility_type": "custom"}).json()
    loc = client.post(
        f"/api/facilities/{fac['id']}/locations",
        headers=admin_hdr,
        json={"name": "ConcGate", "location_type": "zone"},
    ).json()

    # Create 8 disabled cameras sequentially, then race 8 simultaneous /enable calls (limit = 4)
    cam_ids: list[int] = []
    for i in range(8):
        r = client.post(
            "/api/cameras",
            headers=admin_hdr,
            json={
                "camera_code": f"CONC-CAM-{i}",
                "name": f"Conc Cam {i}",
                "source_type": "MOBILE",
                "source_mode": "LIVE",
                "facility_id": fac["id"],
                "location_id": loc["id"],
                "is_enabled": False,
            },
        )
        assert r.status_code == 201
        cam_ids.append(int(r.json()["id"]))

    def _enable_one(cid: int) -> int:
        return client.post(f"/api/cameras/{cid}/enable", headers=admin_hdr).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        enable_codes = list(pool.map(_enable_one, cam_ids))
    # U2 Override #5 removed the 4-enabled-camera cap: all 8 cameras enable cleanly under SQLite WAL
    assert enable_codes.count(200) == 8
    assert enable_codes.count(409) == 0

    # 8 concurrent duplicate camera_code creates -> exactly 1 succeeds (201), rest get 409
    def _create_dup_cam(_idx: int) -> int:
        return client.post(
            "/api/cameras",
            headers=admin_hdr,
            json={
                "camera_code": "CONC-DUP-CODE",
                "name": "Duplicate Race Cam",
                "source_type": "CCTV",
                "source_mode": "RECORDED",
                "facility_id": fac["id"],
                "location_id": loc["id"],
                "is_enabled": False,
            },
        ).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        cam_dup_codes = list(pool.map(_create_dup_cam, range(8)))
    assert cam_dup_codes.count(201) == 1
    assert cam_dup_codes.count(409) == 7

    # 8 concurrent duplicate case_ref person profile creates -> exactly 1 succeeds (201), rest get 409
    def _create_dup_person(_idx: int) -> int:
        return client.post(
            "/api/persons",
            headers=admin_hdr,
            json={
                "case_ref": "CONC-DUP-PERSON",
                "display_name": "Race Person",
                "case_type": "other",
            },
        ).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        p_dup_codes = list(pool.map(_create_dup_person, range(8)))
    assert p_dup_codes.count(201) == 1
    assert p_dup_codes.count(409) == 7

    # Concurrent processing session reservations across separate DB sessions -> at most MAX_CONCURRENT_PROCESSING active
    from app.errors import AppError as _AppError
    from app.models.camera import Camera as _Camera

    session_cap = int(settings.MAX_CONCURRENT_PROCESSING)
    race_cam_ids = list(cam_ids)
    while len(race_cam_ids) < session_cap + 4:
        extra_idx = len(race_cam_ids)
        r_extra = client.post(
            "/api/cameras",
            headers=admin_hdr,
            json={
                "camera_code": f"CONC-CAM-EXTRA-{extra_idx}",
                "name": f"Conc Extra Cam {extra_idx}",
                "source_type": "MOBILE",
                "source_mode": "LIVE",
                "facility_id": fac["id"],
                "location_id": loc["id"],
                "is_enabled": True,
            },
        )
        assert r_extra.status_code == 201
        race_cam_ids.append(int(r_extra.json()["id"]))

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        admin_id = admin_user.id
        for cid in race_cam_ids:
            c_row = db.get(_Camera, cid)
            c_row.is_enabled = True
            c_row.status = "configured"
        db.commit()

    def _reserve_session(cid: int) -> str:
        import uuid

        with SessionLocal() as s:
            try:
                with immediate_transaction(s, auto_commit=False):
                    active_total = s.scalar(
                        select(func.count(ProcessingSession.id)).where(
                            ProcessingSession.status.in_(("starting", "running", "reconnecting", "waiting_for_source", "stopping"))
                        )
                    ) or 0
                    if active_total >= settings.MAX_CONCURRENT_PROCESSING:
                        s.rollback()
                        raise _AppError(409, "PROCESSING_LIMIT_REACHED", "limit")
                    s.add(
                        ProcessingSession(
                            id=uuid.uuid4().hex,
                            camera_id=cid,
                            source_type="MOBILE",
                            source_mode="LIVE",
                            status="starting",
                            sample_fps=2.0,
                            max_frame_side=960,
                            started_by=admin_id,
                        )
                    )
                    s.commit()
                    return "ok"
            except _AppError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=len(race_cam_ids)) as pool:
        sess_outcomes = list(pool.map(_reserve_session, race_cam_ids))
    assert sess_outcomes.count("ok") == session_cap
    assert sess_outcomes.count("PROCESSING_LIMIT_REACHED") == len(race_cam_ids) - session_cap
