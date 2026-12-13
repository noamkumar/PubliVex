from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import re
import threading
from typing import Any, Sequence

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session, joinedload, sessionmaker

from app.config import Settings
from app.database.backend import enforce_secure_delete, short_sqlite_busy_timeout, write_with_retry as run_with_sqlite_retry
from app.database.base import ensure_utc, to_utc_iso, utc_now
from app.errors import AppError
from app.models.audit import AuditLog
from app.models.biometric import FaceEmbedding
from app.models.camera import Camera, MediaObject, VideoSource
from app.models.detection import (
    Detection,
    DetectionReview,
    DetectionSample,
    SystemSetting,
    TrackEvent,
)
from app.models.processing import ProcessingSession
from app.models.report import ReportExport
from app.models.retention import Alert, RetentionRun
from app.models.user import User
from app.services.audit_service import record_audit_log
from app.services.background_worker import (
    OwnedDaemonExecutor,
    WorkerStoppedError,
    sleep_with_stop_event,
    stop_cooperative_worker,
)
from app.storage import InvalidStorageKeyError, MediaStorageError, MediaStore, normalize_media_kind, validate_storage_key

logger = logging.getLogger(__name__)

RETENTION_SETTINGS_KEY = "retention_policy"
ACTIVE_PROCESSING_STATUSES = ("starting", "running", "reconnecting", "waiting_for_source", "stopping")


def default_retention_policy(settings: Settings) -> dict[str, Any]:
    return {
        "evidence_unverified_days": int(settings.RETENTION_EVIDENCE_UNVERIFIED_DAYS),
        "evidence_verified_days": int(settings.RETENTION_EVIDENCE_VERIFIED_DAYS),
        "evidence_rejected_days": int(settings.RETENTION_EVIDENCE_REJECTED_DAYS),
        "uploaded_video_days": int(settings.RETENTION_UPLOADED_VIDEO_DAYS),
        "audit_log_days": int(settings.RETENTION_AUDIT_LOG_DAYS),
        "alerts_days": int(settings.RETENTION_ALERTS_DAYS),
        "report_exports_days": int(settings.RETENTION_REPORT_EXPORTS_DAYS),
        "detections_days": int(settings.RETENTION_DETECTIONS_DAYS),
        "autorun": bool(settings.RETENTION_AUTORUN),
        "interval_hours": int(settings.RETENTION_INTERVAL_HOURS),
    }


def validate_retention_policy_patch(raw: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    merged = dict(current)
    int_bounds = {
        "evidence_unverified_days": (1, 3650),
        "evidence_verified_days": (1, 3650),
        "evidence_rejected_days": (1, 3650),
        "uploaded_video_days": (1, 3650),
        "audit_log_days": (30, 3650),
        "alerts_days": (0, 3650),
        "report_exports_days": (0, 3650),
        "detections_days": (0, 3650),
        "interval_hours": (1, 720),
    }
    fields_err: dict[str, str] = {}
    for key, (lo, hi) in int_bounds.items():
        if key in raw and raw[key] is not None:
            try:
                val = int(raw[key])
            except (TypeError, ValueError):
                fields_err[key] = f"{key} must be an integer between {lo} and {hi}."
                continue
            if val < lo or val > hi:
                fields_err[key] = f"{key} must be between {lo} and {hi}."
            else:
                merged[key] = val
    if "autorun" in raw and raw["autorun"] is not None:
        merged["autorun"] = bool(raw["autorun"])

    if fields_err:
        raise AppError(422, "VALIDATION_ERROR", "Invalid retention policy values.", fields_err)
    return merged


def get_retention_policy_sync(db: Session, settings: Settings) -> dict[str, Any]:
    policy = default_retention_policy(settings)
    row = db.get(SystemSetting, RETENTION_SETTINGS_KEY)
    if row is not None and isinstance(row.value_json, dict):
        for k, v in row.value_json.items():
            if k in policy:
                policy[k] = v
    return policy


def update_retention_policy_sync(
    db: Session,
    *,
    patch: dict[str, Any],
    actor: User,
    settings: Settings,
) -> dict[str, Any]:
    def _do_update(session: Session) -> dict[str, Any]:
        current = get_retention_policy_sync(session, settings)
        updated = validate_retention_policy_patch(patch, current)
        now = utc_now()
        row = session.get(SystemSetting, RETENTION_SETTINGS_KEY)
        if row is None:
            row = SystemSetting(
                key=RETENTION_SETTINGS_KEY,
                value_json=updated,
                updated_by=actor.id,
                updated_at=now,
            )
            session.add(row)
        else:
            row.value_json = updated
            row.updated_by = actor.id
            row.updated_at = now

        # Counts/policy keys only — zero PII
        record_audit_log(
            session,
            user_id=actor.id,
            action="retention_policy_updated",
            entity_type="system_settings",
            entity_id=RETENTION_SETTINGS_KEY,
            details=dict(updated),
        )
        session.flush()
        return updated

    return run_with_sqlite_retry(db, _do_update, immediate=True)


def _check_stop(stop_event: threading.Event | None) -> None:
    if stop_event is not None and stop_event.is_set():
        raise WorkerStoppedError("Retention task interrupted by shutdown.")


def _find_retention_targets(
    db: Session,
    policy: dict[str, Any],
    *,
    now: datetime,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    _check_stop(stop_event)
    ref_now = ensure_utc(now) or utc_now()
    unv_cut = ref_now - timedelta(days=int(policy["evidence_unverified_days"]))
    ver_cut = ref_now - timedelta(days=int(policy["evidence_verified_days"]))
    rej_cut = ref_now - timedelta(days=int(policy["evidence_rejected_days"]))
    vid_cut = ref_now - timedelta(days=int(policy["uploaded_video_days"]))
    aud_cut = ref_now - timedelta(days=int(policy["audit_log_days"]))
    alerts_days = int(policy.get("alerts_days", 0))
    exports_days = int(policy.get("report_exports_days", 0))
    detections_days = int(policy.get("detections_days", 0))
    alerts_cut = (ref_now - timedelta(days=alerts_days)) if alerts_days > 0 else None
    exports_cut = (ref_now - timedelta(days=exports_days)) if exports_days > 0 else None
    det_cut = (ref_now - timedelta(days=detections_days)) if detections_days > 0 else None

    # Expired full detection rows (0 = keep detection rows indefinitely)
    expired_det_ids: list[int] = []
    expired_det_media_items: list[tuple[int, int, int]] = []
    if det_cut is not None:
        exp_det_rows = list(
            db.execute(
                select(
                    Detection.id,
                    Detection.created_at,
                    Detection.media_id,
                    MediaObject.delete_state,
                    MediaObject.size_bytes,
                )
                .outerjoin(MediaObject, Detection.media_id == MediaObject.id)
                .where(Detection.created_at <= det_cut)
            ).all()
        )
        for idx, (det_id, created_at, media_id, m_state, m_size) in enumerate(exp_det_rows):
            if idx % 200 == 0:
                _check_stop(stop_event)
            c_at = ensure_utc(created_at)
            if c_at is None or c_at > det_cut:
                continue
            d_id_int = int(det_id)
            expired_det_ids.append(d_id_int)
            if media_id is not None and m_state == "active":
                expired_det_media_items.append((d_id_int, int(media_id), int(m_size or 0)))
    expired_det_set = set(expired_det_ids)

    # Expired detection evidence crops (detections metadata stays; only crop MediaObject is marked)
    det_rows = list(
        db.execute(
            select(
                Detection.id,
                Detection.review_status,
                Detection.created_at,
                Detection.media_id,
                MediaObject.size_bytes,
            )
            .join(MediaObject, Detection.media_id == MediaObject.id)
            .where(
                Detection.media_id.is_not(None),
                Detection.evidence_state == "active",
                MediaObject.delete_state == "active",
            )
        ).all()
    )
    _check_stop(stop_event)
    ev_unverified_ids: list[tuple[int, int, int]] = []
    ev_verified_ids: list[tuple[int, int, int]] = []
    ev_rejected_ids: list[tuple[int, int, int]] = []

    for idx, (det_id, r_status, created_at, media_id, size_bytes) in enumerate(det_rows):
        if idx % 200 == 0:
            _check_stop(stop_event)
        if int(det_id) in expired_det_set:
            continue
        c_at = ensure_utc(created_at)
        if c_at is None:
            continue
        item = (int(det_id), int(media_id), int(size_bytes or 0))
        if r_status == "pending" and c_at <= unv_cut:
            ev_unverified_ids.append(item)
        elif r_status == "verified" and c_at <= ver_cut:
            ev_verified_ids.append(item)
        elif r_status == "rejected" and c_at <= rej_cut:
            ev_rejected_ids.append(item)

    _check_stop(stop_event)
    # Cameras currently running an active ProcessingSession cannot have their active video purged
    busy_camera_ids = {
        int(cid)
        for cid in db.scalars(
            select(ProcessingSession.camera_id).where(
                ProcessingSession.status.in_(ACTIVE_PROCESSING_STATUSES)
            )
        ).all()
    }
    vs_links = {
        int(vs.upload_media_id): int(vs.camera_id)
        for vs in db.scalars(select(VideoSource).where(VideoSource.upload_media_id.is_not(None))).all()
        if vs.upload_media_id is not None
    }

    _check_stop(stop_event)
    vid_rows = list(
        db.scalars(
            select(MediaObject).where(
                MediaObject.media_type == "video",
                MediaObject.delete_state == "active",
                MediaObject.created_at <= vid_cut,
            )
        ).all()
    )
    expired_video_items: list[tuple[int, int | None, int]] = []
    for mo in vid_rows:
        _check_stop(stop_event)
        c_at = ensure_utc(mo.created_at)
        if c_at is None or c_at > vid_cut:
            continue
        linked_cam_id = vs_links.get(mo.id)
        if linked_cam_id is not None and linked_cam_id in busy_camera_ids:
            continue
        expired_video_items.append((int(mo.id), linked_cam_id, int(mo.size_bytes or 0)))

    # detection_samples targeted for deletion by lifecycle rule:
    # (a) with expired detection rows, (b) with expired or non-active/removed source video, (c) orphaned
    expired_video_media_ids = {int(x[0]) for x in expired_video_items}
    non_active_video_media_ids = {
        int(mid)
        for mid in db.scalars(
            select(MediaObject.id).where(
                MediaObject.media_type == "video",
                MediaObject.delete_state.in_(("pending", "failed", "purged")),
            )
        ).all()
    }
    purge_video_media_ids = sorted(expired_video_media_ids | non_active_video_media_ids)
    video_session_ids: list[str] = []
    if purge_video_media_ids:
        video_session_ids = [
            str(sid)
            for sid in db.scalars(
                select(ProcessingSession.id).where(ProcessingSession.upload_media_id.in_(purge_video_media_ids))
            ).all()
        ]

    sample_with_det_ids: list[int] = []
    if expired_det_ids:
        sample_with_det_ids = sorted(
            int(sid)
            for sid in db.scalars(
                select(DetectionSample.id).where(DetectionSample.detection_id.in_(expired_det_ids))
            ).all()
        )
    sample_with_det_set = set(sample_with_det_ids)

    sample_with_video_ids: list[int] = []
    if video_session_ids:
        sample_with_video_ids = sorted(
            int(sid)
            for sid in db.scalars(
                select(DetectionSample.id).where(DetectionSample.processing_session_id.in_(video_session_ids))
            ).all()
            if int(sid) not in sample_with_det_set
        )
    already_selected_sample_ids = sample_with_det_set | set(sample_with_video_ids)

    all_existing_det_ids = select(Detection.id)
    all_existing_sess_ids = select(ProcessingSession.id)
    all_existing_video_ids = select(MediaObject.id).where(MediaObject.media_type == "video")
    missing_video_sess_ids = select(ProcessingSession.id).where(
        ProcessingSession.upload_media_id.is_not(None),
        ~ProcessingSession.upload_media_id.in_(all_existing_video_ids),
    )
    orphan_cond = or_(
        ~DetectionSample.processing_session_id.in_(all_existing_sess_ids),
        DetectionSample.processing_session_id.in_(missing_video_sess_ids),
        (
            DetectionSample.detection_id.is_not(None)
            & ~DetectionSample.detection_id.in_(all_existing_det_ids)
        ),
        (
            DetectionSample.kind.in_(("candidate", "uncertain"))
            & DetectionSample.detection_id.is_(None)
        ),
    )
    sample_orphaned_ids = sorted(
        int(sid)
        for sid in db.scalars(select(DetectionSample.id).where(orphan_cond)).all()
        if int(sid) not in already_selected_sample_ids
    )
    samples_to_delete_counts = {
        "with_detections": len(sample_with_det_ids),
        "with_video": len(sample_with_video_ids),
        "orphaned": len(sample_orphaned_ids),
        "total": len(sample_with_det_ids) + len(sample_with_video_ids) + len(sample_orphaned_ids),
    }

    _check_stop(stop_event)
    audit_expired_count = int(
        db.scalar(select(func.count(AuditLog.id)).where(AuditLog.event_time <= aud_cut)) or 0
    )
    alerts_expired_count = (
        int(db.scalar(select(func.count(Alert.id)).where(Alert.created_at <= alerts_cut)) or 0)
        if alerts_cut is not None
        else 0
    )
    exports_expired_count = (
        int(db.scalar(select(func.count(ReportExport.id)).where(ReportExport.created_at <= exports_cut)) or 0)
        if exports_cut is not None
        else 0
    )

    reclaimable_bytes = (
        sum(x[2] for x in ev_unverified_ids)
        + sum(x[2] for x in ev_verified_ids)
        + sum(x[2] for x in ev_rejected_ids)
        + sum(x[2] for x in expired_det_media_items)
        + sum(x[2] for x in expired_video_items)
    )

    return {
        "evaluated_at": to_utc_iso(ref_now),
        "cutoffs": {
            "evidence_unverified": to_utc_iso(unv_cut),
            "evidence_verified": to_utc_iso(ver_cut),
            "evidence_rejected": to_utc_iso(rej_cut),
            "uploaded_video": to_utc_iso(vid_cut),
            "detections": to_utc_iso(det_cut) if det_cut is not None else None,
            "audit_log": to_utc_iso(aud_cut),
            "alerts": to_utc_iso(alerts_cut) if alerts_cut is not None else None,
            "report_exports": to_utc_iso(exports_cut) if exports_cut is not None else None,
        },
        "counts": {
            "evidence_unverified": len(ev_unverified_ids),
            "evidence_verified": len(ev_verified_ids),
            "evidence_rejected": len(ev_rejected_ids),
            "uploaded_videos": len(expired_video_items),
            "detections": len(expired_det_ids),
            "samples_to_delete": samples_to_delete_counts,
            "audit_logs": audit_expired_count,
            "alerts": alerts_expired_count,
            "report_exports": exports_expired_count,
        },
        "reclaimable_bytes": reclaimable_bytes,
        "_targets": {
            "evidence_unverified": ev_unverified_ids,
            "evidence_verified": ev_verified_ids,
            "evidence_rejected": ev_rejected_ids,
            "expired_detections": expired_det_ids,
            "expired_detection_media": expired_det_media_items,
            "uploaded_videos": expired_video_items,
            "video_session_ids": video_session_ids,
            "samples_with_detections": sample_with_det_ids,
            "samples_with_video": sample_with_video_ids,
            "samples_orphaned": sample_orphaned_ids,
            "audit_cutoff": aud_cut,
            "alerts_cutoff": alerts_cut,
            "report_exports_cutoff": exports_cut,
        },
    }


def evaluate_retention_dry_run_sync(
    db: Session,
    *,
    settings: Settings,
    actor: User | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    ref_now = ensure_utc(now) or utc_now()
    policy = get_retention_policy_sync(db, settings)
    plan = _find_retention_targets(db, policy, now=ref_now)
    counts = dict(plan["counts"])

    def _record_dry_run(session: Session) -> RetentionRun:
        run = RetentionRun(
            run_type="dry_run",
            triggered_by=actor.id if actor else None,
            started_at=ref_now,
            ended_at=utc_now(),
            status="completed",
            candidates_json={**counts, "reclaimable_bytes": plan["reclaimable_bytes"]},
            purged_counts_json={"media_files_purged": 0, "audit_logs_deleted": 0},
            dry_run=True,
            created_at=ref_now,
        )
        session.add(run)
        if actor is not None:
            record_audit_log(
                session,
                user_id=actor.id,
                action="retention_dry_run",
                entity_type="retention_run",
                entity_id=None,
                details={**counts, "reclaimable_bytes": plan["reclaimable_bytes"]},
            )
        session.flush()
        return run

    run = run_with_sqlite_retry(db, _record_dry_run, immediate=True)
    return {
        "run_id": run.id,
        "dry_run": True,
        "evaluated_at": plan["evaluated_at"],
        "cutoffs": plan["cutoffs"],
        "policy": policy,
        "candidates": counts,
        "reclaimable_bytes": plan["reclaimable_bytes"],
    }


def purge_pending_media_sync(
    db: Session,
    store: MediaStore,
    *,
    media_ids: Sequence[int] | None = None,
    limit: int = 500,
    stop_event: threading.Event | None = None,
    write_max_retries: int | None = None,
) -> dict[str, int]:
    """Two-phase physical file delete before SQLite MediaObject row deletion."""
    if stop_event is not None and stop_event.is_set():
        return {"attempted": 0, "purged": 0, "failed": 0, "bytes_freed": 0}
    stmt = (
        select(MediaObject)
        .where(MediaObject.delete_state.in_(("pending", "failed")))
        .order_by(MediaObject.deleted_at.asc(), MediaObject.id.asc())
        .limit(max(1, int(limit)))
    )
    if media_ids is not None:
        id_list = [int(x) for x in media_ids]
        if not id_list:
            return {"attempted": 0, "purged": 0, "failed": 0, "bytes_freed": 0}
        stmt = (
            select(MediaObject)
            .where(MediaObject.id.in_(id_list), MediaObject.delete_state.in_(("pending", "failed")))
            .order_by(MediaObject.id.asc())
        )

    pending_rows = [
        (int(mo.id), str(mo.media_type), str(mo.storage_key), int(mo.size_bytes or 0), mo.metadata_json)
        for mo in db.scalars(stmt).all()
    ]
    # Ensure read snapshot closes before file unlink & subsequent write transaction
    if db.in_transaction():
        db.commit()

    purged = 0
    failed = 0
    bytes_freed = 0
    unlinked_rows: list[tuple[int, int]] = []
    failed_ids: list[int] = []

    for m_id, media_type, storage_key, size_bytes, metadata_json in pending_rows:
        if stop_event is not None and stop_event.is_set():
            break

        # Phase 1 (outside any DB lock): physically unlink file via MediaStore FIRST
        file_removed_ok = False
        kind = media_type
        if media_type == "legacy_asset":
            try:
                validate_storage_key(storage_key)
                legacy_subdir = (
                    metadata_json.get("legacy_subdir") if isinstance(metadata_json, dict) else None
                )
                if isinstance(legacy_subdir, str) and re.fullmatch(r"[a-z0-9_]{1,32}", legacy_subdir):
                    root_dir = Path(store.dir_for("video")).parent.resolve()
                    legacy_dir = (root_dir / legacy_subdir).resolve()
                    target_path = (legacy_dir / storage_key).resolve()
                    if legacy_dir.parent == root_dir and target_path.parent == legacy_dir:
                        target_path.unlink(missing_ok=True)
                file_removed_ok = True
            except InvalidStorageKeyError:
                file_removed_ok = True
            except OSError as exc:
                logger.warning("Failed deleting legacy asset %s (media_id=%s): %s", storage_key, m_id, exc)
                file_removed_ok = False
        else:
            try:
                kind = normalize_media_kind(media_type)
            except ValueError:
                kind = "detection_evidence"
            try:
                store.delete(kind, storage_key)
                file_removed_ok = True
            except InvalidStorageKeyError:
                # Malformed/synthetic test key with no physical path on store -> treat as no physical file to retain
                file_removed_ok = True
            except (MediaStorageError, OSError) as exc:
                logger.warning("Failed deleting media file %s/%s (media_id=%s): %s", kind, storage_key, m_id, exc)
                file_removed_ok = False

        if stop_event is not None and stop_event.is_set() and file_removed_ok is False:
            break

        if not file_removed_ok:
            failed += 1
            failed_ids.append(m_id)
        else:
            unlinked_rows.append((m_id, size_bytes))

    # Persist failed file-unlink states in batch chunks (avoid N separate write TXs).
    for offset in range(0, len(failed_ids), 400):
        chunk = failed_ids[offset : offset + 400]

        def _mark_failed_batch(session: Session, mids: list[int] = chunk) -> None:
            session.execute(update(MediaObject).where(MediaObject.id.in_(mids)).values(delete_state="failed"))
            session.flush()

        try:
            run_with_sqlite_retry(
                db,
                _mark_failed_batch,
                max_retries=write_max_retries,
                immediate=True,
                stop_event=stop_event,
            )
        except WorkerStoppedError:
            break
        except Exception:
            logger.exception("Unable to record failed purge state for media batch size=%s", len(chunk))

    # Phase 2: confirmed unlinked -> batch delete unreferenced MediaObject rows cleanly (and soft-mark restricted ones).
    for offset in range(0, len(unlinked_rows), 500):
        if stop_event is not None and stop_event.is_set():
            break
        chunk = unlinked_rows[offset : offset + 500]
        chunk_ids = [mid for mid, _sz in chunk]
        chunk_bytes = sum(sz for _mid, sz in chunk)

        def _delete_batch(session: Session, mids: list[int] = chunk_ids) -> None:
            enforce_secure_delete(session)
            ref_ids: set[int] = set()
            ref_ids.update(
                int(x) for x in session.scalars(select(Detection.media_id).where(Detection.media_id.in_(mids))).all() if x is not None
            )
            ref_ids.update(
                int(x) for x in session.scalars(select(VideoSource.upload_media_id).where(VideoSource.upload_media_id.in_(mids))).all() if x is not None
            )
            ref_ids.update(
                int(x)
                for x in session.scalars(
                    select(ProcessingSession.upload_media_id).where(ProcessingSession.upload_media_id.in_(mids))
                ).all()
                if x is not None
            )
            ref_ids.update(
                int(x)
                for x in session.scalars(select(FaceEmbedding.source_media_id).where(FaceEmbedding.source_media_id.in_(mids))).all()
                if x is not None
            )
            del_ids = [mid for mid in mids if mid not in ref_ids]
            if ref_ids:
                session.execute(
                    update(MediaObject)
                    .where(MediaObject.id.in_(sorted(ref_ids)))
                    .values(delete_state="purged", is_active=False)
                )
            if del_ids:
                session.execute(delete(MediaObject).where(MediaObject.id.in_(del_ids)))
            session.flush()

        try:
            run_with_sqlite_retry(
                db,
                _delete_batch,
                max_retries=write_max_retries,
                immediate=True,
                stop_event=stop_event,
            )
            purged += len(chunk)
            bytes_freed += chunk_bytes
        except WorkerStoppedError:
            break
        except Exception:
            failed += len(chunk)
            logger.exception("Failed deleting MediaObject batch (size=%s) after file removal", len(chunk))

    if purged > 0:
        from app.services.thumb_cache import get_thumb_cache  # noqa: PLC0415

        get_thumb_cache().clear()

    return {
        "attempted": len(pending_rows),
        "purged": purged,
        "failed": failed,
        "bytes_freed": bytes_freed,
    }


def execute_retention_sync(
    db: Session,
    *,
    settings: Settings,
    store: MediaStore,
    actor: User | None = None,
    confirm_phrase: str | None = None,
    now: datetime | None = None,
    source: str = "execute",
    run_purge: bool = True,
    stop_event: threading.Event | None = None,
    write_max_retries: int | None = None,
) -> dict[str, Any]:
    if source != "scheduled" and (confirm_phrase or "").strip() != "RUN RETENTION":
        raise AppError(
            422,
            "CONFIRMATION_REQUIRED",
            'Type exact confirmation phrase "RUN RETENTION" before executing destructive retention.',
            {"confirm_phrase": 'Must equal "RUN RETENTION".'},
        )

    _check_stop(stop_event)
    ref_now = ensure_utc(now) or utc_now()
    policy = get_retention_policy_sync(db, settings)
    plan = _find_retention_targets(db, policy, now=ref_now, stop_event=stop_event)
    targets = plan["_targets"]
    counts = dict(plan["counts"])

    marked_media_ids: list[int] = []
    tx_purged_counts: dict[str, Any] = {}

    def _mark_expired_tx(session: Session) -> int:
        tx_now = utc_now()
        local_marked: list[int] = []

        # Evidence crops: mark MediaObject pending, clear Detection.media_id, set evidence_state='purged'
        ev_groups = (
            ("retention_evidence_pending", targets["evidence_unverified"]),
            ("retention_evidence_verified", targets["evidence_verified"]),
            ("retention_evidence_rejected", targets["evidence_rejected"]),
        )
        for reason_tag, items in ev_groups:
            if not items:
                continue
            det_ids = [x[0] for x in items]
            media_ids = [x[1] for x in items]
            session.execute(
                update(Detection)
                .where(Detection.id.in_(det_ids))
                .values(media_id=None, evidence_state="purged", updated_at=tx_now)
            )
            session.execute(
                update(MediaObject)
                .where(MediaObject.id.in_(media_ids), MediaObject.delete_state == "active")
                .values(
                    delete_state="pending",
                    is_active=False,
                    deleted_at=tx_now,
                    purge_reason=reason_tag,
                )
            )
            local_marked.extend(media_ids)

        # Expired detection rows (0 = keep; when enabled, deletes detections + their samples in same tx)
        exp_det_ids = list(targets["expired_detections"])
        exp_det_media_ids = [x[1] for x in targets["expired_detection_media"]]
        samples_with_det_deleted = 0
        detections_deleted = 0
        if exp_det_ids:
            if targets["samples_with_detections"]:
                s_det_res = session.execute(
                    delete(DetectionSample).where(DetectionSample.id.in_(targets["samples_with_detections"]))
                )
                samples_with_det_deleted = int(s_det_res.rowcount or 0)
            session.execute(delete(Alert).where(Alert.detection_id.in_(exp_det_ids)))
            session.execute(delete(DetectionReview).where(DetectionReview.detection_id.in_(exp_det_ids)))
            session.execute(delete(TrackEvent).where(TrackEvent.detection_id.in_(exp_det_ids)))
            det_del_res = session.execute(delete(Detection).where(Detection.id.in_(exp_det_ids)))
            detections_deleted = int(det_del_res.rowcount or 0)
            if exp_det_media_ids:
                session.execute(
                    update(MediaObject)
                    .where(MediaObject.id.in_(exp_det_media_ids), MediaObject.delete_state == "active")
                    .values(
                        delete_state="pending",
                        is_active=False,
                        deleted_at=tx_now,
                        purge_reason="retention_detection",
                    )
                )
                local_marked.extend(exp_det_media_ids)

        # Old uploaded videos & already-removed videos: delete bound session samples & detach before pending mark
        samples_with_video_deleted = 0
        if targets["samples_with_video"]:
            s_vid_res = session.execute(
                delete(DetectionSample).where(DetectionSample.id.in_(targets["samples_with_video"]))
            )
            samples_with_video_deleted = int(s_vid_res.rowcount or 0)
        if targets["video_session_ids"]:
            session.execute(
                update(ProcessingSession)
                .where(ProcessingSession.id.in_(targets["video_session_ids"]))
                .values(upload_media_id=None)
            )

        vid_items = targets["uploaded_videos"]
        if vid_items:
            vid_media_ids = [x[0] for x in vid_items]
            cam_ids = sorted({x[1] for x in vid_items if x[1] is not None})
            session.execute(
                update(VideoSource)
                .where(VideoSource.upload_media_id.in_(vid_media_ids))
                .values(upload_media_id=None)
            )
            if cam_ids:
                session.execute(
                    update(Camera)
                    .where(Camera.id.in_(cam_ids), Camera.status != "disabled")
                    .values(
                        status="configured",
                        last_test_message="Uploaded video purged per retention policy",
                        updated_at=tx_now,
                    )
                )
            session.execute(
                update(MediaObject)
                .where(MediaObject.id.in_(vid_media_ids), MediaObject.delete_state == "active")
                .values(
                    delete_state="pending",
                    is_active=False,
                    deleted_at=tx_now,
                    purge_reason="retention_uploaded_video",
                )
            )
            local_marked.extend(vid_media_ids)

        # Orphaned samples (missing detection or missing/dead session)
        samples_orphaned_deleted = 0
        if targets["samples_orphaned"]:
            s_orp_res = session.execute(
                delete(DetectionSample).where(DetectionSample.id.in_(targets["samples_orphaned"]))
            )
            samples_orphaned_deleted = int(s_orp_res.rowcount or 0)
        samples_deleted_total = (
            samples_with_det_deleted + samples_with_video_deleted + samples_orphaned_deleted
        )

        # Expired audit logs, alerts & report exports (0 = keep)
        aud_res = session.execute(
            delete(AuditLog).where(AuditLog.event_time <= targets["audit_cutoff"])
        )
        audit_deleted = int(aud_res.rowcount or 0)
        alerts_deleted = 0
        if targets["alerts_cutoff"] is not None:
            al_res = session.execute(delete(Alert).where(Alert.created_at <= targets["alerts_cutoff"]))
            alerts_deleted = int(al_res.rowcount or 0)
        exports_deleted = 0
        if targets["report_exports_cutoff"] is not None:
            exp_res = session.execute(
                delete(ReportExport).where(ReportExport.created_at <= targets["report_exports_cutoff"])
            )
            exports_deleted = int(exp_res.rowcount or 0)

        run_row = RetentionRun(
            run_type="scheduled" if source == "scheduled" else "execute",
            triggered_by=actor.id if actor else None,
            started_at=ref_now,
            ended_at=tx_now,
            status="completed",
            candidates_json={**counts, "reclaimable_bytes": plan["reclaimable_bytes"]},
            purged_counts_json={
                "media_marked_pending": len(local_marked),
                "detections_deleted": detections_deleted,
                "samples_deleted": samples_deleted_total,
                "samples_deleted_by_reason": {
                    "with_detections": samples_with_det_deleted,
                    "with_video": samples_with_video_deleted,
                    "orphaned": samples_orphaned_deleted,
                },
                "audit_logs_deleted": audit_deleted,
                "alerts_deleted": alerts_deleted,
                "report_exports_deleted": exports_deleted,
                "media_files_purged": 0,
                "media_files_failed": 0,
            },
            dry_run=False,
            created_at=ref_now,
        )
        session.add(run_row)
        session.flush()

        record_audit_log(
            session,
            user_id=actor.id if actor else None,
            action="retention_executed",
            entity_type="retention_run",
            entity_id=run_row.id,
            details={
                "source": source,
                "media_marked_pending": len(local_marked),
                "detections_deleted": detections_deleted,
                "samples_deleted": samples_deleted_total,
                "samples_deleted_with_detections": samples_with_det_deleted,
                "samples_deleted_with_video": samples_with_video_deleted,
                "samples_deleted_orphaned": samples_orphaned_deleted,
                "audit_logs_deleted": audit_deleted,
                "alerts_deleted": alerts_deleted,
                "report_exports_deleted": exports_deleted,
                **counts,
            },
        )
        marked_media_ids.extend(local_marked)
        tx_purged_counts.update(run_row.purged_counts_json or {})
        session.flush()
        return run_row.id

    run_id = run_with_sqlite_retry(
        db,
        _mark_expired_tx,
        max_retries=write_max_retries,
        immediate=True,
        stop_event=stop_event,
    )

    purge_res = {"attempted": 0, "purged": 0, "failed": 0, "bytes_freed": 0}
    if run_purge and not (stop_event is not None and stop_event.is_set()):
        purge_res = purge_pending_media_sync(
            db,
            store,
            stop_event=stop_event,
            write_max_retries=write_max_retries,
        )

        def _update_run_outcome(session: Session) -> None:
            run_obj = session.get(RetentionRun, run_id)
            if run_obj is not None:
                summary = dict(run_obj.purged_counts_json or {})
                summary["media_files_purged"] = int(purge_res["purged"])
                summary["media_files_failed"] = int(purge_res["failed"])
                summary["bytes_freed"] = int(purge_res["bytes_freed"])
                run_obj.purged_counts_json = summary
                run_obj.ended_at = utc_now()
                if int(purge_res["failed"]) > 0:
                    run_obj.status = "failed"
                    run_obj.error_message = f"{purge_res['failed']} media file(s) failed physical deletion; queued for retry."
                tx_purged_counts.update(summary)
                session.flush()

        run_with_sqlite_retry(
            db,
            _update_run_outcome,
            max_retries=write_max_retries,
            immediate=True,
            stop_event=stop_event,
        )

    from app.services.thumb_cache import get_thumb_cache  # noqa: PLC0415

    get_thumb_cache().clear()
    return {
        "run_id": run_id,
        "dry_run": False,
        "executed_at": to_utc_iso(ref_now),
        "policy": policy,
        "candidates": counts,
        "purged_counts": tx_purged_counts,
        "reclaimable_bytes": plan["reclaimable_bytes"],
        "purge_result": purge_res,
    }


def get_purge_backlog_summary_sync(db: Session, *, overdue_hours: int = 24) -> dict[str, Any]:
    now = utc_now()
    overdue_cutoff = now - timedelta(hours=max(1, int(overdue_hours)))
    pending_count = int(
        db.scalar(select(func.count(MediaObject.id)).where(MediaObject.delete_state == "pending")) or 0
    )
    failed_count = int(
        db.scalar(select(func.count(MediaObject.id)).where(MediaObject.delete_state == "failed")) or 0
    )
    overdue_pending_count = int(
        db.scalar(
            select(func.count(MediaObject.id)).where(
                MediaObject.delete_state.in_(("pending", "failed")),
                MediaObject.deleted_at.is_not(None),
                MediaObject.deleted_at <= overdue_cutoff,
            )
        )
        or 0
    )
    last_run = db.scalar(select(RetentionRun).order_by(RetentionRun.id.desc()).limit(1))
    return {
        "pending_purge_count": pending_count,
        "failed_purge_count": failed_count,
        "overdue_pending_count": overdue_pending_count,
        "last_run": (
            {
                "id": last_run.id,
                "run_type": last_run.run_type,
                "status": last_run.status,
                "dry_run": bool(last_run.dry_run),
                "started_at": to_utc_iso(last_run.started_at),
                "ended_at": to_utc_iso(last_run.ended_at),
                "candidates": dict(last_run.candidates_json or {}),
                "purged_counts": dict(last_run.purged_counts_json or {}),
                "error_message": last_run.error_message,
            }
            if last_run is not None
            else None
        ),
    }


class RetentionWorker:
    """Background worker reconciling pending media purges and running optional scheduled retention."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        store: MediaStore,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._store = store
        self._stop_event = asyncio.Event()
        self._thread_stop_event = threading.Event()
        self._executor: OwnedDaemonExecutor | None = None
        self._task: asyncio.Task[Any] | None = None
        self._last_policy_run_utc: datetime | None = None

    @property
    def stop_event(self) -> threading.Event:
        return self._thread_stop_event

    def _ensure_executor(self) -> OwnedDaemonExecutor:
        if self._executor is None or self._executor.is_shutdown:
            self._executor = OwnedDaemonExecutor(
                max_workers=1,
                thread_name_prefix="publivex-retention",
            )
        return self._executor

    def reconcile_on_startup(self) -> dict[str, int]:
        with self._session_factory() as db:
            with short_sqlite_busy_timeout(db, 500):
                return purge_pending_media_sync(
                    db,
                    self._store,
                    stop_event=self._thread_stop_event,
                    write_max_retries=1,
                )

    async def reconcile_on_startup_async(self) -> dict[str, int]:
        if self._thread_stop_event.is_set():
            return {"attempted": 0, "purged": 0, "failed": 0, "bytes_freed": 0}
        return await self._ensure_executor().run(self.reconcile_on_startup)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._thread_stop_event.clear()
            self._ensure_executor()
            self._task = asyncio.create_task(self._loop(), name="publivex-retention-worker")

    async def stop(self) -> None:
        await stop_cooperative_worker(
            stop_event=self._thread_stop_event,
            async_stop_event=self._stop_event,
            task=self._task,
            executor=self._executor,
            grace_seconds=0.75,
            cancel_timeout=0.5,
        )
        self._task = None
        self._executor = None

    async def _loop(self) -> None:
        interval_s = max(5, int(self._settings.RETENTION_PURGE_INTERVAL_SECONDS))
        try:
            while not self._thread_stop_event.is_set():
                if await sleep_with_stop_event(self._stop_event, self._thread_stop_event, interval_s):
                    break
                if self._thread_stop_event.is_set():
                    break
                try:
                    await self._ensure_executor().run(self._tick_sync)
                except WorkerStoppedError:
                    break
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Retention background tick failed cleanly.")
        except asyncio.CancelledError:
            raise

    def _tick_sync(self) -> None:
        if self._thread_stop_event.is_set():
            return
        with self._session_factory() as db:
            with short_sqlite_busy_timeout(db, 500):
                purge_pending_media_sync(
                    db,
                    self._store,
                    stop_event=self._thread_stop_event,
                    write_max_retries=1,
                )
                if self._thread_stop_event.is_set():
                    return
                policy = get_retention_policy_sync(db, self._settings)
                if not bool(policy.get("autorun", False)) or self._thread_stop_event.is_set():
                    return
                hours = max(1, int(policy.get("interval_hours", 24)))
                now = utc_now()
                last_exec = db.scalar(
                    select(RetentionRun)
                    .where(RetentionRun.dry_run.is_(False), RetentionRun.run_type.in_(("execute", "scheduled")))
                    .order_by(RetentionRun.id.desc())
                    .limit(1)
                )
                anchor = ensure_utc(last_exec.started_at) if last_exec is not None else self._last_policy_run_utc
                if (anchor is None or (now - anchor) >= timedelta(hours=hours)) and not self._thread_stop_event.is_set():
                    self._last_policy_run_utc = now
                    execute_retention_sync(
                        db,
                        settings=self._settings,
                        store=self._store,
                        actor=None,
                        source="scheduled",
                        run_purge=True,
                        stop_event=self._thread_stop_event,
                        write_max_retries=1,
                    )
