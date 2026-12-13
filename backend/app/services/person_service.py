from __future__ import annotations

import io
import logging
from pathlib import Path
import threading
from typing import Any
import uuid

from cryptography.fernet import Fernet
import numpy as np
from PIL import Image
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from ai_engine.cnn_model.recognizer import (
    ALIGNMENT_SPEC,
    EMBEDDING_NORMALIZATION,
    SIMILARITY_METRIC,
)
from ai_engine.face_matching.similarity import (
    IncompatibleEmbeddingError,
    check_compatible,
    cosine_similarity,
    validate_normalized_vector,
)
from ai_engine.feature_extraction.pipeline import QualityThresholds
from ai_engine.worker import FaceEngineClient, FaceEngineError
from app.config import Settings
from app.database.backend import (
    begin_write as immediate_transaction,
    casefold_search as unicode_casefold_contains,
    write_with_retry,
)
from app.database.base import to_utc_iso, utc_now
from app.errors import AppError
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import MediaObject
from app.models.detection import Detection
from app.models.user import User
from app.schemas.biometric import (
    PersonCreateRequest,
    PersonDeletePreviewOut,
    PersonDeleteResponse,
    PersonDetailOut,
    PersonEmbeddingOut,
    PersonListItemOut,
    PersonListResponse,
    PersonModelSummaryOut,
    PersonUpdateRequest,
)
from app.services.audit_service import record_audit_log
from app.services.retention_service import purge_pending_media_sync
from app.services.biometric_crypto import (
    decrypt_biometric_bytes,
    decrypt_embedding_vector,
    encrypt_biometric_bytes,
    encrypt_embedding_vector,
)
from app.storage import InvalidStorageKeyError, MediaStorageError, build_media_store
from app.services.image_intake import ProcessedFaceImage
from app.services.mobile_service import SignalingRateLimiter

logger = logging.getLogger(__name__)
_person_write_lock = threading.Lock()


def build_quality_thresholds(settings: Settings) -> QualityThresholds:
    return QualityThresholds(
        min_det_score=settings.FACE_MIN_DET_SCORE,
        min_face_px=settings.FACE_MIN_FACE_PX,
        multi_face_ratio=settings.FACE_MULTI_FACE_RATIO,
        blur_warn_laplacian=settings.FACE_BLUR_WARN_LAPLACIAN,
        brightness_min=settings.FACE_BRIGHTNESS_MIN,
        brightness_max=settings.FACE_BRIGHTNESS_MAX,
        max_yaw_ratio=settings.FACE_MAX_YAW_RATIO,
    )


def derive_enrollment_status(
    active_embedding: FaceEmbedding | None,
    engine_status: dict[str, Any],
    settings: Settings,
) -> str:
    """Derive person enrollment_status dynamically from current engine metadata."""
    if active_embedding is None:
        return "not_enrolled"

    if engine_status.get("state") == "ready" and engine_status.get("model_version"):
        if (
            active_embedding.model_name == engine_status.get("model_name")
            and active_embedding.model_version == engine_status.get("model_version")
            and active_embedding.dimension == engine_status.get("dimension")
        ):
            return "enrolled"
        return "needs_reenrollment"

    configured_pack = (settings.FACE_MODEL_NAME or "").strip()
    if configured_pack and not active_embedding.model_name.startswith(f"{configured_pack}/"):
        return "needs_reenrollment"
    return "unknown (engine not loaded)"


def _embedding_priority_key(emb: FaceEmbedding) -> tuple[int, int, float, int]:
    """Order active embeddings so the highest-quality frontal photo stays primary instead of being overwritten by additions."""
    q = emb.quality_json if isinstance(emb.quality_json, dict) else {}
    tier_raw = str(q.get("quality_tier") or "").strip().lower()
    warn_codes = {str(w.get("code") or "") for w in (q.get("warnings") or []) if isinstance(w, dict)}
    face_px = float(q.get("face_px") or 0.0)
    if tier_raw == "high":
        tier_rank = 3
    elif tier_raw == "medium":
        tier_rank = 2
    elif tier_raw == "low":
        tier_rank = 1
    else:
        tier_rank = 3 if (face_px >= 80.0 and "HIGH_YAW_HEURISTIC" not in warn_codes) else 2
    pose_cat = str((q.get("pose") or {}).get("pose_category") or "")
    is_frontal = 1 if (pose_cat == "frontal" or (not pose_cat and "HIGH_YAW_HEURISTIC" not in warn_codes)) else 0
    geom_score = float(emb.det_score or 0.0) * min(240.0, max(1.0, face_px))
    return (tier_rank, is_frontal, geom_score, -int(emb.id or 0))


def _get_active_embeddings(person: Person) -> list[FaceEmbedding]:
    return sorted(
        [emb for emb in (person.embeddings or []) if emb.is_active],
        key=_embedding_priority_key,
        reverse=True,
    )


def _get_active_embedding(person: Person) -> FaceEmbedding | None:
    embs = _get_active_embeddings(person)
    return embs[0] if embs else None


def serialize_person_embedding(emb: FaceEmbedding, *, is_primary: bool = False) -> PersonEmbeddingOut:
    q = emb.quality_json or {}
    pose = q.get("pose") if isinstance(q.get("pose"), dict) else {}
    return PersonEmbeddingOut(
        id=int(emb.id),
        person_id=int(emb.person_id),
        model_name=str(emb.model_name),
        model_version=str(emb.model_version),
        dimension=int(emb.dimension),
        detector_name=str(emb.detector_name),
        detector_version=str(emb.detector_version),
        det_score=float(emb.det_score),
        face_px=q.get("face_px"),
        bbox=emb.bbox_json,
        checks=list(q.get("checks") or []),
        warnings=list(q.get("warnings") or []),
        quality_tier=q.get("quality_tier"),
        recommended_role="primary" if is_primary else (q.get("recommended_role") or "supplementary"),
        is_primary_reference=bool(is_primary),
        pose_category=pose.get("pose_category"),
        pose_label=pose.get("pose_label"),
        yaw_ratio=pose.get("yaw_ratio"),
        sharpness_laplacian=q.get("sharpness_laplacian"),
        has_image=bool(emb.source_media is not None and emb.source_media.is_active),
        is_active=bool(emb.is_active),
        created_at=to_utc_iso(emb.created_at) or "",
    )


def serialize_person_list_item(
    person: Person,
    *,
    engine_status: dict[str, Any],
    settings: Settings,
) -> PersonListItemOut:
    active_embs = _get_active_embeddings(person)
    active_emb = active_embs[0] if active_embs else None
    has_ref = any(bool(e.source_media and e.source_media.is_active) for e in active_embs)
    model_out = (
        PersonModelSummaryOut(
            name=active_emb.model_name,
            version=active_emb.model_version,
            dimension=active_emb.dimension,
        )
        if active_emb is not None
        else None
    )
    return PersonListItemOut(
        id=person.id,
        case_ref=person.case_ref,
        display_name=person.display_name,
        case_type=person.case_type,
        status=person.status,
        enrollment_status=derive_enrollment_status(active_emb, engine_status, settings),
        created_at=to_utc_iso(person.created_at) or "",
        created_by=person.creator.username if person.creator else "",
        has_reference_image=has_ref,
        active_photo_count=len(active_embs),
        model=model_out,
    )


def serialize_person_detail(
    person: Person,
    *,
    engine_status: dict[str, Any],
    settings: Settings,
) -> PersonDetailOut:
    embeddings = list(person.embeddings or [])
    active_embs = _get_active_embeddings(person)
    active_emb = active_embs[0] if active_embs else None
    has_ref = any(bool(e.source_media and e.source_media.is_active) for e in active_embs)
    replace_count = sum(1 for emb in embeddings if not emb.is_active)

    quality = (active_emb.quality_json or {}) if active_emb is not None else {}
    return PersonDetailOut(
        id=person.id,
        case_ref=person.case_ref,
        display_name=person.display_name,
        case_type=person.case_type,
        notes=person.notes,
        status=person.status,
        enrollment_status=derive_enrollment_status(active_emb, engine_status, settings),
        created_at=to_utc_iso(person.created_at) or "",
        updated_at=to_utc_iso(person.updated_at) or "",
        created_by=person.creator.username if person.creator else "",
        has_reference_image=has_ref,
        active_photo_count=len(active_embs),
        max_reference_photos=int(settings.MAX_REFERENCE_PHOTOS),
        embeddings=[serialize_person_embedding(e, is_primary=(idx == 0)) for idx, e in enumerate(active_embs)],
        model=(
            PersonModelSummaryOut(
                name=active_emb.model_name,
                version=active_emb.model_version,
                dimension=active_emb.dimension,
            )
            if active_emb is not None
            else None
        ),
        detector=(
            {"name": active_emb.detector_name, "version": active_emb.detector_version}
            if active_emb is not None
            else None
        ),
        alignment_spec=active_emb.alignment_spec if active_emb is not None else None,
        embedding_normalization=active_emb.embedding_normalization if active_emb is not None else None,
        similarity_metric=active_emb.similarity_metric if active_emb is not None else None,
        det_score=active_emb.det_score if active_emb is not None else None,
        face_px=quality.get("face_px") if active_emb is not None else None,
        bbox=active_emb.bbox_json if active_emb is not None else None,
        checks=quality.get("checks", []) if active_emb is not None else [],
        warnings=quality.get("warnings", []) if active_emb is not None else [],
        primary_quality_tier=quality.get("quality_tier") if active_emb is not None else None,
        authorization_confirmed=bool(active_emb.authorization_confirmed) if active_emb is not None else False,
        warnings_acknowledged=bool(active_emb.warnings_acknowledged) if active_emb is not None else False,
        enrolled_by=(active_emb.enroller.username if active_emb and active_emb.enroller else None),
        enrolled_at=to_utc_iso(active_emb.created_at) if active_emb is not None else None,
        replace_count=replace_count,
    )


def _load_person_or_404(db: Session, person_id: int) -> Person:
    person = db.scalar(
        select(Person)
        .options(
            joinedload(Person.creator),
            joinedload(Person.embeddings).joinedload(FaceEmbedding.source_media),
            joinedload(Person.embeddings).joinedload(FaceEmbedding.enroller),
        )
        .where(Person.id == person_id)
    )
    if person is None:
        raise AppError(404, "PERSON_NOT_FOUND", "Person profile not found.")
    return person


def _scan_duplicate_warnings(
    db: Session,
    *,
    checksum: str,
    candidate_vector_bytes: bytes | None,
    candidate_meta: dict[str, Any],
    exclude_person_id: int | None,
    settings: Settings,
) -> list[dict[str, Any]]:
    """Scan active enrolled embeddings of OTHER persons for identical images or compatible high similarity."""
    extra_warnings: list[dict[str, Any]] = []

    same_img_stmt = (
        select(Person.case_ref)
        .join(FaceEmbedding, FaceEmbedding.person_id == Person.id)
        .join(MediaObject, FaceEmbedding.source_media_id == MediaObject.id)
        .where(FaceEmbedding.is_active.is_(True), MediaObject.checksum == checksum)
    )
    if exclude_person_id is not None:
        same_img_stmt = same_img_stmt.where(Person.id != exclude_person_id)
    dup_case_refs = list(db.scalars(same_img_stmt).all())
    if dup_case_refs:
        extra_warnings.append(
            {
                "id": "duplicate_image",
                "code": "SAME_IMAGE_OTHER_PERSON",
                "status": "warn",
                "message": (
                    f"This photo is already enrolled under profile {', '.join(dup_case_refs[:3])}; "
                    "confirm whether this is intentional."
                ),
                "measured": dup_case_refs[:3],
                "threshold": None,
            }
        )

    if candidate_vector_bytes is None:
        return extra_warnings

    other_rows = db.execute(
        select(FaceEmbedding, Person.case_ref)
        .join(Person, FaceEmbedding.person_id == Person.id)
        .where(
            FaceEmbedding.is_active.is_(True),
            *([] if exclude_person_id is None else [Person.id != exclude_person_id]),
        )
    ).all()

    best_score: float | None = None
    best_case_ref: str | None = None
    for emb, other_case_ref in other_rows:
        existing_meta = {
            "model_name": emb.model_name,
            "model_version": emb.model_version,
            "dimension": emb.dimension,
            "alignment_spec": emb.alignment_spec,
            "embedding_normalization": emb.embedding_normalization,
        }
        try:
            check_compatible(candidate_meta, existing_meta)
            other_vec = decrypt_embedding_vector(emb.vector_data, emb.dimension, settings)
            score = cosine_similarity(
                candidate_vector_bytes,
                other_vec,
                meta_a=candidate_meta,
                meta_b=existing_meta,
            )
        except (IncompatibleEmbeddingError, AppError, ValueError):
            continue

        if score >= settings.DUPLICATE_PROFILE_SIMILARITY:
            if best_score is None or score > best_score:
                best_score = score
                best_case_ref = other_case_ref

    if best_score is not None and best_case_ref is not None:
        extra_warnings.append(
            {
                "id": "similar_profile",
                "code": "SIMILAR_PROFILE_WARNING",
                "status": "warn",
                "message": (
                    f"Possible similar profile: {best_case_ref} "
                    f"(score {best_score:.3f} — similarity score, not a probability; human review required)."
                ),
                "measured": {"case_ref": best_case_ref, "score": round(best_score, 4)},
                "threshold": float(settings.DUPLICATE_PROFILE_SIMILARITY),
            }
        )
    return extra_warnings


def analyze_face_sync(
    db: Session,
    *,
    processed: ProcessedFaceImage,
    user: User,
    settings: Settings,
    face_engine: FaceEngineClient,
    rate_limiter: SignalingRateLimiter,
) -> dict[str, Any]:
    """Run stateless detection, quality evaluation, alignment preview, and feature verification."""
    if not rate_limiter.allow(user.id, "face"):
        raise AppError(429, "RATE_LIMITED", "Too many face analysis/enrollment requests. Try again shortly.")

    thresholds = build_quality_thresholds(settings)
    try:
        raw_result = face_engine.analyze_rgb(processed.rgb_array, thresholds)
    except FaceEngineError as exc:
        raise AppError(exc.http_status, exc.code, exc.message) from exc

    emb_bytes = raw_result.pop("embedding_bytes", None)
    engine_meta = raw_result["engine"]
    warnings = list(raw_result.get("warnings") or [])
    checks = list(raw_result.get("checks") or [])

    if emb_bytes is not None:
        extra = _scan_duplicate_warnings(
            db,
            checksum=processed.sha256,
            candidate_vector_bytes=emb_bytes,
            candidate_meta=engine_meta,
            exclude_person_id=None,
            settings=settings,
        )
        warnings.extend(extra)
        checks.extend(extra)

    timings = dict(raw_result.get("timings_ms") or {})
    timings["decode"] = processed.decode_ms

    actor_id = int(user.id)
    audit_details = {
        "faces_found": raw_result["faces_found"],
        "can_enroll": raw_result["can_enroll"],
        "warning_codes": [w.get("code") for w in warnings],
        "hard_failure_codes": [f.get("code") for f in raw_result.get("hard_failures") or []],
    }

    def _audit_face_tx(session: Session) -> None:
        record_audit_log(
            session,
            user_id=actor_id,
            action="face_analysis_run",
            entity_type="face_analysis",
            entity_id=None,
            details=audit_details,
        )

    write_with_retry(db, _audit_face_tx, immediate=True)

    return {
        "engine": engine_meta,
        "image": raw_result["image"],
        "faces_found": raw_result["faces_found"],
        "primary_face": raw_result["primary_face"],
        "quality_summary": raw_result.get("quality_summary"),
        "checks": checks,
        "warnings": warnings,
        "hard_failures": raw_result["hard_failures"],
        "can_enroll": raw_result["can_enroll"],
        "aligned_preview": raw_result["aligned_preview"],
        "embedding": raw_result["embedding"],
        "timings_ms": timings,
    }


def _record_rejection(
    db: Session,
    *,
    user_id: int,
    person_id: int | None,
    code: str,
) -> None:
    actor_id = int(user_id)

    def _audit_rej_tx(session: Session) -> None:
        record_audit_log(
            session,
            user_id=actor_id,
            action="enroll_rejected",
            entity_type="person" if person_id is not None else "face_enrollment",
            entity_id=person_id,
            details={"code": code},
        )

    write_with_retry(db, _audit_rej_tx, immediate=True)


def create_person_profile_only(
    db: Session,
    *,
    payload: PersonCreateRequest,
    actor: User,
    settings: Settings,
    face_engine: FaceEngineClient,
) -> PersonDetailOut:
    with _person_write_lock, immediate_transaction(db, auto_commit=False):
        dup = db.scalar(select(Person).where(func.lower(Person.case_ref) == payload.case_ref.lower()))
        if dup is not None:
            db.rollback()
            raise AppError(
                409,
                "DUPLICATE_CASE_REF",
                f'Case reference ID "{payload.case_ref}" already exists.',
                {"case_ref": f'Case reference ID "{payload.case_ref}" already exists.'},
            )

        now = utc_now()
        person = Person(
            case_ref=payload.case_ref,
            display_name=payload.display_name,
            case_type=payload.case_type,
            notes=payload.notes,
            status="active",
            created_by=actor.id,
            created_at=now,
            updated_at=now,
        )
        db.add(person)
        db.flush()
        record_audit_log(
            db,
            user_id=actor.id,
            action="person_created",
            entity_type="person",
            entity_id=person.id,
            details={"case_ref": person.case_ref, "case_type": person.case_type},
        )
        db.commit()

    from app.services.thumb_cache import get_thumb_cache  # noqa: PLC0415

    get_thumb_cache().evict_person(person.id)
    return get_person_detail(db, person.id, settings=settings, face_engine=face_engine)


def register_or_enroll_sync(
    db: Session,
    *,
    processed: ProcessedFaceImage,
    actor: User,
    settings: Settings,
    face_engine: FaceEngineClient,
    rate_limiter: SignalingRateLimiter,
    authorization_confirmed: bool,
    acknowledge_warnings: bool,
    new_person_payload: PersonCreateRequest | None = None,
    target_person_id: int | None = None,
    replace: bool = False,
    replace_reason: str | None = None,
    add_photo: bool = False,
) -> tuple[PersonDetailOut, dict[str, Any]]:
    """Run server-side analysis, enforce rules, encrypt assets atomically, and persist."""
    if not rate_limiter.allow(actor.id, "face"):
        _record_rejection(db, user_id=actor.id, person_id=target_person_id, code="RATE_LIMITED")
        raise AppError(429, "RATE_LIMITED", "Too many enrollment requests. Try again shortly.")

    if not authorization_confirmed:
        _record_rejection(db, user_id=actor.id, person_id=target_person_id, code="AUTHORIZATION_REQUIRED")
        raise AppError(
            422,
            "AUTHORIZATION_REQUIRED",
            "Explicit user authorization confirmation is required to enroll biometric data.",
            {"authorization_confirmed": "You must confirm authorization to enroll this person."},
        )

    if new_person_payload is not None:
        existing_dup = db.scalar(
            select(Person).where(func.lower(Person.case_ref) == new_person_payload.case_ref.lower())
        )
        if existing_dup is not None:
            _record_rejection(db, user_id=actor.id, person_id=None, code="DUPLICATE_CASE_REF")
            raise AppError(
                409,
                "DUPLICATE_CASE_REF",
                f'Case reference ID "{new_person_payload.case_ref}" already exists.',
                {"case_ref": f'Case reference ID "{new_person_payload.case_ref}" already exists.'},
            )
    elif target_person_id is not None:
        existing_person = _load_person_or_404(db, target_person_id)
        if existing_person.status != "active":
            _record_rejection(db, user_id=actor.id, person_id=existing_person.id, code="PERSON_INACTIVE")
            raise AppError(
                409,
                "PERSON_INACTIVE",
                "Cannot enroll or re-enroll an inactive person profile. Reactivate the profile first.",
            )
        active_embs = _get_active_embeddings(existing_person)
        if active_embs:
            if any(e.source_media and e.source_media.checksum == processed.sha256 for e in active_embs):
                _record_rejection(
                    db,
                    user_id=actor.id,
                    person_id=existing_person.id,
                    code="SAME_IMAGE_AS_CURRENT",
                )
                raise AppError(
                    409,
                    "SAME_IMAGE_AS_CURRENT",
                    "Uploaded photo matches an active reference photo for this person; upload a different photo.",
                )
            if add_photo:
                if len(active_embs) >= int(settings.MAX_REFERENCE_PHOTOS):
                    _record_rejection(
                        db,
                        user_id=actor.id,
                        person_id=existing_person.id,
                        code="REFERENCE_PHOTO_LIMIT",
                    )
                    raise AppError(
                        409,
                        "REFERENCE_PHOTO_LIMIT",
                        f"Maximum of {settings.MAX_REFERENCE_PHOTOS} active reference photos reached for this person.",
                    )
            else:
                if not replace:
                    _record_rejection(db, user_id=actor.id, person_id=existing_person.id, code="ALREADY_ENROLLED")
                    raise AppError(
                        409,
                        "ALREADY_ENROLLED",
                        "This person already has an active face embedding. Confirm replacement to re-enroll.",
                    )
                clean_reason = (replace_reason or "").strip()
                if len(clean_reason) < 5:
                    _record_rejection(
                        db,
                        user_id=actor.id,
                        person_id=existing_person.id,
                        code="REPLACE_REASON_REQUIRED",
                    )
                    raise AppError(
                        422,
                        "REPLACE_REASON_REQUIRED",
                        "Replacing an existing face embedding requires a reason of at least 5 characters.",
                        {"replace_reason": "Provide a replacement reason (min 5 characters)."},
                    )

    # Re-run full analysis on the server (never trust client-side pre-analysis)
    thresholds = build_quality_thresholds(settings)
    try:
        raw_result = face_engine.analyze_rgb(processed.rgb_array, thresholds)
    except FaceEngineError as exc:
        _record_rejection(db, user_id=actor.id, person_id=target_person_id, code=exc.code)
        raise AppError(exc.http_status, exc.code, exc.message) from exc

    hard_failures = list(raw_result.get("hard_failures") or [])
    if hard_failures or raw_result.get("embedding_bytes") is None:
        primary_fail = hard_failures[0] if hard_failures else {
            "code": "INVALID_EMBEDDING",
            "message": "Embedding extraction failed quality validation.",
        }
        code = primary_fail["code"]
        _record_rejection(db, user_id=actor.id, person_id=target_person_id, code=code)
        raise AppError(422, code, primary_fail["message"], {"photo": primary_fail["message"]})

    emb_bytes: bytes = raw_result.pop("embedding_bytes")
    engine_meta = raw_result["engine"]

    try:
        validate_normalized_vector(emb_bytes, expected_dim=int(engine_meta["dimension"]))
    except ValueError as exc:
        _record_rejection(db, user_id=actor.id, person_id=target_person_id, code="INVALID_EMBEDDING")
        raise AppError(422, "INVALID_EMBEDDING", str(exc), {"photo": str(exc)}) from exc

    warnings = list(raw_result.get("warnings") or [])
    checks = list(raw_result.get("checks") or [])
    extra_warnings = _scan_duplicate_warnings(
        db,
        checksum=processed.sha256,
        candidate_vector_bytes=emb_bytes,
        candidate_meta=engine_meta,
        exclude_person_id=target_person_id,
        settings=settings,
    )
    warnings.extend(extra_warnings)
    checks.extend(extra_warnings)

    if warnings and not acknowledge_warnings:
        _record_rejection(
            db,
            user_id=actor.id,
            person_id=target_person_id,
            code="QUALITY_WARNINGS_NOT_ACKNOWLEDGED",
        )
        raise AppError(
            422,
            "QUALITY_WARNINGS_NOT_ACKNOWLEDGED",
            "Quality or similarity warnings require explicit confirmation before saving.",
            {"acknowledge_warnings": "Review and acknowledge the warnings before enrolling."},
            warnings=warnings,
        )

    # Encrypt photo & embedding before touching disk/DB
    dimension = int(engine_meta["dimension"])
    enc_image_bytes = encrypt_biometric_bytes(processed.jpeg_bytes, settings)
    enc_vector_bytes = encrypt_embedding_vector(emb_bytes, dimension, settings)

    # Atomic persistence order: atomic write via MediaStore -> single DB txn -> cleanup file on DB error
    store = build_media_store(settings)
    try:
        stored_media = store.put_bytes("reference_face", enc_image_bytes, ext="bin")
    except (MediaStorageError, OSError) as exc:
        raise AppError(500, "BIOMETRIC_STORAGE_ERROR", "Unable to write encrypted biometric image.") from exc

    persisted_person_id: int | None = None
    try:
        with _person_write_lock, immediate_transaction(db, auto_commit=False):
            now = utc_now()
            was_reenrollment = False
            replaced_old_embedding_id: int | None = None

            if new_person_payload is not None:
                dup_check = db.scalar(
                    select(Person).where(func.lower(Person.case_ref) == new_person_payload.case_ref.lower())
                )
                if dup_check is not None:
                    raise AppError(
                        409,
                        "DUPLICATE_CASE_REF",
                        f'Case reference ID "{new_person_payload.case_ref}" already exists.',
                        {"case_ref": f'Case reference ID "{new_person_payload.case_ref}" already exists.'},
                    )
                person = Person(
                    case_ref=new_person_payload.case_ref,
                    display_name=new_person_payload.display_name,
                    case_type=new_person_payload.case_type,
                    notes=new_person_payload.notes,
                    status="active",
                    created_by=actor.id,
                    created_at=now,
                    updated_at=now,
                )
                db.add(person)
                db.flush()
            else:
                assert target_person_id is not None
                person = _load_person_or_404(db, target_person_id)
                if person.status != "active":
                    raise AppError(409, "PERSON_INACTIVE", "Person profile is inactive.")
                active_embs = _get_active_embeddings(person)
                if active_embs:
                    if add_photo:
                        if len(active_embs) >= int(settings.MAX_REFERENCE_PHOTOS):
                            raise AppError(
                                409,
                                "REFERENCE_PHOTO_LIMIT",
                                f"Maximum of {settings.MAX_REFERENCE_PHOTOS} active reference photos reached.",
                            )
                    else:
                        if not replace:
                            raise AppError(409, "ALREADY_ENROLLED", "Person already has an active embedding.")
                        was_reenrollment = True
                        replaced_old_embedding_id = active_embs[0].id
                        for old_emb in active_embs:
                            old_emb.is_active = False
                            old_emb.deactivated_at = now
                            old_emb.deactivated_reason = "replaced"
                            if old_emb.source_media:
                                old_emb.source_media.is_active = False
                person.updated_at = now

            persisted_person_id = person.id

            media = MediaObject(
                storage_key=stored_media.storage_key,
                media_type="reference_face",
                mime_type="application/octet-stream",
                size_bytes=stored_media.size_bytes,
                checksum=processed.sha256,
                original_filename=None,
                duration_seconds=None,
                is_encrypted=True,
                is_active=True,
                created_at=now,
            )
            db.add(media)
            db.flush()

            primary_face = raw_result["primary_face"]
            clean_replace_reason = (replace_reason or "").strip() if was_reenrollment else None
            embedding_row = FaceEmbedding(
                person_id=person.id,
                vector_data=enc_vector_bytes,
                dimension=dimension,
                model_name=str(engine_meta["model_name"]),
                model_version=str(engine_meta["model_version"]),
                detector_name=str(engine_meta["detector_name"]),
                detector_version=str(engine_meta["detector_version"]),
                alignment_spec=str(engine_meta.get("alignment_spec") or ALIGNMENT_SPEC),
                embedding_normalization=str(engine_meta.get("embedding_normalization") or EMBEDDING_NORMALIZATION),
                similarity_metric=str(engine_meta.get("similarity_metric") or SIMILARITY_METRIC),
                det_score=float(primary_face["det_score"]),
                bbox_json=primary_face["bbox_norm"],
                quality_json={
                    "checks": checks,
                    "warnings": warnings,
                    "face_px": primary_face["face_px"],
                    "quality_tier": primary_face.get("quality_tier"),
                    "recommended_role": primary_face.get("recommended_role"),
                    "pose": primary_face.get("pose"),
                    "sharpness_laplacian": primary_face.get("sharpness_laplacian"),
                    "brightness": primary_face.get("brightness"),
                },
                source_media_id=media.id,
                enrolled_by=actor.id,
                authorization_confirmed=True,
                warnings_acknowledged=bool(acknowledge_warnings),
                replace_reason=clean_replace_reason,
                is_active=True,
                created_at=now,
            )
            db.add(embedding_row)
            db.flush()

            if new_person_payload is not None:
                record_audit_log(
                    db,
                    user_id=actor.id,
                    action="person_created",
                    entity_type="person",
                    entity_id=person.id,
                    details={"case_ref": person.case_ref, "case_type": person.case_type},
                )

            if was_reenrollment:
                record_audit_log(
                    db,
                    user_id=actor.id,
                    action="person_reenrolled",
                    entity_type="person",
                    entity_id=person.id,
                    details={
                        "case_ref": person.case_ref,
                        "old_embedding_id": replaced_old_embedding_id,
                        "new_embedding_id": embedding_row.id,
                        "reason_code": "replaced",
                        "model_version": embedding_row.model_version,
                        "dimension": embedding_row.dimension,
                    },
                )
            else:
                record_audit_log(
                    db,
                    user_id=actor.id,
                    action="person_photo_added" if add_photo else "person_enrolled",
                    entity_type="person",
                    entity_id=person.id,
                    details={
                        "case_ref": person.case_ref,
                        "embedding_id": embedding_row.id,
                        "model_version": embedding_row.model_version,
                        "dimension": embedding_row.dimension,
                        "warnings_acknowledged": bool(acknowledge_warnings),
                    },
                )

            db.commit()
    except IntegrityError as exc:
        db.rollback()
        try:
            store.delete("reference_face", stored_media.storage_key)
        except OSError:
            pass
        raise AppError(409, "DUPLICATE_CASE_REF", "Profile conflicts with an existing record.") from exc
    except Exception:
        db.rollback()
        try:
            store.delete("reference_face", stored_media.storage_key)
        except OSError:
            pass
        raise

    db.expire_all()
    detail = get_person_detail(db, persisted_person_id, settings=settings, face_engine=face_engine)
    timings = dict(raw_result.get("timings_ms") or {})
    timings["decode"] = processed.decode_ms

    analysis_out = {
        "engine": engine_meta,
        "image": raw_result["image"],
        "faces_found": raw_result["faces_found"],
        "primary_face": raw_result["primary_face"],
        "quality_summary": raw_result.get("quality_summary"),
        "checks": checks,
        "warnings": warnings,
        "hard_failures": [],
        "can_enroll": True,
        "aligned_preview": raw_result["aligned_preview"],
        "embedding": raw_result["embedding"],
        "timings_ms": timings,
    }
    return detail, analysis_out


def list_persons_sync(
    db: Session,
    *,
    q: str | None = None,
    status: str | None = None,
    enrollment_status: str | None = None,
    case_type: str | None = None,
    page: int = 1,
    page_size: int = 20,
    actor: User,
    settings: Settings,
    face_engine: FaceEngineClient,
) -> PersonListResponse:
    stmt = (
        select(Person)
        .options(
            joinedload(Person.creator),
            joinedload(Person.embeddings).joinedload(FaceEmbedding.source_media),
        )
        .order_by(Person.created_at.desc(), Person.id.desc())
    )
    if status and status != "all":
        stmt = stmt.where(Person.status == status)
    if case_type and case_type != "all":
        stmt = stmt.where(Person.case_type == case_type)
    if q and q.strip():
        stmt = stmt.where(
            or_(
                unicode_casefold_contains(Person.display_name, q),
                unicode_casefold_contains(Person.case_ref, q),
            )
        )

    all_matching = list(db.scalars(stmt).unique().all())
    engine_status = face_engine.status()
    items_all = [
        serialize_person_list_item(p, engine_status=engine_status, settings=settings)
        for p in all_matching
    ]

    if enrollment_status and enrollment_status != "all":
        if enrollment_status == "unknown":
            items_all = [i for i in items_all if i.enrollment_status.startswith("unknown")]
        else:
            items_all = [i for i in items_all if i.enrollment_status == enrollment_status]

    total = len(items_all)
    capped_size = min(max(page_size, 1), 50)
    safe_page = max(page, 1)
    start = (safe_page - 1) * capped_size
    page_items = items_all[start : start + capped_size]

    # Audit search/list filter KEYS and count only (never search text or person names)
    active_filter_keys = sorted(
        key
        for key, val in (
            ("q", q),
            ("status", status),
            ("enrollment_status", enrollment_status),
            ("case_type", case_type),
        )
        if val and val != "all" and str(val).strip()
    )
    actor_id = int(actor.id)
    audit_details = {
        "filter_keys": active_filter_keys,
        "result_count": len(page_items),
        "total": total,
    }

    def _audit_list_tx(session: Session) -> None:
        record_audit_log(
            session,
            user_id=actor_id,
            action="person_list",
            entity_type="person",
            entity_id=None,
            details=audit_details,
        )

    write_with_retry(db, _audit_list_tx, immediate=True)

    return PersonListResponse(
        items=page_items,
        total=total,
        page=safe_page,
        page_size=capped_size,
    )


def get_person_detail(
    db: Session,
    person_id: int,
    *,
    settings: Settings,
    face_engine: FaceEngineClient,
) -> PersonDetailOut:
    person = _load_person_or_404(db, person_id)
    return serialize_person_detail(person, engine_status=face_engine.status(), settings=settings)


def update_person_sync(
    db: Session,
    *,
    person_id: int,
    payload: PersonUpdateRequest,
    actor: User,
    settings: Settings,
    face_engine: FaceEngineClient,
) -> PersonDetailOut:
    with _person_write_lock, immediate_transaction(db, auto_commit=False):
        person = _load_person_or_404(db, person_id)
        if payload.case_ref is not None and payload.case_ref.strip().lower() != person.case_ref.lower():
            db.rollback()
            raise AppError(
                422,
                "IMMUTABLE_CASE_REF",
                "Case reference ID cannot be modified after creation.",
                {"case_ref": "Case reference ID is immutable."},
            )

        changed_fields: list[str] = []
        if payload.display_name is not None and payload.display_name != person.display_name:
            person.display_name = payload.display_name
            changed_fields.append("display_name")
        if payload.case_type is not None and payload.case_type != person.case_type:
            person.case_type = payload.case_type
            changed_fields.append("case_type")
        if payload.notes is not None:
            next_notes = payload.notes.strip() or None
            if next_notes != person.notes:
                person.notes = next_notes
                changed_fields.append("notes")

        if changed_fields:
            person.updated_at = utc_now()
            record_audit_log(
                db,
                user_id=actor.id,
                action="person_updated",
                entity_type="person",
                entity_id=person.id,
                details={"updated_fields": sorted(changed_fields), "case_ref": person.case_ref},
            )
        db.commit()

    from app.services.thumb_cache import get_thumb_cache  # noqa: PLC0415

    get_thumb_cache().evict_person(person.id)
    return get_person_detail(db, person.id, settings=settings, face_engine=face_engine)


def set_person_status_sync(
    db: Session,
    *,
    person_id: int,
    active: bool,
    reason: str | None,
    actor: User,
    settings: Settings,
    face_engine: FaceEngineClient,
) -> PersonDetailOut:
    """Deactivate or reactivate a person profile without altering stored biometric assets."""
    with _person_write_lock, immediate_transaction(db, auto_commit=False):
        person = _load_person_or_404(db, person_id)
        person.status = "active" if active else "inactive"
        person.updated_at = utc_now()
        record_audit_log(
            db,
            user_id=actor.id,
            action="person_reactivated" if active else "person_deactivated",
            entity_type="person",
            entity_id=person.id,
            details={
                "case_ref": person.case_ref,
                "has_reason": bool(reason and reason.strip()),
            },
        )
        db.commit()
    from app.services.thumb_cache import get_thumb_cache  # noqa: PLC0415

    get_thumb_cache().evict_person(person.id)
    return get_person_detail(db, person.id, settings=settings, face_engine=face_engine)


def list_person_embeddings_sync(db: Session, *, person_id: int) -> list[PersonEmbeddingOut]:
    person = _load_person_or_404(db, person_id)
    return [serialize_person_embedding(e, is_primary=(idx == 0)) for idx, e in enumerate(_get_active_embeddings(person))]


def remove_person_embedding_sync(
    db: Session,
    *,
    person_id: int,
    embedding_id: int,
    reason: str | None,
    actor: User,
    settings: Settings,
    face_engine: FaceEngineClient,
) -> PersonDetailOut:
    removed_media_id: int | None = None
    with _person_write_lock, immediate_transaction(db, auto_commit=False):
        person = _load_person_or_404(db, person_id)
        target = next((e for e in (person.embeddings or []) if int(e.id) == int(embedding_id)), None)
        if target is None:
            raise AppError(404, "EMBEDDING_NOT_FOUND", "Reference photo not found for this person.")
        now = utc_now()
        if target.source_media is not None:
            removed_media_id = int(target.source_media.id)
            target.source_media.is_active = False
            target.source_media.delete_state = "pending"
            target.source_media.deleted_at = now
            target.source_media.purge_reason = "removed_reference"
        case_ref_val = person.case_ref
        emb_id_val = int(target.id)
        if target in person.embeddings:
            person.embeddings.remove(target)
        db.delete(target)
        person.updated_at = now
        record_audit_log(
            db,
            user_id=actor.id,
            action="person_photo_removed",
            entity_type="person",
            entity_id=person.id,
            details={
                "case_ref": case_ref_val,
                "embedding_id": emb_id_val,
            },
        )
        db.commit()
        db.expire_all()
    if removed_media_id is not None:
        purge_res = purge_pending_media_sync(db, build_media_store(settings), media_ids=[removed_media_id])
        if int(purge_res.get("failed") or 0) > 0:
            logger.warning(
                "Pending reference file deletion failed for person_id=%s media_id=%s; flagged delete_state='failed' for retention retry",
                person_id,
                removed_media_id,
            )
    from app.services.thumb_cache import get_thumb_cache  # noqa: PLC0415

    get_thumb_cache().evict_person(person_id)
    return get_person_detail(db, person_id, settings=settings, face_engine=face_engine)


def remove_person_recognition_sync(
    db: Session,
    *,
    person_id: int,
    actor: User,
    settings: Settings,
    face_engine: FaceEngineClient,
) -> PersonDeleteResponse:
    """Remove all enrolled reference photos & embeddings while preserving profile and detection history."""
    removed_media_ids: list[int] = []
    removed_embs = 0
    dets_count = 0
    with _person_write_lock, immediate_transaction(db, auto_commit=False):
        person = _load_person_or_404(db, person_id)
        now = utc_now()
        for emb in list(person.embeddings or []):
            removed_embs += 1
            if emb.source_media is not None:
                removed_media_ids.append(int(emb.source_media.id))
                emb.source_media.is_active = False
                emb.source_media.delete_state = "pending"
                emb.source_media.deleted_at = now
                emb.source_media.purge_reason = "removed_recognition"
            if emb in person.embeddings:
                person.embeddings.remove(emb)
            db.delete(emb)
        person.updated_at = now
        dets_count = int(
            db.scalar(select(func.count(Detection.id)).where(Detection.person_id == person.id)) or 0
        )
        record_audit_log(
            db,
            user_id=actor.id,
            action="person_removed_recognition",
            entity_type="person",
            entity_id=person.id,
            details={
                "embeddings_deleted": removed_embs,
                "media_marked": len(removed_media_ids),
                "detections_kept": dets_count,
            },
        )
        db.commit()
        db.expire_all()

    purged_media = 0
    if removed_media_ids:
        purge_res = purge_pending_media_sync(db, build_media_store(settings), media_ids=removed_media_ids)
        purged_media = int(purge_res.get("purged") or 0)
        if int(purge_res.get("failed") or 0) > 0:
            logger.warning(
                "Pending reference file deletion failed during recognition removal person_id=%s failed=%s; flagged delete_state='failed' for retention retry",
                person_id,
                int(purge_res.get("failed") or 0),
            )
    from app.services.thumb_cache import get_thumb_cache  # noqa: PLC0415

    get_thumb_cache().evict_person(person_id)
    detail = get_person_detail(db, person_id, settings=settings, face_engine=face_engine)
    return PersonDeleteResponse(
        person_id=int(person_id),
        mode="recognition_only",
        person_deleted=False,
        erasure_ref=None,
        embeddings_deleted=removed_embs,
        media_purged=purged_media,
        detections_deleted=0,
        samples_deleted=0,
        enrollment_status=detail.enrollment_status,
        audit_action="person_removed_recognition",
    )


def get_cached_reference_image_sync(
    db: Session,
    *,
    person_id: int,
    actor: User,
    settings: Settings,
    audit_view: bool,
    embedding_id: int | None = None,
    max_px: int | None = None,
) -> tuple[bytes, str]:
    from app.services.thumb_cache import get_thumb_cache  # noqa: PLC0415

    person = _load_person_or_404(db, person_id)
    if embedding_id is not None:
        active_emb = next(
            (e for e in _get_active_embeddings(person) if int(e.id) == int(embedding_id)),
            None,
        )
    else:
        active_emb = _get_active_embedding(person)
    if active_emb is None or active_emb.source_media is None or not active_emb.source_media.is_active:
        raise AppError(404, "REFERENCE_IMAGE_NOT_FOUND", "No active reference image for this person.")

    p_id = int(person.id)
    emb_id = int(active_emb.id)
    media_id = int(active_emb.source_media_id)
    case_ref_val = person.case_ref
    storage_key = active_emb.source_media.storage_key
    size_key = int(max_px) if max_px is not None else 0
    store = build_media_store(settings)
    storage_ns = str(settings.STORAGE_ROOT)

    tcache = get_thumb_cache()
    tcache.configure_mb(getattr(settings, "THUMB_CACHE_MB", 64))
    cache_key = (storage_ns, "ref", p_id, emb_id, media_id, storage_key, size_key)
    cached = tcache.get(cache_key)
    if cached is not None and not store.exists("reference_face", storage_key):
        tcache.evict_person(p_id)
        cached = None
    if cached is None:
        base_key = (storage_ns, "ref", p_id, emb_id, media_id, storage_key, 0)
        base_cached = tcache.get(base_key) if size_key > 0 else None
        if base_cached is not None and not store.exists("reference_face", storage_key):
            tcache.evict_person(p_id)
            base_cached = None
        if base_cached is not None:
            plaintext_full = base_cached[0]
        else:
            try:
                enc_bytes = store.get_bytes("reference_face", storage_key)
            except (FileNotFoundError, InvalidStorageKeyError, MediaStorageError) as exc:
                raise AppError(404, "MEDIA_MISSING", "Encrypted reference image file is missing from storage.") from exc
            plaintext_full = decrypt_biometric_bytes(enc_bytes, settings)
            tcache.put(
                base_key,
                plaintext_full,
                person_id=p_id,
                max_mb=getattr(settings, "THUMB_CACHE_MB", 64),
            )
        if size_key > 0:
            payload_bytes = make_thumbnail_jpeg(plaintext_full, max_px=size_key)
            etag = tcache.put(
                cache_key,
                payload_bytes,
                person_id=p_id,
                max_mb=getattr(settings, "THUMB_CACHE_MB", 64),
            )
        else:
            payload_bytes = plaintext_full
            fresh = tcache.get(cache_key)
            if fresh is not None:
                etag = fresh[1]
            else:
                import hashlib  # noqa: PLC0415

                etag = f'"{hashlib.sha256(payload_bytes).hexdigest()[:16]}"'
    else:
        payload_bytes, etag = cached

    if audit_view:
        actor_id = int(actor.id)

        def _audit_ref_tx(session: Session) -> None:
            record_audit_log(
                session,
                user_id=actor_id,
                action="reference_image_viewed",
                entity_type="person",
                entity_id=p_id,
                details={"case_ref": case_ref_val, "embedding_id": emb_id},
            )

        write_with_retry(db, _audit_ref_tx, immediate=True)

    return payload_bytes, etag


def get_decrypted_reference_image_sync(
    db: Session,
    *,
    person_id: int,
    actor: User,
    settings: Settings,
    audit_view: bool,
    embedding_id: int | None = None,
) -> bytes:
    jpeg_bytes, _etag = get_cached_reference_image_sync(
        db,
        person_id=person_id,
        actor=actor,
        settings=settings,
        audit_view=audit_view,
        embedding_id=embedding_id,
        max_px=None,
    )
    return jpeg_bytes


def reextract_reference_embeddings_sync(
    db: Session,
    *,
    settings: Settings,
    face_engine: FaceEngineClient,
    actor: User | None = None,
    dry_run: bool = False,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Re-extract active reference embeddings from encrypted source photos with the current model."""
    from app.services.audit_service import record_audit_log  # noqa: PLC0415
    from app.services.thumb_cache import get_thumb_cache  # noqa: PLC0415

    active_embs = list(
        db.scalars(
            select(FaceEmbedding)
            .options(joinedload(FaceEmbedding.source_media), joinedload(FaceEmbedding.person))
            .where(FaceEmbedding.is_active.is_(True))
            .order_by(FaceEmbedding.person_id.asc(), FaceEmbedding.id.asc())
        ).all()
    )
    total = len(active_embs)
    if dry_run:
        eng_meta = face_engine.status()
        return {
            "dry_run": True,
            "total": total,
            "updated": 0,
            "skipped": 0,
            "failed": 0,
            "model_name": eng_meta.get("model_name"),
            "model_version": eng_meta.get("model_version"),
            "dimension": eng_meta.get("dimension"),
            "failures": [],
        }

    engine_meta = face_engine.warmup()
    thresholds = build_quality_thresholds(settings)
    store = build_media_store(settings)
    updated = 0
    skipped = 0
    failed = 0
    failures: list[dict[str, Any]] = []
    actor_id = int(actor.id) if actor is not None else None

    for idx, emb in enumerate(active_embs, start=1):
        emb_id = int(emb.id)
        person_id = int(emb.person_id)
        media = emb.source_media
        if (
            media is None
            or not media.is_active
            or getattr(media, "delete_state", "active") != "active"
        ):
            skipped += 1
            if progress_cb is not None:
                progress_cb(idx, total)
            continue

        try:
            enc_bytes = store.get_bytes("reference_face", media.storage_key)
            plaintext_jpeg = decrypt_biometric_bytes(enc_bytes, settings)
            with Image.open(io.BytesIO(plaintext_jpeg)) as img_obj:
                rgb_arr = np.asarray(img_obj.convert("RGB"), dtype=np.uint8)
            raw_result = face_engine.analyze_rgb(rgb_arr, thresholds)
            emb_bytes = raw_result.get("embedding_bytes")
            hard_failures = list(raw_result.get("hard_failures") or [])
            res_meta = raw_result.get("engine") or engine_meta
            dimension = int(res_meta.get("dimension") or engine_meta.get("dimension") or 512)
            if hard_failures or not emb_bytes:
                code = str(hard_failures[0]) if hard_failures else "EXTRACTION_NO_FACE"
                raise AppError(422, code, "No valid face embedding could be extracted from stored reference photo.")
            vec_arr = np.frombuffer(emb_bytes, dtype=np.float32)
            clean_vec = validate_normalized_vector(vec_arr, expected_dim=dimension, name="reextract_embedding")
            enc_vector = encrypt_embedding_vector(clean_vec.astype(np.float32).tobytes(), dimension, settings)
            primary_face = raw_result.get("primary_face") or {}
            checks = list(raw_result.get("checks") or [])
            warnings = list(raw_result.get("warnings") or [])

            def _apply_emb_tx(session: Session) -> None:
                target = session.get(FaceEmbedding, emb_id)
                if target is None or not target.is_active:
                    return
                target.vector_data = enc_vector
                target.dimension = dimension
                target.model_name = str(res_meta.get("model_name") or engine_meta.get("model_name") or "")
                target.model_version = str(res_meta.get("model_version") or engine_meta.get("model_version") or "")
                target.detector_name = str(res_meta.get("detector_name") or engine_meta.get("detector_name") or "")
                target.detector_version = str(
                    res_meta.get("detector_version") or engine_meta.get("detector_version") or ""
                )
                target.alignment_spec = str(res_meta.get("alignment_spec") or ALIGNMENT_SPEC)
                target.embedding_normalization = str(
                    res_meta.get("embedding_normalization") or EMBEDDING_NORMALIZATION
                )
                target.similarity_metric = str(res_meta.get("similarity_metric") or SIMILARITY_METRIC)
                if primary_face.get("det_score") is not None:
                    target.det_score = float(primary_face["det_score"])
                if primary_face.get("bbox_norm") is not None:
                    target.bbox_json = primary_face["bbox_norm"]
                target.quality_json = {
                    "checks": checks,
                    "warnings": warnings,
                    "face_px": primary_face.get("face_px"),
                    "quality_tier": primary_face.get("quality_tier"),
                    "recommended_role": primary_face.get("recommended_role"),
                    "pose": primary_face.get("pose"),
                    "sharpness_laplacian": primary_face.get("sharpness_laplacian"),
                    "brightness": primary_face.get("brightness"),
                }
                session.flush()

            write_with_retry(db, _apply_emb_tx, immediate=True)
            updated += 1
        except (AppError, FaceEngineError, FileNotFoundError, InvalidStorageKeyError, MediaStorageError, OSError, ValueError) as exc:
            failed += 1
            err_code = getattr(exc, "code", None) or type(exc).__name__
            failures.append({"embedding_id": emb_id, "person_id": person_id, "code": str(err_code)})
            logger.warning(
                "Reference photo re-extraction skipped embedding_id=%s person_id=%s code=%s",
                emb_id,
                person_id,
                err_code,
            )
        if progress_cb is not None:
            progress_cb(idx, total)

    def _audit_reextract_tx(session: Session) -> None:
        record_audit_log(
            session,
            user_id=actor_id,
            action="models_reextracted",
            entity_type="face_engine",
            entity_id=str(engine_meta.get("model_version") or ""),
            details={
                "total": total,
                "updated": updated,
                "skipped": skipped,
                "failed": failed,
                "model_name": engine_meta.get("model_name"),
                "model_version": engine_meta.get("model_version"),
                "dimension": engine_meta.get("dimension"),
            },
        )

    write_with_retry(db, _audit_reextract_tx, immediate=True)
    if updated > 0:
        get_thumb_cache().clear()

    return {
        "dry_run": False,
        "total": total,
        "updated": updated,
        "skipped": skipped,
        "failed": failed,
        "model_name": engine_meta.get("model_name"),
        "model_version": engine_meta.get("model_version"),
        "dimension": engine_meta.get("dimension"),
        "failures": failures[:20],
    }


def make_thumbnail_jpeg(jpeg_bytes: bytes, max_px: int = 128) -> bytes:
    """Generate an on-the-fly thumbnail <=128px from decrypted reference image bytes."""
    img = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
    img.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def check_biometric_storage_integrity(db: Session, settings: Settings) -> dict[str, Any]:
    """Read-only storage audit: detect missing encrypted files and orphaned files without deleting anything."""
    store = build_media_store(settings)
    rows = list(
        db.scalars(select(MediaObject).where(MediaObject.media_type == "reference_face")).all()
    )
    expected_keys = {row.storage_key: row.id for row in rows}

    disk_files = store.list_keys("reference_face")
    disk_set = set(disk_files)

    missing_files = [
        {"media_id": media_id, "storage_key": key}
        for key, media_id in sorted(expected_keys.items())
        if key not in disk_set
    ]
    orphan_files = sorted(name for name in disk_files if name not in expected_keys)
    return {
        "db_reference_media_count": len(rows),
        "disk_file_count": len(disk_files),
        "missing_files": missing_files,
        "orphan_files": orphan_files,
    }
