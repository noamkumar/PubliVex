from __future__ import annotations

from pathlib import Path
import sqlite3

from alembic import command
from alembic.config import Config


def test_alembic_upgrade_head_and_downgrade_base(tmp_path: Path, monkeypatch):
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "alembic_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")

    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "database" / "alembic"))

    command.upgrade(cfg, "head")

    conn = sqlite3.connect(db_path)
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        expected = {
            "users",
            "facilities",
            "locations",
            "cameras",
            "video_sources",
            "protected_configs",
            "media_objects",
            "persons",
            "face_embeddings",
            "processing_sessions",
            "audit_logs",
            "alembic_version",
        }
        assert expected.issubset(tables)
        vs_cols = {row[1] for row in conn.execute("PRAGMA table_info(video_sources)").fetchall()}
        assert {"sample_fps", "max_frame_side"}.issubset(vs_cols)
    finally:
        conn.close()

    command.downgrade(cfg, "base")

    conn = sqlite3.connect(db_path)
    try:
        tables_after = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "cameras" not in tables_after
        assert "persons" not in tables_after
        assert "face_embeddings" not in tables_after
        assert "processing_sessions" not in tables_after
        assert "users" not in tables_after
    finally:
        conn.close()
