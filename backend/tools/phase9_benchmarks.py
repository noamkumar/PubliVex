"""Phase 9 isolated performance, EXPLAIN QUERY PLAN, export & concurrency benchmarks.

Never touches backend/publivex.db or ./storage; always creates an isolated tempdir.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import tracemalloc

_BACKEND_ROOT = str(Path(__file__).resolve().parents[1])
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import text

from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine
from app.main import create_app
from app.models.biometric import Person
from app.models.camera import Camera, MediaObject
from app.models.detection import Detection
from app.models.facility import Facility, Location
from app.models.floor_plan import CameraPlacement, FloorPlan
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.models.user import User
from app.services import analytics_service, report_service
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.seed_service import seed_initial_data
from app.storage import build_media_store
from sqlalchemy.orm import sessionmaker


def _make_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (100, 140, 180)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _run_100k_analytics_and_exports(tmp: Path) -> dict:
    db_path = tmp / "bench_100k.db"
    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_path.as_posix()}",
        JWT_SECRET="bench-jwt-secret-key-at-least-32-characters",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp / "storage"),
        BACKUP_DIR=str(tmp / "backups"),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        REPORT_MAX_CSV_ROWS=50_000,
        REPORT_MAX_PDF_ROWS=2_000,
        REPORT_MAX_PDF_PHOTOS=200,
    )
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    Base.metadata.create_all(bind=engine)
    SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    t0 = datetime(2026, 6, 1, 0, 0, 0, tzinfo=timezone.utc)
    with SL() as db:
        seed_initial_data(db, settings)
        admin = db.query(User).filter(User.username == "admin").first()
        fac = Facility(name="BenchHub", facility_type="station", created_at=t0)
        db.add(fac)
        db.flush()
        loc = Location(facility_id=fac.id, name="Zone1", location_type="zone", is_active=True, created_at=t0)
        db.add(loc)
        db.flush()
        cam_ids = []
        for idx in range(4):
            cam = Camera(
                camera_code=f"BCAM-{idx+1}",
                name=f"Bench Cam {idx+1}",
                source_type="CCTV",
                source_mode="RECORDED",
                location_id=loc.id,
                is_enabled=True,
                status="configured",
                created_at=t0,
                updated_at=t0,
            )
            db.add(cam)
            db.flush()
            cam_ids.append(cam.id)
            db.add(ProcessingSession(id=f"bs-{idx+1}", camera_id=cam.id, source_type="CCTV", source_mode="RECORDED", status="completed", sample_fps=2.0, max_frame_side=960, started_by=admin.id, started_at=t0, ended_at=t0 + timedelta(hours=1), frames_sampled=1000, frames_analyzed=950))
        person_ids = []
        for idx in range(500):
            p = Person(case_ref=f"BENCH-{idx:04d}", display_name=f"Person {idx}", case_type="other", status="active", created_by=admin.id, created_at=t0, updated_at=t0)
            db.add(p)
            db.flush()
            person_ids.append(p.id)
        admin_id = admin.id
        db.commit()

    # Fast bulk insert 100,000 detections + 1,000 alerts using SQLAlchemy Core insert inside temp DB
    t_seed0 = time.perf_counter()
    with SL() as db:
        store = build_media_store(settings)
        store.ensure_dirs()
        enc_crop = store.put_bytes("detection_evidence", encrypt_biometric_bytes(_make_jpeg_bytes(), settings), ext="bin")
        mo = MediaObject(
            storage_key=enc_crop.storage_key,
            media_type="detection_evidence",
            mime_type="application/octet-stream",
            size_bytes=enc_crop.size_bytes,
            checksum=enc_crop.checksum,
            is_encrypted=True,
            is_active=True,
            created_at=t0,
        )
        db.add(mo)
        db.flush()
        mo_id = mo.id

        statuses = ("pending", "verified", "rejected")
        batch_rows = []
        for i in range(100_000):
            pid = person_ids[i % 500]
            cid = cam_ids[i % 4]
            ev = t0 + timedelta(seconds=i * 15)
            st = statuses[i % 3]
            batch_rows.append({
                "person_id": pid,
                "case_ref_snapshot": f"BENCH-{i % 500:04d}",
                "camera_id": cid,
                "location_id": loc.id,
                "camera_code_snapshot": f"BCAM-{(i % 4)+1}",
                "camera_name_snapshot": f"Bench Cam {(i % 4)+1}",
                "facility_snapshot": "BenchHub",
                "location_path_snapshot": "BenchHub / Zone1",
                "processing_session_id": f"bs-{(i % 4)+1}",
                "event_time": ev,
                "first_seen_at": ev,
                "last_seen_at": ev,
                "video_pts_ms_first": 0.0,
                "video_pts_ms_last": 0.0,
                "timestamp_source": "recording_start_plus_pts",
                "ingested_at": ev,
                "similarity_score": 0.81,
                "threshold_used": 0.55,
                "second_best_score": 0.0,
                "ambiguous": False,
                "uncertain": False,
                "model_name": "buffalo_l/w600k_r50",
                "model_version": "buffalo_l@v1",
                "detector_version": "det_10g@v1",
                "alignment_spec": "arcface_112",
                "face_px": 112.0,
                "det_score": 0.91,
                "bbox_json": {"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                "media_id": mo_id if i < 250 else None,
                "review_status": st,
                "sighting_count": 1,
                "evidence_replacements": 0,
                "evidence_state": "active",
                "track_conflict": False,
                "created_at": ev,
                "updated_at": ev,
            })
            if len(batch_rows) >= 5_000:
                db.execute(Detection.__table__.insert(), batch_rows)
                batch_rows.clear()
        if batch_rows:
            db.execute(Detection.__table__.insert(), batch_rows)
        db.commit()

    conn = sqlite3.connect(db_path)
    now_str = t0.strftime("%Y-%m-%d %H:%M:%S.%f")
    al_rows = [
        (i + 1, cam_ids[i % 4], person_ids[i % 500], "potential_match", "normal", "medium", "open", 1, "{}", now_str, now_str)
        for i in range(1_000)
    ]
    conn.executemany(
        "INSERT INTO alerts (detection_id, camera_id, person_id, alert_type, priority, severity, status, occurrence_count, payload_json, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        al_rows,
    )
    conn.execute("ANALYZE")
    conn.commit()

    # EXPLAIN QUERY PLAN for core analytics queries
    eqp = {}
    plans = {
        "detections_by_status": "EXPLAIN QUERY PLAN SELECT review_status, COUNT(id) FROM detections GROUP BY review_status",
        "detections_time_range": "EXPLAIN QUERY PLAN SELECT id, event_time FROM detections WHERE event_time >= '2026-06-05' AND event_time < '2026-06-06'",
        "alerts_open_summary": "EXPLAIN QUERY PLAN SELECT alert_type, priority, COUNT(id) FROM alerts WHERE status IN ('open','acknowledged') GROUP BY alert_type, priority",
    }
    for name, q in plans.items():
        eqp[name] = [list(r) for r in conn.execute(q).fetchall()]
    conn.close()
    seed_seconds = round(time.perf_counter() - t_seed0, 3)

    # Measure cold vs cached dashboard summary + series
    with SL() as db:
        admin_u = db.query(User).filter(User.username == "admin").first()
        analytics_service.invalidate_dashboard_cache()
        t_cold0 = time.perf_counter()
        sum_cold = analytics_service.get_dashboard_summary_sync(db, tz_name="Asia/Kolkata", settings=settings, use_cache=True)
        cold_ms = round((time.perf_counter() - t_cold0) * 1000, 2)

        t_hot0 = time.perf_counter()
        _ = analytics_service.get_dashboard_summary_sync(db, tz_name="Asia/Kolkata", settings=settings, use_cache=True)
        cached_ms = round((time.perf_counter() - t_hot0) * 1000, 2)

        t_ser0 = time.perf_counter()
        _ = analytics_service.get_dashboard_series_sync(db, bucket="day", tz_name="Asia/Kolkata", group="review_status")
        series_ms = round((time.perf_counter() - t_ser0) * 1000, 2)

        # 50,000-row CSV export benchmark (using 50,000 person/date rows across 500 persons x 100 visits!)
        # Seed 50,000 persons for fast direct 50k CSV first_last benchmark or stream person visits
        # Add 50,000 person rows so first_last yields 50,000 CSV data rows cleanly
    conn = sqlite3.connect(db_path)
    extra_persons = [(f"P50K-{i:06d}", f"Extra {i}", "other", "active", admin_id, now_str, now_str) for i in range(50_000)]
    conn.executemany(
        "INSERT INTO persons (case_ref, display_name, case_type, status, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        extra_persons,
    )
    conn.commit()
    conn.close()

    try:
        with SL() as db:
            admin_u = db.query(User).filter(User.username == "admin").first()
            p50_ids = [r[0] for r in db.execute(text("SELECT id FROM persons WHERE case_ref LIKE 'P50K-%' ORDER BY id LIMIT 50000")).fetchall()]
            norm_50k = report_service.normalize_report_filters({"person_ids": p50_ids[:50_000]})

            tracemalloc.start()
            t_csv0 = time.perf_counter()
            stream_iter, _ = report_service.stream_csv_export(
                session_factory=SL,
                settings=settings,
                actor=admin_u,
                report_type="first_last",
                norm_filters=norm_50k,
                tz_name="UTC",
                include_names=False,
                reason_category="audit",
                note=None,
            )
            csv_bytes_count = sum(len(chunk) for chunk in stream_iter)
            csv_50k_s = round(time.perf_counter() - t_csv0, 3)
            _, csv_peak_bytes = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            # 2,000-row PDF export
            norm_2k = report_service.normalize_report_filters({"person_ids": p50_ids[:2_000]})
            t_pdf2k0 = time.perf_counter()
            pdf_2k_bytes, _ = report_service.build_pdf_export_bytes(
                db,
                settings=settings,
                actor=admin_u,
                report_type="first_last",
                norm_filters=norm_2k,
                tz_name="UTC",
                include_photos=False,
                include_names=False,
                reason_category="audit",
                note=None,
            )
            pdf_2k_s = round(time.perf_counter() - t_pdf2k0, 3)

            # 200-photo PDF export (first 200 seeded persons each have an encrypted detection crop)
            norm_200p = report_service.normalize_report_filters({"person_ids": person_ids[:200]})
            t_pdf2000 = time.perf_counter()
            pdf_200_bytes, _ = report_service.build_pdf_export_bytes(
                db,
                settings=settings,
                actor=admin_u,
                report_type="person",
                norm_filters=norm_200p,
                tz_name="UTC",
                include_photos=True,
                include_names=False,
                reason_category="audit",
                note=None,
            )
            pdf_200p_s = round(time.perf_counter() - t_pdf2000, 3)
    finally:
        engine.dispose()
    return {
        "seed_100k_seconds": seed_seconds,
        "total_detections_in_summary": sum_cold["kpis"]["total_detections"],
        "explain_query_plan": eqp,
        "dashboard_summary_cold_ms": cold_ms,
        "dashboard_summary_cached_ms": cached_ms,
        "dashboard_series_100k_ms": series_ms,
        "csv_50k_rows_seconds": csv_50k_s,
        "csv_50k_bytes": csv_bytes_count,
        "csv_50k_peak_mb": round(csv_peak_bytes / (1024 * 1024), 2),
        "pdf_2k_rows_seconds": pdf_2k_s,
        "pdf_2k_bytes": len(pdf_2k_bytes),
        "pdf_200_photos_seconds": pdf_200p_s,
        "pdf_200_photos_bytes": len(pdf_200_bytes),
    }


def _run_4_sessions_plus_3_dashboards(tmp: Path) -> dict:
    """Measure dashboard latency, process CPU%, and analysis fps change across 4 concurrent sessions + 3 clients."""
    import concurrent.futures
    import statistics

    from tools.make_synthetic_multicam import _blank_background, _load_face_patch, _paste_patch, _write_clip

    # Render 1 deterministic synthetic clip (24 frames @ 4 fps) shared across both batches
    face_img = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "faces" / "person_a_front.jpg"
    patch = _load_face_patch(face_img, size=(150, 180)) if face_img.is_file() else None
    frames = []
    for i in range(24):
        bg = _blank_background(640, 480, "BENCH-LOAD", seed=500 + i)
        frames.append(_paste_patch(bg, patch, 200, 140) if (patch is not None and 3 <= i <= 20) else bg)
    clip_path = tmp / "load_clip.mp4"
    _write_clip(clip_path, frames, fps=4.0)
    clip_bytes = clip_path.read_bytes()

    def _run_batch(with_dashboard: bool) -> dict:
        batch_dir = tmp / f"batch_{int(with_dashboard)}"
        batch_dir.mkdir(parents=True, exist_ok=True)
        db_path = batch_dir / "bench_load.db"
        settings = Settings(
            DATABASE_URL=f"sqlite:///{db_path.as_posix()}",
            JWT_SECRET="bench-load-secret-key-at-least-32-chars",
            SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
            BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
            STORAGE_ROOT=str(batch_dir / "storage"),
            BACKUP_DIR=str(batch_dir / "backups"),
            SEED_ADMIN_PASSWORD="admin123",
            SEED_OPERATOR_PASSWORD="operator123",
            FACE_ORT_INTRA_OP_THREADS=4,
            FACE_ORT_INTER_OP_THREADS=1,
        )
        engine = build_engine(settings.DATABASE_URL, settings=settings)
        Base.metadata.create_all(bind=engine)
        SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        try:
            with SL() as db:
                seed_initial_data(db, settings)
            app = create_app(custom_settings=settings)
            with TestClient(app) as client:
                tok = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
                hdr = {"Authorization": f"Bearer {tok}"}
                r_warm = client.post("/api/face-engine/warmup", headers=hdr)
                assert r_warm.status_code == 200, r_warm.text
                enroll_img = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "faces" / "person_a_front_enroll.jpg"
                if enroll_img.is_file():
                    r_reg = client.post(
                        "/api/persons/register",
                        headers=hdr,
                        files={"photo": ("person_a_front_enroll.jpg", enroll_img.read_bytes(), "image/jpeg")},
                        data={
                            "case_ref": f"BENCH-{int(with_dashboard)}-P1",
                            "display_name": "Benchmark Person",
                            "case_type": "other",
                            "authorization_confirmed": "true",
                            "acknowledge_warnings": "true",
                        },
                    )
                    assert r_reg.status_code == 201, r_reg.text
                fac = client.post("/api/facilities", headers=hdr, json={"name": f"LoadHub-{int(with_dashboard)}", "facility_type": "custom"}).json()
                loc = client.post(f"/api/facilities/{fac['id']}/locations", headers=hdr, json={"name": "Hall", "location_type": "zone"}).json()
                cam_ids = []
                for i in range(4):
                    code = f"LDCAM-{int(with_dashboard)}-{i+1}"
                    r_cam = client.post("/api/cameras", headers=hdr, json={"camera_code": code, "name": code, "source_type": "CCTV", "source_mode": "RECORDED", "facility_id": fac["id"], "location_id": loc["id"], "is_enabled": True, "protocol": "UPLOAD"})
                    assert r_cam.status_code == 201, r_cam.text
                    c = r_cam.json()
                    client.post(f"/api/cameras/{c['id']}/source-upload", headers=hdr, files={"file": ("clip.mp4", clip_bytes, "video/mp4")})
                    cam_ids.append(c["id"])

                t_wall0 = time.perf_counter()
                t_cpu0 = time.process_time()

                for cid in cam_ids:
                    r = client.post(
                        f"/api/cameras/{cid}/processing/start",
                        headers=hdr,
                        json={
                            "sample_fps": 4.0,
                            "max_frame_side": 640,
                            "playback_speed": "as_fast_as_possible",
                            "analysis_enabled": True,
                            "recording_started_at": "2026-12-01T10:00:00Z",
                        },
                    )
                    assert r.status_code == 200, r.text

                latencies_ms: list[float] = []
                if with_dashboard:
                    tickets = [
                        client.post("/api/ws-ticket", headers=hdr, json={"purpose": "notifications"}).json()["ticket"]
                        for _ in range(3)
                    ]
                    with (
                        client.websocket_connect(f"/ws/notifications?ticket={tickets[0]}") as _ws0,
                        client.websocket_connect(f"/ws/notifications?ticket={tickets[1]}") as _ws1,
                        client.websocket_connect(f"/ws/notifications?ticket={tickets[2]}") as _ws2,
                    ):
                        for ws in (_ws0, _ws1, _ws2):
                            ws.receive_json()
                        deadline = time.monotonic() + 45.0
                        while time.monotonic() < deadline:
                            for _ in range(3):
                                ts0 = time.perf_counter()
                                rs = client.get("/api/dashboard/summary?tz=Asia/Kolkata", headers=hdr)
                                if rs.status_code == 200:
                                    latencies_ms.append((time.perf_counter() - ts0) * 1000.0)
                            sessions = client.get("/api/processing/sessions?limit=20", headers=hdr).json()
                            rel = [s for s in sessions if s["camera_id"] in cam_ids]
                            if len(rel) == 4 and all(s["status"] in {"completed", "completed_with_errors", "failed"} for s in rel):
                                break
                            time.sleep(0.15)
                else:
                    deadline = time.monotonic() + 45.0
                    while time.monotonic() < deadline:
                        sessions = client.get("/api/processing/sessions?limit=20", headers=hdr).json()
                        rel = [s for s in sessions if s["camera_id"] in cam_ids]
                        if len(rel) == 4 and all(s["status"] in {"completed", "completed_with_errors", "failed"} for s in rel):
                            break
                        time.sleep(0.15)

                wall_s = max(0.01, time.perf_counter() - t_wall0)
                cpu_s = max(0.0, time.process_time() - t_cpu0)
                sessions = client.get("/api/processing/sessions?limit=20", headers=hdr).json()
                rel = [s for s in sessions if s["camera_id"] in cam_ids]
                total_analyzed = sum(
                    int(((s.get("analysis") or {}).get("counters") or {}).get("frames_analyzed", 0))
                    for s in rel
                )
                with SL() as stat_db:
                    db_rows = stat_db.query(ProcessingSession).filter(ProcessingSession.camera_id.in_(cam_ids)).all()
                    db_analyzed = sum(int(getattr(r, "frames_analyzed", 0) or 0) for r in db_rows)
                total_analyzed = max(total_analyzed, db_analyzed)
                return {
                    "wall_seconds": round(wall_s, 3),
                    "cpu_percent_approx": round((cpu_s / wall_s) * 100.0, 1),
                    "total_frames_analyzed": total_analyzed,
                    "completed_sessions": sum(1 for s in rel if s["status"] == "completed"),
                    "aggregate_analysis_fps": round(total_analyzed / wall_s, 2),
                    "dashboard_calls": len(latencies_ms),
                    "dashboard_p50_ms": round(statistics.median(latencies_ms), 2) if latencies_ms else None,
                    "dashboard_p95_ms": round(sorted(latencies_ms)[min(len(latencies_ms) - 1, int(0.95 * len(latencies_ms)))], 2) if latencies_ms else None,
                }
        finally:
            engine.dispose()

    base = _run_batch(False)
    loaded = _run_batch(True)
    fps_delta_pct = (
        round(((loaded["aggregate_analysis_fps"] - base["aggregate_analysis_fps"]) / base["aggregate_analysis_fps"]) * 100.0, 2)
        if base["aggregate_analysis_fps"] > 0
        else 0.0
    )
    return {
        "baseline_4_sessions": base,
        "loaded_4_sessions_plus_3_dashboards": loaded,
        "analysis_fps_change_pct": fps_delta_pct,
    }


def _run_pdf_200_concurrent_responsiveness(tmp: Path) -> dict:
    """Measure 200-photo PDF export concurrently with 4 active analysis sessions & connected /ws/notifications."""
    import concurrent.futures
    import statistics

    from tools.make_synthetic_multicam import _blank_background, _load_face_patch, _paste_patch, _write_clip

    face_img = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "faces" / "person_a_front.jpg"
    patch = _load_face_patch(face_img, size=(150, 180)) if face_img.is_file() else None
    frames = []
    # Enough frames (80 frames @ 2 fps, played at 2.0x -> ~20s) so 200-photo PDF overlaps active analysis
    for i in range(80):
        bg = _blank_background(640, 480, "EXPORT-CONC", seed=700 + i)
        frames.append(_paste_patch(bg, patch, 200, 140) if (patch is not None and 2 <= i <= 76) else bg)
    clip_path = tmp / "export_load_clip.mp4"
    _write_clip(clip_path, frames, fps=2.0)
    clip_bytes = clip_path.read_bytes()

    def _measure_phase(run_pdf: bool) -> dict:
        phase_dir = tmp / f"export_conc_{int(run_pdf)}"
        phase_dir.mkdir(parents=True, exist_ok=True)
        db_path = phase_dir / "bench_export.db"
        settings = Settings(
            DATABASE_URL=f"sqlite:///{db_path.as_posix()}",
            JWT_SECRET="bench-export-secret-key-at-least-32-chars",
            SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
            BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
            STORAGE_ROOT=str(phase_dir / "storage"),
            BACKUP_DIR=str(phase_dir / "backups"),
            SEED_ADMIN_PASSWORD="admin123",
            SEED_OPERATOR_PASSWORD="operator123",
            FACE_ORT_INTRA_OP_THREADS=4,
            FACE_ORT_INTER_OP_THREADS=1,
            REPORT_MAX_PDF_PHOTOS=200,
        )
        engine = build_engine(settings.DATABASE_URL, settings=settings)
        Base.metadata.create_all(bind=engine)
        SL = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        t0 = datetime(2026, 6, 1, 0, 0, 0, tzinfo=timezone.utc)
        try:
            store = build_media_store(settings)
            store.ensure_dirs()
            with SL() as db:
                seed_initial_data(db, settings)
                admin = db.query(User).filter(User.username == "admin").first()
                fac = Facility(name=f"ExHub-{int(run_pdf)}", facility_type="station", created_at=t0)
                db.add(fac)
                db.flush()
                loc = Location(facility_id=fac.id, name="Hall", location_type="zone", is_active=True, created_at=t0)
                db.add(loc)
                db.flush()

                seed_cam = Camera(
                    camera_code=f"EXSEED-{int(run_pdf)}",
                    name="Seed Cam",
                    source_type="CCTV",
                    source_mode="RECORDED",
                    location_id=loc.id,
                    is_enabled=False,
                    status="configured",
                    created_at=t0,
                    updated_at=t0,
                )
                db.add(seed_cam)
                db.flush()
                db.add(ProcessingSession(id=f"exseed-{int(run_pdf)}", camera_id=seed_cam.id, source_type="CCTV", source_mode="RECORDED", status="completed", sample_fps=2.0, max_frame_side=640, started_by=admin.id, started_at=t0, ended_at=t0 + timedelta(minutes=5), frames_sampled=100, frames_analyzed=100))

                enc_bytes = encrypt_biometric_bytes(_make_jpeg_bytes(), settings)
                person_ids = []
                for idx in range(200):
                    enc_crop = store.put_bytes("detection_evidence", enc_bytes, ext="bin")
                    mo = MediaObject(
                        storage_key=enc_crop.storage_key,
                        media_type="detection_evidence",
                        mime_type="image/jpeg",
                        size_bytes=enc_crop.size_bytes,
                        checksum=enc_crop.checksum,
                        is_encrypted=True,
                        is_active=True,
                        created_at=t0,
                    )
                    db.add(mo)
                    db.flush()
                    p = Person(case_ref=f"EX-{int(run_pdf)}-{idx:04d}", display_name=f"ExPerson {idx}", case_type="other", status="active", created_by=admin.id, created_at=t0, updated_at=t0)
                    db.add(p)
                    db.flush()
                    person_ids.append(p.id)
                    db.add(
                        Detection(
                            person_id=p.id,
                            case_ref_snapshot=p.case_ref,
                            camera_id=seed_cam.id,
                            location_id=loc.id,
                            camera_code_snapshot=seed_cam.camera_code,
                            camera_name_snapshot=seed_cam.name,
                            facility_snapshot=fac.name,
                            location_path_snapshot=f"{fac.name} / {loc.name}",
                            processing_session_id=f"exseed-{int(run_pdf)}",
                            media_id=mo.id,
                            event_time=t0 + timedelta(seconds=idx),
                            first_seen_at=t0 + timedelta(seconds=idx),
                            last_seen_at=t0 + timedelta(seconds=idx),
                            timestamp_source="recording_start_plus_pts",
                            ingested_at=t0,
                            similarity_score=0.82,
                            threshold_used=0.55,
                            model_name="buffalo_l/w600k_r50",
                            model_version="buffalo_l@v1",
                            detector_version="det_10g@v1",
                            alignment_spec="arcface_112",
                            face_px=112.0,
                            det_score=0.91,
                            bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                            review_status="pending",
                            evidence_state="active",
                            created_at=t0,
                            updated_at=t0,
                        )
                    )
                db.commit()

            app = create_app(custom_settings=settings)
            with TestClient(app) as client:
                tok = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
                hdr = {"Authorization": f"Bearer {tok}"}
                assert client.post("/api/face-engine/warmup", headers=hdr).status_code == 200
                enroll_img = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "faces" / "person_a_front_enroll.jpg"
                if enroll_img.is_file():
                    r_reg = client.post(
                        "/api/persons/register",
                        headers=hdr,
                        files={"photo": ("person_a_front_enroll.jpg", enroll_img.read_bytes(), "image/jpeg")},
                        data={
                            "case_ref": f"EXLIVE-{int(run_pdf)}",
                            "display_name": "Export Live Target",
                            "case_type": "other",
                            "authorization_confirmed": "true",
                            "acknowledge_warnings": "true",
                        },
                    )
                    assert r_reg.status_code == 201, r_reg.text
                cam_ids = []
                for i in range(4):
                    code = f"EXACT-{int(run_pdf)}-{i+1}"
                    r_cam = client.post("/api/cameras", headers=hdr, json={"camera_code": code, "name": code, "source_type": "CCTV", "source_mode": "RECORDED", "facility_id": fac.id, "location_id": loc.id, "is_enabled": True, "protocol": "UPLOAD"})
                    assert r_cam.status_code == 201
                    c = r_cam.json()
                    client.post(f"/api/cameras/{c['id']}/source-upload", headers=hdr, files={"file": ("clip.mp4", clip_bytes, "video/mp4")})
                    cam_ids.append(c["id"])

                for cid in cam_ids:
                    r_st = client.post(
                        f"/api/cameras/{cid}/processing/start",
                        headers=hdr,
                        json={
                            "sample_fps": 2.0,
                            "max_frame_side": 640,
                            "playback_speed": 2.0,
                            "analysis_enabled": True,
                            "recording_started_at": "2026-12-01T10:00:00Z",
                        },
                    )
                    assert r_st.status_code == 200, r_st.text

                def _live_analyzed_total() -> int:
                    st_rows = client.get("/api/processing/status", headers=hdr).json().get("cameras") or []
                    rel = [s for s in st_rows if s["camera_id"] in cam_ids]
                    return sum(
                        int((((s.get("processing") or {}).get("analysis") or {}).get("counters") or {}).get("frames_analyzed", 0))
                        for s in rel
                    )

                # Wait briefly until ingestion + analysis are actively processing frames
                warm_until = time.monotonic() + 10.0
                while time.monotonic() < warm_until:
                    if _live_analyzed_total() >= 4:
                        break
                    time.sleep(0.1)
                start_anl = _live_analyzed_total()

                ticket = client.post("/api/ws-ticket", headers=hdr, json={"purpose": "notifications"}).json()["ticket"]
                ws_pings_ms: list[float] = []
                dash_ms: list[float] = []
                pdf_result: dict = {}
                concurrent_busy_status: list[int] = []

                t_start = time.perf_counter()
                with client.websocket_connect(f"/ws/notifications?ticket={ticket}") as ws:
                    ws.receive_json()

                    def _export_worker() -> None:
                        t_pdf0 = time.perf_counter()
                        r_pdf = client.post(
                            "/api/reports/export",
                            headers=hdr,
                            json={
                                "report_type": "person",
                                "filters": {"person_ids": person_ids},
                                "format": "pdf",
                                "tz": "UTC",
                                "include_photos": True,
                                "include_names": False,
                                "reason_category": "audit",
                            },
                        )
                        pdf_result["status"] = r_pdf.status_code
                        pdf_result["bytes"] = len(r_pdf.content)
                        pdf_result["seconds"] = round(time.perf_counter() - t_pdf0, 3)

                    def _second_export_probe() -> None:
                        time.sleep(0.15)
                        r2 = client.post(
                            "/api/reports/export",
                            headers=hdr,
                            json={
                                "report_type": "date",
                                "filters": {},
                                "format": "csv",
                                "tz": "UTC",
                                "reason_category": "audit",
                            },
                        )
                        concurrent_busy_status.append(r2.status_code)
                        if r2.status_code == 429:
                            pdf_result["second_error_code"] = r2.json().get("error", {}).get("code")

                    if run_pdf:
                        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                            f1 = pool.submit(_export_worker)
                            f2 = pool.submit(_second_export_probe)
                            while not f1.done():
                                tp0 = time.perf_counter()
                                ws.send_text('{"type":"ping"}')
                                pong = ws.receive_json()
                                if pong.get("type") == "pong":
                                    ws_pings_ms.append((time.perf_counter() - tp0) * 1000.0)
                                td0 = time.perf_counter()
                                rd = client.get("/api/dashboard/summary?tz=UTC", headers=hdr)
                                if rd.status_code == 200:
                                    dash_ms.append((time.perf_counter() - td0) * 1000.0)
                                time.sleep(0.08)
                            f1.result()
                            f2.result()
                    else:
                        measure_until = time.monotonic() + 5.0
                        while time.monotonic() < measure_until:
                            tp0 = time.perf_counter()
                            ws.send_text('{"type":"ping"}')
                            pong = ws.receive_json()
                            if pong.get("type") == "pong":
                                ws_pings_ms.append((time.perf_counter() - tp0) * 1000.0)
                            td0 = time.perf_counter()
                            rd = client.get("/api/dashboard/summary?tz=UTC", headers=hdr)
                            if rd.status_code == 200:
                                dash_ms.append((time.perf_counter() - td0) * 1000.0)
                            time.sleep(0.08)

                end_anl = _live_analyzed_total()
                measure_s = max(0.01, time.perf_counter() - t_start)
                for cid in cam_ids:
                    client.post(f"/api/cameras/{cid}/processing/stop", headers=hdr)
                delta_anl = max(0, end_anl - start_anl)

                return {
                    "window_seconds": round(measure_s, 3),
                    "frames_analyzed_during_window": delta_anl,
                    "aggregate_analysis_fps": round(delta_anl / measure_s, 2),
                    "ws_ping_count": len(ws_pings_ms),
                    "ws_ping_p50_ms": round(statistics.median(ws_pings_ms), 2) if ws_pings_ms else None,
                    "ws_ping_p95_ms": round(sorted(ws_pings_ms)[min(len(ws_pings_ms) - 1, int(0.95 * len(ws_pings_ms)))], 2) if ws_pings_ms else None,
                    "ws_ping_max_ms": round(max(ws_pings_ms), 2) if ws_pings_ms else None,
                    "dashboard_calls": len(dash_ms),
                    "dashboard_p95_ms": round(sorted(dash_ms)[min(len(dash_ms) - 1, int(0.95 * len(dash_ms)))], 2) if dash_ms else None,
                    "pdf_export": pdf_result if run_pdf else None,
                    "concurrent_export_statuses": concurrent_busy_status if run_pdf else None,
                }
        finally:
            engine.dispose()

    base = _measure_phase(False)
    during = _measure_phase(True)
    fps_delta_pct = (
        round(((during["aggregate_analysis_fps"] - base["aggregate_analysis_fps"]) / base["aggregate_analysis_fps"]) * 100.0, 2)
        if base["aggregate_analysis_fps"] > 0
        else 0.0
    )
    return {
        "baseline_4_sessions_plus_ws": base,
        "during_200_photo_pdf_export": during,
        "analysis_fps_change_pct": fps_delta_pct,
    }


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="pvx_p9_bench_") as tmp_dir:
        tmp = Path(tmp_dir)
        (tmp / "part1").mkdir(parents=True, exist_ok=True)
        (tmp / "part2").mkdir(parents=True, exist_ok=True)
        (tmp / "part3").mkdir(parents=True, exist_ok=True)
        analytics_res = _run_100k_analytics_and_exports(tmp / "part1")
        load_res = _run_4_sessions_plus_3_dashboards(tmp / "part2")
        export_conc_res = _run_pdf_200_concurrent_responsiveness(tmp / "part3")
        print(
            json.dumps(
                {
                    "analytics_and_exports": analytics_res,
                    "load_4_sessions_3_dashboards": load_res,
                    "pdf_200_concurrent_responsiveness": export_conc_res,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
