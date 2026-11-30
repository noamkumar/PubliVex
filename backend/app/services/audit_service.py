from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from app.database.base import utc_now
from app.models.audit import AuditLog

URL_CREDS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s:]+):([^/@\s]+)@")
URL_USER_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s]+)@")

SECRET_KEYS = {
    "password",
    "secret",
    "token",
    "ciphertext",
    "access_token",
    "stream_password",
    "biometric_encryption_key",
    "vector_data",
    "vector",
    "embedding",
    "image_bytes",
    "display_name",
    "notes",
    "storage_key",
    "file_path",
    "original_filename",
}


def sanitize_details(value: Any) -> Any:
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            if str(k).lower() in SECRET_KEYS:
                continue
            sanitized[k] = sanitize_details(v)
        return sanitized
    if isinstance(value, list):
        return [sanitize_details(item) for item in value]
    if isinstance(value, str):
        text = URL_CREDS_RE.sub(r"\1***:***@", value)
        text = URL_USER_RE.sub(r"\1***@", text)
        return text
    return value


def record_audit_log(
    db: Session,
    *,
    user_id: int | None,
    action: str,
    entity_type: str,
    entity_id: str | int | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    row = AuditLog(
        user_id=user_id,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        event_time=utc_now(),
        details=sanitize_details(details) if details is not None else None,
    )
    db.add(row)
    return row
