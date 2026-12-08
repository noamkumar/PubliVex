from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.schemas.camera import CameraOut
from app.schemas.detection import LiveOverlaySettingsOut


class DemoPhoneUrlItem(BaseModel):
    label: str
    url: str
    interface: str | None = None
    ip: str | None = None


class DemoQuickVideoOut(BaseModel):
    camera_id: int
    camera_code: str
    session_id: str
    status: str
    sample_fps: float
    enrolled_person_count: int
    stream_video_url: str
    camera: CameraOut
    processing: dict[str, Any]
    message: str


class DemoClearVideoResponse(BaseModel):
    cleared: bool
    camera_id: int | None = None
    camera_code: str | None = None
    media_purged: int = 0
    media_pending: int = 0
    message: str


class DemoQuickPhoneOut(BaseModel):
    camera_id: int
    camera_code: str
    session_id: str
    status: str
    sample_fps: float
    enrolled_person_count: int
    urls: list[DemoPhoneUrlItem]
    qr_url: str
    lan_ips: list[str] = Field(default_factory=list)
    phone_path: str = "/mobile-camera?camera=DEMO-PHONE"
    public_frontend_url: str | None = None
    https_note: str | None = None
    requires_login: bool = True
    camera: CameraOut
    processing: dict[str, Any]
    message: str


class DemoStatusOut(BaseModel):
    deployment_mode: str
    demo_available: bool
    review_policy: str
    live_overlay: LiveOverlaySettingsOut
    enrolled_person_count: int
    active_camera_count: int
    max_active_sources: int | None = None
    quick_video_camera: CameraOut | None = None
    quick_video_processing: dict[str, Any] | None = None
    quick_phone_camera: CameraOut | None = None
    quick_phone_processing: dict[str, Any] | None = None
    phone_urls: list[DemoPhoneUrlItem]
    phone_qr_url: str
    lan_ips: list[str] = Field(default_factory=list)
    phone_path: str = "/mobile-camera?camera=DEMO-PHONE"
    camera_code: str = "DEMO-PHONE"
    public_frontend_url: str | None = None
    https_note: str | None = None
