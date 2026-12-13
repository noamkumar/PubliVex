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
    MOBILE_VIDEO_MAX_WIDTH: int = 1280
    MOBILE_VIDEO_MAX_HEIGHT: int = 720
    MOBILE_VIDEO_MAX_FPS: int = 30
    MOBILE_VIDEO_MAX_BITRATE_BPS: int = 2_000_000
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
    MAX_CONCURRENT_PROCESSING: int = 12
    MAX_LIVE_PANEL_SESSIONS: int = 8
    MAX_BATCH_VIDEO_SESSIONS: int = 4
    LIVE_RECONNECT_MAX_SECONDS: float = 30.0
    RTSP_OPEN_TIMEOUT_MS: int = 5000
    RTSP_READ_TIMEOUT_MS: int = 5000
    RTSP_TRANSPORT: str = "tcp"
    RECORDED_CREDITS: int = 8
    CHILD_STOP_TIMEOUT_SECONDS: float = 5.0
    CHILD_SILENCE_TIMEOUT_SECONDS: float = 15.0
    RECORDING_START_MAX_FUTURE_MINUTES: int = 5

    # Phase 6: Face matching & candidate identification (PROVISIONAL / UNCALIBRATED defaults)
    ANALYSIS_ENABLED_DEFAULT: bool = True
    MATCH_THRESHOLD: float = 0.55
    AMBIGUITY_MARGIN: float = 0.05
    UNCERTAIN_MARGIN: float = 0.05
    PROBE_MIN_DET_SCORE: float = 0.60
    PROBE_MIN_FACE_PX: int = 50
    ANALYSIS_DET_SIZE: int = 640
    MAX_FACES_PER_FRAME: int = 20
    FACE_WORKERS: int = 0
    FACE_ALLOW_CPU_FALLBACK: bool = True
    RUNTIME_PROFILE: str = "auto"
    ADAPTIVE_HARDWARE_ENABLED: bool = True
    LIVE_DET_FLOOR: float = 0.18
    DEDUP_WINDOW_SECONDS: float = 30.0
    EVIDENCE_REPLACE_MIN_GAIN: float = 0.03
    MAX_EVIDENCE_REPLACEMENTS: int = 5
    EVIDENCE_CROP_MARGIN: float = 0.4
    EVIDENCE_CONTEXT_MARGIN: float = 0.4
    EVIDENCE_MAX_SIDE: int = 480
    EVIDENCE_JPEG_QUALITY: int = 90
    EVENT_WRITE_QUEUE_MAX: int = 100
    ANALYSIS_MAILBOX_RECORDED: int = 1
    COVERAGE_WARN: float = 0.5
    FACE_ORT_INTRA_OP_THREADS: int = 0
    FACE_ORT_INTER_OP_THREADS: int = 0

    # Phase 7: Within-camera ByteTrack & cross-camera timeline
    TRACKING_ENABLED: bool = True
    TRACK_HIGH_SCORE: float = 0.35
    TRACK_LOW_SCORE: float = 0.10
    TRACK_MATCH_IOU: float = 0.30
    TRACK_LOST_SECONDS: float = 3.0
    TRACK_RESET_GAP_SECONDS: float = 10.0
    TRACK_MIN_CONSECUTIVE: int = 1
    TRACK_MAX_ACTIVE_PER_CAMERA: int = 64
    TRACK_EVENT_MAX_SECONDS: float = 600.0
    TRACK_IDENTITY_HOLD_SECONDS: float = 3.0
    TRACK_IDENTITY_UNCERTAIN_SECONDS: float = 2.0
    TRACK_REASSOCIATION_COSINE: float = 0.58
    TIMELINE_MAX_EVENTS: int = 1000

    # Phase 8: SQLite hardening, storage abstraction, retention & backup
    STORAGE_BACKEND: str = "local"
    STORAGE_ROOT: str = "./storage"
    BACKUP_DIR: str = "./backups"
    SQLITE_WAL_AUTOCHECKPOINT: int = 1000
    SQLITE_BUSY_TIMEOUT_MS: int = 10000
    SQLITE_SYNCHRONOUS: str = "FULL"
    SQLITE_WRITE_RETRIES: int = 5
    DB_VACUUM_ON_UPGRADE: bool = True
    RETENTION_EVIDENCE_UNVERIFIED_DAYS: int = 30
    RETENTION_EVIDENCE_VERIFIED_DAYS: int = 180
    RETENTION_EVIDENCE_REJECTED_DAYS: int = 7
    RETENTION_UPLOADED_VIDEO_DAYS: int = 14
    RETENTION_AUDIT_LOG_DAYS: int = 365
    RETENTION_AUTORUN: bool = False
    RETENTION_INTERVAL_HOURS: int = 24
    RETENTION_PURGE_INTERVAL_SECONDS: int = 60
    BACKUP_RETENTION_COUNT: int = 7
    BACKUP_MAX_AGE_HOURS: int = 48

    # Phase 9: Live dashboard, alerts & reports
    ALERT_COOLDOWN_SECONDS: float = 300.0
    ALERT_RECONCILE_INTERVAL_SECONDS: float = 60.0
    ALERT_UNACKED_WARN_SECONDS: int = 300
    OFFLINE_ALERT_GRACE_SECONDS: float = 30.0
    HEALTH_MONITOR_INTERVAL_SECONDS: float = 5.0
    NOTIFY_MAX_CLIENTS: int = 20
    REPORT_EXPORT_ROLES: str = "admin"
    REPORT_MAX_CSV_ROWS: int = 50000
    REPORT_MAX_PDF_ROWS: int = 2000
    REPORT_MAX_PDF_PHOTOS: int = 200
    REPORT_DEFAULT_TZ: str = "UTC"
    DASHBOARD_CACHE_SECONDS: float = 3.0
    RETENTION_ALERTS_DAYS: int = 0
    RETENTION_REPORT_EXPORTS_DAYS: int = 0
    RETENTION_DETECTIONS_DAYS: int = 0
    PDF_FONT_DIR: str = "./assets/fonts"

    # Phase 10A: Security hardening and local deployment
    DEPLOYMENT_MODE: str = "demo"
    HOST: str = "127.0.0.1"
    PORT: int = 8443
    TLS_CERT_FILE: str = ""
    TLS_KEY_FILE: str = ""
    ALLOW_INSECURE_LAN: bool = False
    STATIC_DIR: str = "../frontend/dist"
    HSTS_ENABLED: bool = False
    DEBUG_DOCS: bool = False
    DEBUG: bool = False
    SESSION_MAX_HOURS: int = 8
    SESSION_IDLE_MINUTES: int = 30
    PASSWORD_MIN_LENGTH: int = 12
    LOGIN_MAX_FAILURES: int = 5
    LOGIN_FAILURE_WINDOW_MINUTES: int = 15
    LOGIN_LOCKOUT_MINUTES: int = 15
    LOGIN_MAX_FAILURES_PER_IP: int = 20
    LOG_DIR: str = "./logs"
    LOG_LEVEL: str = "INFO"
    LOG_RETENTION_DAYS: int = 30
    AUTH_FAILURE_RETENTION_DAYS: int = 7

    # Phase 10B: Demo experience & live overlay
    DEMO_VIDEO_SAMPLE_FPS: float = 3.0
    PUBLIC_BASE_URL: str = ""
    PUBLIC_FRONTEND_URL: str = ""

    # Update Pass U1: Short-lived media playback ticket lifetime
    VIDEO_PLAYBACK_TICKET_MINUTES: int = 15

    # Update Pass U2: OCR time overlay, track embedding aggregation, multi-reference photos
    OCR_SAMPLE_FRAMES: int = 7
    OCR_FIT_TOLERANCE_SECONDS: float = 3.0
    TRACK_AGG_MAX_FRAMES: int = 8
    # Update Pass U4: plain snapshots, speed gates/caches, thumb cache
    SNAPSHOT_DRAW_BOX: bool = False
    GATE_MAX_IDLE_SECONDS: float = 1.0
    GATE_MOTION_THRESHOLD: float = 0.015
    FRAME_GATE_ENABLED: bool = True
    REID_INTERVAL_SECONDS: float = 2.0
    REID_CACHE_ENABLED: bool = True
    DETECTOR_PROFILE: str = "balanced"
    THUMB_CACHE_MB: int = 64
    MAX_REFERENCE_PHOTOS: int = 5
    PREVIEW_FPS: float = 25.0
    PREVIEW_MAX_SIDE: int = 1920
    PREVIEW_JPEG_QUALITY: int = 78

    # Cooperative shutdown timeouts
    SHUTDOWN_GRACE_SECONDS: float = 5.0
    SHUTDOWN_HARD_TIMEOUT_SECONDS: float = 12.0

    @staticmethod
    def _resolve_relative(raw: str, anchor: Path) -> Path:
        p = Path(raw)
        return p if p.is_absolute() else (anchor / p).resolve()

    @property
    def storage_root_path(self) -> Path:
        raw = (self.STORAGE_ROOT or "").strip()
        if raw and raw != "./storage":
            return self._resolve_relative(raw, REPO_ROOT)
        if self.STORAGE_DIR:
            p = Path(self.STORAGE_DIR)
            return p.parent if p.name == "videos" else p
        if self.BIOMETRIC_STORAGE_DIR:
            p = Path(self.BIOMETRIC_STORAGE_DIR)
            return p.parent if p.name in {"reference_faces", "detected_faces"} else p
        return (REPO_ROOT / "storage").resolve()

    @property
    def storage_videos_dir(self) -> Path:
        raw = (self.STORAGE_ROOT or "").strip()
        if raw and raw != "./storage":
            return self.storage_root_path / "videos"
        if self.STORAGE_DIR:
            return Path(self.STORAGE_DIR)
        return self.storage_root_path / "videos"

    @property
    def storage_reference_faces_dir(self) -> Path:
        raw = (self.STORAGE_ROOT or "").strip()
        if raw and raw != "./storage":
            return self.storage_root_path / "reference_faces"
        if self.BIOMETRIC_STORAGE_DIR:
            return Path(self.BIOMETRIC_STORAGE_DIR)
        return self.storage_root_path / "reference_faces"

    @property
    def storage_detected_faces_dir(self) -> Path:
        return self.storage_root_path / "detected_faces"

    @property
    def storage_reports_dir(self) -> Path:
        return self.storage_root_path / "reports"

    @property
    def pdf_font_dir_path(self) -> Path:
        raw = Path(self.PDF_FONT_DIR or "./assets/fonts")
        if not raw.is_absolute():
            return (BACKEND_DIR / raw).resolve()
        return raw

    @property
    def report_export_roles_set(self) -> set[str]:
        return {r.strip().lower() for r in (self.REPORT_EXPORT_ROLES or "").split(",") if r.strip()}

    @property
    def backup_dir_path(self) -> Path:
        raw = (self.BACKUP_DIR or "").strip() or "./backups"
        return self._resolve_relative(raw, BACKEND_DIR)

    @property
    def face_model_dir_path(self) -> Path:
        raw = Path(self.FACE_MODEL_DIR or "./models")
        if not raw.is_absolute():
            return (BACKEND_DIR / raw).resolve()
        return raw

    @property
    def effective_public_frontend_url(self) -> str:
        raw = (self.PUBLIC_FRONTEND_URL or self.PUBLIC_BASE_URL or "").strip().rstrip("/")
        return raw

    @property
    def cors_origins_list(self) -> list[str]:
        origins = [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]
        public_origin = self.effective_public_frontend_url
        if public_origin and public_origin not in origins:
            origins.append(public_origin)
        return origins

    @property
    def ice_stun_urls_list(self) -> list[str]:
        return [url.strip() for url in self.ICE_STUN_URLS.split(",") if url.strip()]

    @property
    def deployment_mode_normalized(self) -> str:
        return (self.DEPLOYMENT_MODE or "demo").strip().lower()

    @property
    def is_operational(self) -> bool:
        return self.deployment_mode_normalized == "operational"

    @property
    def is_loopback_host(self) -> bool:
        h = (self.HOST or "127.0.0.1").strip().lower()
        return h in {"127.0.0.1", "localhost", "::1"}

    @property
    def static_dir_path(self) -> Path:
        raw = (self.STATIC_DIR or "../frontend/dist").strip() or "../frontend/dist"
        return self._resolve_relative(raw, BACKEND_DIR)

    @property
    def log_dir_path(self) -> Path:
        raw = (self.LOG_DIR or "./logs").strip() or "./logs"
        return self._resolve_relative(raw, BACKEND_DIR)

    @property
    def tls_cert_path(self) -> Path | None:
        raw = (self.TLS_CERT_FILE or "").strip()
        return self._resolve_relative(raw, REPO_ROOT) if raw else None

    @property
    def tls_key_path(self) -> Path | None:
        raw = (self.TLS_KEY_FILE or "").strip()
        return self._resolve_relative(raw, REPO_ROOT) if raw else None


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
    if jwt_secret in {enc_key, bio_key}:
        raise RuntimeError(
            "JWT_SECRET must be distinct from SECRETS_ENCRYPTION_KEY and BIOMETRIC_ENCRYPTION_KEY."
        )

    if not (settings.FACE_MODEL_NAME or "").strip():
        raise RuntimeError("FACE_MODEL_NAME cannot be empty.")
    if (settings.FACE_DEVICE or "").lower() not in {"auto", "cpu", "cuda", "directml"}:
        raise RuntimeError("FACE_DEVICE must be one of: auto, cpu, cuda, directml.")
    if settings.GATE_MAX_IDLE_SECONDS < 0.0:
        raise RuntimeError("GATE_MAX_IDLE_SECONDS must be non-negative.")
    if settings.REID_INTERVAL_SECONDS < 0.0:
        raise RuntimeError("REID_INTERVAL_SECONDS must be non-negative.")
    if (settings.DETECTOR_PROFILE or "").lower() not in {"accurate", "balanced", "fast"}:
        raise RuntimeError("DETECTOR_PROFILE must be one of: accurate, balanced, fast.")
    if settings.THUMB_CACHE_MB < 0:
        raise RuntimeError("THUMB_CACHE_MB must be non-negative.")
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
    if not (1.0 <= settings.PREVIEW_FPS <= 60.0):
        raise RuntimeError("PREVIEW_FPS must be between 1.0 and 60.0.")
    if not (320 <= settings.PREVIEW_MAX_SIDE <= 1920):
        raise RuntimeError("PREVIEW_MAX_SIDE must be between 320 and 1920.")
    if not (40 <= settings.PREVIEW_JPEG_QUALITY <= 95):
        raise RuntimeError("PREVIEW_JPEG_QUALITY must be between 40 and 95.")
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
    if settings.CHILD_SILENCE_TIMEOUT_SECONDS < 0.5:
        raise RuntimeError("CHILD_SILENCE_TIMEOUT_SECONDS must be at least 0.5.")
    if not (0 <= settings.RECORDING_START_MAX_FUTURE_MINUTES <= 1440):
        raise RuntimeError("RECORDING_START_MAX_FUTURE_MINUTES must be between 0 and 1440.")

    if not (0.20 <= settings.MATCH_THRESHOLD <= 0.95):
        raise RuntimeError("MATCH_THRESHOLD must be between 0.20 and 0.95.")
    if not (0.0 <= settings.AMBIGUITY_MARGIN <= 0.30):
        raise RuntimeError("AMBIGUITY_MARGIN must be between 0.0 and 0.30.")
    if not (0.0 <= settings.UNCERTAIN_MARGIN <= 0.30):
        raise RuntimeError("UNCERTAIN_MARGIN must be between 0.0 and 0.30.")
    if not (0.30 <= settings.PROBE_MIN_DET_SCORE <= 0.95):
        raise RuntimeError("PROBE_MIN_DET_SCORE must be between 0.30 and 0.95.")
    if not (20 <= settings.PROBE_MIN_FACE_PX <= 300):
        raise RuntimeError("PROBE_MIN_FACE_PX must be between 20 and 300.")
    if settings.ANALYSIS_DET_SIZE < 128 or settings.ANALYSIS_DET_SIZE > 2048 or settings.ANALYSIS_DET_SIZE % 32 != 0:
        raise RuntimeError("ANALYSIS_DET_SIZE must be a multiple of 32 between 128 and 2048.")
    if not (1 <= settings.MAX_FACES_PER_FRAME <= 100):
        raise RuntimeError("MAX_FACES_PER_FRAME must be between 1 and 100.")
    if not (0 <= settings.FACE_WORKERS <= 4):
        raise RuntimeError("FACE_WORKERS must be between 0 and 4.")
    if str(settings.RUNTIME_PROFILE or "auto").strip().lower() not in {"auto", "performance", "balanced", "low_resource"}:
        raise RuntimeError("RUNTIME_PROFILE must be one of: auto, performance, balanced, low_resource.")
    if not (0.0 <= settings.DEDUP_WINDOW_SECONDS <= 600.0):
        raise RuntimeError("DEDUP_WINDOW_SECONDS must be between 0 and 600.")
    if not (0.0 <= settings.EVIDENCE_REPLACE_MIN_GAIN <= 0.50):
        raise RuntimeError("EVIDENCE_REPLACE_MIN_GAIN must be between 0.0 and 0.50.")
    if not (0 <= settings.MAX_EVIDENCE_REPLACEMENTS <= 50):
        raise RuntimeError("MAX_EVIDENCE_REPLACEMENTS must be between 0 and 50.")
    if not (0.0 <= settings.EVIDENCE_CROP_MARGIN <= 2.0):
        raise RuntimeError("EVIDENCE_CROP_MARGIN must be between 0.0 and 2.0.")
    if not (64 <= settings.EVIDENCE_MAX_SIDE <= 2048):
        raise RuntimeError("EVIDENCE_MAX_SIDE must be between 64 and 2048.")
    if not (40 <= settings.EVIDENCE_JPEG_QUALITY <= 95):
        raise RuntimeError("EVIDENCE_JPEG_QUALITY must be between 40 and 95.")
    if not (1 <= settings.EVENT_WRITE_QUEUE_MAX <= 2000):
        raise RuntimeError("EVENT_WRITE_QUEUE_MAX must be between 1 and 2000.")
    if not (1 <= settings.ANALYSIS_MAILBOX_RECORDED <= 32):
        raise RuntimeError("ANALYSIS_MAILBOX_RECORDED must be between 1 and 32.")
    if not (0.05 <= settings.COVERAGE_WARN <= 1.0):
        raise RuntimeError("COVERAGE_WARN must be between 0.05 and 1.0.")
    if not (0 <= settings.FACE_ORT_INTRA_OP_THREADS <= 128):
        raise RuntimeError("FACE_ORT_INTRA_OP_THREADS must be between 0 and 128.")
    if not (0 <= settings.FACE_ORT_INTER_OP_THREADS <= 128):
        raise RuntimeError("FACE_ORT_INTER_OP_THREADS must be between 0 and 128.")
    if not (0.10 <= settings.TRACK_HIGH_SCORE <= 0.99):
        raise RuntimeError("TRACK_HIGH_SCORE must be between 0.10 and 0.99.")
    if not (0.0 <= settings.TRACK_LOW_SCORE < settings.TRACK_HIGH_SCORE):
        raise RuntimeError("TRACK_LOW_SCORE must be non-negative and less than TRACK_HIGH_SCORE.")
    if not (0.05 <= settings.TRACK_MATCH_IOU <= 0.95):
        raise RuntimeError("TRACK_MATCH_IOU must be between 0.05 and 0.95.")
    if not (0.0 <= settings.TRACK_IDENTITY_HOLD_SECONDS <= 15.0):
        raise RuntimeError("TRACK_IDENTITY_HOLD_SECONDS must be between 0.0 and 15.0.")
    if not (0.0 <= settings.TRACK_IDENTITY_UNCERTAIN_SECONDS <= 10.0):
        raise RuntimeError("TRACK_IDENTITY_UNCERTAIN_SECONDS must be between 0.0 and 10.0.")
    if not (0.40 <= settings.TRACK_REASSOCIATION_COSINE <= 0.90):
        raise RuntimeError("TRACK_REASSOCIATION_COSINE must be between 0.40 and 0.90.")
        raise RuntimeError("TRACK_MATCH_IOU must be between 0.05 and 0.95.")
    if not (0.1 <= settings.TRACK_LOST_SECONDS <= 60.0):
        raise RuntimeError("TRACK_LOST_SECONDS must be between 0.1 and 60.0.")
    if not (settings.TRACK_LOST_SECONDS <= settings.TRACK_RESET_GAP_SECONDS <= 600.0):
        raise RuntimeError("TRACK_RESET_GAP_SECONDS must be between TRACK_LOST_SECONDS and 600.0.")
    if not (1 <= settings.TRACK_MIN_CONSECUTIVE <= 20):
        raise RuntimeError("TRACK_MIN_CONSECUTIVE must be between 1 and 20.")
    if not (4 <= settings.TRACK_MAX_ACTIVE_PER_CAMERA <= 512):
        raise RuntimeError("TRACK_MAX_ACTIVE_PER_CAMERA must be between 4 and 512.")
    if not (10.0 <= settings.TRACK_EVENT_MAX_SECONDS <= 86400.0):
        raise RuntimeError("TRACK_EVENT_MAX_SECONDS must be between 10.0 and 86400.0.")
    if not (10 <= settings.TIMELINE_MAX_EVENTS <= 50000):
        raise RuntimeError("TIMELINE_MAX_EVENTS must be between 10 and 50000.")

    if (settings.STORAGE_BACKEND or "").lower() != "local":
        raise RuntimeError("STORAGE_BACKEND must be 'local' in Phase 8 (S3/MinIO is not supported).")
    if not (100 <= settings.SQLITE_WAL_AUTOCHECKPOINT <= 100_000):
        raise RuntimeError("SQLITE_WAL_AUTOCHECKPOINT must be between 100 and 100000.")
    if not (500 <= settings.SQLITE_BUSY_TIMEOUT_MS <= 60_000):
        raise RuntimeError("SQLITE_BUSY_TIMEOUT_MS must be between 500 and 60000.")
    if (settings.SQLITE_SYNCHRONOUS or "").upper() not in {"NORMAL", "FULL", "EXTRA"}:
        raise RuntimeError("SQLITE_SYNCHRONOUS must be NORMAL, FULL, or EXTRA.")
    if not (0 <= settings.SQLITE_WRITE_RETRIES <= 20):
        raise RuntimeError("SQLITE_WRITE_RETRIES must be between 0 and 20.")
    if settings.RETENTION_EVIDENCE_UNVERIFIED_DAYS < 1:
        raise RuntimeError("RETENTION_EVIDENCE_UNVERIFIED_DAYS must be at least 1.")
    if settings.RETENTION_EVIDENCE_VERIFIED_DAYS < 1:
        raise RuntimeError("RETENTION_EVIDENCE_VERIFIED_DAYS must be at least 1.")
    if settings.RETENTION_EVIDENCE_REJECTED_DAYS < 1:
        raise RuntimeError("RETENTION_EVIDENCE_REJECTED_DAYS must be at least 1.")
    if settings.RETENTION_UPLOADED_VIDEO_DAYS < 1:
        raise RuntimeError("RETENTION_UPLOADED_VIDEO_DAYS must be at least 1.")
    if settings.RETENTION_AUDIT_LOG_DAYS < 30:
        raise RuntimeError("RETENTION_AUDIT_LOG_DAYS must be at least 30.")
    if not (1 <= settings.RETENTION_INTERVAL_HOURS <= 720):
        raise RuntimeError("RETENTION_INTERVAL_HOURS must be between 1 and 720.")
    if not (5 <= settings.RETENTION_PURGE_INTERVAL_SECONDS <= 86_400):
        raise RuntimeError("RETENTION_PURGE_INTERVAL_SECONDS must be between 5 and 86400.")
    if not (1 <= settings.BACKUP_RETENTION_COUNT <= 365):
        raise RuntimeError("BACKUP_RETENTION_COUNT must be between 1 and 365.")
    if not (1 <= settings.BACKUP_MAX_AGE_HOURS <= 8760):
        raise RuntimeError("BACKUP_MAX_AGE_HOURS must be between 1 and 8760.")

    if not (0.0 <= settings.ALERT_COOLDOWN_SECONDS <= 86400.0):
        raise RuntimeError("ALERT_COOLDOWN_SECONDS must be between 0 and 86400.")
    if not (1.0 <= settings.ALERT_RECONCILE_INTERVAL_SECONDS <= 86400.0):
        raise RuntimeError("ALERT_RECONCILE_INTERVAL_SECONDS must be between 1 and 86400.")
    if not (1 <= settings.ALERT_UNACKED_WARN_SECONDS <= 86400):
        raise RuntimeError("ALERT_UNACKED_WARN_SECONDS must be between 1 and 86400.")
    if not (0.0 <= settings.OFFLINE_ALERT_GRACE_SECONDS <= 86400.0):
        raise RuntimeError("OFFLINE_ALERT_GRACE_SECONDS must be between 0 and 86400.")
    if not (0.1 <= settings.HEALTH_MONITOR_INTERVAL_SECONDS <= 3600.0):
        raise RuntimeError("HEALTH_MONITOR_INTERVAL_SECONDS must be between 0.1 and 3600.")
    if not (1 <= settings.NOTIFY_MAX_CLIENTS <= 500):
        raise RuntimeError("NOTIFY_MAX_CLIENTS must be between 1 and 500.")
    if not settings.report_export_roles_set or not settings.report_export_roles_set.issubset({"admin", "operator"}):
        raise RuntimeError("REPORT_EXPORT_ROLES must contain one or more of: admin, operator.")
    if not (1 <= settings.REPORT_MAX_CSV_ROWS <= 500_000):
        raise RuntimeError("REPORT_MAX_CSV_ROWS must be between 1 and 500000.")
    if not (1 <= settings.REPORT_MAX_PDF_ROWS <= 50_000):
        raise RuntimeError("REPORT_MAX_PDF_ROWS must be between 1 and 50000.")
    if not (0 <= settings.REPORT_MAX_PDF_PHOTOS <= 5_000):
        raise RuntimeError("REPORT_MAX_PDF_PHOTOS must be between 0 and 5000.")
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo((settings.REPORT_DEFAULT_TZ or "UTC").strip())
    except Exception as exc:
        raise RuntimeError(f"REPORT_DEFAULT_TZ is not a valid IANA timezone: {settings.REPORT_DEFAULT_TZ!r}") from exc
    if not (0.0 <= settings.DASHBOARD_CACHE_SECONDS <= 300.0):
        raise RuntimeError("DASHBOARD_CACHE_SECONDS must be between 0 and 300.")
    if settings.RETENTION_ALERTS_DAYS < 0 or settings.RETENTION_ALERTS_DAYS > 3650:
        raise RuntimeError("RETENTION_ALERTS_DAYS must be between 0 and 3650.")
    if settings.RETENTION_REPORT_EXPORTS_DAYS < 0 or settings.RETENTION_REPORT_EXPORTS_DAYS > 3650:
        raise RuntimeError("RETENTION_REPORT_EXPORTS_DAYS must be between 0 and 3650.")
    if settings.RETENTION_DETECTIONS_DAYS < 0 or settings.RETENTION_DETECTIONS_DAYS > 3650:
        raise RuntimeError("RETENTION_DETECTIONS_DAYS must be between 0 and 3650.")

    if settings.deployment_mode_normalized not in {"demo", "operational"}:
        raise RuntimeError("DEPLOYMENT_MODE must be 'demo' or 'operational'.")
    if not (1 <= settings.PORT <= 65535):
        raise RuntimeError("PORT must be between 1 and 65535.")
    if any("*" in origin for origin in settings.cors_origins_list):
        raise RuntimeError("CORS_ORIGINS cannot contain wildcard '*' — use explicit origin URLs.")
    if not (1 <= settings.SESSION_MAX_HOURS <= 168):
        raise RuntimeError("SESSION_MAX_HOURS must be between 1 and 168.")
    if not (1 <= settings.SESSION_IDLE_MINUTES <= 1440):
        raise RuntimeError("SESSION_IDLE_MINUTES must be between 1 and 1440.")
    if not (8 <= settings.PASSWORD_MIN_LENGTH <= 72):
        raise RuntimeError("PASSWORD_MIN_LENGTH must be between 8 and 72.")
    if not (1 <= settings.LOGIN_MAX_FAILURES <= 100):
        raise RuntimeError("LOGIN_MAX_FAILURES must be between 1 and 100.")
    if not (1 <= settings.LOGIN_FAILURE_WINDOW_MINUTES <= 1440):
        raise RuntimeError("LOGIN_FAILURE_WINDOW_MINUTES must be between 1 and 1440.")
    if not (1 <= settings.LOGIN_LOCKOUT_MINUTES <= 1440):
        raise RuntimeError("LOGIN_LOCKOUT_MINUTES must be between 1 and 1440.")
    if not (1 <= settings.LOGIN_MAX_FAILURES_PER_IP <= 1000):
        raise RuntimeError("LOGIN_MAX_FAILURES_PER_IP must be between 1 and 1000.")
    if (settings.LOG_LEVEL or "INFO").strip().upper() not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise RuntimeError("LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL.")
    if settings.LOG_RETENTION_DAYS < 1 or settings.RETENTION_AUDIT_LOG_DAYS < 30:
        pass
    if settings.LOG_RETENTION_DAYS < 1 or settings.LOG_RETENTION_DAYS > 3650:
        raise RuntimeError("LOG_RETENTION_DAYS must be between 1 and 3650.")
    if settings.AUTH_FAILURE_RETENTION_DAYS < 1 or settings.AUTH_FAILURE_RETENTION_DAYS > 365:
        raise RuntimeError("AUTH_FAILURE_RETENTION_DAYS must be between 1 and 365.")
    if not (0.2 <= float(settings.DEMO_VIDEO_SAMPLE_FPS) <= 15.0):
        raise RuntimeError("DEMO_VIDEO_SAMPLE_FPS must be between 0.2 and 15.0.")
    pub_url = (settings.PUBLIC_BASE_URL or "").strip()
    if pub_url and not (pub_url.startswith("https://") or pub_url.startswith("http://")):
        raise RuntimeError("PUBLIC_BASE_URL must start with https:// or http:// when configured.")
    if not (0.5 <= float(settings.SHUTDOWN_GRACE_SECONDS) <= 120.0):
        raise RuntimeError("SHUTDOWN_GRACE_SECONDS must be between 0.5 and 120.")
    if not (1.0 <= float(settings.SHUTDOWN_HARD_TIMEOUT_SECONDS) <= 300.0):
        raise RuntimeError("SHUTDOWN_HARD_TIMEOUT_SECONDS must be between 1 and 300.")
    if not (1 <= settings.MAX_LIVE_PANEL_SESSIONS <= 16):
        raise RuntimeError("MAX_LIVE_PANEL_SESSIONS must be between 1 and 16.")
    if not (1 <= settings.MAX_BATCH_VIDEO_SESSIONS <= 16):
        raise RuntimeError("MAX_BATCH_VIDEO_SESSIONS must be between 1 and 16.")
    if not (0.0 <= float(settings.EVIDENCE_CONTEXT_MARGIN) <= 3.0):
        raise RuntimeError("EVIDENCE_CONTEXT_MARGIN must be between 0.0 and 3.0.")
    if not (3 <= settings.OCR_SAMPLE_FRAMES <= 30):
        raise RuntimeError("OCR_SAMPLE_FRAMES must be between 3 and 30.")
    if not (0.5 <= float(settings.OCR_FIT_TOLERANCE_SECONDS) <= 30.0):
        raise RuntimeError("OCR_FIT_TOLERANCE_SECONDS must be between 0.5 and 30.0.")
    if not (1 <= settings.TRACK_AGG_MAX_FRAMES <= 32):
        raise RuntimeError("TRACK_AGG_MAX_FRAMES must be between 1 and 32.")
    if not (1 <= settings.MAX_REFERENCE_PHOTOS <= 20):
        raise RuntimeError("MAX_REFERENCE_PHOTOS must be between 1 and 20.")


@lru_cache
def get_settings() -> Settings:
    return Settings()
