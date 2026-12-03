from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models.camera import Camera
from app.models.mobile import CameraAssignment
from app.models.user import User
from camera_engine.mobile.gateway import MobileStreamManager

logger = logging.getLogger(__name__)


def find_stream_revocations_sync(
    session_factory: sessionmaker[Session],
    active_sessions: list[tuple[int, str, int]],
) -> list[tuple[int, str, str, str]]:
    """Inspect active stream (camera_id, session_id, user_id) against current DB permissions.

    Returns list of (camera_id, session_id, end_reason, final_camera_status) to terminate.
    """
    if not active_sessions:
        return []

    revocations: list[tuple[int, str, str, str]] = []
    with session_factory() as db:
        for camera_id, session_id, user_id in active_sessions:
            user = db.scalar(select(User).where(User.id == user_id))
            if user is None or not user.is_active:
                revocations.append((camera_id, session_id, "operator_deactivated", "offline"))
                continue

            cam = db.scalar(select(Camera).where(Camera.id == camera_id))
            if cam is None:
                revocations.append((camera_id, session_id, "camera_removed", "offline"))
                continue
            if not cam.is_enabled:
                revocations.append((camera_id, session_id, "camera_disabled", "disabled"))
                continue
            if cam.source_type != "MOBILE" or cam.source_mode != "LIVE":
                revocations.append((camera_id, session_id, "source_changed", "offline"))
                continue

            assigned = db.scalar(
                select(CameraAssignment.id).where(
                    CameraAssignment.camera_id == camera_id,
                    CameraAssignment.user_id == user_id,
                )
            )
            if assigned is None:
                revocations.append((camera_id, session_id, "assignment_revoked", "offline"))

    return revocations


class SessionGuard:
    """Periodic background guard ensuring active publishers remain authorized in the DB."""

    def __init__(
        self,
        *,
        gateway: MobileStreamManager,
        session_factory: sessionmaker[Session],
        interval_seconds: float = 10.0,
    ) -> None:
        self._gateway = gateway
        self._session_factory = session_factory
        self._interval_seconds = interval_seconds
        self._task: asyncio.Task[Any] | None = None
        self._running = False

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(self._interval_seconds)
                await self.check_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("SessionGuard iteration failed")

    def attach_stream_manager(self, stream_manager: Any) -> None:
        self._stream_manager = stream_manager

    async def check_once(self) -> int:
        from app.services import processing_service

        active_tuples: list[tuple[int, str, int]] = []
        # Inspect active gateway sessions snapshot without mutating
        for cam_id, sess in list(self._gateway._sessions.items()):  # noqa: SLF001
            if sess.state != "ended":
                active_tuples.append((cam_id, sess.session_id, sess.user_id))

        ended_count = 0
        if active_tuples:
            revocations = await asyncio.to_thread(
                find_stream_revocations_sync,
                self._session_factory,
                active_tuples,
            )
            for camera_id, session_id, reason, final_status in revocations:
                ended = await self._gateway.end_session(
                    camera_id,
                    reason=reason,
                    final_camera_status=final_status,
                    expected_session_id=session_id,
                )
                if ended is not None:
                    ended_count += 1

        sm = getattr(self, "_stream_manager", None)
        if sm is not None:
            proc_active: list[tuple[int, str, int]] = []
            for cam_id in sm.active_camera_ids():
                owner = sm.get_session_owner(cam_id)
                if owner is not None:
                    proc_active.append((cam_id, owner[0], owner[1]))
            if proc_active:
                from app.config import get_settings

                proc_cfg = getattr(self, "_settings", None) or get_settings()
                proc_revocations = await asyncio.to_thread(
                    processing_service.find_processing_revocations_sync,
                    self._session_factory,
                    proc_active,
                    settings=proc_cfg,
                )
                for camera_id, _session_id, reason in proc_revocations:
                    stopped = await sm.stop_session(camera_id, reason=reason)
                    if stopped is not None:
                        ended_count += 1

        sh = getattr(self, "_status_hub", None)
        fh = getattr(self, "_frame_hub", None)
        if sh is not None or fh is not None:
            from app.auth.security import is_session_active_sync
            from app.config import get_settings

            cfg = getattr(self, "_settings", None) or get_settings()
            ws_pairs: set[tuple[int, str]] = set()
            if sh is not None and hasattr(sh, "active_subscriber_sessions"):
                ws_pairs.update(sh.active_subscriber_sessions())
            if fh is not None and hasattr(fh, "active_subscriber_sessions"):
                ws_pairs.update(fh.active_subscriber_sessions())
            if ws_pairs:
                def _find_dead_ws_sessions() -> list[str]:
                    dead: list[str] = []
                    for uid, jti in ws_pairs:
                        if not is_session_active_sync(
                            self._session_factory, session_jti=jti, user_id=uid, settings=cfg
                        ):
                            dead.append(jti)
                    return dead

                dead_jtis = await asyncio.to_thread(_find_dead_ws_sessions)
                if dead_jtis:
                    if sh is not None and hasattr(sh, "revoke_session_jtis"):
                        ended_count += await sh.revoke_session_jtis(dead_jtis)
                    if fh is not None and hasattr(fh, "revoke_session_jtis"):
                        ended_count += await fh.revoke_session_jtis(dead_jtis)

        return ended_count

    def attach_ws_hubs(self, *, status_hub: Any, frame_hub: Any, settings: Any = None) -> None:
        self._status_hub = status_hub
        self._frame_hub = frame_hub
        self._settings = settings
