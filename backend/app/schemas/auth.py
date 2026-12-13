from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class CameraScopeSummary(BaseModel):
    type: Literal["all", "restricted"]
    allowed_camera_count: int | None = None
    restricted: bool = False


class AuthorizationMeSummary(BaseModel):
    deployment_mode: Literal["demo", "operational"]
    demo_banner_text: str | None = None
    review_policy: Literal["off", "required", "optional", "uncertain_only"] = "off"
    active_facility_count: int = 0
    active_authorization_ref: str | None = None
    valid_until: str | None = None
    expiring_soon: bool = False


class UserSummary(BaseModel):
    id: int | None = None
    username: str
    display_name: str | None = None
    role: str
    permissions: list[str] = Field(default_factory=list)
    camera_scope: CameraScopeSummary | None = None
    must_change_password: bool = False
    deployment_mode: Literal["demo", "operational"] = "demo"
    review_policy: Literal["off", "required", "optional", "uncertain_only"] = "off"
    live_overlay: dict[str, Any] = Field(
        default_factory=lambda: {
            "show_names": True,
            "uncertain_shows_name": True,
            "show_score": False,
            "show_no_match_label": False,
            "show_landmarks": False,
            "overlay_style": "reference",
            "name_bar_size": "standard",
            "show_unregistered_boxes": False,
            "show_case_type_tag": False,
            "snapshot_draw_box": False,
        }
    )
    authorization: AuthorizationMeSummary | None = None


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: str
    user: UserSummary


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class ChangePasswordResponse(BaseModel):
    changed: bool = True
    access_token: str
    token_type: str = "bearer"
    user: UserSummary


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{2,63}$")
    display_name: str | None = Field(default=None, max_length=120)
    role: Literal["admin", "operator"] = "operator"
    password: str | None = Field(default=None, min_length=1, max_length=256)
    permissions: list[Literal["biometric_view", "enroll", "review", "processing_control"]] = Field(
        default_factory=lambda: ["biometric_view", "enroll", "review", "processing_control"]
    )
    camera_scope: Literal["all", "restricted"] = "all"
    camera_ids: list[int] = Field(default_factory=list)


class UserUpdateRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=120)
    role: Literal["admin", "operator"] | None = None
    is_active: bool | None = None
    permissions: list[Literal["biometric_view", "enroll", "review", "processing_control"]] | None = None
    camera_scope: Literal["all", "restricted"] | None = None
    camera_ids: list[int] | None = None


class UserManageOut(BaseModel):
    id: int
    username: str
    display_name: str | None = None
    role: str
    is_active: bool
    must_change_password: bool
    password_changed_at: str | None = None
    last_login_at: str | None = None
    camera_scope: str
    permissions: list[str] = Field(default_factory=list)
    camera_ids: list[int] = Field(default_factory=list)
    active_session_count: int = 0
    is_locked_out: bool = False
    created_at: str


class UserCreateResponse(BaseModel):
    user: UserManageOut
    temporary_password: str | None = None


class ResetPasswordResponse(BaseModel):
    user_id: int
    username: str
    temporary_password: str
    must_change_password: bool = True


class AuthSessionOut(BaseModel):
    session_id: str
    user_id: int
    username: str
    role: str
    created_at: str
    expires_at: str
    last_seen_at: str
    revoked_at: str | None = None
    revoke_reason: str | None = None
    user_agent: str | None = None
    is_active: bool = False
