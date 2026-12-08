from __future__ import annotations

import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
import re
import sys
import threading
from typing import Any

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


def _scrub_arg_value(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_log_message(value)
    if value is None or isinstance(value, (int, float, bool, bytes)):
        return value
    if type(value).__module__.startswith("httpx"):
        raw = str(value)
        cleaned = scrub_log_message(raw)
        if cleaned != raw:
            return cleaned
    return value


class RedactionFilter(logging.Filter):
    """Logging filter preserving record.msg format placeholders and record.args shape.

    String elements and URL arguments inside tuple/dict args keep their exact
    container shape and length (so uvicorn.access 5-tuple unpacking succeeds
    cleanly), while formatters also scrub the full rendered message and any
    exception traceback post-format.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            # Never mutate or clear record.args for uvicorn.access (AccessFormatter requires
            # the original 5-tuple); _WrappedRedactingFormatter / RedactingFormatter scrub
            # the formatted access line immediately after formatting.
            if record.name == "uvicorn.access":
                return True
            args = record.args
            if not args:
                if isinstance(record.msg, str):
                    scrubbed = scrub_log_message(record.msg)
                    if scrubbed != record.msg:
                        record.msg = scrubbed
            elif isinstance(args, tuple):
                new_args = tuple(_scrub_arg_value(item) for item in args)
                if new_args != args:
                    record.args = new_args
            elif isinstance(args, dict):
                new_dict = {k: _scrub_arg_value(v) for k, v in args.items()}
                if new_dict != args:
                    record.args = new_dict
            if record.exc_info:
                record.exc_text = None
        except Exception:
            pass
        return True


class RedactingFormatter(logging.Formatter):
    def formatException(self, ei: Any) -> str:
        return scrub_log_message(super().formatException(ei))

    def format(self, record: logging.LogRecord) -> str:
        rendered = super().format(record)
        if record.exc_text:
            record.exc_text = scrub_log_message(record.exc_text)
        return scrub_log_message(rendered)


class _WrappedRedactingFormatter(logging.Formatter):
    """Wraps an existing handler formatter so uvicorn/third-party logs are scrubbed after formatting."""

    def __init__(self, inner: logging.Formatter | None) -> None:
        super().__init__()
        self._inner = inner

    def formatException(self, ei: Any) -> str:
        raw = self._inner.formatException(ei) if self._inner is not None else super().formatException(ei)
        return scrub_log_message(raw)

    def format(self, record: logging.LogRecord) -> str:
        if record.exc_text:
            record.exc_text = scrub_log_message(record.exc_text)
        rendered = self._inner.format(record) if self._inner is not None else super().format(record)
        if record.exc_text:
            record.exc_text = scrub_log_message(record.exc_text)
        return scrub_log_message(rendered)


_REDACTOR = RedactionFilter()


def install_redaction_filters(
    logger_names: tuple[str, ...] = (
        "",
        "uvicorn",
        "uvicorn.error",
        "uvicorn.access",
        "uvicorn.asgi",
        "websockets",
        "websockets.server",
        "websockets.client",
        "publivex",
        "publivex.access",
    ),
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
            # Remove prior managed PubliVex handlers cleanly before attaching new ones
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
            setattr(file_handler, "_publivex_managed_file", True)
            root_logger.addHandler(file_handler)

            has_console = False
            for h in root_logger.handlers:
                if getattr(h, "_publivex_managed_console", False):
                    has_console = True
                    if sys.stderr is not None and getattr(h, "stream", None) is not sys.stderr:
                        h.setStream(sys.stderr)
            if not has_console:
                stream_handler = logging.StreamHandler()
                stream_handler.setLevel(level)
                stream_handler.setFormatter(formatter)
                stream_handler.addFilter(_REDACTOR)
                setattr(stream_handler, "_publivex_managed", True)
                setattr(stream_handler, "_publivex_managed_console", True)
                root_logger.addHandler(stream_handler)

            _CONFIGURED_LOG_FILE = str(log_file)
        else:
            for h in root_logger.handlers:
                if getattr(h, "_publivex_managed_console", False) and sys.stderr is not None:
                    if getattr(h, "stream", None) is not sys.stderr:
                        h.setStream(sys.stderr)

        install_redaction_filters()

    return log_file
