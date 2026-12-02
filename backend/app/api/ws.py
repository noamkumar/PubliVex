from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.security import get_current_user
from app.database.base import to_utc_iso, utc_now
from app.database.session import get_db
from app.errors import AppError
from app.models.camera import Camera
from app.models.user import User
from app.schemas.mobile import WsTicketRequest, WsTicketResponse
from app.services import mobile_service
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(tags=["websockets"])

MAX_WS_MESSAGE_BYTES = 4096


def _ws_origin_allowed(websocket: WebSocket, runtime: MobileRuntime) -> bool:
    origin = websocket.headers.get("origin")
    if origin is None:
        return True
    return origin in runtime.settings.cors_origins_list


def _user_is_active_sync(runtime: MobileRuntime, user_id: int) -> bool:
    with runtime.session_factory() as db:
        usr = db.scalar(select(User).where(User.id == user_id))
        return bool(usr and usr.is_active)


def _mobile_snapshot_sync(runtime: MobileRuntime) -> list[dict]:
    with runtime.session_factory() as db:
        cams = list(db.scalars(select(Camera).order_by(Camera.id.asc())).all())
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
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> WsTicketResponse:
    if payload.purpose == "frames":
        if payload.camera_id is None:
            raise AppError(
                422,
                "VALIDATION_ERROR",
                "camera_id is required for frames WebSocket tickets.",
                {"camera_id": "camera_id is required when purpose='frames'."},
            )
        cam = mobile_service.get_camera_or_404(db, payload.camera_id)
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
        )
        return WsTicketResponse(ticket=ticket, purpose="frames", expires_in_seconds=ttl)

    if payload.purpose == "mobile":
        if not payload.session_id:
            raise AppError(422, "VALIDATION_ERROR", "session_id is required for mobile WebSocket tickets.")
        matched = any(
            s.session_id == payload.session_id and s.user_id == current_user.id and s.state != "ended"
            for s in runtime.gateway._sessions.values()  # noqa: SLF001
        )
        if not matched:
            raise AppError(403, "FORBIDDEN", "No active mobile session owned by current user matches session_id.")

    ticket = runtime.status_hub.issue_ticket(
        user_id=current_user.id,
        username=current_user.username,
        purpose=payload.purpose,
        session_id=payload.session_id if payload.purpose == "mobile" else None,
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

    is_active = await asyncio.to_thread(_user_is_active_sync, runtime, record.user_id)
    if not is_active:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    sub = runtime.status_hub.register_status_subscriber(websocket, user_id=record.user_id)
    try:
        cameras_snapshot = await asyncio.to_thread(_mobile_snapshot_sync, runtime)
        for item in cameras_snapshot:
            proc_sum = dict(runtime.stream_manager.get_camera_processing_summary(item["camera_id"]))
            if runtime.analysis_scheduler is not None:
                proc_sum["analysis"] = runtime.analysis_scheduler.get_camera_analysis_summary(item["camera_id"])
            item["processing"] = proc_sum
            item["analysis"] = proc_sum.get("analysis")
        await websocket.send_json({"type": "snapshot", "cameras": cameras_snapshot})

        while True:
            raw_text = await websocket.receive_text()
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

    is_active = await asyncio.to_thread(_user_is_active_sync, runtime, record.user_id)
    if not is_active:
        await websocket.close(code=1008)
        return

    if runtime.frame_hub.total_subscribers() >= runtime.settings.MAX_VIEWER_CONNECTIONS:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    sub = runtime.frame_hub.register_subscriber(camera_id, websocket, user_id=record.user_id)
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
            raw_text = await websocket.receive_text()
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

    is_active = await asyncio.to_thread(_user_is_active_sync, runtime, record.user_id)
    if not is_active:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    socket_id = runtime.status_hub.register_mobile_socket(session_id, websocket, user_id=record.user_id)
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
            raw_text = await websocket.receive_text()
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
