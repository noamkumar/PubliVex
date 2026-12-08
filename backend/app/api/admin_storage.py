from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.security import require_admin
from app.config import Settings, get_settings
from app.database import backend as db_backend
from app.database.base import ensure_utc, to_utc_iso, utc_now
from app.database.session import get_db
from app.errors import AppError
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import MediaObject
from app.models.detection import Detection, DetectionReview, DetectionSample, SystemSetting
from app.models.report import ReportExport
from app.models.retention import Alert, ErasureRecord, RetentionRun
from app.models.user import User
from app.ops.backup import key_fingerprint, list_backups
from app.services.audit_service import record_audit_log
from app.services.integrity_service import INTEGRITY_SETTINGS_KEY, check_integrity_sync
from app.services.maintenance_service import MaintenanceBlockedError, run_sqlite_maintenance
from app.services.retention_service import (
    evaluate_retention_dry_run_sync,
    execute_retention_sync,
    get_purge_backlog_summary_sync,
    get_retention_policy_sync,
    update_retention_policy_sync,
)
from app.services.runtime import MobileRuntime, get_mobile_runtime
from app.storage import build_media_store

router = APIRouter(prefix="/api/admin", tags=["admin-storage"])


class RetentionPolicyPatchRequest(BaseModel):
    evidence_unverified_days: int | None = Field(default=None, ge=1, le=3650)
    evidence_verified_days: int | None = Field(default=None, ge=1, le=3650)
    evidence_rejected_days: int | None = Field(default=None, ge=1, le=3650)
    uploaded_video_days: int | None = Field(default=None, ge=1, le=3650)
    audit_log_days: int | None = Field(default=None, ge=30, le=3650)
    alerts_days: int | None = Field(default=None, ge=0, le=3650)
    report_exports_days: int | None = Field(default=None, ge=0, le=3650)
    detections_days: int | None = Field(default=None, ge=0, le=3650)
    autorun: bool | None = None
    interval_hours: int | None = Field(default=None, ge=1, le=720)


class RetentionExecuteRequest(BaseModel):
    confirm_phrase: str = Field(..., min_length=1, max_length=64)


class IntegrityRunRequest(BaseModel):
    deep: bool = False
    mark_missing: bool = False


class DbMaintenanceRequest(BaseModel):
    checkpoint_only: bool = False


def compute_sqlite_and_storage_metrics(
    db: Session,
    *,
    settings: Settings,
    runtime: MobileRuntime | None = None,
) -> dict[str, Any]:
    store = (runtime.media_store if runtime is not None else None) or build_media_store(settings)
    storage_usage = store.usage_summary()
    total_storage_bytes = sum(int(v.get("total_bytes", 0)) for v in storage_usage.values())
    total_storage_files = sum(int(v.get("file_count", 0)) for v in storage_usage.values())
    temp_storage_files = sum(int(v.get("temp_file_count", 0)) for v in storage_usage.values())

    storage_rw = True
    try:
        store.ensure_dirs()
        root_dir = settings.storage_root_path
        probe_dir = store.dir_for("detection_evidence")
        storage_rw = root_dir.exists() and probe_dir.is_dir()
    except Exception:
        storage_rw = False

    db_metrics = db_backend.get_runtime_metrics(db, settings=settings)
    backlog = get_purge_backlog_summary_sync(db)

    backups = list_backups(settings=settings)
    last_backup_at = backups[0]["created_at"] if backups else None
    backup_stale = True
    if last_backup_at:
        parsed_bak = ensure_utc(datetime.fromisoformat(last_backup_at.replace("Z", "+00:00")))
        if parsed_bak is not None:
            age_hours = (utc_now() - parsed_bak).total_seconds() / 3600.0
            backup_stale = age_hours > float(settings.BACKUP_MAX_AGE_HOURS)

    integrity_row = db.get(SystemSetting, INTEGRITY_SETTINGS_KEY)
    last_integrity = dict(integrity_row.value_json) if integrity_row and isinstance(integrity_row.value_json, dict) else None

    warnings: list[str] = []
    if backlog["failed_purge_count"] > 0:
        warnings.append(f"{backlog['failed_purge_count']} media file purge(s) failed and await retry.")
    if backlog["overdue_pending_count"] > 0:
        warnings.append(f"{backlog['overdue_pending_count']} media purge(s) overdue (>24h).")
    if last_integrity and not bool(last_integrity.get("healthy", True)):
        warnings.append("Latest integrity check reported missing or inconsistent files.")
    if last_backup_at is None:
        warnings.append("No encrypted backup bundle found in configured BACKUP_DIR.")
    elif backup_stale:
        warnings.append(f"Latest backup is older than BACKUP_MAX_AGE_HOURS={settings.BACKUP_MAX_AGE_HOURS}h.")

    return {
        "database": {
            "status": "ok",
            **db_metrics,
            "pending_purge_count": backlog["pending_purge_count"],
            "failed_purge_count": backlog["failed_purge_count"],
            "overdue_pending_count": backlog["overdue_pending_count"],
        },
        "storage": {
            "backend": settings.STORAGE_BACKEND,
            "readable_writable": storage_rw,
            "total_files": total_storage_files,
            "total_bytes": total_storage_bytes,
            "temp_files": temp_storage_files,
            "by_kind": storage_usage,
        },
        "last_retention_run": backlog["last_run"],
        "last_integrity_run": last_integrity,
        "last_backup_at": last_backup_at,
        "backup_stale": backup_stale,
        "backup_count": len(backups),
        "warnings": warnings,
    }


@router.get("/retention")
def get_retention_overview(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    policy = get_retention_policy_sync(db, settings)
    backlog = get_purge_backlog_summary_sync(db)
    runs = list(db.scalars(select(RetentionRun).order_by(RetentionRun.id.desc()).limit(15)).all())
    return {
        "policy": policy,
        "backlog": backlog,
        "recent_runs": [
            {
                "id": r.id,
                "run_type": r.run_type,
                "status": r.status,
                "dry_run": bool(r.dry_run),
                "started_at": to_utc_iso(r.started_at),
                "ended_at": to_utc_iso(r.ended_at),
                "candidates": dict(r.candidates_json or {}),
                "purged_counts": dict(r.purged_counts_json or {}),
                "error_message": r.error_message,
            }
            for r in runs
        ],
    }


@router.put("/retention")
def update_retention_policy(
    payload: RetentionPolicyPatchRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    updated = update_retention_policy_sync(
        db,
        patch=payload.model_dump(exclude_none=True),
        actor=admin,
        settings=settings,
    )
    return {"policy": updated}


@router.post("/retention/dry-run")
def run_retention_dry_run(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    return evaluate_retention_dry_run_sync(db, settings=settings, actor=admin)


@router.post("/retention/execute")
def execute_retention(
    payload: RetentionExecuteRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    store = runtime.media_store or build_media_store(settings)
    return execute_retention_sync(
        db,
        settings=settings,
        store=store,
        actor=admin,
        confirm_phrase=payload.confirm_phrase,
        source="execute",
        run_purge=True,
    )


@router.get("/storage/summary")
def get_storage_summary(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    metrics = compute_sqlite_and_storage_metrics(db, settings=settings, runtime=runtime)
    counts = {
        "persons": int(db.scalar(select(func.count(Person.id))) or 0),
        "embeddings": int(db.scalar(select(func.count(FaceEmbedding.id))) or 0),
        "detections": int(db.scalar(select(func.count(Detection.id))) or 0),
        "detection_samples": int(db.scalar(select(func.count(DetectionSample.id))) or 0),
        "reviews": int(db.scalar(select(func.count(DetectionReview.id))) or 0),
        "media_objects": int(db.scalar(select(func.count(MediaObject.id))) or 0),
        "alerts": int(db.scalar(select(func.count(Alert.id))) or 0),
        "report_exports": int(db.scalar(select(func.count(ReportExport.id))) or 0),
        "erasure_records": int(db.scalar(select(func.count(ErasureRecord.id))) or 0),
    }
    erasures = list(db.scalars(select(ErasureRecord).order_by(ErasureRecord.id.desc()).limit(10)).all())
    return {
        **metrics,
        "table_counts": counts,
        "key_fingerprints": {
            "biometric": key_fingerprint(settings.BIOMETRIC_ENCRYPTION_KEY),
            "secrets": key_fingerprint(settings.SECRETS_ENCRYPTION_KEY),
        },
        "recent_erasures": [
            {
                "erasure_ref": e.erasure_ref,
                "reason_category": e.reason_category,
                "embeddings_deleted": e.embeddings_deleted,
                "media_marked": e.media_marked,
                "detections_deleted": e.detections_deleted,
                "samples_deleted": e.samples_deleted,
                "alerts_deleted": e.alerts_deleted,
                "db_verified_clean": bool(e.db_verified_clean),
                "raw_bytes_verified_clean": bool(e.raw_bytes_verified_clean),
                "created_at": to_utc_iso(e.created_at),
            }
            for e in erasures
        ],
    }


@router.get("/integrity")
def get_integrity_status(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    row = db.get(SystemSetting, INTEGRITY_SETTINGS_KEY)
    if row is not None and isinstance(row.value_json, dict):
        return {"last_run": dict(row.value_json)}
    store = runtime.media_store or build_media_store(settings)
    rep = check_integrity_sync(db, settings=settings, store=store, deep=False, mark_missing=False, record_result=False)
    return {"last_run": rep}


@router.post("/integrity/check")
def trigger_integrity_check(
    payload: IntegrityRunRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, Any]:
    store = runtime.media_store or build_media_store(settings)
    return check_integrity_sync(
        db,
        settings=settings,
        store=store,
        deep=payload.deep,
        mark_missing=payload.mark_missing,
        record_result=True,
        actor=admin,
    )


@router.post("/db/maintenance")
def trigger_db_maintenance(
    payload: DbMaintenanceRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    admin_id = admin.id
    bind = db.get_bind()
    url_str = str(bind.url) if bind is not None else settings.DATABASE_URL
    # Release auth dependency's read snapshot BEFORE external database maintenance/compaction
    if db.in_transaction():
        db.commit()

    compact_flag = not payload.checkpoint_only
    try:
        res = run_sqlite_maintenance(
            database_url=url_str,
            settings=settings,
            vacuum=compact_flag,
            analyze=True,
            allow_active=False,
        )
    except MaintenanceBlockedError as exc:
        raise AppError(409, "MAINTENANCE_BLOCKED", str(exc)) from exc

    def _audit_maint(session: Session) -> None:
        record_audit_log(
            session,
            user_id=admin_id,
            action="db_maintenance_executed",
            entity_type="database",
            entity_id=None,
            details={
                "vacuumed": res["vacuumed"],
                "reclaimed_bytes": res["reclaimed_bytes"],
                "page_count": res["page_count"],
            },
        )
        session.flush()

    db_backend.write_with_retry(db, _audit_maint, immediate=True)
    return res


@router.get("/backups")
def get_backup_inventory(
    _admin: User = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    items = list_backups(settings=settings)
    sanitized = [
        {
            "backup_id": item.get("backup_id"),
            "created_at": item.get("created_at"),
            "schema_version": item.get("schema_version"),
            "file_count": item.get("file_count"),
            "media_counts": item.get("media_counts"),
            "plaintext_bytes": item.get("plaintext_bytes"),
            "ciphertext_bytes": item.get("ciphertext_bytes"),
            "sqlite_sha256": item.get("sqlite_sha256"),
            "ciphertext_sha256": item.get("ciphertext_sha256"),
            "biometric_key_fingerprint": item.get("biometric_key_fingerprint"),
            "secrets_key_fingerprint": item.get("secrets_key_fingerprint"),
        }
        for item in items
    ]
    return {
        "backup_dir": "configured",
        "retention_count": int(settings.BACKUP_RETENTION_COUNT),
        "max_age_hours": int(settings.BACKUP_MAX_AGE_HOURS),
        "items": sanitized,
    }
