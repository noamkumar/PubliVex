from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import logging
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.auth.access import HUMAN_VERIFICATION_NOTICE
from app.config import Settings
from app.database.backend import (
    begin_write as immediate_transaction,
    short_sqlite_busy_timeout,
    write_with_retry as run_with_sqlite_retry,
)
from app.database.base import ensure_utc, to_utc_iso, utc_now
from app.errors import AppError
from app.models.camera import Camera
from app.models.detection import Detection
from app.models.facility import Facility, Location
from app.models.mobile import StreamSession
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.models.user import User
from app.services.audit_service import record_audit_log
from app.services.background_worker import (
    OwnedDaemonExecutor,
    WorkerStoppedError,
    sleep_with_stop_event,
    stop_cooperative_worker,
)
from app.services.facility_service import build_location_path
from app.services.source_labels import derive_detection_source, format_camera_snapshot_label, normalize_source_filter
from app.services.timezone_utils import format_local_display, format_local_iso

logger = logging.getLogger(__name__)

INTENTIONAL_STOP_REASONS = frozenset(
    {
        "operator_stop",
        "user_stopped",
        "camera_disabled",
        "eof",
        "server_shutdown",
        "session_replaced",
        "authorization_ended",
        "camera_deleted",
    }
)


def _format_detection_ref(detection_id: int | None) -> str | None:
    if detection_id is None:
        return None
    return f"DET-{int(detection_id):06d}"


def _build_camera_meta_maps(db: Session) -> tuple[dict[int, Camera], dict[int, Facility], dict[int, Location]]:
    cams = {c.id: c for c in db.scalars(select(Camera)).all()}
    facs = {f.id: f for f in db.scalars(select(Facility)).all()}
    locs = {loc.id: loc for loc in db.scalars(select(Location)).all()}
    return cams, facs, locs


def _camera_context(
    camera_id: int,
    cams: dict[int, Camera],
    facs: dict[int, Facility],
    locs: dict[int, Location],
    detection: Detection | None = None,
) -> dict[str, Any]:
    cam = cams.get(camera_id)
    det_sess = getattr(detection, "processing_session", None) if detection is not None else None
    src_type = (det_sess.source_type if det_sess is not None else None) or (cam.source_type if cam is not None else None)
    src_mode = (det_sess.source_mode if det_sess is not None else None) or (cam.source_mode if cam is not None else None)
    _, src_label = derive_detection_source(src_type, src_mode)
    if cam is not None and getattr(cam, "deleted_at", None) is None:
        loc = locs.get(cam.location_id)
        fac = facs.get(loc.facility_id) if loc is not None else None
        loc_path = build_location_path(loc, locs, fac.name) if (loc is not None and fac is not None) else ""
        return {
            "camera_code": cam.camera_code,
            "camera_name": cam.name,
            "camera_deleted": False,
            "facility_name": fac.name if fac else "",
            "location_path": loc_path or (loc.name if loc else ""),
            "source_type": src_type,
            "source_mode": src_mode,
            "source_label": src_label,
        }
    if detection is not None or cam is not None:
        cam_code_disp, cam_name_disp, cam_deleted = format_camera_snapshot_label(
            camera=cam,
            code_snapshot=detection.camera_code_snapshot if detection is not None else None,
            name_snapshot=detection.camera_name_snapshot if detection is not None else None,
        )
        return {
            "camera_code": cam_code_disp,
            "camera_name": cam_name_disp,
            "camera_deleted": cam_deleted,
            "facility_name": detection.facility_snapshot if detection is not None else "",
            "location_path": detection.location_path_snapshot if detection is not None else "",
            "source_type": src_type,
            "source_mode": src_mode,
            "source_label": src_label,
        }
    return {
        "camera_code": f"CAM-{camera_id}",
        "camera_name": f"Camera {camera_id} (deleted camera)",
        "camera_deleted": True,
        "facility_name": "",
        "location_path": "",
        "source_type": src_type,
        "source_mode": src_mode,
        "source_label": src_label,
    }


def build_ws_notification_alert_payload(
    alert: Alert,
    *,
    camera_ctx: dict[str, Any],
) -> dict[str, Any]:
    """Generic privacy-safe alert payload for WebSocket notifications (NO name, case_ref, score, photo)."""
    src_mode = camera_ctx.get("source_mode")
    return {
        "id": alert.id,
        "alert_type": alert.alert_type,
        "priority": alert.priority,
        "status": alert.status,
        "resolution": alert.resolution,
        "occurrence_count": int(alert.occurrence_count or 1),
        "camera_id": alert.camera_id,
        "camera_code": camera_ctx.get("camera_code", ""),
        "camera_name": camera_ctx.get("camera_name", ""),
        "camera_deleted": bool(camera_ctx.get("camera_deleted", False)),
        "location_path": camera_ctx.get("location_path", ""),
        "source_type": camera_ctx.get("source_type"),
        "source_mode": src_mode,
        "source_label": camera_ctx.get("source_label") or "Unknown source",
        "suppress_live_toast": bool(str(src_mode or "").upper() == "RECORDED"),
        "detection_id": alert.detection_id,
        "detection_ref": _format_detection_ref(alert.detection_id),
        "created_at": to_utc_iso(alert.created_at),
        "last_occurrence_at": to_utc_iso(alert.last_occurrence_at or alert.created_at),
        "updated_at": to_utc_iso(alert.updated_at),
    }


def build_ws_detection_created_payload(
    *,
    detection_id: int,
    camera_id: int,
    camera_code: str,
    camera_name: str,
    location_path: str,
    event_time: datetime | None,
    priority: str,
    source_type: str | None = None,
    source_mode: str | None = None,
    source_label: str | None = None,
) -> dict[str, Any]:
    """Privacy-safe detection_created message for /ws/notifications (NO name, case_ref, score, photo)."""
    if source_label is None:
        _, source_label = derive_detection_source(source_type, source_mode)
    return {
        "type": "detection_created",
        "detection_id": int(detection_id),
        "detection_ref": _format_detection_ref(detection_id),
        "camera_id": int(camera_id),
        "camera_code": camera_code,
        "camera_name": camera_name,
        "location_path": location_path,
        "source_type": source_type,
        "source_mode": source_mode,
        "source_label": source_label,
        "suppress_live_toast": bool(str(source_mode or "").upper() == "RECORDED"),
        "event_time": to_utc_iso(event_time),
        "priority": priority,
    }


def serialize_alert(
    alert: Alert,
    *,
    cams: dict[int, Camera],
    facs: dict[int, Facility],
    locs: dict[int, Location],
    zi: ZoneInfo = ZoneInfo("UTC"),
    tz_name: str = "UTC",
    unacked_warn_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, Any]:
    ref_now = ensure_utc(now) or utc_now()
    ctx = _camera_context(alert.camera_id, cams, facs, locs, alert.detection)
    created_utc = ensure_utc(alert.created_at) or ref_now
    age_s = max(0.0, (ref_now - created_utc).total_seconds())
    is_unacked = alert.status == "open"
    is_unacked_warn = bool(is_unacked and alert.alert_type == "potential_match" and age_s >= float(unacked_warn_seconds))

    det_status = alert.detection.review_status if alert.detection is not None else None
    ack_username = alert.acknowledger.username if getattr(alert, "acknowledger", None) is not None else None
    res_username = alert.resolver.username if getattr(alert, "resolver", None) is not None else None

    return {
        "id": alert.id,
        "alert_type": alert.alert_type,
        "priority": alert.priority,
        "severity": alert.severity,
        "status": alert.status,
        "resolution": alert.resolution,
        "detection_id": alert.detection_id,
        "detection_ref": _format_detection_ref(alert.detection_id),
        "detection_review_status": det_status,
        "camera_id": alert.camera_id,
        "camera_code": ctx["camera_code"],
        "camera_name": ctx["camera_name"],
        "camera_deleted": bool(ctx.get("camera_deleted", False)),
        "facility_name": ctx["facility_name"],
        "location_path": ctx["location_path"],
        "source_type": ctx.get("source_type"),
        "source_mode": ctx.get("source_mode"),
        "source_label": ctx.get("source_label") or "Unknown source",
        "suppress_live_toast": bool(str(ctx.get("source_mode") or "").upper() == "RECORDED"),
        "person_id": alert.person_id,
        "dedup_key": alert.dedup_key,
        "occurrence_count": int(alert.occurrence_count or 1),
        "last_occurrence_at": to_utc_iso(alert.last_occurrence_at or alert.created_at),
        "last_occurrence_local": format_local_display(alert.last_occurrence_at or alert.created_at, zi, tz_name),
        "payload_json": dict(alert.payload_json or {}),
        "acknowledged_by": alert.acknowledged_by,
        "acknowledged_by_username": ack_username,
        "acknowledged_at": to_utc_iso(alert.acknowledged_at),
        "resolved_by": alert.resolved_by,
        "resolved_by_username": res_username,
        "resolved_at": to_utc_iso(alert.resolved_at),
        "notes": alert.notes,
        "age_seconds": round(age_s, 1),
        "is_unacked_warn": is_unacked_warn,
        "timezone": tz_name,
        "created_at": to_utc_iso(alert.created_at),
        "created_at_local": format_local_iso(alert.created_at, zi),
        "created_at_display": format_local_display(alert.created_at, zi, tz_name),
        "updated_at": to_utc_iso(alert.updated_at),
    }


def list_alerts_sync(
    db: Session,
    *,
    alert_type: str | None = None,
    status: str | None = None,
    priority: str | None = None,
    camera_id: int | None = None,
    from_dt: datetime | None = None,
    to_dt: datetime | None = None,
    zi: ZoneInfo = ZoneInfo("UTC"),
    tz_name: str = "UTC",
    unacked_warn_seconds: int = 300,
    page: int = 1,
    page_size: int = 50,
    now: datetime | None = None,
    scope: Any = None,
) -> dict[str, Any]:
    stmt = (
        select(Alert)
        .options(
            joinedload(Alert.detection).joinedload(Detection.processing_session),
            joinedload(Alert.acknowledger),
            joinedload(Alert.resolver),
        )
    )
    count_stmt = select(func.count(Alert.id))

    filters: list[Any] = []
    if scope is not None and not scope.is_all:
        filters.append(scope.predicate(Alert.camera_id))
    if alert_type and alert_type != "all":
        filters.append(Alert.alert_type == alert_type)
    if status and status != "all":
        filters.append(Alert.status == status)
    if priority and priority != "all":
        filters.append(Alert.priority == priority)
    if camera_id is not None:
        filters.append(Alert.camera_id == int(camera_id))
    if from_dt is not None:
        filters.append(Alert.created_at >= from_dt)
    if to_dt is not None:
        filters.append(Alert.created_at <= to_dt)

    if filters:
        stmt = stmt.where(*filters)
        count_stmt = count_stmt.where(*filters)

    total = int(db.scalar(count_stmt) or 0)
    offset = max(0, (page - 1) * page_size)
    rows = list(
        db.scalars(
            stmt.order_by(Alert.created_at.desc(), Alert.id.desc()).offset(offset).limit(page_size)
        )
        .unique()
        .all()
    )
    cams, facs, locs = _build_camera_meta_maps(db)
    ref_now = ensure_utc(now) or utc_now()
    items = [
        serialize_alert(
            a,
            cams=cams,
            facs=facs,
            locs=locs,
            zi=zi,
            tz_name=tz_name,
            unacked_warn_seconds=unacked_warn_seconds,
            now=ref_now,
        )
        for a in rows
    ]
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "timezone": tz_name,
    }


def get_alert_detail_sync(
    db: Session,
    *,
    alert_id: int,
    zi: ZoneInfo = ZoneInfo("UTC"),
    tz_name: str = "UTC",
    unacked_warn_seconds: int = 300,
    now: datetime | None = None,
    scope: Any = None,
) -> dict[str, Any]:
    row = db.scalar(
        select(Alert)
        .options(
            joinedload(Alert.detection).joinedload(Detection.processing_session),
            joinedload(Alert.acknowledger),
            joinedload(Alert.resolver),
        )
        .where(Alert.id == alert_id)
    )
    if row is None or (scope is not None and not scope.allows(row.camera_id)):
        raise AppError(404, "ALERT_NOT_FOUND", "Alert not found.")
    cams, facs, locs = _build_camera_meta_maps(db)
    return serialize_alert(
        row,
        cams=cams,
        facs=facs,
        locs=locs,
        zi=zi,
        tz_name=tz_name,
        unacked_warn_seconds=unacked_warn_seconds,
        now=now,
    )


def _upsert_potential_match_alert_in_session(
    session: Session,
    *,
    det: Detection,
    settings: Settings,
    now: datetime | None = None,
) -> tuple[str, Alert]:
    """Create or cooldown-group a potential_match alert inside the caller's active transaction."""
    ref_now = ensure_utc(now) or utc_now()
    det_created = ensure_utc(det.created_at) or ref_now
    is_elevated = bool(det.uncertain or det.ambiguous or det.track_conflict)
    priority = "elevated" if is_elevated else "normal"
    severity = "high" if is_elevated else "medium"
    dedup_key = (
        f"potential_match:{det.person_id}:{det.camera_id}"
        if det.person_id is not None
        else f"potential_match:det:{det.id}"
    )
    cooldown_s = float(settings.ALERT_COOLDOWN_SECONDS)

    # 1) Already alerted for this detection idempotently?
    existing_direct = session.scalar(
        select(Alert).where(Alert.alert_type == "potential_match", Alert.detection_id == det.id)
    )
    if existing_direct is not None:
        return "noop", existing_direct

    # 2) Cooldown grouping window check on (potential_match, person_id, camera_id)
    if cooldown_s > 0.0:
        cutoff = det_created - timedelta(seconds=cooldown_s)
        recent_group = session.scalar(
            select(Alert)
            .where(
                Alert.alert_type == "potential_match",
                Alert.dedup_key == dedup_key,
                Alert.created_at >= cutoff,
            )
            .order_by(Alert.created_at.desc(), Alert.id.desc())
            .limit(1)
        )
        if recent_group is not None:
            payload = dict(recent_group.payload_json or {})
            grouped_ids: list[int] = [int(x) for x in (payload.get("grouped_detection_ids") or [])]
            if det.id in grouped_ids:
                return "noop", recent_group

            grouped_ids.append(int(det.id))
            payload["grouped_detection_ids"] = grouped_ids[-20:]
            payload["grouped_total"] = int(payload.get("grouped_total") or 0) + 1
            recent_group.payload_json = payload
            recent_group.occurrence_count = int(recent_group.occurrence_count or 1) + 1
            recent_group.last_occurrence_at = ref_now
            recent_group.updated_at = ref_now

            # Never reopen a rejected alert within cooldown; escalate only open/acknowledged alerts
            if recent_group.status in {"open", "acknowledged"} and priority == "elevated":
                recent_group.priority = "elevated"
                recent_group.severity = "high"

            record_audit_log(
                session,
                user_id=None,
                action="alert_grouped",
                entity_type="alert",
                entity_id=recent_group.id,
                details={
                    "detection_id": det.id,
                    "camera_id": det.camera_id,
                    "occurrence_count": recent_group.occurrence_count,
                    "kept_rejected_closed": bool(recent_group.resolution == "reviewed_rejected"),
                },
            )
            session.flush()
            return "updated", recent_group

    # 3) Create new open alert (or resolved if detection was already reviewed)
    initial_status = "open"
    initial_resolution = None
    resolved_at = None
    if det.review_status == "verified":
        initial_status = "resolved"
        initial_resolution = "reviewed_verified"
        resolved_at = det.reviewed_at or ref_now
    elif det.review_status == "rejected":
        initial_status = "resolved"
        initial_resolution = "reviewed_rejected"
        resolved_at = det.reviewed_at or ref_now

    new_alert = Alert(
        detection_id=det.id,
        camera_id=det.camera_id,
        person_id=det.person_id,
        alert_type="potential_match",
        priority=priority,
        severity=severity,
        status=initial_status,
        dedup_key=dedup_key,
        occurrence_count=1,
        last_occurrence_at=det_created,
        payload_json={
            "detection_id": det.id,
            "detection_ref": _format_detection_ref(det.id),
            "grouped_detection_ids": [],
        },
        resolved_at=resolved_at,
        resolution=initial_resolution,
        created_at=det_created,
        updated_at=ref_now,
    )
    session.add(new_alert)
    session.flush()
    record_audit_log(
        session,
        user_id=None,
        action="alert_created",
        entity_type="alert",
        entity_id=new_alert.id,
        details={
            "alert_type": "potential_match",
            "priority": priority,
            "detection_id": det.id,
            "camera_id": det.camera_id,
        },
    )
    session.flush()
    return "created", new_alert


def create_or_group_potential_match_alert_in_savepoint(
    db: Session,
    *,
    det: Detection,
    settings: Settings,
    now: datetime | None = None,
) -> tuple[str, Alert, dict[str, str]]:
    """Create or group a potential_match alert inside the caller transaction using a SQL SAVEPOINT."""
    with db.begin_nested():
        action, alert_obj = _upsert_potential_match_alert_in_session(
            db,
            det=det,
            settings=settings,
            now=now,
        )
    cams, facs, locs = _build_camera_meta_maps(db)
    ctx = _camera_context(det.camera_id, cams, facs, locs, det)
    return action, alert_obj, ctx


def create_or_group_potential_match_alert_sync(
    db: Session,
    *,
    detection_id: int,
    settings: Settings,
    now: datetime | None = None,
) -> tuple[str, Alert, dict[str, str]] | None:
    """Create or cooldown-group a potential_match alert in its own transaction (e.g. reconciliation)."""
    det = db.get(Detection, detection_id)
    if det is None:
        return None

    def _tx(session: Session) -> tuple[str, int]:
        det_row = session.get(Detection, detection_id)
        if det_row is None:
            raise LookupError("Detection disappeared before alert creation.")
        action, alert_obj = _upsert_potential_match_alert_in_session(
            session,
            det=det_row,
            settings=settings,
            now=now,
        )
        return action, alert_obj.id

    try:
        action, alert_id = run_with_sqlite_retry(db, _tx, immediate=True)
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(Alert).where(Alert.alert_type == "potential_match", Alert.detection_id == det.id)
        )
        if existing is None:
            raise
        action, alert_id = "noop", existing.id

    alert_obj = db.get(Alert, alert_id)
    assert alert_obj is not None
    cams, facs, locs = _build_camera_meta_maps(db)
    ctx = _camera_context(det.camera_id, cams, facs, locs, det)
    return action, alert_obj, ctx


def apply_detection_review_to_alert_sync(
    session: Session,
    *,
    detection_id: int,
    decision: str,
    actor: User,
    now: datetime,
) -> tuple[int | None, bool]:
    """Synchronize potential_match alert resolution INSIDE the same review BEGIN IMMEDIATE transaction."""
    alert = session.scalar(
        select(Alert).where(
            Alert.alert_type == "potential_match",
            Alert.detection_id == detection_id,
        )
    )
    if alert is None:
        return None, False

    target_res = "reviewed_verified" if decision == "verified" else "reviewed_rejected"
    is_overturn = bool(alert.status == "resolved" and alert.resolution is not None and alert.resolution != target_res)

    alert.status = "resolved"
    alert.resolution = target_res
    alert.resolved_by = actor.id
    alert.resolved_at = now
    if alert.acknowledged_by is None:
        alert.acknowledged_by = actor.id
    if alert.acknowledged_at is None:
        alert.acknowledged_at = now
    alert.updated_at = now

    record_audit_log(
        session,
        user_id=actor.id,
        action="alert_review_overturned" if is_overturn else "alert_resolved",
        entity_type="alert",
        entity_id=alert.id,
        details={
            "alert_id": alert.id,
            "detection_id": detection_id,
            "resolution": target_res,
            "overturned": is_overturn,
        },
    )
    session.flush()
    return alert.id, True


def acknowledge_alert_sync(
    db: Session,
    *,
    alert_id: int,
    note: str | None,
    actor: User,
    zi: ZoneInfo = ZoneInfo("UTC"),
    tz_name: str = "UTC",
    unacked_warn_seconds: int = 300,
    scope: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    cleaned_note = (note or "").strip() or None
    if cleaned_note is not None and len(cleaned_note) > 500:
        raise AppError(422, "VALIDATION_ERROR", "Note must be <= 500 characters.", {"note": "Maximum 500 characters."})

    def _tx(session: Session) -> int:
        row = session.get(Alert, alert_id)
        if row is None or (scope is not None and not scope.allows(row.camera_id)):
            raise AppError(404, "ALERT_NOT_FOUND", "Alert not found.")
        if row.status == "resolved":
            raise AppError(409, "ALERT_CONFLICT", "Resolved alerts cannot be acknowledged.")

        now = utc_now()
        if row.status == "open":
            res = session.execute(
                update(Alert)
                .where(Alert.id == alert_id, Alert.status == "open")
                .values(
                    status="acknowledged",
                    acknowledged_by=actor.id,
                    acknowledged_at=now,
                    notes=cleaned_note if cleaned_note is not None else row.notes,
                    updated_at=now,
                )
            )
            if res.rowcount != 1:
                fresh = session.get(Alert, alert_id)
                if fresh is not None and fresh.status == "acknowledged":
                    return fresh.id
                raise AppError(409, "ALERT_CONFLICT", "Alert status changed concurrently; reload alerts.")
            record_audit_log(
                session,
                user_id=actor.id,
                action="alert_acknowledged",
                entity_type="alert",
                entity_id=alert_id,
                details={"alert_id": alert_id, "camera_id": row.camera_id},
            )
        else:
            # Idempotent re-acknowledge on 'acknowledged'
            if cleaned_note is not None and cleaned_note != row.notes:
                res = session.execute(
                    update(Alert)
                    .where(Alert.id == alert_id, Alert.status == "acknowledged")
                    .values(notes=cleaned_note, updated_at=now)
                )
                if res.rowcount != 1:
                    raise AppError(409, "ALERT_CONFLICT", "Alert was resolved concurrently; reload alerts.")
        session.flush()
        return alert_id

    updated_id = run_with_sqlite_retry(db, _tx, immediate=True)
    db.expire_all()
    detail = get_alert_detail_sync(
        db,
        alert_id=updated_id,
        zi=zi,
        tz_name=tz_name,
        unacked_warn_seconds=unacked_warn_seconds,
    )
    row_obj = db.get(Alert, updated_id)
    assert row_obj is not None
    cams, facs, locs = _build_camera_meta_maps(db)
    ws_msg = {
        "type": "alert_updated",
        "alert": build_ws_notification_alert_payload(
            row_obj,
            camera_ctx=_camera_context(row_obj.camera_id, cams, facs, locs, row_obj.detection),
        ),
    }
    return detail, ws_msg


def acknowledge_all_alerts_sync(
    db: Session,
    *,
    actor: User,
    alert_type: str = "all",
    note: str | None = None,
    unacked_warn_seconds: int = 300,
    scope: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if actor.role not in {"admin", "operator"}:
        raise AppError(403, "FORBIDDEN", "Administrator or operator privileges are required to acknowledge alerts.")
    cleaned_note = (note or "").strip() or None
    if cleaned_note is not None and len(cleaned_note) > 500:
        raise AppError(422, "VALIDATION_ERROR", "Note must be <= 500 characters.", {"note": "Maximum 500 characters."})

    def _tx(session: Session) -> int:
        q = select(Alert.id).where(Alert.status == "open")
        if alert_type != "all":
            q = q.where(Alert.alert_type == alert_type)
        if scope is not None:
            q = scope.filter(q, Alert.camera_id)
        target_ids = [int(aid) for aid in session.scalars(q).all()]
        if not target_ids:
            return 0
        now = utc_now()
        vals: dict[str, Any] = {
            "status": "acknowledged",
            "acknowledged_by": actor.id,
            "acknowledged_at": now,
            "updated_at": now,
        }
        if cleaned_note is not None:
            vals["notes"] = cleaned_note
        res = session.execute(
            update(Alert)
            .where(Alert.id.in_(target_ids), Alert.status == "open")
            .values(**vals)
        )
        acked = int(res.rowcount or 0)
        if acked > 0:
            record_audit_log(
                session,
                user_id=actor.id,
                action="alerts_acknowledged_all",
                entity_type="alert",
                entity_id=None,
                details={"acknowledged_count": acked, "alert_type": alert_type},
            )
        session.flush()
        return acked

    acked_count = run_with_sqlite_retry(db, _tx, immediate=True)
    db.expire_all()
    from app.services import analytics_service

    allowed_ids = None if (scope is None or scope.is_all) else scope.allowed_camera_ids
    summary = analytics_service.get_alerts_summary_sync(
        db,
        unacked_warn_seconds=unacked_warn_seconds,
        allowed_camera_ids=allowed_ids,
    )
    result = {"acknowledged_count": acked_count, "summary": summary}
    ws_msg = {
        "type": "alerts_bulk_acknowledged",
        "acknowledged_count": acked_count,
        "summary": summary,
    }
    return result, ws_msg


def resolve_offline_alert_sync(
    db: Session,
    *,
    alert_id: int,
    note: str,
    actor: User,
    zi: ZoneInfo = ZoneInfo("UTC"),
    tz_name: str = "UTC",
    unacked_warn_seconds: int = 300,
    scope: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    cleaned_note = (note or "").strip()
    if not cleaned_note or len(cleaned_note) > 500:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Resolution note is required (1-500 characters).",
            {"note": "Provide a resolution note between 1 and 500 characters."},
        )

    def _tx(session: Session) -> int:
        row = session.get(Alert, alert_id)
        if row is None or (scope is not None and not scope.allows(row.camera_id)):
            raise AppError(404, "ALERT_NOT_FOUND", "Alert not found.")
        if row.alert_type != "camera_offline":
            raise AppError(
                422,
                "CANNOT_RESOLVE_POTENTIAL_MATCH",
                "Potential match alerts can only be resolved by reviewing the candidate detection.",
            )
        if row.status == "resolved":
            raise AppError(409, "ALERT_CONFLICT", "Alert is already resolved.")

        now = utc_now()
        expected = row.status
        res = session.execute(
            update(Alert)
            .where(Alert.id == alert_id, Alert.status == expected)
            .values(
                status="resolved",
                resolution="dismissed",
                resolved_by=actor.id,
                resolved_at=now,
                acknowledged_by=row.acknowledged_by or actor.id,
                acknowledged_at=row.acknowledged_at or now,
                notes=cleaned_note,
                updated_at=now,
            )
        )
        if res.rowcount != 1:
            raise AppError(409, "ALERT_CONFLICT", "Alert status changed concurrently; reload alerts.")

        record_audit_log(
            session,
            user_id=actor.id,
            action="alert_resolved",
            entity_type="alert",
            entity_id=alert_id,
            details={"alert_id": alert_id, "camera_id": row.camera_id, "resolution": "dismissed"},
        )
        session.flush()
        return alert_id

    updated_id = run_with_sqlite_retry(db, _tx, immediate=True)
    db.expire_all()
    detail = get_alert_detail_sync(
        db,
        alert_id=updated_id,
        zi=zi,
        tz_name=tz_name,
        unacked_warn_seconds=unacked_warn_seconds,
    )
    row_obj = db.get(Alert, updated_id)
    assert row_obj is not None
    cams, facs, locs = _build_camera_meta_maps(db)
    ws_msg = {
        "type": "alert_updated",
        "alert": build_ws_notification_alert_payload(
            row_obj,
            camera_ctx=_camera_context(row_obj.camera_id, cams, facs, locs),
        ),
    }
    return detail, ws_msg


def acknowledge_all_alerts_sync(
    db: Session,
    *,
    actor: User,
    alert_type: str = "all",
    note: str | None = None,
    unacked_warn_seconds: int = 300,
    scope: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if actor.role not in {"admin", "operator"}:
        raise AppError(403, "FORBIDDEN", "Administrator or operator privileges are required to acknowledge alerts.")
    cleaned_note = (note or "").strip() or None
    if cleaned_note is not None and len(cleaned_note) > 500:
        raise AppError(422, "VALIDATION_ERROR", "Note must be <= 500 characters.", {"note": "Maximum 500 characters."})

    def _tx(session: Session) -> int:
        q = select(Alert.id).where(Alert.status == "open")
        if alert_type != "all":
            q = q.where(Alert.alert_type == alert_type)
        if scope is not None:
            q = scope.filter(q, Alert.camera_id)
        target_ids = [int(aid) for aid in session.scalars(q).all()]
        if not target_ids:
            return 0
        now = utc_now()
        vals: dict[str, Any] = {
            "status": "acknowledged",
            "acknowledged_by": actor.id,
            "acknowledged_at": now,
            "updated_at": now,
        }
        if cleaned_note is not None:
            vals["notes"] = cleaned_note
        res = session.execute(
            update(Alert)
            .where(Alert.id.in_(target_ids), Alert.status == "open")
            .values(**vals)
        )
        acked = int(res.rowcount or 0)
        if acked > 0:
            record_audit_log(
                session,
                user_id=actor.id,
                action="alerts_acknowledged_all",
                entity_type="alert",
                entity_id=None,
                details={"acknowledged_count": acked, "alert_type": alert_type},
            )
        session.flush()
        return acked

    acked_count = run_with_sqlite_retry(db, _tx, immediate=True)
    db.expire_all()
    from app.services import analytics_service

    allowed_ids = None if (scope is None or scope.is_all) else scope.allowed_camera_ids
    summary = analytics_service.get_alerts_summary_sync(
        db,
        unacked_warn_seconds=unacked_warn_seconds,
        allowed_camera_ids=allowed_ids,
    )
    result = {"acknowledged_count": acked_count, "summary": summary}
    ws_msg = {
        "type": "alerts_bulk_acknowledged",
        "acknowledged_count": acked_count,
        "summary": summary,
    }
    return result, ws_msg


def reconcile_potential_match_alerts_sync(
    db: Session,
    *,
    settings: Settings,
    now: datetime | None = None,
    stop_event: threading.Event | None = None,
) -> tuple[int, list[dict[str, Any]]]:
    """Create/group missing potential_match alerts for pending detections newer than 24h."""
    if stop_event is not None and stop_event.is_set():
        return 0, []
    from app.services.analysis.settings_store import get_effective_review_policy  # noqa: PLC0415

    eff_rp = get_effective_review_policy(db, settings)
    if eff_rp == "off":
        return 0, []
    ref_now = ensure_utc(now) or utc_now()
    cutoff_24h = ref_now - timedelta(hours=24)

    existing_alerts = list(db.scalars(select(Alert).where(Alert.alert_type == "potential_match")).all())
    covered_det_ids: set[int] = set()
    for al in existing_alerts:
        if stop_event is not None and stop_event.is_set():
            return 0, []
        if al.detection_id is not None:
            covered_det_ids.add(int(al.detection_id))
        if isinstance(al.payload_json, dict):
            for gid in al.payload_json.get("grouped_detection_ids") or []:
                try:
                    covered_det_ids.add(int(gid))
                except (TypeError, ValueError):
                    pass

    pending_stmt = select(Detection.id).where(Detection.review_status == "pending", Detection.created_at >= cutoff_24h)
    if eff_rp == "uncertain_only":
        from sqlalchemy import or_  # noqa: PLC0415

        pending_stmt = pending_stmt.where(
            or_(Detection.uncertain.is_(True), Detection.ambiguous.is_(True), Detection.track_conflict.is_(True))
        )
    pending_recent = list(db.scalars(pending_stmt.order_by(Detection.id.asc())).all())

    reconciled = 0
    ws_messages: list[dict[str, Any]] = []
    for det_id in pending_recent:
        if stop_event is not None and stop_event.is_set():
            break
        if int(det_id) in covered_det_ids:
            continue
        res = create_or_group_potential_match_alert_sync(
            db,
            detection_id=int(det_id),
            settings=settings,
            now=ref_now,
        )
        if res is None:
            continue
        action, alert_obj, ctx = res
        if action in {"created", "updated"}:
            reconciled += 1
            ws_messages.append(
                {
                    "type": "alert_created" if action == "created" else "alert_updated",
                    "alert": build_ws_notification_alert_payload(alert_obj, camera_ctx=ctx),
                }
            )
    return reconciled, ws_messages


def record_camera_offline_alert_sync(
    db: Session,
    *,
    camera_id: int,
    reason: str,
    settings: Settings,
    now: datetime | None = None,
) -> tuple[str, Alert, dict[str, str]] | None:
    ref_now = ensure_utc(now) or utc_now()
    dedup_key = f"camera_offline:{camera_id}"
    cooldown_s = float(settings.ALERT_COOLDOWN_SECONDS)

    def _tx(session: Session) -> tuple[str, int] | None:
        cam = session.get(Camera, camera_id)
        if cam is None or not cam.is_enabled or cam.source_mode != "LIVE":
            return None

        active_alert = session.scalar(
            select(Alert)
            .where(
                Alert.alert_type == "camera_offline",
                Alert.camera_id == camera_id,
                Alert.dedup_key == dedup_key,
                Alert.status.in_(("open", "acknowledged")),
            )
            .order_by(Alert.id.desc())
            .limit(1)
        )
        if active_alert is not None:
            payload = dict(active_alert.payload_json or {})
            payload["last_reason"] = reason
            active_alert.payload_json = payload
            active_alert.occurrence_count = int(active_alert.occurrence_count or 1) + 1
            active_alert.last_occurrence_at = ref_now
            active_alert.updated_at = ref_now
            record_audit_log(
                session,
                user_id=None,
                action="alert_grouped",
                entity_type="alert",
                entity_id=active_alert.id,
                details={
                    "alert_type": "camera_offline",
                    "camera_id": camera_id,
                    "occurrence_count": active_alert.occurrence_count,
                },
            )
            session.flush()
            return "updated", active_alert.id

        # Check flapping recovery inside cooldown -> reopen with incremented counter
        if cooldown_s > 0.0:
            cutoff = ref_now - timedelta(seconds=cooldown_s)
            recent_recovered = session.scalar(
                select(Alert)
                .where(
                    Alert.alert_type == "camera_offline",
                    Alert.camera_id == camera_id,
                    Alert.dedup_key == dedup_key,
                    Alert.status == "resolved",
                    Alert.resolution == "recovered",
                    Alert.created_at >= cutoff,
                )
                .order_by(Alert.created_at.desc(), Alert.id.desc())
                .limit(1)
            )
            if recent_recovered is not None:
                payload = dict(recent_recovered.payload_json or {})
                payload["last_reason"] = reason
                recent_recovered.payload_json = payload
                recent_recovered.status = "open"
                recent_recovered.resolution = None
                recent_recovered.resolved_at = None
                recent_recovered.resolved_by = None
                recent_recovered.occurrence_count = int(recent_recovered.occurrence_count or 1) + 1
                recent_recovered.last_occurrence_at = ref_now
                recent_recovered.updated_at = ref_now
                record_audit_log(
                    session,
                    user_id=None,
                    action="alert_reopened",
                    entity_type="alert",
                    entity_id=recent_recovered.id,
                    details={
                        "alert_type": "camera_offline",
                        "camera_id": camera_id,
                        "occurrence_count": recent_recovered.occurrence_count,
                    },
                )
                session.flush()
                return "updated", recent_recovered.id

        new_alert = Alert(
            detection_id=None,
            camera_id=camera_id,
            person_id=None,
            alert_type="camera_offline",
            priority="elevated",
            severity="high",
            status="open",
            dedup_key=dedup_key,
            occurrence_count=1,
            last_occurrence_at=ref_now,
            payload_json={"camera_id": camera_id, "camera_code": cam.camera_code, "last_reason": reason},
            created_at=ref_now,
            updated_at=ref_now,
        )
        session.add(new_alert)
        session.flush()
        record_audit_log(
            session,
            user_id=None,
            action="alert_created",
            entity_type="alert",
            entity_id=new_alert.id,
            details={"alert_type": "camera_offline", "camera_id": camera_id, "reason": reason},
        )
        session.flush()
        return "created", new_alert.id

    res = run_with_sqlite_retry(db, _tx, immediate=True)
    if res is None:
        return None
    action, alert_id = res
    alert_obj = db.get(Alert, alert_id)
    assert alert_obj is not None
    cams, facs, locs = _build_camera_meta_maps(db)
    ctx = _camera_context(camera_id, cams, facs, locs)
    return action, alert_obj, ctx


def auto_resolve_camera_offline_alerts_sync(
    db: Session,
    *,
    camera_id: int,
    now: datetime | None = None,
) -> list[tuple[Alert, dict[str, str]]]:
    ref_now = ensure_utc(now) or utc_now()

    def _tx(session: Session) -> list[int]:
        rows = list(
            session.scalars(
                select(Alert).where(
                    Alert.alert_type == "camera_offline",
                    Alert.camera_id == camera_id,
                    Alert.status.in_(("open", "acknowledged")),
                )
            ).all()
        )
        resolved_ids: list[int] = []
        for al in rows:
            al.status = "resolved"
            al.resolution = "recovered"
            al.resolved_at = ref_now
            al.updated_at = ref_now
            resolved_ids.append(al.id)
            record_audit_log(
                session,
                user_id=None,
                action="alert_recovered",
                entity_type="alert",
                entity_id=al.id,
                details={"alert_type": "camera_offline", "camera_id": camera_id, "resolution": "recovered"},
            )
        if resolved_ids:
            session.flush()
        return resolved_ids

    resolved_ids = run_with_sqlite_retry(db, _tx, immediate=True)
    if not resolved_ids:
        return []
    cams, facs, locs = _build_camera_meta_maps(db)
    ctx = _camera_context(camera_id, cams, facs, locs)
    return [(db.get(Alert, aid), ctx) for aid in resolved_ids if db.get(Alert, aid) is not None]


def reconcile_camera_offline_alerts_on_startup_sync(
    db: Session,
    *,
    now: datetime | None = None,
) -> int:
    """Resolve stale open/acknowledged camera_offline alerts on startup against persisted state."""
    ref_now = ensure_utc(now) or utc_now()

    def _tx(session: Session) -> int:
        open_offline = list(
            session.scalars(
                select(Alert).where(
                    Alert.alert_type == "camera_offline",
                    Alert.status.in_(("open", "acknowledged")),
                )
            ).all()
        )
        if not open_offline:
            return 0
        resolved_cnt = 0
        for al in open_offline:
            cam = session.get(Camera, al.camera_id)
            if cam is None or not cam.is_enabled or cam.source_mode != "LIVE":
                should_resolve = True
            else:
                has_active_proc = (
                    session.scalar(
                        select(ProcessingSession.id).where(
                            ProcessingSession.camera_id == cam.id,
                            ProcessingSession.status.in_(("running", "reconnecting", "waiting_for_source", "starting")),
                        )
                    )
                    is not None
                )
                has_active_stream = (
                    session.scalar(
                        select(StreamSession.id).where(
                            StreamSession.camera_id == cam.id,
                            StreamSession.status.in_(("connected", "reconnecting")),
                        )
                    )
                    is not None
                )
                # On fresh server startup no old live processing/WebRTC connection survived restart
                should_resolve = (not has_active_proc) and (not has_active_stream)
            if should_resolve:
                al.status = "resolved"
                al.resolution = "recovered"
                al.resolved_at = ref_now
                al.updated_at = ref_now
                resolved_cnt += 1
        if resolved_cnt:
            session.flush()
        return resolved_cnt

    return run_with_sqlite_retry(db, _tx, immediate=True)


class CameraHealthMonitor:
    """Periodic live-camera health evaluator + potential_match reconciler."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: Any,
        runtime: Any = None,
        clock: Callable[[], float] = time.monotonic,
        utc_clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._runtime = runtime
        self._clock = clock
        self._utc_clock = utc_clock
        self._offline_since_mono: dict[int, float] = {}
        self._outage_alerted: dict[int, bool] = {}
        self._last_reconcile_mono: float | None = None
        self._task: asyncio.Task[Any] | None = None
        self._running = False
        self._stop_event = threading.Event()
        self._async_stop_event = asyncio.Event()
        self._executor: OwnedDaemonExecutor | None = None

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    def _ensure_executor(self) -> OwnedDaemonExecutor:
        if self._executor is None or self._executor.is_shutdown:
            self._executor = OwnedDaemonExecutor(
                max_workers=1,
                thread_name_prefix="publivex-health-monitor",
            )
        return self._executor

    def attach_runtime(self, runtime: Any) -> None:
        self._runtime = runtime

    def start(self) -> None:
        if self._running and self._task is not None and not self._task.done():
            return
        self._running = True
        self._stop_event.clear()
        self._async_stop_event.clear()
        self._ensure_executor()
        self._task = asyncio.create_task(self._loop(), name="publivex-health-monitor")

    async def stop(self) -> None:
        self._running = False
        await stop_cooperative_worker(
            stop_event=self._stop_event,
            async_stop_event=self._async_stop_event,
            task=self._task,
            executor=self._executor,
            grace_seconds=0.5,
            cancel_timeout=0.5,
        )
        self._task = None
        self._executor = None

    async def _loop(self) -> None:
        try:
            while self._running and not self._stop_event.is_set():
                try:
                    await self.step_once()
                except WorkerStoppedError:
                    break
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("CameraHealthMonitor tick failed")
                if await sleep_with_stop_event(
                    self._async_stop_event,
                    self._stop_event,
                    float(self._settings.HEALTH_MONITOR_INTERVAL_SECONDS),
                ):
                    break
        except asyncio.CancelledError:
            raise

    @staticmethod
    def _is_camera_offline_fault(
        cam: Camera,
        *,
        gw_summary: dict[str, Any] | None,
        proc_summary: dict[str, Any] | None,
        latest_proc: ProcessingSession | None,
        latest_stream: StreamSession | None,
    ) -> tuple[bool, bool, str | None]:
        """Return (is_offline_fault, is_healthy_recovered, reason)."""
        if not cam.is_enabled or cam.source_mode != "LIVE":
            return False, True, None

        proc_state = str((proc_summary or {}).get("state") or "")
        gw_state = str((gw_summary or {}).get("state") or "")

        if cam.source_type == "CCTV":
            if proc_state in {"reconnecting", "waiting_for_source"}:
                return True, False, f"processing_{proc_state}"
            if proc_state == "running":
                # Check if running smoothly
                return False, True, None
            if latest_proc is not None and latest_proc.status == "failed":
                reason = str(latest_proc.end_reason or latest_proc.error_message or "unexpected_failure")
                if reason not in INTENTIONAL_STOP_REASONS:
                    return True, False, reason
            if cam.status in {"offline", "error"}:
                # Only fault if latest processing session failed unexpectedly or active reconnecting
                return False, True, None
            return False, True, None

        # MOBILE LIVE
        if gw_state == "connected" or proc_state == "running":
            return False, True, None
        if gw_state == "reconnecting" or proc_state in {"reconnecting", "waiting_for_source"}:
            return True, False, "reconnecting"
        if latest_stream is not None and latest_stream.status == "ended":
            reason = str(latest_stream.end_reason or "")
            if reason and reason not in INTENTIONAL_STOP_REASONS and reason in {"connection_lost", "connect_timeout", "frame_stall"}:
                return True, False, reason
        if latest_proc is not None and latest_proc.status == "failed":
            reason = str(latest_proc.end_reason or "")
            if reason and reason not in INTENTIONAL_STOP_REASONS:
                return True, False, reason
        return False, True, None

    async def step_once(self) -> list[dict[str, Any]]:
        if self._stop_event.is_set():
            return []
        now_mono = self._clock()
        now_utc = self._utc_clock()
        ws_events = await self._ensure_executor().run(self._evaluate_sync, now_mono, now_utc)
        hub = getattr(self._runtime, "status_hub", None)
        if hub is not None and not self._stop_event.is_set():
            for msg in ws_events:
                if self._stop_event.is_set():
                    break
                try:
                    await hub.broadcast_notification(msg)
                except Exception:
                    logger.exception("Failed broadcasting notification WS event")
        return ws_events

    def _evaluate_sync(self, now_mono: float, now_utc: datetime) -> list[dict[str, Any]]:
        if self._stop_event.is_set():
            return []
        ws_messages: list[dict[str, Any]] = []
        grace_s = float(self._settings.OFFLINE_ALERT_GRACE_SECONDS)
        rt = self._runtime

        with self._session_factory() as db:
            with short_sqlite_busy_timeout(db, 500):
                cams = list(db.scalars(select(Camera).order_by(Camera.id.asc())).all())
                for cam in cams:
                    if self._stop_event.is_set():
                        return ws_messages
                    gw_sum = rt.gateway.get_camera_summary(cam.id) if (rt and cam.source_type == "MOBILE") else None
                    proc_sum = rt.stream_manager.get_camera_processing_summary(cam.id) if rt else None
                    latest_proc = db.scalar(
                        select(ProcessingSession)
                        .where(ProcessingSession.camera_id == cam.id)
                        .order_by(ProcessingSession.started_at.desc())
                        .limit(1)
                    )
                    latest_stream = (
                        db.scalar(
                            select(StreamSession)
                            .where(StreamSession.camera_id == cam.id)
                            .order_by(StreamSession.started_at.desc())
                            .limit(1)
                        )
                        if cam.source_type == "MOBILE"
                        else None
                    )

                    is_offline, is_healthy, reason = self._is_camera_offline_fault(
                        cam,
                        gw_summary=gw_sum,
                        proc_summary=proc_sum,
                        latest_proc=latest_proc,
                        latest_stream=latest_stream,
                    )

                    if not is_offline:
                        self._offline_since_mono.pop(cam.id, None)
                        self._outage_alerted.pop(cam.id, None)
                        if is_healthy:
                            recovered = auto_resolve_camera_offline_alerts_sync(
                                db,
                                camera_id=cam.id,
                                now=now_utc,
                            )
                            for al_obj, ctx in recovered:
                                ws_messages.append(
                                    {
                                        "type": "alert_updated",
                                        "alert": build_ws_notification_alert_payload(al_obj, camera_ctx=ctx),
                                    }
                                )
                        continue

                    since = self._offline_since_mono.get(cam.id)
                    if since is None:
                        self._offline_since_mono[cam.id] = now_mono
                        since = now_mono

                    if (now_mono - since) >= grace_s and not self._outage_alerted.get(cam.id, False):
                        res = record_camera_offline_alert_sync(
                            db,
                            camera_id=cam.id,
                            reason=reason or "connection_lost",
                            settings=self._settings,
                            now=now_utc,
                        )
                        self._outage_alerted[cam.id] = True
                        if res is not None:
                            action, al_obj, ctx = res
                            ws_messages.append(
                                {
                                    "type": "alert_created" if action == "created" else "alert_updated",
                                    "alert": build_ws_notification_alert_payload(al_obj, camera_ctx=ctx),
                                }
                            )

                if self._stop_event.is_set():
                    return ws_messages
                reconcile_interval = float(self._settings.ALERT_RECONCILE_INTERVAL_SECONDS)
                if self._last_reconcile_mono is None or (now_mono - self._last_reconcile_mono) >= reconcile_interval:
                    self._last_reconcile_mono = now_mono
                    _, rec_msgs = reconcile_potential_match_alerts_sync(
                        db,
                        settings=self._settings,
                        now=now_utc,
                        stop_event=self._stop_event,
                    )
                    ws_messages.extend(rec_msgs)

        return ws_messages
