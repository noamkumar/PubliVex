from __future__ import annotations

from pathlib import Path
import subprocess
import sys

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]
for p in (str(BACKEND_ROOT), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine, get_db
from app.main import create_app
from app.services.seed_service import seed_initial_data
from camera_engine.common import find_executable
from sqlalchemy.orm import sessionmaker


@pytest.fixture(autouse=True)
def _reset_settings_cache_around_test():
    from app.config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture()
def test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_publivex.db"
    storage_dir = tmp_path / "storage" / "videos"
    storage_dir.mkdir(parents=True, exist_ok=True)
    fernet_key = Fernet.generate_key().decode("utf-8")
    bio_key = Fernet.generate_key().decode("utf-8")

    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        JWT_EXPIRE_MINUTES=60,
        SECRETS_ENCRYPTION_KEY=fernet_key,
        BIOMETRIC_ENCRYPTION_KEY=bio_key,
        MAX_CONCURRENT_PROCESSING=8,
        MAX_LIVE_PANEL_SESSIONS=4,
        MAX_BATCH_VIDEO_SESSIONS=4,
        MAX_UPLOAD_MB=500,
        PROBE_TIMEOUT_SECONDS=4,
        CORS_ORIGINS="http://localhost:5173",
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=True,
        STORAGE_DIR=str(storage_dir),
    )
    return {
        "db_file": db_file,
        "storage_dir": storage_dir,
        "settings": settings,
    }


def clear_test_must_change_password(db) -> None:
    """Clear forced first-login password change for non-auth Phase 1-9 test helpers."""
    from sqlalchemy import update
    from app.models.user import User

    db.execute(update(User).values(must_change_password=False))
    db.commit()


def make_client_for_settings(settings: Settings):
    engine = build_engine(settings.DATABASE_URL)
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    with SessionLocal() as seed_db:
        seed_initial_data(seed_db, settings)
        clear_test_must_change_password(seed_db)

    app = create_app(custom_settings=settings)

    def override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    return app, engine, SessionLocal


@pytest.fixture()
def app_ctx(test_env):
    settings: Settings = test_env["settings"]
    app, engine, SessionLocal = make_client_for_settings(settings)
    with TestClient(app) as client:
        yield {
            "client": client,
            "app": app,
            "engine": engine,
            "SessionLocal": SessionLocal,
            "settings": settings,
            "db_file": test_env["db_file"],
            "storage_dir": test_env["storage_dir"],
        }
    engine.dispose()


def auth_header(client: TestClient, username: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def sample_mp4_bytes(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    ffmpeg_bin = find_executable("ffmpeg")
    if not ffmpeg_bin:
        pytest.skip("ffmpeg binary not found; skipping real video fixture tests")
    out_path = tmp_path_factory.mktemp("media") / "tiny_sample.mp4"
    cmd = [
        ffmpeg_bin,
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=1:size=160x120:rate=10",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(out_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
    if proc.returncode != 0 or not out_path.is_file():
        pytest.skip(f"ffmpeg failed to generate sample MP4: {proc.stderr}")
    return out_path.read_bytes()
