from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from ai_engine.worker import FaceEngineClient, FaceEngineConfig, FakeFaceEngine
from app.config import Settings
from app.services import mobile_service
from app.services.session_guard import SessionGuard
from app.services.status_hub import StatusHub
from app.storage import MediaStore, build_media_store
from camera_engine.mobile.gateway import MobileGatewayConfig, MobileStreamManager, StreamEvent

logger = logging.getLogger(__name__)


@dataclass
class MobileRuntime:
    settings: Settings
    session_factory: sessionmaker[Session]
    gateway: MobileStreamManager
    status_hub: StatusHub
    session_guard: SessionGuard
    rate_limiter: mobile_service.SignalingRateLimiter
    face_engine: FaceEngineClient
    enroll_rate_limiter: mobile_service.SignalingRateLimiter
    owned_engine: Engine | None = None

    async def on_gateway_event(self, event: StreamEvent) -> None:
        try:
            await asyncio.to_thread(
                mobile_service.persist_gateway_event_sync,
                self.session_factory,
                event,
            )
        except Exception:
            logger.exception(
                "Failed persisting gateway event type=%s camera_id=%s session_id=%s",
                event.event_type,
                event.camera_id,
                event.session_id,
            )

        status_value = (
            event.final_camera_status
            if event.final_camera_status is not None
            else (
                "online"
                if event.state == "connected"
                else ("offline" if event.state == "reconnecting" else "connecting")
            )
        )
        await self.status_hub.broadcast_status(
            {
                "type": "camera_status",
                "event": event.event_type,
                "camera_id": event.camera_id,
                "status": status_value,
                "reason": event.reason,
                "stream": event.summary,
            }
        )
        await self.status_hub.broadcast_notification(
            {
                "type": "camera_status",
                "camera_id": event.camera_id,
                "status": status_value,
                "reason": event.reason,
            }
        )

        if event.event_type == "session_ended":
            await self.status_hub.notify_mobile_session(
                event.session_id,
                {
                    "type": "session_ended",
                    "camera_id": event.camera_id,
                    "session_id": event.session_id,
                    "reason": event.reason,
                },
                close_socket=True,
            )
        elif event.event_type in {"state_changed", "resumed", "viewer_changed"}:
            await self.status_hub.notify_mobile_session(
                event.session_id,
                {
                    "type": "state_changed",
                    "camera_id": event.camera_id,
                    "session_id": event.session_id,
                    "state": event.state,
                    "reason": event.reason,
                    "stream": event.summary,
                },
                close_socket=False,
            )

    async def on_stats_sample(self, camera_id: int, summary: dict[str, Any]) -> None:
        await self.status_hub.maybe_broadcast_stats(
            camera_id,
            {
                "type": "stream_stats",
                "camera_id": camera_id,
                "status": "online" if summary.get("state") == "connected" else summary.get("state"),
                "stream": summary,
            },
        )


class AppRuntime(MobileRuntime):
    """Extended runtime holding Phase 3-6 streaming, face-engine, ingestion, and matching subsystems."""

    def __init__(
        self,
        *,
        frame_hub: Any,
        frame_bus: Any,
        stats_consumer: Any,
        preview_consumer: Any,
        stream_manager: Any,
        media_store: MediaStore | None = None,
        settings_manager: Any = None,
        gallery_cache: Any = None,
        event_writer: Any = None,
        analysis_scheduler: Any = None,
        face_match_consumer: Any = None,
        retention_worker: Any = None,
        health_monitor: Any = None,
        overlay_settings_manager: Any = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.frame_hub = frame_hub
        self.frame_bus = frame_bus
        self.stats_consumer = stats_consumer
        self.preview_consumer = preview_consumer
        self.stream_manager = stream_manager
        self.media_store = media_store
        self.settings_manager = settings_manager
        self.overlay_settings_manager = overlay_settings_manager
        self.gallery_cache = gallery_cache
        self.event_writer = event_writer
        self.analysis_scheduler = analysis_scheduler
        self.face_match_consumer = face_match_consumer
        self.retention_worker = retention_worker
        self.health_monitor = health_monitor

    async def on_analysis_state_change(self, camera_id: int, analysis_summary: dict[str, Any]) -> None:
        from app.services import processing_service

        proc_summary = self.stream_manager.get_camera_processing_summary(camera_id)
        session_id = proc_summary.get("session_id")
        if session_id:
            await asyncio.to_thread(
                processing_service.persist_analysis_state_sync,
                self.session_factory,
                session_id,
                analysis_summary,
            )
        proc_with_analysis = {**proc_summary, "analysis": analysis_summary}
        payload = {
            "type": "processing_state",
            "event": "analysis_state",
            "camera_id": camera_id,
            "processing": proc_with_analysis,
            "analysis": analysis_summary,
            "error_message": analysis_summary.get("last_error"),
        }
        await self.status_hub.broadcast_status(payload)
        await self.frame_hub.broadcast_status(
            camera_id,
            {
                "type": "processing_status",
                "event": "analysis_state",
                "camera_id": camera_id,
                "processing": proc_with_analysis,
                "analysis": analysis_summary,
                "error_message": analysis_summary.get("last_error"),
            },
        )

    async def on_ingest_event(self, event: Any) -> None:
        import asyncio
        from app.services import processing_service

        is_terminal = event.event in {"completed", "completed_with_errors", "stopped", "error", "failed"}
        if self.analysis_scheduler is not None:
            if is_terminal:
                analysis_summary = self.analysis_scheduler.finalize_session_summary(
                    event.session_id, event.camera_id
                )
            else:
                analysis_summary = self.analysis_scheduler.get_session_analysis_summary(event.session_id)
        else:
            analysis_summary = None

        await asyncio.to_thread(
            processing_service.persist_ingest_event_sync,
            self.session_factory,
            event,
            analysis_summary,
        )
        proc_summary = dict(event.summary or {})
        if analysis_summary is not None:
            proc_summary["analysis"] = analysis_summary
        payload = {
            "type": "processing_state",
            "event": event.event,
            "camera_id": event.camera_id,
            "camera_code": event.camera_code,
            "status": event.camera_status,
            "processing": proc_summary,
            "analysis": analysis_summary,
            "reason": event.reason,
            "error_message": event.error_message,
        }
        if event.event == "stats":
            await self.status_hub.maybe_broadcast_stats(event.camera_id + 1_000_000, payload)
        else:
            await self.status_hub.broadcast_status(payload)
            await self.status_hub.broadcast_notification(
                {
                    "type": "camera_status",
                    "camera_id": event.camera_id,
                    "camera_code": event.camera_code,
                    "status": event.camera_status,
                    "reason": event.reason,
                }
            )
            await self.frame_hub.broadcast_status(
                event.camera_id,
                {
                    "type": "processing_status",
                    "event": event.event,
                    "camera_id": event.camera_id,
                    "processing": proc_summary,
                    "analysis": analysis_summary,
                    "reason": event.reason,
                    "error_message": event.error_message,
                },
            )


def build_mobile_runtime(
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
    owned_engine: Engine | None = None,
    testing_fake_face_engine: FakeFaceEngine | None = None,
) -> AppRuntime:
    import asyncio
    from app.services.alert_service import CameraHealthMonitor
    from app.services.analysis.event_writer import EventWriter
    from app.services.analysis.gallery_cache import GalleryCache
    from app.services.analysis.scheduler import AnalysisScheduler, FaceMatchConsumer
    from app.services.analysis.settings_store import LiveOverlaySettingsManager, MatchingSettingsManager
    from app.services.frame_hub import FramePreviewHub
    from app.services.retention_service import RetentionWorker
    from camera_engine.consumers import PreviewConsumer, StatsConsumer
    from camera_engine.frame_bus import FrameBus
    from camera_engine.stream_manager import IngestConfig, StreamManager

    status_hub = StatusHub(ticket_ttl_seconds=settings.WS_TICKET_TTL_SECONDS)
    frame_hub = FramePreviewHub(ticket_ttl_seconds=settings.WS_TICKET_TTL_SECONDS)
    rate_limiter = mobile_service.SignalingRateLimiter(max_per_min=settings.SIGNALING_RATE_LIMIT_PER_MIN)
    enroll_rate_limiter = mobile_service.SignalingRateLimiter(max_per_min=settings.ENROLL_RATE_LIMIT_PER_MIN)

    async def _on_candidate_persisted(summary: dict[str, Any]) -> None:
        det_ws = summary.get("detection_ws_payload")
        if det_ws is not None:
            await status_hub.broadcast_notification(det_ws)
        al_ws = summary.get("alert_ws_payload")
        if al_ws is not None:
            await status_hub.broadcast_notification(al_ws)

    face_cfg = FaceEngineConfig(
        model_name=settings.FACE_MODEL_NAME,
        model_dir=str(settings.face_model_dir_path),
        device=settings.FACE_DEVICE,
        det_size=settings.FACE_DET_SIZE,
        min_det_score=settings.FACE_MIN_DET_SCORE,
        job_timeout_seconds=settings.FACE_JOB_TIMEOUT_SECONDS,
        max_pending_jobs=settings.FACE_MAX_PENDING_JOBS,
        preload=settings.FACE_PRELOAD,
        workers=settings.FACE_WORKERS,
        ort_intra_op_threads=settings.FACE_ORT_INTRA_OP_THREADS,
        ort_inter_op_threads=settings.FACE_ORT_INTER_OP_THREADS,
    )
    face_engine = FaceEngineClient(face_cfg, testing_fake=testing_fake_face_engine)

    media_store = build_media_store(settings)
    media_store.ensure_dirs()
    settings_manager = MatchingSettingsManager(settings)
    overlay_settings_manager = LiveOverlaySettingsManager(settings)
    frame_hub.attach_overlay_config_getter(lambda: overlay_settings_manager.ensure_loaded(session_factory).as_dict())
    gallery_cache = GalleryCache(settings)
    event_writer = EventWriter(
        settings=settings,
        session_factory=session_factory,
        media_store=media_store,
        on_candidate_persisted=_on_candidate_persisted,
    )
    retention_worker = RetentionWorker(settings=settings, session_factory=session_factory, store=media_store)
    health_monitor = CameraHealthMonitor(settings=settings, session_factory=session_factory)

    gw_config = MobileGatewayConfig(
        max_width=settings.MOBILE_VIDEO_MAX_WIDTH,
        max_height=settings.MOBILE_VIDEO_MAX_HEIGHT,
        max_fps=settings.MOBILE_VIDEO_MAX_FPS,
        ice_stun_urls=tuple(settings.ice_stun_urls_list),
        frame_stall_seconds=settings.FRAME_STALL_SECONDS,
        connect_timeout_seconds=settings.CONNECT_TIMEOUT_SECONDS,
        reconnect_grace_seconds=settings.RECONNECT_GRACE_SECONDS,
        max_viewer_connections=settings.MAX_VIEWER_CONNECTIONS,
        max_sdp_bytes=settings.MAX_SDP_BYTES,
    )

    runtime: AppRuntime | None = None

    async def _dispatch_event(event: StreamEvent) -> None:
        assert runtime is not None
        await runtime.on_gateway_event(event)

    async def _dispatch_stats(cam_id: int, summary: dict[str, Any]) -> None:
        assert runtime is not None
        await runtime.on_stats_sample(cam_id, summary)

    async def _dispatch_ingest_event(event: Any) -> None:
        assert runtime is not None
        await runtime.on_ingest_event(event)

    async def _dispatch_analysis_state(cam_id: int, analysis_summary: dict[str, Any]) -> None:
        assert runtime is not None
        await runtime.on_analysis_state_change(cam_id, analysis_summary)

    gateway = MobileStreamManager(
        config=gw_config,
        on_event=_dispatch_event,
        on_stats_sample=_dispatch_stats,
    )
    session_guard = SessionGuard(
        gateway=gateway,
        session_factory=session_factory,
        interval_seconds=settings.SESSION_GUARD_INTERVAL_SECONDS,
    )

    frame_bus = FrameBus()
    stats_consumer = StatsConsumer()
    preview_consumer = PreviewConsumer(
        has_subscribers=frame_hub.has_subscribers,
        on_preview_frame=frame_hub.broadcast_frame,
        jpeg_quality=settings.FRAME_JPEG_QUALITY,
    )
    analysis_scheduler = AnalysisScheduler(
        settings=settings,
        session_factory=session_factory,
        face_engine=face_engine,
        gallery_cache=gallery_cache,
        settings_manager=settings_manager,
        event_writer=event_writer,
        frame_bus=frame_bus,
        on_analysis_result=frame_hub.broadcast_analysis_result,
        on_state_change=_dispatch_analysis_state,
    )
    face_match_consumer = FaceMatchConsumer(analysis_scheduler)

    frame_bus.register_consumer(stats_consumer)
    frame_bus.register_consumer(preview_consumer)
    frame_bus.register_consumer(face_match_consumer)

    ingest_cfg = IngestConfig(
        max_concurrent=settings.MAX_CONCURRENT_PROCESSING,
        default_sample_fps=settings.DEFAULT_SAMPLE_FPS,
        max_frame_side=settings.MAX_FRAME_SIDE,
        jpeg_quality=settings.FRAME_JPEG_QUALITY,
        live_reconnect_max_seconds=settings.LIVE_RECONNECT_MAX_SECONDS,
        rtsp_open_timeout_ms=settings.RTSP_OPEN_TIMEOUT_MS,
        rtsp_read_timeout_ms=settings.RTSP_READ_TIMEOUT_MS,
        rtsp_transport=settings.RTSP_TRANSPORT,
        recorded_credits=settings.RECORDED_CREDITS,
        child_stop_timeout_seconds=settings.CHILD_STOP_TIMEOUT_SECONDS,
        child_silence_timeout_seconds=settings.CHILD_SILENCE_TIMEOUT_SECONDS,
    )
    stream_manager = StreamManager(
        config=ingest_cfg,
        frame_bus=frame_bus,
        stats_consumer=stats_consumer,
        mobile_gateway=gateway,
        on_event=_dispatch_ingest_event,
    )
    analysis_scheduler.attach_pipeline(stream_manager=stream_manager, frame_bus=frame_bus)
    session_guard.attach_stream_manager(stream_manager)
    session_guard.attach_ws_hubs(status_hub=status_hub, frame_hub=frame_hub, settings=settings)

    runtime = AppRuntime(
        settings=settings,
        session_factory=session_factory,
        gateway=gateway,
        status_hub=status_hub,
        session_guard=session_guard,
        rate_limiter=rate_limiter,
        face_engine=face_engine,
        enroll_rate_limiter=enroll_rate_limiter,
        owned_engine=owned_engine,
        frame_hub=frame_hub,
        frame_bus=frame_bus,
        stats_consumer=stats_consumer,
        preview_consumer=preview_consumer,
        stream_manager=stream_manager,
        media_store=media_store,
        settings_manager=settings_manager,
        gallery_cache=gallery_cache,
        event_writer=event_writer,
        analysis_scheduler=analysis_scheduler,
        face_match_consumer=face_match_consumer,
        retention_worker=retention_worker,
        health_monitor=health_monitor,
        overlay_settings_manager=overlay_settings_manager,
    )
    health_monitor.attach_runtime(runtime)
    return runtime


def get_mobile_runtime(request: Request) -> MobileRuntime:
    rt = getattr(request.app.state, "mobile_runtime", None)
    if rt is None:
        raise HTTPException(status_code=503, detail="Mobile streaming runtime is not initialized.")
    return rt
