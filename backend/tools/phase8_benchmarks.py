from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
from typing import Any

# Allow running directly as `python tools/phase8_benchmarks.py` from backend/
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from sqlalchemy import func, insert, select, text
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.config import Settings
from app.database.base import Base, to_utc_iso, utc_now
from app.database.session import (
    build_engine,
    get_sqlite_stats,
    reset_sqlite_stats,
    run_with_sqlite_retry,
)
from app.models.biometric import Person
from app.models.camera import Camera
from app.models.detection import Detection
from app.models.facility import Facility, Location
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.detection_service import get_review_stats_sync, list_detections_sync
from app.services.retention_service import _find_retention_targets, default_retention_policy
from app.services.timeline_service import get_person_timeline_sync


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 3)


def _explain_sql(db_path: Path, sql: str, params: tuple[Any, ...] = ()) -> list[str]:
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
        return [str(r[-1]) for r in rows]
    finally:
        conn.close()


def _seed_synthetic_dataset(
    session_factory: sessionmaker,
    *,
    num_detections: int = 100_000,
    num_persons: int = 100,
    num_cameras: int = 10,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    rng = random.Random(42)

    with session_factory() as db:
        admin = User(
            username="bench_admin",
            password_hash="not_used_in_bench",
            role="admin",
            is_active=True,
        )
        db.add(admin)
        db.flush()

        fac = Facility(name="Bench Facility", facility_type="railway_station", created_at=now)
        db.add(fac)
        db.flush()

        loc = Location(facility_id=fac.id, name="Main Hall", location_type="zone", parent_id=None, created_at=now)
        db.add(loc)
        db.flush()

        camera_ids: list[int] = []
        session_ids: list[str] = []
        for idx in range(num_cameras):
            cam = Camera(
                camera_code=f"BENCH-CAM-{idx:02d}",
                name=f"Bench Camera {idx}",
                location_id=loc.id,
                source_type="CCTV",
                source_mode="LIVE",
                is_enabled=True,
                status="online",
                created_at=now,
                updated_at=now,
            )
            db.add(cam)
            db.flush()
            camera_ids.append(cam.id)

            ps_id = f"bench-sess-{idx:02d}"
            db.add(
                ProcessingSession(
                    id=ps_id,
                    camera_id=cam.id,
                    source_type="CCTV",
                    source_mode="LIVE",
                    status="stopped",
                    sample_fps=2.0,
                    max_frame_side=960,
                    analysis_enabled=True,
                    started_by=admin.id,
                    started_at=now - timedelta(days=30),
                    ended_at=now - timedelta(days=29),
                    frames_sampled=1000,
                    frames_analyzed=1000,
                    candidates_created=100,
                )
            )
            session_ids.append(ps_id)

        person_ids: list[int] = []
        for idx in range(num_persons):
            p = Person(
                case_ref=f"BENCH-CASE-{idx:04d}",
                display_name=f"Synthetic Subject {idx:04d}",
                case_type="missing_child",
                status="active",
                created_by=admin.id,
                created_at=now - timedelta(days=35),
                updated_at=now - timedelta(days=35),
            )
            db.add(p)
            db.flush()
            person_ids.append(p.id)

        db.commit()

    statuses = ("pending", "verified", "rejected")
    bbox = {"x": 10, "y": 10, "w": 80, "h": 80}
    batch_size = 5000
    batch: list[dict[str, Any]] = []

    with session_factory() as db:
        for i in range(num_detections):
            ev_dt = now - timedelta(seconds=(num_detections - i) * 20)
            c_idx = i % num_cameras
            p_idx = i % num_persons
            r_status = statuses[i % 3]
            sim = round(0.55 + rng.random() * 0.40, 4)
            ev_iso = to_utc_iso(ev_dt)
            batch.append(
                {
                    "person_id": person_ids[p_idx],
                    "case_ref_snapshot": f"BENCH-CASE-{p_idx:04d}",
                    "camera_id": camera_ids[c_idx],
                    "location_id": loc.id,
                    "camera_code_snapshot": f"BENCH-CAM-{c_idx:02d}",
                    "camera_name_snapshot": f"Bench Camera {c_idx}",
                    "facility_snapshot": "Bench Facility",
                    "location_path_snapshot": "Bench Facility",
                    "processing_session_id": session_ids[c_idx],
                    "media_id": None,
                    "evidence_state": "purged" if i % 4 == 0 else "active",
                    "event_time": ev_dt,
                    "first_seen_at": ev_dt,
                    "last_seen_at": ev_dt,
                    "video_pts_ms_first": float((i % 1000) * 500),
                    "video_pts_ms_last": float((i % 1000) * 500),
                    "timestamp_source": "server_receive",
                    "ingested_at": ev_dt,
                    "similarity_score": sim,
                    "threshold_used": 0.55,
                    "second_best_score": round(sim - 0.12, 4),
                    "ambiguous": (i % 17 == 0),
                    "uncertain": (i % 13 == 0),
                    "model_name": "buffalo_l/w600k_r50",
                    "model_version": "bench-v1",
                    "detector_version": "scrfd_10g",
                    "alignment_spec": "arcface_112",
                    "face_px": 96.0,
                    "det_score": 0.85,
                    "bbox_json": bbox,
                    "sighting_count": 1 + (i % 4),
                    "evidence_replacements": 0,
                    "track_conflict": False,
                    "review_status": r_status,
                    "reviewed_by": admin.id if r_status != "pending" else None,
                    "reviewed_at": ev_dt if r_status != "pending" else None,
                    "review_reason": "Bench reviewed" if r_status != "pending" else None,
                    "created_at": ev_dt,
                    "updated_at": ev_dt,
                }
            )
            if len(batch) >= batch_size:
                db.execute(insert(Detection), batch)
                batch.clear()
        if batch:
            db.execute(insert(Detection), batch)
            batch.clear()
        db.commit()

    elapsed = round(time.perf_counter() - t0, 3)
    return {
        "rows_seeded": num_detections,
        "seed_seconds": elapsed,
        "admin_id": admin.id,
        "sample_camera_id": camera_ids[0],
        "sample_person_id": person_ids[0],
        "sample_session_id": session_ids[0],
        "location_id": loc.id,
    }


def _time_query(fn, iterations: int = 25) -> dict[str, Any]:
    # Warm up 2 calls
    fn()
    fn()
    latencies_ms: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        fn()
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
    return {
        "iterations": iterations,
        "min_ms": round(min(latencies_ms), 3),
        "p50_ms": _percentile(latencies_ms, 50),
        "p95_ms": _percentile(latencies_ms, 95),
        "max_ms": round(max(latencies_ms), 3),
    }


def run_contention_benchmark(
    db_path: Path,
    settings: Settings,
    seed_info: dict[str, Any],
    *,
    duration_seconds: float = 30.0,
    num_writers: int = 4,
) -> dict[str, Any]:
    reset_sqlite_stats()
    stop_event = threading.Event()
    writer_results: list[dict[str, Any]] = []
    reader_latencies_ms: list[float] = []
    reader_reads = 0
    reader_errors: list[str] = []

    engine = build_engine(f"sqlite:///{db_path}", settings=settings)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def _writer_loop(worker_idx: int) -> None:
        writes_ok = 0
        uncaught_errors: list[str] = []
        lat_ms: list[float] = []
        now_base = utc_now()
        bbox = {"x": 12, "y": 12, "w": 84, "h": 84}

        with SessionLocal() as db:
            seq = 0
            while not stop_event.is_set():
                seq += 1
                ev_dt = now_base + timedelta(milliseconds=seq)

                def _insert_one(session) -> int:
                    row = Detection(
                        person_id=seed_info["sample_person_id"],
                        case_ref_snapshot="BENCH-CASE-0000",
                        camera_id=seed_info["sample_camera_id"],
                        location_id=seed_info["location_id"],
                        camera_code_snapshot="BENCH-CAM-00",
                        camera_name_snapshot="Bench Camera 0",
                        facility_snapshot="Bench Facility",
                        location_path_snapshot="Bench Facility",
                        processing_session_id=seed_info["sample_session_id"],
                        media_id=None,
                        evidence_state="active",
                        event_time=ev_dt,
                        first_seen_at=ev_dt,
                        last_seen_at=ev_dt,
                        timestamp_source="server_receive",
                        ingested_at=ev_dt,
                        similarity_score=0.79,
                        threshold_used=0.55,
                        model_name="buffalo_l/w600k_r50",
                        model_version="bench-v1",
                        detector_version="scrfd_10g",
                        alignment_spec="arcface_112",
                        face_px=92.0,
                        det_score=0.88,
                        bbox_json=bbox,
                        sighting_count=1,
                        evidence_replacements=0,
                        review_status="pending",
                        created_at=ev_dt,
                        updated_at=ev_dt,
                    )
                    session.add(row)
                    session.flush()
                    return row.id

                t0 = time.perf_counter()
                try:
                    run_with_sqlite_retry(db, _insert_one, immediate=True)
                    writes_ok += 1
                    lat_ms.append((time.perf_counter() - t0) * 1000.0)
                except Exception as exc:
                    uncaught_errors.append(f"{type(exc).__name__}: {exc}")

        writer_results.append(
            {
                "worker": worker_idx,
                "writes_ok": writes_ok,
                "uncaught_errors": uncaught_errors,
                "p50_ms": _percentile(lat_ms, 50),
                "p95_ms": _percentile(lat_ms, 95),
                "max_ms": round(max(lat_ms), 3) if lat_ms else 0.0,
            }
        )

    def _reader_loop() -> None:
        nonlocal reader_reads
        while not stop_event.is_set():
            t0 = time.perf_counter()
            try:
                with SessionLocal() as db:
                    list_detections_sync(db, page=1, page_size=20)
                reader_reads += 1
                reader_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            except Exception as exc:
                reader_errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=_writer_loop, args=(i,), daemon=True) for i in range(num_writers)]
    reader_t = threading.Thread(target=_reader_loop, daemon=True)

    t_start = time.perf_counter()
    for t in threads:
        t.start()
    reader_t.start()

    time.sleep(duration_seconds)
    stop_event.set()
    for t in threads:
        t.join(timeout=15)
    reader_t.join(timeout=15)
    elapsed = round(time.perf_counter() - t_start, 3)

    sqlite_stats = get_sqlite_stats()
    integrity_msg = "unknown"
    conn = sqlite3.connect(str(db_path))
    try:
        integrity_msg = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        conn.close()

    engine.dispose()

    total_writes = sum(w["writes_ok"] for w in writer_results)
    total_uncaught = sum(len(w["uncaught_errors"]) for w in writer_results) + len(reader_errors)
    return {
        "duration_seconds": elapsed,
        "num_writers": num_writers,
        "total_writes": total_writes,
        "writes_per_second": round(total_writes / max(0.001, elapsed), 2),
        "total_reads": reader_reads,
        "reads_per_second": round(reader_reads / max(0.001, elapsed), 2),
        "reader_p50_ms": _percentile(reader_latencies_ms, 50),
        "reader_p95_ms": _percentile(reader_latencies_ms, 95),
        "busy_errors_total": sqlite_stats["busy_errors_total"],
        "write_retries_total": sqlite_stats["write_retries_total"],
        "max_write_stall_ms": round(max((float(w["max_ms"]) for w in writer_results), default=0.0), 3),
        "uncaught_errors": total_uncaught,
        "post_run_integrity_check": integrity_msg,
        "writers": sorted(writer_results, key=lambda item: item["worker"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="PubliVex Phase 8 SQLite 100k & 4-writer contention benchmarks")
    parser.add_argument("--rows", type=int, default=100_000, help="Synthetic detection rows to seed (default 100000)")
    parser.add_argument("--iterations", type=int, default=25, help="Timing iterations per query (default 25)")
    parser.add_argument(
        "--contention-seconds",
        type=float,
        default=30.0,
        help="Duration in seconds for 4-writer + 1-reader contention benchmark (default 30)",
    )
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="publivex_bench_") as tmp_str:
        tmp_dir = Path(tmp_str)
        db_path = tmp_dir / "bench.db"
        storage_dir = tmp_dir / "storage"
        backup_dir = tmp_dir / "backups"
        db_url = f"sqlite:///{db_path.as_posix()}"

        defaults = Settings()
        settings = Settings(
            DATABASE_URL=db_url,
            STORAGE_ROOT=str(storage_dir),
            BACKUP_DIR=str(backup_dir),
            SQLITE_BUSY_TIMEOUT_MS=defaults.SQLITE_BUSY_TIMEOUT_MS,
            SQLITE_SYNCHRONOUS=defaults.SQLITE_SYNCHRONOUS,
            SQLITE_WAL_AUTOCHECKPOINT=defaults.SQLITE_WAL_AUTOCHECKPOINT,
        )

        engine = build_engine(db_url, settings=settings)
        try:
            Base.metadata.create_all(engine)
            SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

            seed_info = _seed_synthetic_dataset(SessionLocal, num_detections=args.rows)

            # Run ANALYZE before benchmarking query plans (same as db-maintenance / upgrade)
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute("ANALYZE")
                conn.commit()
            finally:
                conn.close()

            db_size_bytes = db_path.stat().st_size if db_path.is_file() else 0

            with SessionLocal() as db:
                admin = db.get(User, seed_info["admin_id"])
                policy = default_retention_policy(settings)

                queries = {
                    "paginated_newest_page_1": _time_query(
                        lambda: list_detections_sync(db, page=1, page_size=20),
                        iterations=args.iterations,
                    ),
                    "paginated_newest_page_50": _time_query(
                        lambda: list_detections_sync(db, page=50, page_size=20),
                        iterations=args.iterations,
                    ),
                    "filtered_cam_status_min_score": _time_query(
                        lambda: list_detections_sync(
                            db,
                            camera_id=seed_info["sample_camera_id"],
                            review_status="pending",
                            min_score=0.65,
                            page=1,
                            page_size=20,
                        ),
                        iterations=args.iterations,
                    ),
                    "lookup_det_ref_exact": _time_query(
                        lambda: list_detections_sync(db, q=f"DET-{args.rows // 2:06d}"),
                        iterations=args.iterations,
                    ),
                    "person_timeline_sync": _time_query(
                        lambda: get_person_timeline_sync(
                            db,
                            person_id=seed_info["sample_person_id"],
                            actor=admin,
                            settings=settings,
                            status_filter="all",
                        ),
                        iterations=args.iterations,
                    ),
                    "review_stats_100k_sync": _time_query(
                        lambda: get_review_stats_sync(db),
                        iterations=max(5, args.iterations // 2),
                    ),
                    "retention_candidate_scan": _time_query(
                        lambda: _find_retention_targets(db, policy, now=utc_now()),
                        iterations=max(5, args.iterations // 2),
                    ),
                }

            explain_plans = {
                "person_timeline_index": _explain_sql(
                    db_path,
                    "SELECT id, event_time FROM detections WHERE person_id = ? ORDER BY event_time ASC, id ASC",
                    (seed_info["sample_person_id"],),
                ),
                "det_ref_pk_lookup": _explain_sql(
                    db_path,
                    "SELECT id FROM detections WHERE id = ?",
                    (max(1, args.rows // 2),),
                ),
                "newest_paginated_coalesce": _explain_sql(
                    db_path,
                    "SELECT id FROM detections ORDER BY coalesce(event_time, ingested_at) DESC, id DESC LIMIT 20 OFFSET 0",
                ),
                "filtered_review_created": _explain_sql(
                    db_path,
                    "SELECT id FROM detections WHERE review_status = ? AND created_at <= ?",
                    ("pending", "2026-11-20T00:00:00.000000Z"),
                ),
            }
        finally:
            engine.dispose()

        contention = run_contention_benchmark(
            db_path,
            settings,
            seed_info,
            duration_seconds=args.contention_seconds,
            num_writers=4,
        )

        report = {
            "seed": seed_info,
            "db_size_mb": round(db_size_bytes / (1024 * 1024), 2),
            "queries": queries,
            "explain_plans": explain_plans,
            "contention": contention,
        }
        print(json.dumps(report, indent=2))
        if contention["uncaught_errors"] > 0 or contention["post_run_integrity_check"] != "ok":
            return 1
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
