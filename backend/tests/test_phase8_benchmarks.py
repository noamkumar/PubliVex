from __future__ import annotations

from pathlib import Path
import sqlite3
import subprocess
import sys

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine
from app.models.user import User
from tools.phase8_benchmarks import _seed_synthetic_dataset, run_contention_benchmark


def test_phase8_explain_query_plans_and_short_multiwriter_contention(tmp_path: Path) -> None:
    db_path = tmp_path / "bench_smoke.db"
    storage_dir = tmp_path / "storage"
    backup_dir = tmp_path / "backups"
    db_url = f"sqlite:///{db_path.as_posix()}"

    settings = Settings(
        DATABASE_URL=db_url,
        STORAGE_ROOT=str(storage_dir),
        BACKUP_DIR=str(backup_dir),
        SQLITE_BUSY_TIMEOUT_MS=500,
        SQLITE_SYNCHRONOUS="NORMAL",
    )

    engine = build_engine(db_url, settings=settings)
    try:
        Base.metadata.create_all(engine)
        SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        seed_info = _seed_synthetic_dataset(SessionLocal, num_detections=2000, num_persons=20, num_cameras=4)
    finally:
        engine.dispose()

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("ANALYZE")
        conn.commit()
        plan_newest = [
            str(r[-1])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM detections "
                "ORDER BY coalesce(event_time, ingested_at) DESC, id DESC LIMIT 20 OFFSET 0"
            ).fetchall()
        ]
        plan_timeline = [
            str(r[-1])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT id, event_time FROM detections "
                "WHERE person_id = ? ORDER BY event_time ASC, id ASC",
                (seed_info["sample_person_id"],),
            ).fetchall()
        ]
        plan_cam_filter = [
            str(r[-1])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM detections "
                "WHERE camera_id = ? AND review_status = ? AND similarity_score >= ?",
                (seed_info["sample_camera_id"], "pending", 0.65),
            ).fetchall()
        ]
    finally:
        conn.close()

    assert any("ix_detections_sort_time_id" in line for line in plan_newest), plan_newest
    assert not any("TEMP B-TREE" in line for line in plan_newest), plan_newest
    assert any(
        "ix_detections_person_time_id" in line or "ix_detections_person_event_time" in line
        for line in plan_timeline
    ), plan_timeline
    assert not any("TEMP B-TREE" in line for line in plan_timeline), plan_timeline
    assert any("ix_detections_cam_status_score" in line for line in plan_cam_filter), plan_cam_filter

    contention = run_contention_benchmark(
        db_path,
        settings,
        seed_info,
        duration_seconds=2.5,
        num_writers=4,
    )
    assert contention["uncaught_errors"] == 0
    assert contention["total_writes"] > 100
    assert contention["total_reads"] >= 1
    assert contention["post_run_integrity_check"] == "ok"


def test_phase8_benchmark_cli_smoke(tmp_path: Path) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    res = subprocess.run(
        [
            sys.executable,
            "tools/phase8_benchmarks.py",
            "--rows",
            "500",
            "--iterations",
            "3",
            "--contention-seconds",
            "1.0",
        ],
        cwd=str(backend_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert '"post_run_integrity_check": "ok"' in res.stdout
