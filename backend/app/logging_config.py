from __future__ import annotations

import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
import re
import threading

from app.config import Settings
from app.services.audit_service import sanitize_log_text

_KV_SECRET_RE = re.compile(
    r"(?i)(\b(?:password|current_password|new_password|temporary_password|passphrase|"
    r"jwt_secret|secrets_encryption_key|biometric_encryption_key|api_key|secret_key)\b\s*[:=]\s*)"
    r"(['\"]?[^'\"\s,;]+['\"]?)"
)

_CONFIG_LOCK = threading.Lock()
_CONFIGURED_LOG_FILE: str | None = None


def scrub_log_message(text: str) -> str:
    cleaned = sanitize_log_text(text)
    return _KV_SECRET_RE.sub(r"\1[REDACTED]", cleaned)


class RedactionFilter(logging.Filter):
    """Logging filter that strips secrets, tokens, URL credentials, and passwords."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            scrubbed = scrub_log_message(rendered)
            if scrubbed != rendered:
                record.msg = scrubbed
                record.args = ()
            if record.exc_info:
                # Clear pre-cached exc_text and normalize formatted exception later via Formatter
                record.exc_text = None
        except Exception:
            pass
        return True


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        return scrub_log_message(formatted)


class _WrappedRedactingFormatter(logging.Formatter):
    """Wraps an existing handler formatter so uvicorn/third-party logs are scrubbed too."""

    def __init__(self, inner: logging.Formatter | None) -> None:
        super().__init__()
        self._inner = inner

    def format(self, record: logging.LogRecord) -> str:
        rendered = self._inner.format(record) if self._inner is not None else super().format(record)
        return scrub_log_message(rendered)


_REDACTOR = RedactionFilter()


def install_redaction_filters(
    logger_names: tuple[str, ...] = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "websockets"),
) -> None:
    """Attach the log redaction filter/wrapper to PubliVex and ASGI server loggers."""
    for name in logger_names:
        target = logging.getLogger(name)
        if _REDACTOR not in target.filters:
            target.addFilter(_REDACTOR)
        for handler in target.handlers:
            if _REDACTOR not in handler.filters:
                handler.addFilter(_REDACTOR)
            if not isinstance(handler.formatter, (RedactingFormatter, _WrappedRedactingFormatter)):
                handler.setFormatter(_WrappedRedactingFormatter(handler.formatter))


def configure_logging(settings: Settings) -> Path | None:
    """Configure rotating file + stderr logging with global secret/token redaction."""
    global _CONFIGURED_LOG_FILE

    level_name = (settings.LOG_LEVEL or "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)
    retention = max(1, int(settings.LOG_RETENTION_DAYS))

    log_dir = settings.log_dir_path
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = (log_dir / "publivex.log").resolve()

    fmt = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
    formatter = RedactingFormatter(fmt)

    with _CONFIG_LOCK:
        root_logger = logging.getLogger()
        root_logger.setLevel(level)

        if _CONFIGURED_LOG_FILE != str(log_file):
            # Remove prior managed PubliVex file handlers cleanly before attaching new one
            for h in list(root_logger.handlers):
                if getattr(h, "_publivex_managed", False):
                    root_logger.removeHandler(h)
                    try:
                        h.close()
                    except Exception:
                        pass

            file_handler = TimedRotatingFileHandler(
                filename=str(log_file),
                when="midnight",
                interval=1,
                backupCount=retention,
                encoding="utf-8",
                utc=True,
                delay=True,
            )
            file_handler.setLevel(level)
            file_handler.setFormatter(formatter)
            file_handler.addFilter(_REDACTOR)
            setattr(file_handler, "_publivex_managed", True)
            root_logger.addHandler(file_handler)

            if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in root_logger.handlers):
                stream_handler = logging.StreamHandler()
                stream_handler.setLevel(level)
                stream_handler.setFormatter(formatter)
                stream_handler.addFilter(_REDACTOR)
                setattr(stream_handler, "_publivex_managed", True)
                root_logger.addHandler(stream_handler)

            _CONFIGURED_LOG_FILE = str(log_file)

        install_redaction_filters()

    return log_file
