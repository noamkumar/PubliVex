from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from app.database.base import utc_now
from app.models.audit import AuditLog

URL_CREDS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s:]+):([^/@\s]+)@")
URL_USER_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s]+)@")
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
BEARER_RE = re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+|bearer\s+)[A-Za-z0-9\-._~+/]+=*")
TICKET_PARAM_RE = re.compile(r"(?i)(ticket=)([^&\s\"']+)")
FERNET_RE = re.compile(r"gAAAAAB[A-Za-z0-9_\-]{20,}={0,2}")

SECRET_KEYS = {
    "password",
    "current_password",
    "new_password",
    "temporary_password",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "jwt",
    "jti",
    "ticket",
    "passphrase",
    "ciphertext",
    "stream_password",
    "biometric_encryption_key",
    "secrets_encryption_key",
    "jwt_secret",
    "private_key",
    "tls_key",
    "vector_data",
    "vector",
    "embedding",
    "image_bytes",
    "display_name",
    "notes",
    "storage_key",
    "file_path",
    "original_filename",
    "ip_address",
}

AUDIT_ACTION_CATALOG: dict[str, tuple[str, str]] = {
    # Authentication & sessions
    "LOGIN_SUCCEEDED": ("Authentication", "Successful login issuing an auth session (actor id & role only)."),
    "LOGIN_FAILED": ("Authentication", "Failed login attempt with sha256 username reference or IP count; never logs secrets."),
    "LOGIN_LOCKED_OUT": ("Authentication", "Login rejected with 429 due to username-hash or IP failure threshold (counts only)."),
    "LOGOUT": ("Authentication", "Explicit user logout revoking current auth_session and closing open WebSockets."),
    "PASSWORD_CHANGED": ("Authentication", "Password changed via /api/auth/change-password; other active sessions revoked."),
    "USER_CREATED": ("User Management", "Admin created a user account (role, permissions, camera_scope field names only)."),
    "USER_UPDATED": ("User Management", "Admin updated user profile/role/permissions/scope (changed_fields list only)."),
    "USER_DEACTIVATED": ("User Management", "Admin deactivated user account and revoked all active sessions."),
    "USER_PASSWORD_RESET": ("User Management", "Admin reset user password to a one-time temporary hash with must_change_password=True."),
    "USER_SESSIONS_REVOKED": ("User Management", "Admin revoked all active sessions for target user and disconnected WebSockets."),
    "USER_UNLOCKED": ("User Management", "Admin cleared active login lockout window for target user."),
    "PERMISSION_DENIED_BIOMETRIC_VIEW": ("Access Control", "Denied biometric image/thumbnail access (throttled per user+endpoint/5m; ids only)."),
    "WS_TICKET_ISSUED": ("WebSockets", "Short-lived single-use WebSocket ticket minted for authenticated user."),
    # Deployment mode & authorization records
    "AUTHORIZATION_RECORD_CREATED": ("Authorization", "Admin created facility legal authorization record (record id & facility id only)."),
    "AUTHORIZATION_RECORD_REVOKED": ("Authorization", "Admin revoked active facility authorization record."),
    "OPERATIONAL_MODE_GATE_REFUSED": ("Authorization", "Operational mode blocked un-authorized processing or demo helper command."),
    "SESSION_STOPPED_AUTHORIZATION_ENDED": (
        "Authorization",
        "Active processing session stopped because facility authorization expired or was revoked.",
    ),
    # Facilities, locations & cameras
    "FACILITY_CREATED": ("Facilities & Cameras", "Facility created."),
    "FACILITY_UPDATED": ("Facilities & Cameras", "Facility updated."),
    "LOCATION_CREATED": ("Facilities & Cameras", "Facility location hierarchy node created."),
    "LOCATION_UPDATED": ("Facilities & Cameras", "Facility location node updated or deactivated."),
    "LOCATION_DELETED": ("Facilities & Cameras", "Facility location node removed."),
    "CAMERA_CREATED": ("Facilities & Cameras", "Camera source registered (credentials encrypted, redacted from logs)."),
    "CAMERA_UPDATED": ("Facilities & Cameras", "Camera configuration updated (secrets never logged)."),
    "CAMERA_ENABLED": ("Facilities & Cameras", "Camera enabled by admin."),
    "CAMERA_DISABLED": ("Facilities & Cameras", "Camera disabled by admin."),
    "CAMERA_TESTED": ("Facilities & Cameras", "Camera connectivity probe executed."),
    "CAMERA_SOURCE_UPLOADED": ("Facilities & Cameras", "Recorded video file uploaded and attached to camera."),
    "CAMERA_OPERATORS_UPDATED": ("Facilities & Cameras", "Mobile operator assignments updated on camera."),
    "CAMERA_PROCESSING_SETTINGS_UPDATED": ("Facilities & Cameras", "Per-camera ingestion sampling/resolution settings updated."),
    "CAMERA_STREAM_RELEASED": ("Facilities & Cameras", "Active mobile stream forcefully released by admin."),
    "camera_clock_updated": ("Facilities & Cameras", "Camera clock calibration offset/note updated."),
    "camera_deleted": ("Facilities & Cameras", "Admin archived/deleted a camera while keeping historical detections (IDs and counts only)."),
    # Mobile & ingestion processing
    "MOBILE_STREAM_STARTED": ("Ingestion & Streams", "Mobile WebRTC publisher stream initialized."),
    "MOBILE_STREAM_CONNECTED": ("Ingestion & Streams", "Mobile WebRTC publisher connected."),
    "MOBILE_STREAM_RECONNECTING": ("Ingestion & Streams", "Mobile WebRTC publisher entered reconnect grace window."),
    "MOBILE_STREAM_RESUMED": ("Ingestion & Streams", "Mobile WebRTC publisher resumed existing stream session."),
    "MOBILE_STREAM_ENDED": ("Ingestion & Streams", "Mobile WebRTC publisher stream ended."),
    "MOBILE_STREAMS_RECONCILED": ("Ingestion & Streams", "Stale mobile streams reconciled on startup/shutdown."),
    "SIGNALING_REJECTED": ("Ingestion & Streams", "Invalid or unauthorized mobile WebRTC signaling rejected."),
    "PROCESSING_STARTED": ("Ingestion & Streams", "Video ingestion/processing session started."),
    "PROCESSING_STOPPED": ("Ingestion & Streams", "Video ingestion/processing session stopped."),
    "PROCESSING_COMPLETED": ("Ingestion & Streams", "Recorded processing session finished."),
    "PROCESSING_COMPLETED_WITH_ERRORS": ("Ingestion & Streams", "Recorded processing session finished with frame errors."),
    "PROCESSING_FAILED": ("Ingestion & Streams", "Processing session failed cleanly."),
    "PROCESSING_SESSIONS_RECONCILED": ("Ingestion & Streams", "Stale processing sessions reconciled on startup/shutdown."),
    "analysis_started": ("Face Analysis", "Live/recorded analysis scheduler session attached."),
    "analysis_stopped": ("Face Analysis", "Analysis scheduler session detached."),
    "engine_warmup": ("Face Analysis", "InsightFace ONNX engine warmed up and calibrated metadata loaded."),
    # Biometrics & human review
    "face_analysis_run": ("Biometrics", "Stateless single-photo enrollment quality analysis run."),
    "person_created": ("Biometrics", "Person profile created and initial face embedding enrolled (vectors never logged)."),
    "person_enrolled": ("Biometrics", "Primary face embedding enrolled on existing profile."),
    "person_photo_added": ("Biometrics", "Additional active reference face photo added to existing profile."),
    "person_photo_removed": ("Biometrics", "Active reference face photo removed from profile (preserving remaining/audit state)."),
    "person_reenrolled": ("Biometrics", "Person re-enrolled replacing active embedding."),
    "enroll_rejected": ("Biometrics", "Enrollment photo rejected by quality gates or duplicate guard."),
    "person_updated": ("Biometrics", "Person metadata updated (counts/ids only)."),
    "person_deactivated": ("Biometrics", "Person profile deactivated (preserved for read-only audit/history)."),
    "person_reactivated": ("Biometrics", "Person profile reactivated."),
    "person_list": ("Biometrics", "Enrolled persons list queried (counts only)."),
    "person_timeline_viewed": ("Biometrics", "Cross-camera person timeline viewed (throttled 60s; IDs only)."),
    "reference_image_viewed": ("Biometrics", "Authorized user viewed reference face photo or thumbnail."),
    "detection_evidence_viewed": ("Biometrics", "Authorized user viewed detection evidence crop."),
    "detection_review": ("Human Review", "Authorized user verified/rejected candidate detection or overturned prior decision."),
    # Alerts & reports
    "alert_created": ("Alerts & Notifications", "Alert created inside detection SAVEPOINT or health monitor (PII-free)."),
    "alert_grouped": ("Alerts & Notifications", "Repeated alert grouped within cooldown window."),
    "alert_recovered": ("Alerts & Notifications", "Camera offline alert auto-resolved on stream recovery."),
    "alert_acknowledged": ("Alerts & Notifications", "Alert acknowledged by operator/admin."),
    "alerts_acknowledged_all": ("Alerts & Notifications", "Bulk alert acknowledgement recorded (count and filter type only)."),
    "alert_resolved": ("Alerts & Notifications", "Alert resolved manually or via human detection review."),
    "alert_reopened": ("Alerts & Notifications", "Alert reopened upon review overturn."),
    "alert_review_overturned": ("Alerts & Notifications", "Previously verified detection overturned inside alert linkage."),
    "report_exported": ("Reports", "Admin exported controlled CSV/PDF report (row count & sha256 only; notes redacted)."),
    # Settings, retention, erasure, backup & integrity
    "matching_settings_changed": ("Administration", "Admin updated provisional matching/calibration settings."),
    "review_policy_changed": ("Administration", "Admin switched demo review policy between optional, off, and required."),
    "review_policy_migrated": ("Administration", "Migration converted stored demo review policy from optional to off."),
    "live_overlay_settings_changed": ("Administration", "Admin updated live video overlay display settings."),
    "models_reextracted": ("Administration", "Admin re-extracted reference face embeddings for active model."),
    "demo_quick_video_started": ("Demo Experience", "Staff uploaded and started Quick Start local video demo (IDs/sizes only)."),
    "demo_quick_video_cleared": ("Demo Experience", "Staff stopped and cleared Quick Start demo video media."),
    "demo_quick_phone_started": ("Demo Experience", "Staff prepared DEMO-PHONE stream in waiting_for_source state."),
    # Video processing library & playback tickets
    "video_uploaded": ("Video Processing", "Recorded video uploaded to library and probed with ffprobe (media_id & duration only)."),
    "video_updated": ("Video Processing", "Video title or recording start timestamp updated (no personal content)."),
    "video_deleted": ("Video Processing", "Uploaded video deleted from library and storage."),
    "video_selected_active": ("Video Processing", "Uploaded library video attached to enabled RECORDED camera."),
    "video_time_overlay_detected": ("Video Processing", "On-screen video clock OCR probe executed on uploaded clip."),
    "video_reprocess_confirmed": ("Video Processing", "Confirmed reprocessing of previously analysed uploaded video."),
    "video_playback_ticket_issued": ("Video Processing", "Short-lived media-bound playback ticket issued (throttled; never logs token)."),
    "video_stream_viewed": ("Video Processing", "Recorded video file streamed for authenticated playback (throttled 60s)."),
    "retention_policy_updated": ("Storage & Retention", "Admin updated retention window configuration."),
    "retention_dry_run": ("Storage & Retention", "Admin executed retention dry-run scan."),
    "retention_executed": ("Storage & Retention", "Admin executed retention purge removing expired rows/files."),
    "person_erased": ("Storage & Retention", "Admin irreversibly erased all biometric data, detections, and files for a person."),
    "person_removed_recognition": ("Storage & Retention", "Authorized user removed enrolled face embeddings while keeping detection history."),
    "camera_erased": ("Storage & Retention", "Admin permanently erased a camera and all linked detections, samples, tracks, alerts, and videos."),
    "backup_created": ("Backup & Integrity", "Encrypted offline backup bundle created."),
    "backup_restored": ("Backup & Integrity", "Encrypted backup restored to target DB and storage."),
    "integrity_checked": ("Backup & Integrity", "SQLite + MediaStore integrity check completed."),
    "integrity_mark_missing": ("Backup & Integrity", "Detections with missing media files flagged as evidence_state='missing'."),
    "db_maintenance_executed": ("Backup & Integrity", "SQLite WAL checkpoint/VACUUM/ANALYZE maintenance executed."),
    "SECURITY_CHECK_RUN": ("Security & Configuration", "Admin ran configuration & host security verification check."),
}


def sanitize_log_text(text: str) -> str:
    """Redact credentials, Bearer tokens, JWTs, WS tickets, and Fernet blobs from arbitrary strings."""
    if not text:
        return text
    cleaned = URL_CREDS_RE.sub(r"\1***:***@", text)
    cleaned = URL_USER_RE.sub(r"\1***@", cleaned)
    cleaned = BEARER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = TICKET_PARAM_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = JWT_RE.sub("[REDACTED_JWT]", cleaned)
    cleaned = FERNET_RE.sub("[REDACTED_TOKEN]", cleaned)
    return cleaned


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
        return sanitize_log_text(value)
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


def render_audit_actions_markdown() -> str:
    """Generate deterministic Markdown reference table from AUDIT_ACTION_CATALOG."""
    lines = [
        "# PubliVex Audit Action Constants",
        "",
        "Generated directly from `AUDIT_ACTION_CATALOG` in `backend/app/services/audit_service.py`.",
        "",
        "| Action Constant | Category | Meaning & PII Policy |",
        "| --- | --- | --- |",
    ]
    for action, (category, desc) in sorted(AUDIT_ACTION_CATALOG.items()):
        lines.append(f"| `{action}` | {category} | {desc} |")
    lines.append("")
    return "\n".join(lines)


def write_audit_actions_doc(output_path: Any = None) -> Any:
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[3]
    target = Path(output_path) if output_path is not None else (repo_root / "docs" / "audit-actions.md")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_audit_actions_markdown(), encoding="utf-8")
    return target
