from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]

PLACEHOLDER_SECRETS = {"", "change-me", "changeme", "replace-me", "secret", "your-secret-here"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(BACKEND_DIR / ".env"), str(REPO_ROOT / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    DATABASE_URL: str = "sqlite:///./publivex.db"
    JWT_SECRET: str = "change-me"
    JWT_EXPIRE_MINUTES: int = 480
    SECRETS_ENCRYPTION_KEY: str = ""
    MAX_ACTIVE_SOURCES: int = 4
    MAX_UPLOAD_MB: int = 500
    PROBE_TIMEOUT_SECONDS: int = 10
    CORS_ORIGINS: str = "https://localhost:5173,http://localhost:5173,https://127.0.0.1:5173,http://127.0.0.1:5173"
    SEED_ADMIN_PASSWORD: str = "admin123"
    SEED_OPERATOR_PASSWORD: str = "operator123"
    SEED_EXAMPLE_FACILITIES: bool = True
    STORAGE_DIR: str = ""

    # Phase 3: Mobile live WebRTC streaming
    MOBILE_VIDEO_MAX_WIDTH: int = 640
    MOBILE_VIDEO_MAX_HEIGHT: int = 480
    MOBILE_VIDEO_MAX_FPS: int = 15
    ICE_STUN_URLS: str = ""
    FRAME_STALL_SECONDS: float = 5.0
    CONNECT_TIMEOUT_SECONDS: float = 20.0
    RECONNECT_GRACE_SECONDS: float = 30.0
    MAX_VIEWER_CONNECTIONS: int = 8
    MAX_SDP_BYTES: int = 65536
    WS_TICKET_TTL_SECONDS: int = 30
    SIGNALING_RATE_LIMIT_PER_MIN: int = 10
    SESSION_GUARD_INTERVAL_SECONDS: float = 10.0

    # Phase 4: Face registration and CNN feature extraction
    BIOMETRIC_ENCRYPTION_KEY: str = ""
    BIOMETRIC_STORAGE_DIR: str = ""
    FACE_MODEL_NAME: str = "buffalo_l"
    FACE_MODEL_DIR: str = "./models"
    FACE_DEVICE: str = "auto"
    FACE_DET_SIZE: int = 640
    FACE_MIN_DET_SCORE: float = 0.70
    FACE_MIN_FACE_PX: int = 80
    FACE_MULTI_FACE_RATIO: float = 0.25
    FACE_BLUR_WARN_LAPLACIAN: float = 40.0
    FACE_BRIGHTNESS_MIN: float = 50.0
    FACE_BRIGHTNESS_MAX: float = 205.0
    FACE_MAX_YAW_RATIO: float = 0.35
    FACE_MAX_UPLOAD_MB: int = 5
    FACE_MAX_PIXELS: int = 25_000_000
    FACE_STORE_MAX_SIDE: int = 2048
    FACE_JOB_TIMEOUT_SECONDS: float = 30.0
    FACE_MAX_PENDING_JOBS: int = 4
    FACE_PRELOAD: bool = False
    ENROLL_RATE_LIMIT_PER_MIN: int = 20
    DUPLICATE_PROFILE_SIMILARITY: float = 0.60

    # Phase 5: Video ingestion & normalization
    DEFAULT_SAMPLE_FPS: float = 2.0
    MAX_FRAME_SIDE: int = 960
    FRAME_JPEG_QUALITY: int = 80
    MAX_CONCURRENT_PROCESSING: int = 4
    LIVE_RECONNECT_MAX_SECONDS: float = 30.0
    RTSP_OPEN_TIMEOUT_MS: int = 5000
    RTSP_READ_TIMEOUT_MS: int = 5000
    RTSP_TRANSPORT: str = "tcp"
    RECORDED_CREDITS: int = 8
    CHILD_STOP_TIMEOUT_SECONDS: float = 5.0

    @property
    def storage_videos_dir(self) -> Path:
        if self.STORAGE_DIR:
            return Path(self.STORAGE_DIR)
        return REPO_ROOT / "storage" / "videos"

    @property
    def storage_reference_faces_dir(self) -> Path:
        if self.BIOMETRIC_STORAGE_DIR:
            return Path(self.BIOMETRIC_STORAGE_DIR)
        if self.STORAGE_DIR:
            p = Path(self.STORAGE_DIR)
            return (p.parent if p.name == "videos" else p) / "reference_faces"
        return REPO_ROOT / "storage" / "reference_faces"

    @property
    def face_model_dir_path(self) -> Path:
        raw = Path(self.FACE_MODEL_DIR or "./models")
        if not raw.is_absolute():
            return (BACKEND_DIR / raw).resolve()
        return raw

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def ice_stun_urls_list(self) -> list[str]:
        return [url.strip() for url in self.ICE_STUN_URLS.split(",") if url.strip()]


def validate_security_settings(settings: Settings) -> None:
    jwt_secret = (settings.JWT_SECRET or "").strip()
    if jwt_secret.lower() in PLACEHOLDER_SECRETS or len(jwt_secret) < 16:
        raise RuntimeError(
            "Invalid JWT_SECRET: configure a strong random JWT_SECRET (>= 16 chars) in backend/.env before starting."
        )

    enc_key = (settings.SECRETS_ENCRYPTION_KEY or "").strip()
    if enc_key.lower() in PLACEHOLDER_SECRETS:
        raise RuntimeError(
            "Missing SECRETS_ENCRYPTION_KEY: generate a Fernet key and set SECRETS_ENCRYPTION_KEY in backend/.env."
        )
    try:
        Fernet(enc_key.encode("utf-8"))
    except Exception as exc:
        raise RuntimeError(
            "Invalid SECRETS_ENCRYPTION_KEY: must be a valid URL-safe base64 32-byte Fernet key."
        ) from exc

    bio_key = (settings.BIOMETRIC_ENCRYPTION_KEY or "").strip()
    if bio_key.lower() in PLACEHOLDER_SECRETS:
        raise RuntimeError(
            "Missing BIOMETRIC_ENCRYPTION_KEY: generate a dedicated Fernet key and set BIOMETRIC_ENCRYPTION_KEY in backend/.env."
        )
    try:
        Fernet(bio_key.encode("utf-8"))
    except Exception as exc:
        raise RuntimeError(
            "Invalid BIOMETRIC_ENCRYPTION_KEY: must be a valid URL-safe base64 32-byte Fernet key."
        ) from exc
    if bio_key == enc_key:
        raise RuntimeError(
            "BIOMETRIC_ENCRYPTION_KEY must be distinct from SECRETS_ENCRYPTION_KEY."
        )

    if not (settings.FACE_MODEL_NAME or "").strip():
        raise RuntimeError("FACE_MODEL_NAME cannot be empty.")
    if (settings.FACE_DEVICE or "").lower() not in {"auto", "cpu", "cuda"}:
        raise RuntimeError("FACE_DEVICE must be one of: auto, cpu, cuda.")
    if settings.FACE_DET_SIZE < 128 or settings.FACE_DET_SIZE > 2048 or settings.FACE_DET_SIZE % 32 != 0:
        raise RuntimeError("FACE_DET_SIZE must be a multiple of 32 between 128 and 2048.")
    if not (0.1 <= settings.FACE_MIN_DET_SCORE <= 0.99):
        raise RuntimeError("FACE_MIN_DET_SCORE must be between 0.1 and 0.99.")
    if not (20 <= settings.FACE_MIN_FACE_PX <= 1024):
        raise RuntimeError("FACE_MIN_FACE_PX must be between 20 and 1024.")
    if not (0.05 <= settings.FACE_MULTI_FACE_RATIO <= 1.0):
        raise RuntimeError("FACE_MULTI_FACE_RATIO must be between 0.05 and 1.0.")
    if settings.FACE_BLUR_WARN_LAPLACIAN < 0:
        raise RuntimeError("FACE_BLUR_WARN_LAPLACIAN cannot be negative.")
    if not (0 <= settings.FACE_BRIGHTNESS_MIN < settings.FACE_BRIGHTNESS_MAX <= 255):
        raise RuntimeError("FACE_BRIGHTNESS_MIN must be less than FACE_BRIGHTNESS_MAX within [0, 255].")
    if not (0.05 <= settings.FACE_MAX_YAW_RATIO <= 2.0):
        raise RuntimeError("FACE_MAX_YAW_RATIO must be between 0.05 and 2.0.")
    if not (1 <= settings.FACE_MAX_UPLOAD_MB <= 50):
        raise RuntimeError("FACE_MAX_UPLOAD_MB must be between 1 and 50.")
    if not (10_000 <= settings.FACE_MAX_PIXELS <= 100_000_000):
        raise RuntimeError("FACE_MAX_PIXELS must be between 10,000 and 100,000,000.")
    if not (256 <= settings.FACE_STORE_MAX_SIDE <= 8192):
        raise RuntimeError("FACE_STORE_MAX_SIDE must be between 256 and 8192.")
    if not (1.0 <= settings.FACE_JOB_TIMEOUT_SECONDS <= 300.0):
        raise RuntimeError("FACE_JOB_TIMEOUT_SECONDS must be between 1 and 300.")
    if not (1 <= settings.FACE_MAX_PENDING_JOBS <= 32):
        raise RuntimeError("FACE_MAX_PENDING_JOBS must be between 1 and 32.")
    if settings.ENROLL_RATE_LIMIT_PER_MIN < 1:
        raise RuntimeError("ENROLL_RATE_LIMIT_PER_MIN must be at least 1.")
    if not (0.1 <= settings.DUPLICATE_PROFILE_SIMILARITY <= 0.99):
        raise RuntimeError("DUPLICATE_PROFILE_SIMILARITY must be between 0.1 and 0.99.")

    if not (160 <= settings.MOBILE_VIDEO_MAX_WIDTH <= 1920):
        raise RuntimeError("MOBILE_VIDEO_MAX_WIDTH must be between 160 and 1920.")
    if not (120 <= settings.MOBILE_VIDEO_MAX_HEIGHT <= 1080):
        raise RuntimeError("MOBILE_VIDEO_MAX_HEIGHT must be between 120 and 1080.")
    if not (1 <= settings.MOBILE_VIDEO_MAX_FPS <= 60):
        raise RuntimeError("MOBILE_VIDEO_MAX_FPS must be between 1 and 60.")
    if settings.FRAME_STALL_SECONDS <= 0:
        raise RuntimeError("FRAME_STALL_SECONDS must be positive.")
    if settings.CONNECT_TIMEOUT_SECONDS <= 0:
        raise RuntimeError("CONNECT_TIMEOUT_SECONDS must be positive.")
    if settings.RECONNECT_GRACE_SECONDS < 0:
        raise RuntimeError("RECONNECT_GRACE_SECONDS cannot be negative.")
    if not (1 <= settings.MAX_VIEWER_CONNECTIONS <= 64):
        raise RuntimeError("MAX_VIEWER_CONNECTIONS must be between 1 and 64.")
    if not (1024 <= settings.MAX_SDP_BYTES <= 1048576):
        raise RuntimeError("MAX_SDP_BYTES must be between 1024 and 1048576.")
    if not (5 <= settings.WS_TICKET_TTL_SECONDS <= 300):
        raise RuntimeError("WS_TICKET_TTL_SECONDS must be between 5 and 300.")
    if settings.SIGNALING_RATE_LIMIT_PER_MIN < 1:
        raise RuntimeError("SIGNALING_RATE_LIMIT_PER_MIN must be at least 1.")
    if settings.SESSION_GUARD_INTERVAL_SECONDS <= 0:
        raise RuntimeError("SESSION_GUARD_INTERVAL_SECONDS must be positive.")

    if not (0.2 <= settings.DEFAULT_SAMPLE_FPS <= 15.0):
        raise RuntimeError("DEFAULT_SAMPLE_FPS must be between 0.2 and 15.0.")
    if not (240 <= settings.MAX_FRAME_SIDE <= 1920):
        raise RuntimeError("MAX_FRAME_SIDE must be between 240 and 1920.")
    if not (40 <= settings.FRAME_JPEG_QUALITY <= 95):
        raise RuntimeError("FRAME_JPEG_QUALITY must be between 40 and 95.")
    if not (1 <= settings.MAX_CONCURRENT_PROCESSING <= 16):
        raise RuntimeError("MAX_CONCURRENT_PROCESSING must be between 1 and 16.")
    if settings.LIVE_RECONNECT_MAX_SECONDS < 1.0:
        raise RuntimeError("LIVE_RECONNECT_MAX_SECONDS must be at least 1.0.")
    if settings.RTSP_OPEN_TIMEOUT_MS < 500:
        raise RuntimeError("RTSP_OPEN_TIMEOUT_MS must be at least 500.")
    if settings.RTSP_READ_TIMEOUT_MS < 500:
        raise RuntimeError("RTSP_READ_TIMEOUT_MS must be at least 500.")
    if (settings.RTSP_TRANSPORT or "").lower() not in {"tcp", "udp"}:
        raise RuntimeError("RTSP_TRANSPORT must be 'tcp' or 'udp'.")
    if settings.RECORDED_CREDITS < 1:
        raise RuntimeError("RECORDED_CREDITS must be at least 1.")
    if settings.CHILD_STOP_TIMEOUT_SECONDS < 0.5:
        raise RuntimeError("CHILD_STOP_TIMEOUT_SECONDS must be at least 0.5.")


@lru_cache
def get_settings() -> Settings:
    return Settings()
