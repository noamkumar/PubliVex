from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.backend import write_with_retry
from app.database.base import ensure_utc, to_utc_iso, utc_now
from app.errors import AppError
from app.models.authorization import AuthorizationRecord
from app.models.camera import Camera
from app.models.detection import SystemSetting
from app.models.facility import Facility, Location
from app.models.user import User
from app.services.analysis.settings_store import MATCHING_CALIBRATION_KEY
from app.services.audit_service import record_audit_log

MAX_AUTHORIZATION_DAYS = 365
EXPIRING_SOON_DAYS = 7


def parse_iso_with_explicit_tz(raw: str, *, field_name: str) -> datetime:
    text = (raw or "").strip()
    if not text:
        raise AppError(422, "VALIDATION_ERROR", f"{field_name} is required.", {field_name: "Required."})
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            f"Invalid ISO datetime for {field_name}.",
            {field_name: "Provide an ISO-8601 timestamp with explicit timezone offset or Z."},
        ) from exc
    if parsed.tzinfo is None:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            f"{field_name} must include a timezone offset or Z.",
            {field_name: "Include explicit timezone offset (e.g. Z or +05:30)."},
        )
    return parsed.astimezone(timezone.utc)


def _compute_effective_state(row: AuthorizationRecord, now: datetime) -> str:
    if row.status == "revoked":
        return "revoked"
    vf = ensure_utc(row.valid_from)
    vu = ensure_utc(row.valid_until)
    if vu is not None and now > vu:
        return "expired"
    if vf is not None and now < vf:
        return "scheduled"
    return "active"


def serialize_authorization_record(
    row: AuthorizationRecord,
    *,
    facility_name: str = "",
    created_by_username: str | None = None,
    revoked_by_username: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    ref_now = ensure_utc(now) or utc_now()
    eff_state = _compute_effective_state(row, ref_now)
    vu = ensure_utc(row.valid_until)
    soon_cutoff = ref_now + timedelta(days=EXPIRING_SOON_DAYS)
    expiring_soon = bool(eff_state == "active" and vu is not None and vu <= soon_cutoff)
    days_remaining = (
        max(0.0, round((vu - ref_now).total_seconds() / 86400.0, 2))
        if vu is not None and eff_state == "active"
        else 0.0
    )
    return {
        "id": row.id,
        "facility_id": row.facility_id,
        "facility_name": facility_name,
        "purpose": row.purpose,
        "legal_basis_ref": row.legal_basis_ref,
        "authorizing_organization": row.authorizing_organization,
        "valid_from": to_utc_iso(row.valid_from) or "",
        "valid_until": to_utc_iso(row.valid_until) or "",
        "status": row.status,
        "effective_state": eff_state,
        "expiring_soon": expiring_soon,
        "days_remaining": days_remaining,
        "created_by": row.created_by,
        "created_by_username": created_by_username,
        "created_at": to_utc_iso(row.created_at) or "",
        "revoked_by": row.revoked_by,
        "revoked_by_username": revoked_by_username,
        "revoked_at": to_utc_iso(row.revoked_at),
        "note": row.note,
    }


def get_active_authorization_for_facility(
    db: Session,
    facility_id: int,
    *,
    now: datetime | None = None,
) -> AuthorizationRecord | None:
    ref_now = ensure_utc(now) or utc_now()
    return db.scalar(
        select(AuthorizationRecord)
        .where(
            AuthorizationRecord.facility_id == facility_id,
            AuthorizationRecord.status == "active",
            AuthorizationRecord.valid_from <= ref_now,
            AuthorizationRecord.valid_until >= ref_now,
        )
        .order_by(AuthorizationRecord.valid_until.desc(), AuthorizationRecord.id.desc())
        .limit(1)
    )


def list_active_authorization_references(db: Session, *, now: datetime | None = None) -> list[dict[str, Any]]:
    ref_now = ensure_utc(now) or utc_now()
    rows = list(
        db.scalars(
            select(AuthorizationRecord)
            .where(
                AuthorizationRecord.status == "active",
                AuthorizationRecord.valid_from <= ref_now,
                AuthorizationRecord.valid_until >= ref_now,
            )
            .order_by(AuthorizationRecord.facility_id.asc(), AuthorizationRecord.valid_until.asc())
        ).all()
    )
    fac_map = {f.id: f.name for f in db.scalars(select(Facility)).all()}
    return [
        {
            "id": r.id,
            "facility_id": r.facility_id,
            "facility_name": fac_map.get(r.facility_id, f"Facility #{r.facility_id}"),
            "legal_basis_ref": r.legal_basis_ref,
            "authorizing_organization": r.authorizing_organization,
            "valid_until": to_utc_iso(r.valid_until) or "",
        }
        for r in rows
    ]


def list_authorization_records_sync(
    db: Session,
    *,
    settings: Settings,
    facility_id: int | None = None,
    status_filter: str | None = None,
) -> dict[str, Any]:
    stmt = select(AuthorizationRecord).order_by(AuthorizationRecord.created_at.desc(), AuthorizationRecord.id.desc())
    if facility_id is not None:
        stmt = stmt.where(AuthorizationRecord.facility_id == int(facility_id))
    if status_filter and status_filter != "all":
        stmt = stmt.where(AuthorizationRecord.status == status_filter)
    rows = list(db.scalars(stmt).all())
    fac_map = {f.id: f.name for f in db.scalars(select(Facility)).all()}
    users_map = {u.id: u.username for u in db.scalars(select(User)).all()}
    now = utc_now()
    items = [
        serialize_authorization_record(
            r,
            facility_name=fac_map.get(r.facility_id, ""),
            created_by_username=users_map.get(r.created_by) if r.created_by else None,
            revoked_by_username=users_map.get(r.revoked_by) if r.revoked_by else None,
            now=now,
        )
        for r in rows
    ]
    return {
        "deployment_mode": settings.deployment_mode_normalized,
        "expiring_soon_days": EXPIRING_SOON_DAYS,
        "expiring_soon_count": sum(1 for it in items if it["expiring_soon"]),
        "items": items,
    }


def create_authorization_record_sync(
    db: Session,
    *,
    facility_id: int,
    purpose: str,
    legal_basis_ref: str,
    authorizing_organization: str,
    valid_from: str,
    valid_until: str,
    note: str | None,
    actor: User,
) -> dict[str, Any]:
    clean_purpose = (purpose or "").strip()
    clean_ref = (legal_basis_ref or "").strip()
    clean_org = (authorizing_organization or "").strip()
    clean_note = (note or "").strip() or None

    fields: dict[str, str] = {}
    if len(clean_purpose) < 5 or len(clean_purpose) > 500:
        fields["purpose"] = "Purpose must be 5-500 characters."
    if len(clean_ref) < 3 or len(clean_ref) > 200:
        fields["legal_basis_ref"] = "Legal basis reference must be 3-200 characters."
    if len(clean_org) < 2 or len(clean_org) > 200:
        fields["authorizing_organization"] = "Authorizing organization must be 2-200 characters."
    if clean_note is not None and len(clean_note) > 200:
        fields["note"] = "Note must be <= 200 characters."
    if fields:
        raise AppError(422, "VALIDATION_ERROR", "Invalid authorization record fields.", fields)

    vf = parse_iso_with_explicit_tz(valid_from, field_name="valid_from")
    vu = parse_iso_with_explicit_tz(valid_until, field_name="valid_until")
    now = utc_now()
    if vu <= vf:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "valid_until must be later than valid_from.",
            {"valid_until": "valid_until must be strictly after valid_from."},
        )
    if vu > vf + timedelta(days=MAX_AUTHORIZATION_DAYS):
        raise AppError(
            422,
            "AUTHORIZATION_DURATION_EXCEEDED",
            f"Authorization duration cannot exceed {MAX_AUTHORIZATION_DAYS} days.",
            {"valid_until": f"Maximum authorization window is {MAX_AUTHORIZATION_DAYS} days."},
        )
    if vu <= now:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "valid_until must be in the future.",
            {"valid_until": "Authorization end timestamp must be in the future."},
        )

    def _tx(session: Session) -> tuple[AuthorizationRecord, str]:
        fac = session.get(Facility, facility_id)
        if fac is None:
            raise AppError(404, "FACILITY_NOT_FOUND", "Facility not found.")
        rec = AuthorizationRecord(
            facility_id=fac.id,
            purpose=clean_purpose,
            legal_basis_ref=clean_ref,
            authorizing_organization=clean_org,
            valid_from=vf,
            valid_until=vu,
            status="active",
            created_by=actor.id,
            created_at=now,
            note=clean_note,
        )
        session.add(rec)
        session.flush()
        record_audit_log(
            session,
            user_id=actor.id,
            action="AUTHORIZATION_RECORD_CREATED",
            entity_type="authorization_record",
            entity_id=str(rec.id),
            details={
                "facility_id": fac.id,
                "legal_basis_ref": clean_ref,
                "authorizing_organization": clean_org,
                "valid_from": to_utc_iso(vf),
                "valid_until": to_utc_iso(vu),
            },
        )
        return rec, fac.name

    created_rec, fac_name = write_with_retry(db, _tx, immediate=True)
    db.refresh(created_rec)
    return serialize_authorization_record(
        created_rec,
        facility_name=fac_name,
        created_by_username=actor.username,
        now=now,
    )


def revoke_authorization_record_sync(
    db: Session,
    *,
    record_id: int,
    note: str | None,
    actor: User,
) -> tuple[dict[str, Any], int]:
    clean_note = (note or "").strip() or None
    if clean_note is not None and len(clean_note) > 200:
        raise AppError(422, "VALIDATION_ERROR", "Note must be <= 200 characters.", {"note": "Max 200 characters."})

    def _tx(session: Session) -> tuple[AuthorizationRecord, str, int, str | None]:
        rec = session.get(AuthorizationRecord, record_id)
        if rec is None:
            raise AppError(404, "AUTHORIZATION_RECORD_NOT_FOUND", "Authorization record not found.")
        fac = session.get(Facility, rec.facility_id)
        fac_name = fac.name if fac else ""
        creator_name = None
        if rec.created_by is not None:
            cr = session.get(User, rec.created_by)
            creator_name = cr.username if cr else None
        if rec.status == "revoked":
            return rec, fac_name, rec.facility_id, creator_name

        now = utc_now()
        rec.status = "revoked"
        rec.revoked_by = actor.id
        rec.revoked_at = now
        if clean_note is not None:
            rec.note = clean_note
        session.flush()
        record_audit_log(
            session,
            user_id=actor.id,
            action="AUTHORIZATION_RECORD_REVOKED",
            entity_type="authorization_record",
            entity_id=str(rec.id),
            details={
                "facility_id": rec.facility_id,
                "legal_basis_ref": rec.legal_basis_ref,
                "note": clean_note,
            },
        )
        return rec, fac_name, rec.facility_id, creator_name

    rec, fac_name, fac_id, creator_name = write_with_retry(db, _tx, immediate=True)
    db.refresh(rec)
    payload = serialize_authorization_record(
        rec,
        facility_name=fac_name,
        created_by_username=creator_name,
        revoked_by_username=actor.username,
    )
    return payload, fac_id


def check_facility_authorization_for_camera(
    db: Session,
    *,
    camera_id: int,
    actor: User | None,
    settings: Settings,
    gate_name: str,
) -> AuthorizationRecord | None:
    """Enforce active facility authorization in operational mode; returns active record or None in demo mode."""
    if not settings.is_operational:
        return None
    fac_id = db.scalar(
        select(Location.facility_id)
        .join(Camera, Camera.location_id == Location.id)
        .where(Camera.id == camera_id)
    )
    now = utc_now()
    rec = (
        get_active_authorization_for_facility(db, int(fac_id), now=now)
        if fac_id is not None
        else None
    )
    if rec is None:
        if db.in_transaction():
            db.commit()

        def _audit_refusal(session: Session) -> None:
            record_audit_log(
                session,
                user_id=actor.id if actor else None,
                action="OPERATIONAL_MODE_GATE_REFUSED",
                entity_type="camera",
                entity_id=str(camera_id),
                details={"gate": gate_name, "facility_id": fac_id},
            )

        write_with_retry(db, _audit_refusal, immediate=True)
        raise AppError(
            403,
            "AUTHORIZATION_RECORD_REQUIRED",
            "Operational mode requires an active legal authorization record for this camera's facility.",
        )
    return rec


def validate_operational_startup_gates(db: Session, settings: Settings) -> list[str]:
    """Return fatal startup failure reasons when DEPLOYMENT_MODE=operational."""
    if not settings.is_operational:
        return []
    errors: list[str] = []

    if not settings.is_loopback_host and (
        not settings.TLS_CERT_FILE.strip() or not settings.TLS_KEY_FILE.strip()
    ):
        errors.append(
            "DEPLOYMENT_MODE=operational refuses non-loopback binding without TLS_CERT_FILE and TLS_KEY_FILE."
        )

    from app.auth.security import verify_password

    default_candidates = {
        settings.SEED_ADMIN_PASSWORD,
        settings.SEED_OPERATOR_PASSWORD,
        "admin123",
        "operator123",
    }
    users = list(db.scalars(select(User).where(User.is_active.is_(True))).all())
    for usr in users:
        for cand in default_candidates:
            if cand and verify_password(cand, usr.password_hash):
                errors.append(
                    f"Active user '{usr.username}' still uses a seed/default password; change all default passwords before operational startup."
                )
                break

    cal_row = db.get(SystemSetting, MATCHING_CALIBRATION_KEY)
    cal_val = dict(cal_row.value_json) if (cal_row is not None and isinstance(cal_row.value_json, dict)) else None
    if not cal_val or int(cal_val.get("genuine_comparisons") or len(cal_val.get("genuine_scores") or [])) <= 0:
        errors.append(
            "Matching calibration benchmark is missing; run face-eval --record-calibration before operational startup."
        )

    from app.services.analysis.settings_store import get_raw_stored_review_policy  # noqa: PLC0415

    if get_raw_stored_review_policy(db) in {"optional", "off", "uncertain_only"}:
        errors.append(
            "DEPLOYMENT_MODE=operational refuses startup while stored system_settings 'review_policy' is not 'required'; change review_policy to 'required'."
        )

    return errors
