from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.access import get_user_permissions, load_camera_scope
from app.auth.security import (
    DUMMY_PASSWORD_HASH,
    check_login_lockout,
    create_access_token,
    create_auth_session,
    extract_client_ip,
    get_current_auth,
    get_current_auth_for_password_flow,
    hash_password,
    hash_username,
    record_login_failure,
    require_admin,
    revoke_user_sessions,
    validate_password_policy,
    verify_password,
)
from app.config import Settings, get_settings
from app.database.backend import write_with_retry
from app.database.base import ensure_utc, to_utc_iso, utc_now
from app.database.session import get_db
from app.errors import AppError
from app.models.authorization import AuthorizationRecord
from app.models.user import AuthFailure, AuthSession, User
from app.schemas.auth import (
    AuthorizationMeSummary,
    AuthSessionOut,
    CameraScopeSummary,
    ChangePasswordRequest,
    ChangePasswordResponse,
    LoginRequest,
    LoginResponse,
    UserSummary,
)
from app.services.audit_service import record_audit_log
from app.services.runtime import MobileRuntime, get_mobile_runtime

DEMO_BANNER_TEXT = (
    "DEMONSTRATION MODE - use only with consenting participants. "
    "Names shown are machine matches."
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
admin_router = APIRouter(prefix="/api/admin", tags=["admin-auth"])


def _build_authorization_summary(db: Session, settings: Settings) -> AuthorizationMeSummary:
    from app.services.analysis.settings_store import get_effective_review_policy  # noqa: PLC0415

    mode = "operational" if settings.is_operational else "demo"
    review_policy = get_effective_review_policy(db, settings)
    now = utc_now()
    active_recs = list(
        db.scalars(
            select(AuthorizationRecord)
            .where(
                AuthorizationRecord.status == "active",
                AuthorizationRecord.valid_from <= now,
                AuthorizationRecord.valid_until >= now,
            )
            .order_by(AuthorizationRecord.valid_until.asc(), AuthorizationRecord.id.asc())
        ).all()
    )
    fac_ids = {int(r.facility_id) for r in active_recs}
    soon_cutoff = now + timedelta(days=7)
    expiring_soon = any(ensure_utc(r.valid_until) <= soon_cutoff for r in active_recs)
    first_ref = active_recs[0].legal_basis_ref if active_recs else None
    earliest_until = to_utc_iso(active_recs[0].valid_until) if active_recs else None
    return AuthorizationMeSummary(
        deployment_mode=mode,
        demo_banner_text=DEMO_BANNER_TEXT if mode == "demo" else None,
        review_policy=review_policy,
        active_facility_count=len(fac_ids),
        active_authorization_ref=first_ref,
        valid_until=earliest_until,
        expiring_soon=expiring_soon,
    )


def _build_user_summary(db: Session, user: User, settings: Settings) -> UserSummary:
    from app.services.analysis.settings_store import LiveOverlaySettingsManager  # noqa: PLC0415

    perms = sorted(get_user_permissions(db, user))
    scope = load_camera_scope(db, user)
    authz = _build_authorization_summary(db, settings)
    overlay_cfg = LiveOverlaySettingsManager(settings).load_from_db(db).as_dict()
    return UserSummary(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        permissions=perms,
        camera_scope=CameraScopeSummary(**scope.as_summary()),
        must_change_password=bool(user.must_change_password),
        deployment_mode=authz.deployment_mode,
        review_policy=authz.review_policy,
        live_overlay=overlay_cfg,
        authorization=authz,
    )


@router.post("/login", response_model=LoginResponse)
def login(
    request: Request,
    payload: LoginRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> LoginResponse | JSONResponse:
    username_clean = payload.username.strip()
    u_hash = hash_username(username_clean)
    client_ip = extract_client_ip(request)

    retry_after = check_login_lockout(
        db,
        username_hash=u_hash,
        ip_address=client_ip,
        settings=settings,
    )
    if retry_after is not None:
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": str(retry_after)},
            content={
                "error": {
                    "code": "ACCOUNT_LOCKED",
                    "message": "Too many failed login attempts. Try again later.",
                    "fields": {},
                }
            },
        )

    user = db.scalar(select(User).where(func.lower(User.username) == username_clean.lower()))
    user_id = int(user.id) if user is not None else None
    pw_hash = user.password_hash if user is not None else DUMMY_PASSWORD_HASH
    user_active = bool(user.is_active) if user is not None else False
    # Close the read-only snapshot before bcrypt CPU work so SQLite WAL writes can proceed freely.
    if db.in_transaction():
        db.commit()

    pw_ok = verify_password(payload.password, pw_hash)

    if user_id is None or not user_active or not pw_ok:
        def _record_fail_tx(session: Session) -> None:
            record_login_failure(
                session,
                username_hash=u_hash,
                ip_address=client_ip,
                user_id=user_id,
                settings=settings,
            )
            session.flush()

        write_with_retry(db, _record_fail_tx, immediate=True)
        raise AppError(401, "INVALID_CREDENTIALS", "Invalid username or password.")

    ua_header = request.headers.get("user-agent")

    def _login_success_tx(session: Session) -> tuple[str, str, UserSummary]:
        db_user = session.get(User, user_id)
        if db_user is None or not db_user.is_active:
            raise AppError(401, "INVALID_CREDENTIALS", "Invalid username or password.")
        token_val, auth_sess_val = create_auth_session(
            session,
            user=db_user,
            settings=settings,
            user_agent=ua_header,
        )
        record_audit_log(
            session,
            user_id=db_user.id,
            action="LOGIN_SUCCEEDED",
            entity_type="auth",
            entity_id=str(db_user.id),
            details={"role": db_user.role, "must_change_password": bool(db_user.must_change_password)},
        )
        user_sum = _build_user_summary(session, db_user, settings)
        session.flush()
        return token_val, (to_utc_iso(auth_sess_val.expires_at) or ""), user_sum

    token, expires_at_iso, summary = write_with_retry(db, _login_success_tx, immediate=True)

    return LoginResponse(
        access_token=token,
        token_type="bearer",
        expires_at=expires_at_iso,
        user=summary,
    )


@router.post("/logout")
def logout(
    auth_pair: tuple[User, AuthSession] = Depends(get_current_auth_for_password_flow),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, bool]:
    user, auth_sess = auth_pair
    uid = int(user.id)
    role_val = user.role
    sid = auth_sess.id

    def _logout_tx(session: Session) -> None:
        row = session.scalar(select(AuthSession).where(AuthSession.id == sid))
        if row is not None and row.revoked_at is None:
            row.revoked_at = utc_now()
            row.revoke_reason = "logout"
        record_audit_log(
            session,
            user_id=uid,
            action="LOGOUT",
            entity_type="auth_session",
            entity_id=str(uid),
            details={"role": role_val},
        )

    write_with_retry(db, _logout_tx, immediate=True)
    from app.auth.security import _notify_ws_hubs_of_revoked_sessions  # noqa: PLC0415

    _notify_ws_hubs_of_revoked_sessions(runtime, [sid])
    return {"logged_out": True}


@router.post("/change-password", response_model=ChangePasswordResponse)
def change_password(
    payload: ChangePasswordRequest,
    auth_pair: tuple[User, AuthSession] = Depends(get_current_auth_for_password_flow),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> ChangePasswordResponse:
    user, current_sess = auth_pair
    if not verify_password(payload.current_password, user.password_hash):
        raise AppError(401, "INVALID_CREDENTIALS", "Current password is incorrect.")
    validate_password_policy(payload.new_password, username=user.username, settings=settings)

    now = utc_now()
    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = False
    user.password_changed_at = now
    current_sess.last_seen_at = now

    revoked_others = revoke_user_sessions(
        db,
        user_id=user.id,
        reason="password_change",
        exclude_session_id=current_sess.id,
        runtime=runtime,
    )
    new_token = create_access_token(
        user,
        settings,
        jti=current_sess.id,
        expires_at=ensure_utc(current_sess.expires_at),
        pwd_change_only=False,
    )
    record_audit_log(
        db,
        user_id=user.id,
        action="PASSWORD_CHANGED",
        entity_type="user",
        entity_id=str(user.id),
        details={"revoked_other_sessions": len(revoked_others)},
    )
    summary = _build_user_summary(db, user, settings)
    db.commit()

    return ChangePasswordResponse(
        changed=True,
        access_token=new_token,
        token_type="bearer",
        user=summary,
    )


@router.get("/me", response_model=UserSummary)
def get_me(
    auth_pair: tuple[User, AuthSession] = Depends(get_current_auth_for_password_flow),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserSummary:
    user, _sess = auth_pair
    return _build_user_summary(db, user, settings)


@admin_router.get("/sessions", response_model=list[AuthSessionOut])
def list_admin_sessions(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[AuthSessionOut]:
    rows = db.execute(
        select(AuthSession, User)
        .join(User, User.id == AuthSession.user_id)
        .order_by(AuthSession.created_at.desc())
        .limit(200)
    ).all()
    now = utc_now()
    idle_limit = timedelta(minutes=int(settings.SESSION_IDLE_MINUTES))
    out: list[AuthSessionOut] = []
    for sess, usr in rows:
        active = (
            sess.revoked_at is None
            and ensure_utc(sess.expires_at) > now
            and (now - ensure_utc(sess.last_seen_at)) <= idle_limit
            and bool(usr.is_active)
        )
        out.append(
            AuthSessionOut(
                session_id=sess.id[:8] + "...",
                user_id=usr.id,
                username=usr.username,
                role=usr.role,
                created_at=to_utc_iso(sess.created_at) or "",
                expires_at=to_utc_iso(sess.expires_at) or "",
                last_seen_at=to_utc_iso(sess.last_seen_at) or "",
                revoked_at=to_utc_iso(sess.revoked_at),
                revoke_reason=sess.revoke_reason,
                user_agent=sess.user_agent,
                is_active=active,
            )
        )
    return out


@admin_router.post("/users/{user_id}/revoke-sessions")
def admin_revoke_user_sessions(
    user_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict[str, int | bool]:
    target = db.scalar(select(User).where(User.id == user_id))
    if target is None:
        raise AppError(404, "USER_NOT_FOUND", "User not found.")
    revoked = revoke_user_sessions(
        db,
        user_id=target.id,
        reason="admin_revoke",
        exclude_session_id=None,
        runtime=runtime,
    )
    record_audit_log(
        db,
        user_id=admin.id,
        action="USER_SESSIONS_REVOKED",
        entity_type="user",
        entity_id=str(target.id),
        details={"revoked_count": len(revoked)},
    )
    db.commit()
    return {"user_id": target.id, "revoked_count": len(revoked), "ok": True}


@admin_router.post("/users/{user_id}/unlock")
def admin_unlock_user(
    user_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, int | bool]:
    target = db.scalar(select(User).where(User.id == user_id))
    if target is None:
        raise AppError(404, "USER_NOT_FOUND", "User not found.")
    u_hash = hash_username(target.username)
    now = utc_now()
    rows = list(
        db.scalars(
            select(AuthFailure).where(
                AuthFailure.username_sha256 == u_hash,
                AuthFailure.unlocked_at.is_(None),
            )
        ).all()
    )
    for row in rows:
        row.unlocked_at = now
    record_audit_log(
        db,
        user_id=admin.id,
        action="USER_UNLOCKED",
        entity_type="user",
        entity_id=str(target.id),
        details={"cleared_failures": len(rows)},
    )
    db.commit()
    return {"user_id": target.id, "cleared_failures": len(rows), "unlocked": True}
