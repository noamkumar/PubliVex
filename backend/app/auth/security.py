from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import secrets
from uuid import uuid4

import bcrypt
from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database.backend import write_with_retry
from app.database.base import ensure_utc, utc_now
from app.database.session import get_db
from app.errors import AppError
from app.models.user import AuthFailure, AuthSession, User
from app.services.audit_service import record_audit_log

bearer_scheme = HTTPBearer(auto_error=False)

MAX_BCRYPT_BYTES = 72
COMMON_PASSWORDS: frozenset[str] = frozenset(
    {
        "admin123",
        "operator123",
        "password",
        "password123",
        "password1234",
        "password12345",
        "password123456",
        "administrator",
        "administrator123",
        "qwerty123456",
        "welcome123456",
        "letmein123456",
        "changeme12345",
        "123456789012",
        "publivex12345",
        "publivexadmin",
        "passw0rd1234",
        "adminadmin123",
    }
)

# Precomputed at import using standard bcrypt cost so unknown-username path does equal cryptographic work
DUMMY_PASSWORD_HASH: str = bcrypt.hashpw(
    b"PubliVex_Dummy_Timing_Verification_Secret_2026!",
    bcrypt.gensalt(),
).decode("utf-8")


def hash_username(username: str) -> str:
    return hashlib.sha256(username.strip().lower().encode("utf-8")).hexdigest()


def extract_client_ip(request: Request | None) -> str:
    if request is None or request.client is None or not request.client.host:
        return "unknown"
    return str(request.client.host)[:64]


def validate_password_policy(password: str, *, username: str, settings: Settings) -> None:
    raw = password.encode("utf-8")
    if len(raw) > MAX_BCRYPT_BYTES:
        raise AppError(
            422,
            "PASSWORD_POLICY_VIOLATION",
            f"Password must not exceed {MAX_BCRYPT_BYTES} UTF-8 bytes.",
            {"password": f"Maximum {MAX_BCRYPT_BYTES} UTF-8 bytes."},
        )
    min_len = int(settings.PASSWORD_MIN_LENGTH)
    if len(password) < min_len:
        raise AppError(
            422,
            "PASSWORD_POLICY_VIOLATION",
            f"Password must be at least {min_len} characters long.",
            {"password": f"Minimum {min_len} characters."},
        )
    uname_clean = (username or "").strip().lower()
    pw_lower = password.strip().lower()
    if pw_lower == uname_clean or (len(uname_clean) >= 3 and uname_clean in password.lower()):
        raise AppError(
            422,
            "PASSWORD_POLICY_VIOLATION",
            "Password must not contain the username.",
            {"password": "Password must not contain the username."},
        )
    has_lower = any(ch.islower() for ch in password)
    has_upper = any(ch.isupper() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    if not (has_lower and has_upper and has_digit):
        raise AppError(
            422,
            "PASSWORD_POLICY_VIOLATION",
            "Password must include at least one uppercase letter, one lowercase letter, and one digit.",
            {"password": "Include uppercase, lowercase, and digit characters."},
        )
    if pw_lower in COMMON_PASSWORDS:
        raise AppError(
            422,
            "PASSWORD_POLICY_VIOLATION",
            "Password is on the disallowed common-password list.",
            {"password": "Choose a stronger, unique password."},
        )


def hash_password(plain_password: str) -> str:
    raw = plain_password.encode("utf-8")
    if len(raw) > MAX_BCRYPT_BYTES:
        raise ValueError(f"Password exceeds {MAX_BCRYPT_BYTES}-byte bcrypt limit.")
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(raw, salt).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        raw = plain_password.encode("utf-8")
        if len(raw) > MAX_BCRYPT_BYTES:
            return False
        return bcrypt.checkpw(raw, password_hash.encode("utf-8"))
    except ValueError:
        return False


def generate_temporary_password(length: int = 16) -> str:
    """Generate a high-entropy single-use temporary password guaranteed within 72-byte limit."""
    uppers = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    lowers = "abcdefghijkmnpqrstuvwxyz"
    digits = "23456789"
    symbols = "!@#$%^&*-_"
    alphabet = uppers + lowers + digits + symbols
    n = max(16, min(32, int(length)))
    chars = [
        secrets.choice(uppers),
        secrets.choice(lowers),
        secrets.choice(digits),
        secrets.choice(symbols),
    ] + [secrets.choice(alphabet) for _ in range(n - 4)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def create_access_token(
    user: User,
    settings: Settings,
    *,
    jti: str | None = None,
    expires_at: datetime | None = None,
    pwd_change_only: bool | None = None,
) -> str:
    now = utc_now()
    max_lifetime = min(
        timedelta(hours=int(settings.SESSION_MAX_HOURS)),
        timedelta(minutes=int(settings.JWT_EXPIRE_MINUTES)),
    )
    resolved_exp = expires_at or (now + max_lifetime)
    resolved_jti = jti or str(uuid4())
    restricted = bool(user.must_change_password) if pwd_change_only is None else bool(pwd_change_only)
    payload = {
        "sub": str(user.id),
        "jti": resolved_jti,
        "username": user.username,
        "role": user.role,
        "pwd_change_only": restricted,
        "iat": int(now.timestamp()),
        "exp": int(resolved_exp.timestamp()),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")


def create_auth_session(
    db: Session,
    *,
    user: User,
    settings: Settings,
    user_agent: str | None = None,
) -> tuple[str, AuthSession]:
    now = utc_now()
    jti = str(uuid4())
    max_lifetime = min(
        timedelta(hours=int(settings.SESSION_MAX_HOURS)),
        timedelta(minutes=int(settings.JWT_EXPIRE_MINUTES)),
    )
    expires_at = now + max_lifetime
    ua_clean = (user_agent or "").strip()[:120] or None
    row = AuthSession(
        id=jti,
        user_id=user.id,
        created_at=now,
        expires_at=expires_at,
        last_seen_at=now,
        revoked_at=None,
        revoke_reason=None,
        user_agent=ua_clean,
    )
    db.add(row)
    user.last_login_at = now
    db.flush()
    token = create_access_token(
        user,
        settings,
        jti=jti,
        expires_at=expires_at,
        pwd_change_only=bool(user.must_change_password),
    )
    return token, row


def decode_access_token(token: str, settings: Settings) -> dict:
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise AppError(401, "INVALID_TOKEN", "Invalid or malformed authentication token.") from exc
    if str(header.get("alg") or "") != "HS256":
        raise AppError(401, "INVALID_TOKEN", "Unsupported token signing algorithm.")
    try:
        return jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=["HS256"],
            options={"require": ["sub", "exp", "iat", "jti"]},
        )
    except jwt.PyJWTError as exc:
        raise AppError(401, "INVALID_TOKEN", "Invalid or expired authentication token.") from exc


def revoke_user_sessions(
    db: Session,
    *,
    user_id: int,
    reason: str,
    exclude_session_id: str | None = None,
    runtime: object | None = None,
) -> list[str]:
    now = utc_now()
    q = select(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
    if exclude_session_id is not None:
        q = q.where(AuthSession.id != exclude_session_id)
    rows = list(db.scalars(q).all())
    revoked_jtis = [r.id for r in rows]
    for r in rows:
        r.revoked_at = now
        r.revoke_reason = reason
    if revoked_jtis:
        db.flush()
    if runtime is not None and revoked_jtis:
        _notify_ws_hubs_of_revoked_sessions(runtime, revoked_jtis)
    return revoked_jtis


def _notify_ws_hubs_of_revoked_sessions(runtime: object, session_jtis: list[str]) -> None:
    """Schedule immediate closing of WebSockets/tickets bound to revoked auth sessions."""
    import asyncio

    sh = getattr(runtime, "status_hub", None)
    fh = getattr(runtime, "frame_hub", None)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if sh is not None and hasattr(sh, "revoke_session_jtis"):
        if loop is not None:
            loop.create_task(sh.revoke_session_jtis(session_jtis))
        else:
            sh.invalidate_tickets_for_sessions(session_jtis)
    if fh is not None and hasattr(fh, "revoke_session_jtis"):
        if loop is not None:
            loop.create_task(fh.revoke_session_jtis(session_jtis))
        else:
            fh.invalidate_tickets_for_sessions(session_jtis)


def prune_old_auth_failures(db: Session, *, retention_days: int) -> int:
    cutoff = utc_now() - timedelta(days=max(1, int(retention_days)))
    res = db.query(AuthFailure).filter(AuthFailure.failed_at < cutoff).delete(synchronize_session=False)
    return int(res or 0)


def check_login_lockout(
    db: Session,
    *,
    username_hash: str,
    ip_address: str,
    settings: Settings,
) -> int | None:
    """Return Retry-After seconds if either username hash or IP is currently locked out."""
    now = utc_now()
    window_start = now - timedelta(minutes=int(settings.LOGIN_FAILURE_WINDOW_MINUTES))
    lockout_td = timedelta(minutes=int(settings.LOGIN_LOCKOUT_MINUTES))

    user_rows = list(
        db.scalars(
            select(AuthFailure)
            .where(
                AuthFailure.username_sha256 == username_hash,
                AuthFailure.failed_at >= window_start,
                AuthFailure.unlocked_at.is_(None),
            )
            .order_by(AuthFailure.failed_at.desc())
        ).all()
    )
    user_retry = 0
    if len(user_rows) >= int(settings.LOGIN_MAX_FAILURES):
        unlock_at = ensure_utc(user_rows[0].failed_at) + lockout_td
        if unlock_at > now:
            user_retry = max(1, int((unlock_at - now).total_seconds() + 0.999))

    ip_rows = list(
        db.scalars(
            select(AuthFailure)
            .where(
                AuthFailure.ip_address == ip_address,
                AuthFailure.failed_at >= window_start,
                AuthFailure.unlocked_at.is_(None),
            )
            .order_by(AuthFailure.failed_at.desc())
        ).all()
    )
    ip_retry = 0
    if len(ip_rows) >= int(settings.LOGIN_MAX_FAILURES_PER_IP):
        unlock_at = ensure_utc(ip_rows[0].failed_at) + lockout_td
        if unlock_at > now:
            ip_retry = max(1, int((unlock_at - now).total_seconds() + 0.999))

    retry_after = max(user_retry, ip_retry)
    return retry_after if retry_after > 0 else None


def record_login_failure(
    db: Session,
    *,
    username_hash: str,
    ip_address: str,
    user_id: int | None,
    settings: Settings,
) -> int | None:
    """Persist failure record, prune stale failures, and return Retry-After if threshold crossed."""
    now = utc_now()
    db.add(
        AuthFailure(
            username_sha256=username_hash,
            ip_address=ip_address,
            failed_at=now,
            unlocked_at=None,
        )
    )
    prune_old_auth_failures(db, retention_days=int(settings.AUTH_FAILURE_RETENTION_DAYS))
    db.flush()

    window_start = now - timedelta(minutes=int(settings.LOGIN_FAILURE_WINDOW_MINUTES))
    user_count = db.scalar(
        select(func.count(AuthFailure.id)).where(
            AuthFailure.username_sha256 == username_hash,
            AuthFailure.failed_at >= window_start,
            AuthFailure.unlocked_at.is_(None),
        )
    ) or 0
    ip_count = db.scalar(
        select(func.count(AuthFailure.id)).where(
            AuthFailure.ip_address == ip_address,
            AuthFailure.failed_at >= window_start,
            AuthFailure.unlocked_at.is_(None),
        )
    ) or 0

    record_audit_log(
        db,
        user_id=user_id,
        action="LOGIN_FAILED",
        entity_type="auth",
        entity_id=username_hash[:16],
        details={"failure_count_window": int(user_count), "ip_failure_count_window": int(ip_count)},
    )

    if int(user_count) >= int(settings.LOGIN_MAX_FAILURES) or int(ip_count) >= int(
        settings.LOGIN_MAX_FAILURES_PER_IP
    ):
        record_audit_log(
            db,
            user_id=user_id,
            action="LOGIN_LOCKED_OUT",
            entity_type="auth",
            entity_id=username_hash[:16],
            details={
                "user_failure_count": int(user_count),
                "ip_failure_count": int(ip_count),
                "lockout_minutes": int(settings.LOGIN_LOCKOUT_MINUTES),
            },
        )
        return max(1, int(settings.LOGIN_LOCKOUT_MINUTES) * 60)
    return None


def create_video_playback_ticket(
    *,
    user_id: int,
    auth_session_id: str,
    media_id: int,
    settings: Settings,
) -> tuple[str, int]:
    now = utc_now()
    ttl_seconds = max(60, int(settings.VIDEO_PLAYBACK_TICKET_MINUTES) * 60)
    exp = now + timedelta(seconds=ttl_seconds)
    payload = {
        "typ": "video_playback",
        "sub": str(user_id),
        "jti": str(auth_session_id),
        "mid": int(media_id),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")
    return token, ttl_seconds


def _load_active_session_pair(
    db: Session,
    *,
    user_id: int,
    jti: str,
    settings: Settings,
    allow_pwd_change_only: bool = False,
    pwd_change_only_claim: bool = False,
) -> tuple[User, AuthSession]:
    user = db.scalar(select(User).where(User.id == user_id))
    auth_sess = db.scalar(
        select(AuthSession).where(AuthSession.id == jti, AuthSession.user_id == user_id)
    )
    if not user or not user.is_active:
        if auth_sess is not None and auth_sess.revoked_at is None:
            sid = auth_sess.id
            revoked_ts = utc_now()
            write_with_retry(
                db,
                lambda s: s.execute(
                    update(AuthSession)
                    .where(AuthSession.id == sid, AuthSession.revoked_at.is_(None))
                    .values(revoked_at=revoked_ts, revoke_reason="deactivated")
                ),
                immediate=True,
            )
        raise AppError(401, "UNAUTHORIZED", "Account is inactive or no longer exists.")

    if auth_sess is None:
        raise AppError(401, "SESSION_INVALID", "Authentication session does not exist.")

    now = utc_now()
    if auth_sess.revoked_at is not None:
        raise AppError(401, "SESSION_REVOKED", "Authentication session has been revoked.")

    if now >= ensure_utc(auth_sess.expires_at):
        sid = auth_sess.id
        write_with_retry(
            db,
            lambda s: s.execute(
                update(AuthSession)
                .where(AuthSession.id == sid, AuthSession.revoked_at.is_(None))
                .values(revoked_at=now, revoke_reason="expired")
            ),
            immediate=True,
        )
        raise AppError(401, "SESSION_EXPIRED", "Authentication session has expired.")

    idle_limit = timedelta(minutes=int(settings.SESSION_IDLE_MINUTES))
    if (now - ensure_utc(auth_sess.last_seen_at)) > idle_limit:
        sid = auth_sess.id
        write_with_retry(
            db,
            lambda s: s.execute(
                update(AuthSession)
                .where(AuthSession.id == sid, AuthSession.revoked_at.is_(None))
                .values(revoked_at=now, revoke_reason="idle")
            ),
            immediate=True,
        )
        raise AppError(401, "SESSION_IDLE_TIMEOUT", "Authentication session timed out due to inactivity.")

    if (user.must_change_password or pwd_change_only_claim) and not allow_pwd_change_only:
        raise AppError(
            403,
            "PASSWORD_CHANGE_REQUIRED",
            "Password change is required before accessing application endpoints.",
        )

    return user, auth_sess


def validate_session_token(
    db: Session,
    token: str,
    settings: Settings,
    *,
    allow_pwd_change_only: bool = False,
) -> tuple[User, AuthSession]:
    payload = decode_access_token(token, settings)
    if payload.get("typ") not in (None, "access"):
        raise AppError(401, "INVALID_TOKEN", "Unsupported authentication token type.")
    user_id_raw = payload.get("sub")
    jti = str(payload.get("jti") or "")
    try:
        user_id = int(user_id_raw)
    except (TypeError, ValueError) as exc:
        raise AppError(401, "INVALID_TOKEN", "Malformed authentication token.") from exc
    if not jti:
        raise AppError(401, "INVALID_TOKEN", "Authentication token is missing session identifier.")

    user, auth_sess = _load_active_session_pair(
        db,
        user_id=user_id,
        jti=jti,
        settings=settings,
        allow_pwd_change_only=allow_pwd_change_only,
        pwd_change_only_claim=bool(payload.get("pwd_change_only")),
    )

    now = utc_now()
    # Throttle last_seen_at updates to at most once every 60 seconds and write under
    # BEGIN IMMEDIATE with retry so concurrent SPA requests never hit SQLite lock upgrades.
    if (now - ensure_utc(auth_sess.last_seen_at)).total_seconds() >= 60.0:
        sid = auth_sess.id
        write_with_retry(
            db,
            lambda s: s.execute(update(AuthSession).where(AuthSession.id == sid).values(last_seen_at=now)),
            immediate=True,
        )
        auth_sess.last_seen_at = now

    return user, auth_sess


def validate_video_playback_ticket(
    db: Session,
    ticket: str,
    *,
    media_id: int,
    settings: Settings,
) -> tuple[User, AuthSession]:
    payload = decode_access_token(ticket, settings)
    if payload.get("typ") != "video_playback":
        raise AppError(401, "INVALID_TICKET", "Invalid video playback ticket.")
    try:
        ticket_media_id = int(payload.get("mid"))
        user_id = int(payload.get("sub"))
    except (TypeError, ValueError) as exc:
        raise AppError(401, "INVALID_TICKET", "Malformed video playback ticket.") from exc
    if ticket_media_id != int(media_id):
        raise AppError(403, "TICKET_MEDIA_MISMATCH", "Playback ticket is not bound to this video.")
    jti = str(payload.get("jti") or "")
    if not jti:
        raise AppError(401, "INVALID_TICKET", "Playback ticket is missing session identifier.")
    return _load_active_session_pair(
        db,
        user_id=user_id,
        jti=jti,
        settings=settings,
        allow_pwd_change_only=False,
        pwd_change_only_claim=False,
    )


def is_session_active_sync(
    session_factory,
    *,
    session_jti: str | None,
    user_id: int,
    settings: Settings,
) -> bool:
    if not session_jti:
        return False
    with session_factory() as db:
        user = db.scalar(select(User).where(User.id == user_id))
        if user is None or not user.is_active:
            return False
        sess = db.scalar(
            select(AuthSession).where(AuthSession.id == session_jti, AuthSession.user_id == user_id)
        )
        if sess is None or sess.revoked_at is not None:
            return False
        now = utc_now()
        if now >= ensure_utc(sess.expires_at):
            sid = sess.id
            write_with_retry(
                db,
                lambda s: s.execute(
                    update(AuthSession)
                    .where(AuthSession.id == sid, AuthSession.revoked_at.is_(None))
                    .values(revoked_at=now, revoke_reason="expired")
                ),
                immediate=True,
            )
            return False
        if (now - ensure_utc(sess.last_seen_at)) > timedelta(minutes=int(settings.SESSION_IDLE_MINUTES)):
            sid = sess.id
            write_with_retry(
                db,
                lambda s: s.execute(
                    update(AuthSession)
                    .where(AuthSession.id == sid, AuthSession.revoked_at.is_(None))
                    .values(revoked_at=now, revoke_reason="idle")
                ),
                immediate=True,
            )
            return False
        return True


def _extract_bearer(credentials: HTTPAuthorizationCredentials | None) -> str:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise AppError(401, "UNAUTHORIZED", "Authentication credentials were not provided.")
    return credentials.credentials


def get_current_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> tuple[User, AuthSession]:
    token = _extract_bearer(credentials)
    return validate_session_token(db, token, settings, allow_pwd_change_only=False)


def get_current_user(
    auth_pair: tuple[User, AuthSession] = Depends(get_current_auth),
) -> User:
    return auth_pair[0]


def get_current_auth_session(
    auth_pair: tuple[User, AuthSession] = Depends(get_current_auth),
) -> AuthSession:
    return auth_pair[1]


def get_current_auth_for_password_flow(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> tuple[User, AuthSession]:
    token = _extract_bearer(credentials)
    return validate_session_token(db, token, settings, allow_pwd_change_only=True)


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != "admin":
        raise AppError(403, "FORBIDDEN", "Administrator privileges are required for this action.")
    return current_user
