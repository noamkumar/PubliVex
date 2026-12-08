from __future__ import annotations

from collections import deque
from collections.abc import Callable
from datetime import datetime, timezone
import logging
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.database.backend import write_with_retry as run_with_sqlite_retry
from app.database.base import to_utc_iso, utc_now
from app.errors import AppError
from app.models.camera import Camera
from app.models.mobile import CameraAssignment, StreamSession
from app.models.user import User
from app.schemas.mobile import (
    AssignedOperatorOut,
    CameraOperatorsResponse,
    StreamSessionOut,
    UserSummaryOut,
)
from app.services.audit_service import record_audit_log
from camera_engine.mobile.gateway import StreamEvent

logger = logging.getLogger(__name__)


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


class SignalingRateLimiter:
    """Sliding-window rate limiter per (user_id, scope) for signaling endpoints."""

    def __init__(
        self,
        *,
        max_per_min: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_per_min = max_per_min
        self._clock = clock
        self._buckets: dict[tuple[int, str], deque[float]] = {}

    def allow(self, user_id: int, scope: str) -> bool:
        now = self._clock()
        cutoff = now - 60.0
        key = (user_id, scope)
        dq = self._buckets.setdefault(key, deque())
        while dq and dq[0] < cutoff:
            dq.popleft()
        if len(dq) >= self.max_per_min:
            return False
        dq.append(now)
        return True


def list_users_for_assignment(db: Session) -> list[UserSummaryOut]:
    users = list(db.scalars(select(User).order_by(User.id.asc())).all())
    return [
        UserSummaryOut(
            id=u.id,
            username=u.username,
            role=u.role,
            is_active=u.is_active,
            created_at=to_utc_iso(u.created_at) or "",
        )
        for u in users
    ]


def get_camera_or_404(db: Session, camera_id: int) -> Camera:
    cam = db.scalar(select(Camera).where(Camera.id == camera_id, Camera.deleted_at.is_(None)))
    if cam is None:
        raise AppError(404, "CAMERA_NOT_FOUND", "Camera not found.")
    return cam


def get_camera_operators(db: Session, camera_id: int) -> CameraOperatorsResponse:
    cam = get_camera_or_404(db, camera_id)
    if cam.source_type != "MOBILE":
        raise AppError(
            422,
            "INVALID_CAMERA_TYPE",
            "Operator assignment is only supported for MOBILE cameras.",
        )

    rows = db.execute(
        select(CameraAssignment, User)
        .join(User, CameraAssignment.user_id == User.id)
        .where(CameraAssignment.camera_id == cam.id)
        .order_by(User.username.asc())
    ).all()

    operators = [
        AssignedOperatorOut(
            user_id=usr.id,
            username=usr.username,
            role=usr.role,
            is_active=usr.is_active,
            assigned_at=to_utc_iso(assign.assigned_at) or "",
        )
        for assign, usr in rows
    ]
    return CameraOperatorsResponse(
        camera_id=cam.id,
        camera_code=cam.camera_code,
        operators=operators,
    )


def set_camera_operators(
    db: Session,
    *,
    camera_id: int,
    user_ids: list[int],
    actor: User,
) -> tuple[CameraOperatorsResponse, set[int]]:
    cam = get_camera_or_404(db, camera_id)
    if cam.source_type != "MOBILE":
        raise AppError(
            422,
            "INVALID_CAMERA_TYPE",
            "Operator assignment is only supported for MOBILE cameras.",
        )

    unique_ids = sorted(set(user_ids))
    if unique_ids:
        users = list(db.scalars(select(User).where(User.id.in_(unique_ids))).all())
        found_by_id = {u.id: u for u in users}
        missing = [uid for uid in unique_ids if uid not in found_by_id]
        if missing:
            raise AppError(
                422,
                "INVALID_OPERATOR",
                f"Unknown operator user IDs: {missing}",
                {"user_ids": "One or more selected users do not exist."},
            )
        inactive = [u.username for u in users if not u.is_active]
        if inactive:
            raise AppError(
                422,
                "INACTIVE_OPERATOR",
                f"Cannot assign inactive user(s): {', '.join(inactive)}",
                {"user_ids": "Only active users can be assigned to operate a camera."},
            )

    existing_rows = list(
        db.scalars(select(CameraAssignment).where(CameraAssignment.camera_id == cam.id)).all()
    )
    existing_ids = {row.user_id for row in existing_rows}
    target_ids = set(unique_ids)
    removed_ids = existing_ids - target_ids
    added_ids = target_ids - existing_ids

    for row in existing_rows:
        if row.user_id in removed_ids:
            db.delete(row)

    now = utc_now()
    for uid in sorted(added_ids):
        db.add(
            CameraAssignment(
                camera_id=cam.id,
                user_id=uid,
                assigned_by=actor.id,
                assigned_at=now,
            )
        )

    record_audit_log(
        db,
        user_id=actor.id,
        action="CAMERA_OPERATORS_UPDATED",
        entity_type="camera",
        entity_id=cam.camera_code,
        details={
            "camera_id": cam.id,
            "user_ids": unique_ids,
            "added_user_ids": sorted(added_ids),
            "removed_user_ids": sorted(removed_ids),
        },
    )
    db.commit()
    return get_camera_operators(db, cam.id), removed_ids


def assert_can_publish(db: Session, *, camera_id: int, user: User) -> Camera:
    fresh_user = db.scalar(select(User).where(User.id == user.id))
    if fresh_user is None or not fresh_user.is_active:
        raise AppError(401, "UNAUTHORIZED", "Operator account is inactive or no longer exists.")

    cam = get_camera_or_404(db, camera_id)
    if cam.source_type != "MOBILE" or cam.source_mode != "LIVE":
        raise AppError(
            409,
            "INVALID_CAMERA_MODE",
            "Only MOBILE cameras in LIVE mode can accept live mobile streams.",
        )
    if not cam.is_enabled:
        raise AppError(409, "CAMERA_DISABLED", "Camera is disabled.")

    assignment = db.scalar(
        select(CameraAssignment).where(
            CameraAssignment.camera_id == cam.id,
            CameraAssignment.user_id == fresh_user.id,
        )
    )
    if assignment is None:
        raise AppError(
            403,
            "NOT_ASSIGNED",
            "You are not assigned to operate this mobile camera.",
        )
    return cam


def list_camera_sessions(db: Session, *, camera_id: int, limit: int = 20) -> list[StreamSessionOut]:
    _ = get_camera_or_404(db, camera_id)
    capped = min(max(limit, 1), 100)
    rows = db.execute(
        select(StreamSession, User.username)
        .outerjoin(User, StreamSession.user_id == User.id)
        .where(StreamSession.camera_id == camera_id)
        .order_by(StreamSession.started_at.desc())
        .limit(capped)
    ).all()

    return [
        StreamSessionOut(
            id=sess.id,
            camera_id=sess.camera_id,
            user_id=sess.user_id,
            username=username,
            status=sess.status,
            started_at=to_utc_iso(sess.started_at) or "",
            connected_at=to_utc_iso(sess.connected_at),
            ended_at=to_utc_iso(sess.ended_at),
            end_reason=sess.end_reason,
            last_frame_at=to_utc_iso(sess.last_frame_at),
            frames_received=sess.frames_received,
            reconnect_count=sess.reconnect_count,
            facing_mode=sess.facing_mode,
            width=sess.width,
            height=sess.height,
        )
        for sess, username in rows
    ]


def record_signaling_rejection(
    db: Session,
    *,
    user_id: int | None,
    camera_id: int | None,
    code: str,
    reason: str,
) -> None:
    """Audit signaling rejection using code/reason only (never SDP, JWT, or WS tickets)."""
    def _write(session: Session) -> None:
        record_audit_log(
            session,
            user_id=user_id,
            action="SIGNALING_REJECTED",
            entity_type="camera" if camera_id is not None else "signaling",
            entity_id=camera_id,
            details={"code": code, "reason": reason},
        )
        session.flush()

    run_with_sqlite_retry(db, _write, immediate=True)


def record_ws_ticket_issued(
    db: Session,
    *,
    user_id: int,
    purpose: str,
    session_id: str | None,
) -> None:
    """Audit WS ticket issuance using purpose and session_id only (never ticket secret)."""
    def _write(session: Session) -> None:
        record_audit_log(
            session,
            user_id=user_id,
            action="WS_TICKET_ISSUED",
            entity_type="ws_ticket",
            entity_id=session_id or purpose,
            details={"purpose": purpose, "session_id": session_id},
        )
        session.flush()

    run_with_sqlite_retry(db, _write, immediate=True)


def persist_gateway_event_sync(
    session_factory: sessionmaker[Session],
    event: StreamEvent,
) -> None:
    """Persist stream lifecycle transitions and camera status cleanly in a short transaction."""
    def _tx(db: Session) -> None:
        cam = db.scalar(select(Camera).where(Camera.id == event.camera_id))
        sess = db.scalar(select(StreamSession).where(StreamSession.id == event.session_id))
        now = utc_now()
        summary = event.summary

        last_frame_dt = _parse_iso_dt(summary.get("last_frame_at"))
        connected_dt = _parse_iso_dt(summary.get("connected_at"))
        started_dt = _parse_iso_dt(summary.get("started_at")) or now
        frames_received = int(summary.get("frames_received") or 0)
        reconnect_count = int(summary.get("reconnect_count") or 0)
        width = summary.get("width")
        height = summary.get("height")
        facing_mode = summary.get("facing_mode")

        if event.event_type == "session_started":
            if sess is None:
                sess = StreamSession(
                    id=event.session_id,
                    camera_id=event.camera_id,
                    user_id=event.user_id,
                    status="connecting",
                    started_at=started_dt,
                    frames_received=0,
                    reconnect_count=0,
                    facing_mode=facing_mode,
                )
                db.add(sess)
            if cam is not None and cam.is_enabled:
                cam.status = "connecting"
                cam.last_test_message = "Mobile publisher connecting..."
                cam.updated_at = now
            record_audit_log(
                db,
                user_id=event.user_id,
                action="MOBILE_STREAM_STARTED",
                entity_type="camera",
                entity_id=cam.camera_code if cam else str(event.camera_id),
                details={"session_id": event.session_id, "facing_mode": facing_mode},
            )
            db.flush()
            return

        if event.event_type == "resumed":
            if sess is not None:
                sess.status = "connecting"
                sess.reconnect_count = reconnect_count
                if facing_mode:
                    sess.facing_mode = facing_mode
            if cam is not None and cam.is_enabled:
                cam.status = "connecting"
                cam.last_test_message = "Mobile publisher resuming..."
                cam.updated_at = now
            record_audit_log(
                db,
                user_id=event.user_id,
                action="MOBILE_STREAM_RESUMED",
                entity_type="camera",
                entity_id=cam.camera_code if cam else str(event.camera_id),
                details={"session_id": event.session_id, "reconnect_count": reconnect_count},
            )
            db.flush()
            return

        if event.event_type == "state_changed":
            first_connect = False
            if sess is not None:
                if event.state == "connected" and sess.connected_at is None:
                    first_connect = True
                sess.status = event.state
                if connected_dt is not None and sess.connected_at is None:
                    sess.connected_at = connected_dt
                sess.frames_received = frames_received
                sess.last_frame_at = last_frame_dt
                if width is not None:
                    sess.width = width
                if height is not None:
                    sess.height = height

            if cam is not None:
                if not cam.is_enabled:
                    cam.status = "disabled"
                elif event.state == "connected":
                    cam.status = "online"
                    cam.last_tested_at = now
                    cam.last_test_message = f"Mobile stream live ({summary.get('fps', 0.0)} fps)"
                elif event.state == "reconnecting":
                    cam.status = "offline"
                    cam.last_test_message = "Reconnecting"
                cam.updated_at = now

            if event.state == "connected" and first_connect:
                record_audit_log(
                    db,
                    user_id=event.user_id,
                    action="MOBILE_STREAM_CONNECTED",
                    entity_type="camera",
                    entity_id=cam.camera_code if cam else str(event.camera_id),
                    details={"session_id": event.session_id, "width": width, "height": height},
                )
            elif event.state == "reconnecting":
                record_audit_log(
                    db,
                    user_id=event.user_id,
                    action="MOBILE_STREAM_RECONNECTING",
                    entity_type="camera",
                    entity_id=cam.camera_code if cam else str(event.camera_id),
                    details={"session_id": event.session_id, "reason": event.reason},
                )
            db.flush()
            return

        if event.event_type == "session_ended":
            if sess is not None and sess.ended_at is None:
                sess.status = "ended"
                sess.ended_at = now
                sess.end_reason = event.reason
                sess.frames_received = frames_received
                sess.last_frame_at = last_frame_dt
                sess.reconnect_count = reconnect_count
                if width is not None:
                    sess.width = width
                if height is not None:
                    sess.height = height

            if cam is not None:
                if not cam.is_enabled:
                    cam.status = "disabled"
                    cam.last_test_message = "Camera disabled"
                else:
                    cam.status = event.final_camera_status or "offline"
                    cam.last_test_message = f"Mobile stream ended ({event.reason or 'stopped'})"
                cam.updated_at = now

            record_audit_log(
                db,
                user_id=event.user_id,
                action="MOBILE_STREAM_ENDED",
                entity_type="camera",
                entity_id=cam.camera_code if cam else str(event.camera_id),
                details={
                    "session_id": event.session_id,
                    "end_reason": event.reason,
                    "frames_received": frames_received,
                    "reconnect_count": reconnect_count,
                },
            )
            db.flush()

    with session_factory() as db:
        run_with_sqlite_retry(db, _tx, immediate=True)


def reconcile_stale_streams_sync(db: Session, *, reason: str = "server_restart") -> int:
    """Close any stale active stream sessions and reset mobile camera statuses on startup/shutdown."""
    def _tx(session: Session) -> int:
        now = utc_now()
        stale_sessions = list(
            session.scalars(
                select(StreamSession).where(
                    StreamSession.status.in_(["connecting", "connected", "reconnecting"])
                )
            ).all()
        )
        for sess in stale_sessions:
            sess.status = "ended"
            sess.ended_at = now
            sess.end_reason = reason

        stale_cameras = list(
            session.scalars(
                select(Camera).where(
                    Camera.deleted_at.is_(None),
                    Camera.source_type == "MOBILE",
                    Camera.source_mode == "LIVE",
                    Camera.status.in_(["online", "connecting", "reconnecting"]),
                )
            ).all()
        )
        for cam in stale_cameras:
            cam.status = "disabled" if not cam.is_enabled else "offline"
            cam.last_test_message = f"Mobile stream reset ({reason})"
            cam.updated_at = now

        if stale_sessions or stale_cameras:
            record_audit_log(
                session,
                user_id=None,
                action="MOBILE_STREAMS_RECONCILED",
                entity_type="system",
                entity_id="mobile_gateway",
                details={
                    "reason": reason,
                    "ended_sessions": len(stale_sessions),
                    "reset_cameras": len(stale_cameras),
                },
            )
        session.flush()
        return len(stale_sessions)

    return run_with_sqlite_retry(db, _tx, immediate=True)
