from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute, APIWebSocketRoute
from starlette.routing import BaseRoute

from app.auth.access import get_camera_scope
from app.auth.security import (
    get_current_auth,
    get_current_auth_for_password_flow,
    get_current_user,
    require_admin,
)


@dataclass(frozen=True, slots=True)
class RouteAuthPolicy:
    auth: str  # public | any_auth | allow_pw_change | admin_only | ws_ticket
    permission: str | None = None
    camera_scoped: str = "no"  # no | yes | facility_cameras | ws_filtered
    note: str = ""


# Canonical policy expectations for every backend HTTP & WebSocket endpoint.
# Verified by tests and `python -m app.cli authz-matrix` against FastAPI dependencies.
ROUTE_POLICIES: dict[tuple[str, str], RouteAuthPolicy] = {
    # Health / System public routes
    ("GET", "/api/system/health"): RouteAuthPolicy(
        "public",
        note="System health, SQLite runtime PRAGMA/storage metrics, and engine readiness (no secrets or PII)",
    ),
    # Authentication & Self-service
    ("POST", "/api/auth/login"): RouteAuthPolicy("public", note="Credential verification & revocable DB session creation"),
    ("POST", "/api/auth/logout"): RouteAuthPolicy(
        "allow_pw_change",
        note="Revokes active auth_session row idempotently",
    ),
    ("POST", "/api/auth/change-password"): RouteAuthPolicy(
        "allow_pw_change",
        note="Changes own password, clears must_change_password, revokes other sessions",
    ),
    ("GET", "/api/auth/me"): RouteAuthPolicy(
        "allow_pw_change",
        note="Returns current user identity, permissions, camera scope summary, must_change_password, and mode summary",
    ),
    ("POST", "/api/ws-ticket"): RouteAuthPolicy(
        "any_auth",
        note="Issues single-use 30s WebSocket ticket bound to auth_session_id and camera scope",
    ),
    ("POST", "/api/auth/ws-ticket"): RouteAuthPolicy(
        "any_auth",
        note="Issues single-use 30s WebSocket ticket bound to auth_session_id and camera scope",
    ),
    # Admin User & Session Management
    ("GET", "/api/users"): RouteAuthPolicy("admin_only", note="List staff users, permissions, scope, and session counts"),
    ("POST", "/api/users"): RouteAuthPolicy("admin_only", note="Create operator/admin account with explicit password/temp password"),
    ("PATCH", "/api/users/{user_id}"): RouteAuthPolicy(
        "admin_only",
        note="Update display name, role, active state, camera_scope/camera_ids, or 4 permissions (revokes sessions on change)",
    ),
    ("POST", "/api/users/{user_id}/reset-password"): RouteAuthPolicy(
        "admin_only",
        note="Generate temporary password, set must_change_password, revoke sessions",
    ),
    ("GET", "/api/admin/sessions"): RouteAuthPolicy("admin_only", note="List recent revocable auth sessions"),
    ("POST", "/api/admin/users/{user_id}/revoke-sessions"): RouteAuthPolicy(
        "admin_only",
        note="Revoke all active DB & WebSocket sessions for user",
    ),
    ("POST", "/api/admin/users/{user_id}/unlock"): RouteAuthPolicy(
        "admin_only",
        note="Clear auth failure lockout counters for user",
    ),
    # Admin Storage, Retention, Integrity & Backups
    ("GET", "/api/admin/storage/summary"): RouteAuthPolicy("admin_only"),
    ("GET", "/api/admin/retention"): RouteAuthPolicy("admin_only"),
    ("PUT", "/api/admin/retention"): RouteAuthPolicy("admin_only"),
    ("POST", "/api/admin/retention/dry-run"): RouteAuthPolicy("admin_only"),
    ("POST", "/api/admin/retention/execute"): RouteAuthPolicy("admin_only"),
    ("GET", "/api/admin/backups"): RouteAuthPolicy("admin_only"),
    ("GET", "/api/admin/audit"): RouteAuthPolicy("admin_only", note="Paginated filtered admin audit log viewer"),
    ("GET", "/api/admin/security-check"): RouteAuthPolicy("admin_only", note="Run configuration security checker"),
    ("POST", "/api/admin/security-check"): RouteAuthPolicy("admin_only", note="Run and audit configuration security check"),
    ("GET", "/api/authorization-records"): RouteAuthPolicy("admin_only", note="List operational authorization records"),
    ("POST", "/api/authorization-records"): RouteAuthPolicy("admin_only", note="Create facility authorization record"),
    ("POST", "/api/authorization-records/{record_id}/revoke"): RouteAuthPolicy(
        "admin_only",
        note="Revoke authorization record (stops active operational facility processing sessions)",
    ),
    ("GET", "/{full_path:path}"): RouteAuthPolicy(
        "public",
        note="Serves built frontend static assets and SPA index fallback (never intercepts /api, /ws, /storage)",
    ),
    ("GET", "/api/admin/integrity"): RouteAuthPolicy("admin_only"),
    ("POST", "/api/admin/integrity/check"): RouteAuthPolicy("admin_only"),
    ("POST", "/api/admin/db/maintenance"): RouteAuthPolicy("admin_only"),
    # System Settings & Calibration
    ("GET", "/api/settings/matching"): RouteAuthPolicy("admin_only", note="View matching calibration thresholds"),
    ("PATCH", "/api/settings/matching"): RouteAuthPolicy("admin_only", note="Update matching calibration thresholds"),
    ("GET", "/api/settings/review-policy"): RouteAuthPolicy(
        "admin_only",
        note="View effective review policy ('required' or 'optional')",
    ),
    ("PATCH", "/api/settings/review-policy"): RouteAuthPolicy(
        "admin_only",
        note="Switch review policy in demo mode (locked to 'required' in operational mode)",
    ),
    ("GET", "/api/settings/live-overlay"): RouteAuthPolicy(
        "admin_only",
        note="View live frame overlay display settings (names/score/no_match/landmarks)",
    ),
    ("PATCH", "/api/settings/live-overlay"): RouteAuthPolicy(
        "admin_only",
        note="Update live frame overlay display settings",
    ),
    ("POST", "/api/settings/reextract-embeddings"): RouteAuthPolicy(
        "admin_only",
        note="Re-extract active reference face embeddings with currently configured recognition model",
    ),
    # Demo Quick Start (demo mode only; 403 DEMO_ONLY in operational mode)
    ("GET", "/api/demo/status"): RouteAuthPolicy(
        "any_auth",
        camera_scoped="yes",
        note="Demo Quick Start status, enrolled counts, and LAN phone URLs (403 DEMO_ONLY in operational)",
    ),
    ("POST", "/api/demo/quick-phone"): RouteAuthPolicy(
        "any_auth",
        permission="processing_control",
        camera_scoped="yes",
        note="Prepare DEMO-PHONE in waiting_for_source with LAN URLs (requires scope=all; demo only)",
    ),
    # Facilities & Locations
    ("GET", "/api/facilities"): RouteAuthPolicy(
        "any_auth",
        camera_scoped="facility_cameras",
        note="Restricted operators see only facilities/locations containing permitted cameras",
    ),
    ("POST", "/api/facilities"): RouteAuthPolicy("admin_only"),
    ("PATCH", "/api/facilities/{facility_id}"): RouteAuthPolicy("admin_only"),
    ("GET", "/api/facilities/{facility_id}/locations"): RouteAuthPolicy(
        "any_auth",
        camera_scoped="facility_cameras",
        note="Returns 404 when restricted operator has no permitted cameras in facility",
    ),
    ("POST", "/api/facilities/{facility_id}/locations"): RouteAuthPolicy("admin_only"),
    ("PATCH", "/api/locations/{location_id}"): RouteAuthPolicy("admin_only"),
    ("DELETE", "/api/locations/{location_id}"): RouteAuthPolicy("admin_only"),
    # Cameras, Sources & Legacy Per-Camera Operator Assignment
    ("GET", "/api/cameras"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("POST", "/api/cameras"): RouteAuthPolicy("admin_only"),
    ("GET", "/api/cameras/{camera_id}"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("PATCH", "/api/cameras/{camera_id}"): RouteAuthPolicy("admin_only"),
    ("PATCH", "/api/cameras/{camera_id}/clock"): RouteAuthPolicy("admin_only"),
    ("POST", "/api/cameras/{camera_id}/enable"): RouteAuthPolicy("admin_only"),
    ("POST", "/api/cameras/{camera_id}/disable"): RouteAuthPolicy("admin_only"),
    ("GET", "/api/cameras/{camera_id}/delete-preview"): RouteAuthPolicy("admin_only"),
    ("DELETE", "/api/cameras/{camera_id}"): RouteAuthPolicy("admin_only"),
    ("POST", "/api/cameras/{camera_id}/erase"): RouteAuthPolicy("admin_only"),
    ("POST", "/api/cameras/{camera_id}/test"): RouteAuthPolicy("admin_only"),
    ("POST", "/api/cameras/{camera_id}/source-upload"): RouteAuthPolicy("admin_only"),
    ("GET", "/api/cameras/{camera_id}/operators"): RouteAuthPolicy("admin_only"),
    ("PUT", "/api/cameras/{camera_id}/operators"): RouteAuthPolicy("admin_only"),
    ("POST", "/api/cameras/{camera_id}/release-stream"): RouteAuthPolicy("admin_only"),
    ("GET", "/api/cameras/{camera_id}/video"): RouteAuthPolicy(
        "any_auth",
        camera_scoped="yes",
        note="Stream uploaded recorded video with HTTP Range support",
    ),
    ("GET", "/api/cameras/{camera_id}/recorded-overlays"): RouteAuthPolicy(
        "any_auth",
        camera_scoped="yes",
        note="Cached session overlays for recorded replay (biometric-filtered per user)",
    ),
    # Monitor & Stream Controls
    ("POST", "/api/cameras/{camera_id}/viewer/offer"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("POST", "/api/cameras/{camera_id}/viewer/stop"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    # Video Processing Library & Ticketed Playback
    ("GET", "/api/videos"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("POST", "/api/videos/upload"): RouteAuthPolicy(
        "any_auth",
        permission="processing_control",
        camera_scoped="yes",
        note="Upload and probe recorded video file into Video Processing library",
    ),
    ("PATCH", "/api/videos/{media_id}"): RouteAuthPolicy(
        "any_auth",
        permission="processing_control",
        camera_scoped="yes",
    ),
    ("DELETE", "/api/videos/{media_id}"): RouteAuthPolicy(
        "any_auth",
        permission="processing_control",
        camera_scoped="yes",
    ),
    ("POST", "/api/videos/{media_id}/select-active"): RouteAuthPolicy(
        "any_auth",
        permission="processing_control",
        camera_scoped="yes",
    ),
    ("POST", "/api/videos/{media_id}/time-overlay/detect"): RouteAuthPolicy(
        "any_auth",
        permission="processing_control",
        camera_scoped="yes",
        note="Detect and verify on-screen CCTV clock overlay using RapidOCR",
    ),
    ("POST", "/api/videos/{media_id}/process"): RouteAuthPolicy(
        "any_auth",
        permission="processing_control",
        camera_scoped="yes",
    ),
    ("POST", "/api/videos/{media_id}/playback-ticket"): RouteAuthPolicy(
        "any_auth",
        camera_scoped="yes",
        note="Mints short-lived JWT playback ticket bound to user + auth_session + media_id",
    ),
    ("GET", "/api/videos/{media_id}/stream"): RouteAuthPolicy(
        "media_ticket",
        camera_scoped="yes",
        note="HTTP Range video streaming authenticated via short-lived ?ticket= or Bearer JWT",
    ),
    ("GET", "/api/videos/{media_id}/overlay"): RouteAuthPolicy(
        "any_auth",
        camera_scoped="yes",
        note="Persisted DetectionSample replay boxes gated by biometric_view and live_overlay settings",
    ),
    # Mobile Camera Upload & Handshake
    ("GET", "/api/mobile/config"): RouteAuthPolicy(
        "any_auth",
        note="Returns mobile WebRTC availability, ICE server config, and video constraints",
    ),
    ("GET", "/api/mobile/cameras"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("POST", "/api/cameras/{camera_id}/mobile/offer"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("POST", "/api/cameras/{camera_id}/mobile/stop"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/cameras/{camera_id}/sessions"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    # Processing Controls
    ("POST", "/api/cameras/{camera_id}/processing/start"): RouteAuthPolicy(
        "any_auth",
        permission="processing_control",
        camera_scoped="yes",
        note="Operational mode also requires active legal authorization_record",
    ),
    ("POST", "/api/cameras/{camera_id}/processing/stop"): RouteAuthPolicy(
        "any_auth",
        permission="processing_control",
        camera_scoped="yes",
    ),
    ("GET", "/api/cameras/{camera_id}/processing/status"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("PATCH", "/api/cameras/{camera_id}/processing-settings"): RouteAuthPolicy("admin_only"),
    ("GET", "/api/processing/status"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/processing/sessions"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/processing/sessions/{session_id}"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("POST", "/api/processing/sessions/{session_id}/stop"): RouteAuthPolicy(
        "any_auth",
        permission="processing_control",
        camera_scoped="yes",
    ),
    # Enrolled Persons & Biometrics
    ("POST", "/api/face-analysis"): RouteAuthPolicy("any_auth", permission="enroll"),
    ("GET", "/api/persons"): RouteAuthPolicy(
        "any_auth",
        note="Returns non-biometric profile metadata only (no image bytes, vectors, or camera events)",
    ),
    ("POST", "/api/persons"): RouteAuthPolicy("any_auth", permission="enroll"),
    ("POST", "/api/persons/register"): RouteAuthPolicy("any_auth", permission="enroll"),
    ("POST", "/api/persons/{person_id}/enroll"): RouteAuthPolicy("any_auth", permission="enroll"),
    ("GET", "/api/persons/{person_id}/embeddings"): RouteAuthPolicy("any_auth", permission="biometric_view"),
    ("POST", "/api/persons/{person_id}/embeddings"): RouteAuthPolicy("any_auth", permission="enroll"),
    ("DELETE", "/api/persons/{person_id}/embeddings/{embedding_id}"): RouteAuthPolicy("any_auth", permission="enroll"),
    ("GET", "/api/persons/{person_id}/embeddings/{embedding_id}/image"): RouteAuthPolicy(
        "any_auth", permission="biometric_view"
    ),
    ("GET", "/api/persons/{person_id}"): RouteAuthPolicy(
        "any_auth",
        note="Returns person profile metadata without image bytes or embedding vectors",
    ),
    ("PATCH", "/api/persons/{person_id}"): RouteAuthPolicy("any_auth", permission="enroll"),
    ("POST", "/api/persons/{person_id}/deactivate"): RouteAuthPolicy("any_auth", permission="enroll"),
    ("POST", "/api/persons/{person_id}/reactivate"): RouteAuthPolicy("any_auth", permission="enroll"),
    ("GET", "/api/persons/{person_id}/reference-image"): RouteAuthPolicy("any_auth", permission="biometric_view"),
    ("GET", "/api/persons/{person_id}/thumbnail"): RouteAuthPolicy("any_auth", permission="biometric_view"),
    ("POST", "/api/face-engine/warmup"): RouteAuthPolicy("admin_only"),
    ("GET", "/api/persons/{person_id}/delete-preview"): RouteAuthPolicy(
        "any_auth",
        permission="enroll",
        note="Preview person deletion impact (demo allows enroll permission; operational requires admin)",
    ),
    ("DELETE", "/api/persons/{person_id}"): RouteAuthPolicy(
        "any_auth",
        permission="enroll",
        note="Remove enrolled person or recognition data in demo mode only (403 in operational mode)",
    ),
    ("GET", "/api/persons/{person_id}/erase/preview"): RouteAuthPolicy("admin_only"),
    ("POST", "/api/persons/{person_id}/erase"): RouteAuthPolicy("admin_only"),
    # Detections & Human Review
    ("GET", "/api/detections"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/detections/review-stats"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/detections/summary"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/detections/{detection_id}"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/detections/{detection_id}/evidence"): RouteAuthPolicy(
        "any_auth",
        permission="biometric_view",
        camera_scoped="yes",
    ),
    ("POST", "/api/detections/{detection_id}/review"): RouteAuthPolicy(
        "any_auth",
        permission="review",
        camera_scoped="yes",
    ),
    # Timeline
    ("GET", "/api/timeline/persons"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/persons/{person_id}/timeline"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/timeline/cameras"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    # Alerts & Notifications
    ("GET", "/api/alerts/summary"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/alerts"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/alerts/{alert_id}"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("POST", "/api/alerts/{alert_id}/acknowledge"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("POST", "/api/alerts/acknowledge-all"): RouteAuthPolicy(
        "any_auth",
        camera_scoped="yes",
        note="Bulk acknowledge open alerts within caller camera scope (admin/operator)",
    ),
    ("POST", "/api/alerts/{alert_id}/resolve"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    # Dashboard & Reports
    ("GET", "/api/dashboard/bootstrap"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/dashboard/summary"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/dashboard/latest-detections"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/dashboard/series"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/reports/person"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/reports/camera"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/reports/date"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("GET", "/api/reports/first-last"): RouteAuthPolicy("any_auth", camera_scoped="yes"),
    ("POST", "/api/reports/export"): RouteAuthPolicy(
        "admin_only",
        camera_scoped="yes",
        note="Role-gated via REPORT_EXPORT_ROLES (admin by default); photo PDFs also require biometric_view",
    ),
    ("GET", "/api/reports/exports"): RouteAuthPolicy("admin_only"),
    # WebSockets
    ("WS", "/ws/status"): RouteAuthPolicy(
        "ws_ticket",
        camera_scoped="ws_filtered",
        note="Ticket bound to auth_session_id; broadcasts filtered by allowed_camera_ids; closes on revocation",
    ),
    ("WS", "/ws/notifications"): RouteAuthPolicy(
        "ws_ticket",
        camera_scoped="ws_filtered",
        note="Ticket bound to auth_session_id; alert notifications filtered by allowed_camera_ids; closes on revocation",
    ),
    ("WS", "/ws/mobile/{session_id}"): RouteAuthPolicy(
        "ws_ticket",
        camera_scoped="yes",
        note="Ticket binds session ownership + camera scope; closes on revocation",
    ),
    ("WS", "/ws/frames/{camera_id}"): RouteAuthPolicy(
        "ws_ticket",
        camera_scoped="yes",
        note="Ticket enforces camera scope at ticket issuance and WS handshake; closes on revocation",
    ),
}

# Routes implemented in later Phase 10A steps if queried dynamically:
OPTIONAL_FUTURE_ROUTE_POLICIES: dict[tuple[str, str], RouteAuthPolicy] = {
    ("GET", "/api/authorization-records"): RouteAuthPolicy("admin_only", note="List operational authorization records"),
    ("POST", "/api/authorization-records"): RouteAuthPolicy("admin_only", note="Create operational authorization record"),
    ("POST", "/api/authorization-records/{record_id}/revoke"): RouteAuthPolicy(
        "admin_only",
        note="Revoke operational authorization record (may stop active sessions)",
    ),
    ("GET", "/api/admin/audit"): RouteAuthPolicy("admin_only", note="Paginated filtered admin audit log viewer"),
    ("GET", "/api/admin/security-check"): RouteAuthPolicy("admin_only", note="Run configuration security checker"),
    ("POST", "/api/admin/security-check"): RouteAuthPolicy("admin_only", note="Run configuration security checker"),
}


def iter_fastapi_routes(routes: Iterable[BaseRoute]) -> Iterable[APIRoute | APIWebSocketRoute]:
    for r in routes:
        orig = getattr(r, "original_router", None)
        if orig is not None:
            yield from iter_fastapi_routes(orig.routes)
            continue
        if isinstance(r, (APIRoute, APIWebSocketRoute)):
            yield r


def _collect_dependency_calls(dependant: Any) -> list[Any]:
    calls: list[Any] = []
    if dependant is None:
        return calls
    if getattr(dependant, "call", None) is not None:
        calls.append(dependant.call)
    for child in getattr(dependant, "dependencies", ()) or ():
        calls.extend(_collect_dependency_calls(child))
    return calls


def inspect_app_routes(app: FastAPI) -> list[dict[str, Any]]:
    """Inspect all registered HTTP and WebSocket endpoints from the live FastAPI app."""
    all_policies = {**ROUTE_POLICIES, **OPTIONAL_FUTURE_ROUTE_POLICIES}
    seen: set[tuple[str, str]] = set()
    rows: list[dict[str, Any]] = []

    for route in iter_fastapi_routes(app.routes):
        if isinstance(route, APIWebSocketRoute):
            methods = ["WS"]
        else:
            raw_methods = sorted(m for m in (route.methods or set()) if m not in {"HEAD", "OPTIONS"})
            methods = raw_methods or ["GET"]

        dep_calls = _collect_dependency_calls(getattr(route, "dependant", None))
        has_admin = any(c is require_admin for c in dep_calls)
        has_auth = any(c in {get_current_user, get_current_auth} for c in dep_calls)
        has_pw_change_auth = any(c is get_current_auth_for_password_flow for c in dep_calls)
        has_media_ticket_auth = any(bool(getattr(c, "_is_media_ticket_auth", False)) for c in dep_calls)
        has_scope_dep = any(c is get_camera_scope for c in dep_calls)
        perm_set = sorted(
            {
                str(getattr(c, "_required_permission"))
                for c in dep_calls
                if getattr(c, "_required_permission", None)
            }
        )

        for method in methods:
            key = (method, route.path)
            if key in seen:
                continue
            seen.add(key)
            policy = all_policies.get(key)
            if has_admin:
                detected_auth = "admin_only"
            elif has_pw_change_auth:
                detected_auth = "allow_pw_change"
            elif has_auth:
                detected_auth = "any_auth"
            elif has_media_ticket_auth:
                detected_auth = "media_ticket"
            elif method == "WS":
                detected_auth = "ws_ticket"
            else:
                detected_auth = "public"

            rows.append(
                {
                    "method": method,
                    "path": route.path,
                    "name": route.name,
                    "detected_auth": detected_auth,
                    "detected_permissions": perm_set,
                    "has_scope_dep": has_scope_dep,
                    "policy": policy,
                }
            )

    rows.sort(key=lambda r: (r["path"], r["method"]))
    return rows


def verify_route_policies(app: FastAPI) -> list[str]:
    """Return human-readable mismatch errors if live routes diverge from ROUTE_POLICIES."""
    errors: list[str] = []
    inspected = inspect_app_routes(app)
    for row in inspected:
        key = (row["method"], row["path"])
        pol: RouteAuthPolicy | None = row["policy"]
        if pol is None:
            errors.append(f"Unmapped route in matrix: {key[0]} {key[1]}")
            continue
        if pol.auth == "admin_only" and key != ("POST", "/api/reports/export"):
            if row["detected_auth"] != "admin_only":
                errors.append(f"{key[0]} {key[1]} expected require_admin, got {row['detected_auth']}")
        elif pol.auth == "allow_pw_change":
            if row["detected_auth"] != "allow_pw_change":
                errors.append(f"{key[0]} {key[1]} expected allow_pw_change, got {row['detected_auth']}")
        elif pol.auth == "any_auth":
            if row["detected_auth"] not in {"any_auth", "allow_pw_change"}:
                errors.append(f"{key[0]} {key[1]} expected any_auth, got {row['detected_auth']}")
        elif pol.auth == "media_ticket":
            if row["detected_auth"] != "media_ticket":
                errors.append(f"{key[0]} {key[1]} expected media_ticket, got {row['detected_auth']}")
        elif pol.auth == "public":
            if row["detected_auth"] != "public":
                errors.append(f"{key[0]} {key[1]} expected public, got {row['detected_auth']}")
        if pol.permission is not None and pol.permission not in row["detected_permissions"]:
            errors.append(
                f"{key[0]} {key[1]} expected permission {pol.permission}, got {row['detected_permissions']}"
            )
    return errors


def render_authorization_matrix_markdown(app: FastAPI) -> str:
    """Render the Markdown authorization matrix generated from live FastAPI routes."""
    inspected = inspect_app_routes(app)
    lines = [
        "# Authorization Matrix",
        "",
        "Generated automatically by `python -m app.cli authz-matrix --write` from the registered FastAPI routes.",
        "",
        "- **Auth levels**: `public` (no JWT / mobile token), `allow_pw_change` (JWT allowed even when `must_change_password=True`), `any_auth` (active JWT with `must_change_password=False`), `admin_only` (active `admin` JWT), `ws_ticket` (single-use WebSocket ticket bound to `auth_session_id` + camera scope).",
        "- **Biometric / sensitive permissions (operators)**: `biometric_view`, `enroll`, `review`, `processing_control` (`admin` always has all permissions).",
        "- **Camera scope**: Restricted operators only see/access explicitly assigned `camera_id`s; out-of-scope cameras, detections, alerts, or facilities return `404`.",
        "",
        "| Method | Endpoint | Access / Auth | Required Permission | Camera Scope | Notes |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in inspected:
        pol: RouteAuthPolicy | None = row["policy"]
        auth_col = pol.auth if pol is not None else row["detected_auth"]
        perm_col = (
            pol.permission
            if (pol is not None and pol.permission)
            else (", ".join(row["detected_permissions"]) or "—")
        )
        scope_col = pol.camera_scoped if pol is not None else ("yes" if row["has_scope_dep"] else "no")
        note_col = (pol.note if pol is not None and pol.note else "—").replace("|", "\\|")
        lines.append(
            f"| `{row['method']}` | `{row['path']}` | `{auth_col}` | `{perm_col}` | `{scope_col}` | {note_col} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_authorization_matrix_doc(app: FastAPI, output_path: Path | None = None) -> Path:
    repo_root = Path(__file__).resolve().parents[3]
    target = output_path or (repo_root / "docs" / "authorization-matrix.md")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_authorization_matrix_markdown(app), encoding="utf-8")
    return target
