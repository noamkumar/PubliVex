from __future__ import annotations

import asyncio
import json
from urllib.parse import urlsplit

import anyio
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.access import CameraScope, get_camera_scope, get_user_permissions, load_camera_scope
from app.auth.security import (
    get_current_auth,
    is_session_active_sync,
)
from app.database.base import to_utc_iso, utc_now
from app.database.session import get_db
from app.errors import AppError
from app.models.camera import Camera
from app.models.user import AuthSession, User
from app.schemas.mobile import WsTicketRequest, WsTicketResponse
from app.services import mobile_service
from app.services.network_info import (
    get_lan_ipv4_set,
    is_loopback_host,
    is_private_or_loopback_ip,
)
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(tags=["websockets"])

MAX_WS_MESSAGE_BYTES = 4096


async def _receive_text_or_shutdown(websocket: WebSocket, runtime: MobileRuntime) -> str | None:
    shutting_down: asyncio.Event | None = getattr(websocket.app.state, "shutting_down", None) or getattr(
        runtime, "shutting_down", None
    )
    if shutting_down is None:
        return await websocket.receive_text()
    if shutting_down.is_set() or runtime.is_shutting_down():
        try:
            await websocket.close(code=1001)
        except Exception:
            pass
        return None
    stopped = False
    has_result = False
    result: str | None = None
    recv_exc: Exception | None = None
    async with anyio.create_task_group() as tg:
        async def _watch_shutdown() -> None:
            nonlocal stopped
            await shutting_down.wait()
            stopped = True
            tg.cancel_scope.cancel()

        tg.start_soon(_watch_shutdown)
        try:
            result = await websocket.receive_text()
            has_result = True
        except Exception as exc:
            recv_exc = exc
        finally:
            tg.cancel_scope.cancel()
    if stopped or (not has_result and (shutting_down.is_set() or runtime.is_shutting_down())):
        try:
            await websocket.close(code=1001)
        except Exception:
            pass
        return None
    if recv_exc is not None:
        raise recv_exc
    return result


def _allowed_origin_ports(runtime: MobileRuntime) -> set[int]:
    ports: set[int] = {int(runtime.settings.PORT or 8443)}
    for raw in runtime.settings.cors_origins_list:
        parsed = urlsplit(raw)
        if parsed.port:
            ports.add(int(parsed.port))
        elif parsed.scheme == "https":
            ports.add(443)
        elif parsed.scheme == "http":
            ports.add(80)
    return ports


def _ws_origin_allowed(websocket: WebSocket, runtime: MobileRuntime) -> bool:
    origin = websocket.headers.get("origin")
    if origin is None:
        return True
    origin_norm = origin.strip().rstrip("/")
    allowed_exact = {item.strip().rstrip("/") for item in runtime.settings.cors_origins_list if item.strip()}
    if origin_norm in allowed_exact:
        return True

    parsed = urlsplit(origin_norm)
    origin_scheme = parsed.scheme.lower()
    if origin_scheme not in {"http", "https"} or not parsed.hostname:
        return False

    host_hdr = (websocket.headers.get("host") or "").strip().lower()
    if not host_hdr:
        return False
    expected_scheme = "https" if websocket.url.scheme in {"wss", "https"} else "http"
    if origin_scheme == expected_scheme and parsed.netloc.lower() == host_hdr:
        return True

    # Support Vite / local reverse proxy on loopback forwarding LAN HTTP/HTTPS origins to local uvicorn.
    host_only = urlsplit(f"//{host_hdr}").hostname or ""
    lan_hosts = get_lan_ipv4_set(use_cache=True)
    if not (is_loopback_host(host_only) or host_only in lan_hosts):
        return False

    origin_host = parsed.hostname.lower()
    origin_port = parsed.port or (443 if origin_scheme == "https" else 80)
    if origin_port not in _allowed_origin_ports(runtime):
        return False

    if is_loopback_host(origin_host) or origin_host in lan_hosts:
        return True

    fwd_host = (websocket.headers.get("x-forwarded-host") or "").split(",", 1)[0].strip().lower()
    fwd_proto = (websocket.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
    if fwd_host and fwd_host == parsed.netloc.lower() and is_private_or_loopback_ip(origin_host):
        if not fwd_proto or fwd_proto == origin_scheme:
            return True

    return False


def _user_and_scope_sync(
    runtime: MobileRuntime,
    *,
    user_id: int,
    auth_session_id: str | None,
) -> tuple[bool, frozenset[int] | None, bool]:
    if not is_session_active_sync(
        runtime.session_factory,
        session_jti=auth_session_id,
        user_id=user_id,
        settings=runtime.settings,
    ):
        return False, None, False
    with runtime.session_factory() as db:
        usr = db.scalar(select(User).where(User.id == user_id))
        if usr is None or not usr.is_active:
            return False, None, False
        scope = load_camera_scope(db, usr)
        perms = get_user_permissions(db, usr)
        return True, None if scope.is_all else scope.allowed_camera_ids, ("biometric_view" in perms)


def _mobile_snapshot_sync(
    runtime: MobileRuntime,
    *,
    allowed_camera_ids: frozenset[int] | None = None,
) -> list[dict]:
    with runtime.session_factory() as db:
        q = select(Camera).where(Camera.deleted_at.is_(None)).order_by(Camera.id.asc())
        if allowed_camera_ids is not None:
            if not allowed_camera_ids:
                return []
            q = q.where(Camera.id.in_(sorted(allowed_camera_ids)))
        cams = list(db.scalars(q).all())
        items = []
        for cam in cams:
            is_mobile_live = cam.source_type == "MOBILE" and cam.source_mode == "LIVE"
            summary = runtime.gateway.get_camera_summary(cam.id) if is_mobile_live else None
            effective_status = cam.status
            if not cam.is_enabled:
                effective_status = "disabled"
            elif summary is not None:
                if summary["state"] == "connected":
                    effective_status = "online"
                elif summary["state"] == "connecting":
                    effective_status = "connecting"
                elif summary["state"] == "reconnecting":
                    effective_status = "offline"
            items.append(
                {
                    "camera_id": cam.id,
                    "camera_code": cam.camera_code,
                    "status": effective_status,
                    "stream": summary,
                }
            )
        return items


@router.post("/api/ws-ticket", response_model=WsTicketResponse)
@router.post("/api/auth/ws-ticket", response_model=WsTicketResponse)
def issue_ws_ticket(
    payload: WsTicketRequest,
    auth_pair: tuple[User, AuthSession] = Depends(get_current_auth),
    scope: CameraScope = Depends(get_camera_scope),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> WsTicketResponse:
    current_user, auth_session = auth_pair
    allowed_ids = None if scope.is_all else scope.allowed_camera_ids

    if payload.purpose == "frames":
        if payload.camera_id is None:
            raise AppError(
                422,
                "VALIDATION_ERROR",
                "camera_id is required for frames WebSocket tickets.",
                {"camera_id": "camera_id is required when purpose='frames'."},
            )
        cam = mobile_service.get_camera_or_404(db, payload.camera_id)
        scope.require_camera(cam.id)
        if runtime.frame_hub.total_subscribers() >= runtime.settings.MAX_VIEWER_CONNECTIONS:
            raise AppError(
                429,
                "TOO_MANY_VIEWERS",
                f"Maximum concurrent frame preview viewers ({runtime.settings.MAX_VIEWER_CONNECTIONS}) reached.",
            )
        ticket, ttl = runtime.frame_hub.issue_ticket(
            user_id=current_user.id,
            username=current_user.username,
            camera_id=cam.id,
            auth_session_id=auth_session.id,
        )
        mobile_service.record_ws_ticket_issued(
            db,
            user_id=current_user.id,
            purpose=payload.purpose,
            session_id=str(cam.id),
        )
        return WsTicketResponse(ticket=ticket, purpose="frames", expires_in_seconds=ttl)

    if payload.purpose == "notifications":
        if runtime.status_hub.total_notification_subscribers() >= runtime.settings.NOTIFY_MAX_CLIENTS:
            raise AppError(
                429,
                "TOO_MANY_NOTIFICATION_CLIENTS",
                f"Maximum concurrent notification clients ({runtime.settings.NOTIFY_MAX_CLIENTS}) reached.",
            )

    if payload.purpose == "mobile":
        if not payload.session_id:
            raise AppError(422, "VALIDATION_ERROR", "session_id is required for mobile WebSocket tickets.")
        matched_sess = next(
            (
                s
                for s in runtime.gateway._sessions.values()  # noqa: SLF001
                if s.session_id == payload.session_id and s.user_id == current_user.id and s.state != "ended"
            ),
            None,
        )
        if matched_sess is None:
            raise AppError(403, "FORBIDDEN", "No active mobile session owned by current user matches session_id.")
        if not scope.allows(matched_sess.camera_id):
            raise AppError(404, "CAMERA_NOT_FOUND", "Camera not found.")

    ticket = runtime.status_hub.issue_ticket(
        user_id=current_user.id,
        username=current_user.username,
        purpose=payload.purpose,
        session_id=payload.session_id if payload.purpose == "mobile" else None,
        auth_session_id=auth_session.id,
        allowed_camera_ids=allowed_ids,
    )
    mobile_service.record_ws_ticket_issued(
        db,
        user_id=current_user.id,
        purpose=payload.purpose,
        session_id=payload.session_id,
    )
    return WsTicketResponse(
        ticket=ticket,
        purpose=payload.purpose,
        expires_in_seconds=runtime.settings.WS_TICKET_TTL_SECONDS,
    )


@router.websocket("/ws/status")
async def websocket_status(websocket: WebSocket) -> None:
    runtime: MobileRuntime | None = getattr(websocket.app.state, "mobile_runtime", None)
    if runtime is None:
        await websocket.close(code=1011)
        return

    if not _ws_origin_allowed(websocket, runtime):
        await websocket.close(code=1008)
        return

    ticket = websocket.query_params.get("ticket")
    record = runtime.status_hub.consume_ticket(ticket, expected_purpose="status")
    if record is None:
        await websocket.close(code=1008)
        return

    ok, allowed_ids, _ = await asyncio.to_thread(
        _user_and_scope_sync,
        runtime,
        user_id=record.user_id,
        auth_session_id=record.auth_session_id,
    )
    if not ok:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    sub = runtime.status_hub.register_status_subscriber(
        websocket,
        user_id=record.user_id,
        auth_session_id=record.auth_session_id,
        allowed_camera_ids=allowed_ids,
    )
    try:
        cameras_snapshot = await asyncio.to_thread(
            _mobile_snapshot_sync,
            runtime,
            allowed_camera_ids=allowed_ids,
        )
        for item in cameras_snapshot:
            proc_sum = dict(runtime.stream_manager.get_camera_processing_summary(item["camera_id"]))
            if runtime.analysis_scheduler is not None:
                proc_sum["analysis"] = runtime.analysis_scheduler.get_camera_analysis_summary(item["camera_id"])
            item["processing"] = proc_sum
            item["analysis"] = proc_sum.get("analysis")
        await websocket.send_json({"type": "snapshot", "cameras": cameras_snapshot})

        while True:
            raw_text = await _receive_text_or_shutdown(websocket, runtime)
            if raw_text is None:
                break
            if len(raw_text.encode("utf-8")) > MAX_WS_MESSAGE_BYTES:
                await websocket.close(code=1009)
                break
            try:
                msg = json.loads(raw_text)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("type") == "ping":
                await websocket.send_json({"type": "pong", "server_time": to_utc_iso(utc_now())})
    except WebSocketDisconnect:
        pass
    finally:
        runtime.status_hub.unregister_status_subscriber(sub.subscriber_id)


@router.websocket("/ws/frames/{camera_id}")
async def websocket_frames(websocket: WebSocket, camera_id: int) -> None:
    runtime: MobileRuntime | None = getattr(websocket.app.state, "mobile_runtime", None)
    if runtime is None:
        await websocket.close(code=1011)
        return

    if not _ws_origin_allowed(websocket, runtime):
        await websocket.close(code=1008)
        return

    ticket = websocket.query_params.get("ticket")
    record = runtime.frame_hub.consume_ticket(ticket, expected_camera_id=camera_id)
    if record is None:
        await websocket.close(code=1008)
        return

    ok, allowed_ids, can_view_biometric = await runtime.run_blocking(
        _user_and_scope_sync,
        runtime,
        user_id=record.user_id,
        auth_session_id=record.auth_session_id,
    )
    if not ok or (allowed_ids is not None and int(camera_id) not in allowed_ids):
        await websocket.close(code=1008)
        return

    if runtime.frame_hub.total_subscribers() >= runtime.settings.MAX_VIEWER_CONNECTIONS:
        await websocket.close(code=1008)
        return

    frames_param = (websocket.query_params.get("frames") or "1").strip().lower()
    include_frames = frames_param not in {"0", "false", "no", "off"}

    await websocket.accept()
    sub = runtime.frame_hub.register_subscriber(
        camera_id,
        websocket,
        user_id=record.user_id,
        auth_session_id=record.auth_session_id,
        can_view_biometric=can_view_biometric,
        include_frames=include_frames,
    )
    try:
        proc_sum = dict(runtime.stream_manager.get_camera_processing_summary(camera_id))
        if runtime.analysis_scheduler is not None:
            proc_sum["analysis"] = runtime.analysis_scheduler.get_camera_analysis_summary(camera_id)
        await websocket.send_json(
            {
                "type": "processing_status",
                "camera_id": camera_id,
                "processing": proc_sum,
                "analysis": proc_sum.get("analysis"),
            }
        )
        while True:
            raw_text = await _receive_text_or_shutdown(websocket, runtime)
            if raw_text is None:
                break
            if len(raw_text.encode("utf-8")) > MAX_WS_MESSAGE_BYTES:
                await websocket.close(code=1009)
                break
            try:
                msg = json.loads(raw_text)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("type") == "ping":
                await websocket.send_json({"type": "pong", "server_time": to_utc_iso(utc_now())})
    except WebSocketDisconnect:
        pass
    finally:
        runtime.frame_hub.unregister_subscriber(camera_id, sub.subscriber_id)


@router.websocket("/ws/mobile/{session_id}")
async def websocket_mobile_control(websocket: WebSocket, session_id: str) -> None:
    runtime: MobileRuntime | None = getattr(websocket.app.state, "mobile_runtime", None)
    if runtime is None:
        await websocket.close(code=1011)
        return

    if not _ws_origin_allowed(websocket, runtime):
        await websocket.close(code=1008)
        return

    ticket = websocket.query_params.get("ticket")
    record = runtime.status_hub.consume_ticket(
        ticket,
        expected_purpose="mobile",
        expected_session_id=session_id,
    )
    if record is None:
        await websocket.close(code=1008)
        return

    active_session = next(
        (
            s
            for s in runtime.gateway._sessions.values()  # noqa: SLF001
            if s.session_id == session_id and s.user_id == record.user_id and s.state != "ended"
        ),
        None,
    )
    if active_session is None:
        await websocket.close(code=1008)
        return

    ok, allowed_ids, _ = await asyncio.to_thread(
        _user_and_scope_sync,
        runtime,
        user_id=record.user_id,
        auth_session_id=record.auth_session_id,
    )
    if not ok or (allowed_ids is not None and active_session.camera_id not in allowed_ids):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    socket_id = runtime.status_hub.register_mobile_socket(
        session_id,
        websocket,
        user_id=record.user_id,
        auth_session_id=record.auth_session_id,
    )
    try:
        await websocket.send_json(
            {
                "type": "connected",
                "session_id": session_id,
                "camera_id": active_session.camera_id,
                "server_time": to_utc_iso(utc_now()),
            }
        )
        while True:
            raw_text = await _receive_text_or_shutdown(websocket, runtime)
            if raw_text is None:
                break
            if len(raw_text.encode("utf-8")) > MAX_WS_MESSAGE_BYTES:
                await websocket.close(code=1009)
                break
            try:
                msg = json.loads(raw_text)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("type") == "heartbeat":
                # Informational keepalive only: never alters stream online/frame status.
                await websocket.send_json(
                    {
                        "type": "heartbeat_ack",
                        "session_id": session_id,
                        "server_time": to_utc_iso(utc_now()),
                    }
                )
    except WebSocketDisconnect:
        pass
    finally:
        runtime.status_hub.unregister_mobile_socket(session_id, socket_id)


def _notifications_snapshot_sync(
    runtime: MobileRuntime,
    *,
    allowed_camera_ids: frozenset[int] | None = None,
) -> dict:
    from app.models.retention import Alert
    from app.services import alert_service, analytics_service

    with runtime.session_factory() as db:
        summary = analytics_service.get_alerts_summary_sync(
            db,
            unacked_warn_seconds=int(runtime.settings.ALERT_UNACKED_WARN_SECONDS),
            allowed_camera_ids=allowed_camera_ids,
        )
        from app.models.detection import Detection
        from sqlalchemy.orm import joinedload

        q = select(Alert).options(joinedload(Alert.detection).joinedload(Detection.processing_session))
        if allowed_camera_ids is not None:
            q = q.where(Alert.camera_id.in_(sorted(allowed_camera_ids))) if allowed_camera_ids else q.where(False)
        latest_rows = list(db.scalars(q.order_by(Alert.created_at.desc(), Alert.id.desc()).limit(10)).all())
        cams, facs, locs = alert_service._build_camera_meta_maps(db)  # noqa: SLF001
        latest_alerts = [
            alert_service.build_ws_notification_alert_payload(
                al,
                camera_ctx=alert_service._camera_context(al.camera_id, cams, facs, locs, al.detection),  # noqa: SLF001
            )
            for al in latest_rows
        ]
        return {
            "type": "snapshot",
            "summary": summary,
            "open_counts_by_type": summary["open_by_type"],
            "oldest_open_age_seconds": summary["oldest_open_age_seconds"],
            "latest_alerts": latest_alerts,
        }


@router.websocket("/ws/notifications")
async def websocket_notifications(websocket: WebSocket) -> None:
    runtime: MobileRuntime | None = getattr(websocket.app.state, "mobile_runtime", None)
    if runtime is None:
        await websocket.close(code=1011)
        return

    if not _ws_origin_allowed(websocket, runtime):
        await websocket.close(code=1008)
        return

    if runtime.status_hub.total_notification_subscribers() >= runtime.settings.NOTIFY_MAX_CLIENTS:
        await websocket.close(code=1008)
        return

    ticket = websocket.query_params.get("ticket")
    record = runtime.status_hub.consume_ticket(ticket, expected_purpose="notifications")
    if record is None:
        await websocket.close(code=1008)
        return

    ok, allowed_ids, _ = await runtime.run_blocking(
        _user_and_scope_sync,
        runtime,
        user_id=record.user_id,
        auth_session_id=record.auth_session_id,
    )
    if not ok:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    sub = runtime.status_hub.register_notification_subscriber(
        websocket,
        user_id=record.user_id,
        auth_session_id=record.auth_session_id,
        allowed_camera_ids=allowed_ids,
    )
    try:
        snapshot = await runtime.run_blocking(
            _notifications_snapshot_sync,
            runtime,
            allowed_camera_ids=allowed_ids,
        )
        await websocket.send_json(snapshot)

        while True:
            raw_text = await _receive_text_or_shutdown(websocket, runtime)
            if raw_text is None:
                break
            if len(raw_text.encode("utf-8")) > MAX_WS_MESSAGE_BYTES:
                await websocket.close(code=1009)
                break
            try:
                msg = json.loads(raw_text)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("type") == "ping":
                await websocket.send_json({"type": "pong", "server_time": to_utc_iso(utc_now())})
    except WebSocketDisconnect:
        pass
    finally:
        runtime.status_hub.unregister_notification_subscriber(sub.subscriber_id)
