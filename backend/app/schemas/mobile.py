from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class IceServerOut(BaseModel):
    urls: list[str]


class StreamSummaryOut(BaseModel):
    state: str = "idle"
    session_id: str | None = None
    operator_id: int | None = None
    operator_username: str | None = None
    started_at: str | None = None
    connected_at: str | None = None
    last_frame_at: str | None = None
    fps: float = 0.0
    frames_received: int = 0
    width: int | None = None
    height: int | None = None
    viewer_count: int = 0
    facing_mode: str | None = None
    reconnect_count: int = 0


class AssignedOperatorOut(BaseModel):
    user_id: int
    username: str
    role: str
    is_active: bool
    assigned_at: str


class CameraOperatorsUpdateRequest(BaseModel):
    user_ids: list[int] = Field(default_factory=list)


class CameraOperatorsResponse(BaseModel):
    camera_id: int
    camera_code: str
    operators: list[AssignedOperatorOut]


class StreamReleaseResponse(BaseModel):
    camera_id: int
    released: bool
    ended_session_id: str | None = None
    status: str
    message: str


class MobileOfferRequest(BaseModel):
    sdp: str = Field(min_length=1)
    type: Literal["offer"] = "offer"
    facing_mode: Literal["environment", "user", "unknown"] | None = None
    session_id: str | None = Field(default=None, max_length=64)


class MobileOfferResponse(BaseModel):
    session_id: str
    camera_id: int
    sdp: str
    type: Literal["answer"] = "answer"
    ice_servers: list[IceServerOut] = Field(default_factory=list)
    resumed: bool = False
    reconnect_count: int = 0
    processing_session_id: str | None = None
    processing_status: str | None = None


class MobileStopRequest(BaseModel):
    session_id: str | None = Field(default=None, max_length=64)


class MobileStopResponse(BaseModel):
    camera_id: int
    session_id: str | None = None
    stopped: bool
    status: str
    message: str


class MobileConfigOut(BaseModel):
    webrtc_available: bool
    webrtc_error: str | None = None
    ice_servers: list[IceServerOut] = Field(default_factory=list)
    max_width: int
    max_height: int
    max_fps: int
    max_bitrate_bps: int = 2_000_000
    hd_max_width: int = 1920
    hd_max_height: int = 1080
    hd_max_fps: int = 30
    hd_max_bitrate_bps: int = 4_000_000
    video_only: bool = True


class ViewerOfferRequest(BaseModel):
    sdp: str = Field(min_length=1)
    type: Literal["offer"] = "offer"


class ViewerOfferResponse(BaseModel):
    viewer_id: str
    camera_id: int
    session_id: str
    sdp: str
    type: Literal["answer"] = "answer"
    ice_servers: list[IceServerOut] = Field(default_factory=list)


class ViewerStopRequest(BaseModel):
    viewer_id: str = Field(min_length=1, max_length=64)


class ViewerStopResponse(BaseModel):
    camera_id: int
    viewer_id: str
    stopped: bool


class WsTicketRequest(BaseModel):
    purpose: Literal["status", "mobile", "frames", "notifications"]
    session_id: str | None = Field(default=None, max_length=64)
    camera_id: int | None = None


class WsTicketResponse(BaseModel):
    ticket: str
    purpose: str
    expires_in_seconds: int


class StreamSessionOut(BaseModel):
    id: str
    camera_id: int
    user_id: int
    username: str | None = None
    status: str
    started_at: str
    connected_at: str | None = None
    ended_at: str | None = None
    end_reason: str | None = None
    last_frame_at: str | None = None
    frames_received: int
    reconnect_count: int
    facing_mode: str | None = None
    width: int | None = None
    height: int | None = None


class UserSummaryOut(BaseModel):
    id: int
    username: str
    role: str
    is_active: bool
    created_at: str
