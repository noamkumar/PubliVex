from __future__ import annotations

import bisect
from datetime import datetime, timedelta, timezone
import re
from typing import Any

from sqlalchemy import asc, case, desc, func, or_, select, update
from sqlalchemy.orm import Session, joinedload, selectinload

from app.auth.access import HUMAN_VERIFICATION_NOTICE
from app.config import Settings
from app.database.backend import (
    begin_write as immediate_transaction,
    casefold_search as unicode_casefold_contains,
    write_with_retry,
)
from app.database.base import to_utc_iso, utc_now
from app.errors import AppError
from app.models.biometric import FaceEmbedding, Person
from app.models.detection import Detection, DetectionReview, TrackEvent
from app.models.user import User
from app.schemas.detection import (
    DetectionDetailOut,
    DetectionListItemOut,
    DetectionListResponse,
    DetectionReviewOut,
    DetectionReviewRequest,
    ReviewStatsBandOut,
    ReviewStatsResponse,
    ScoreContextOut,
    StoredRecordOut,
)
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.audit_service import record_audit_log
from app.services.biometric_crypto import decrypt_biometric_bytes
from app.storage import InvalidStorageKeyError, MediaStorageError, build_media_store

_DET_REF_RE = re.compile(r"^DET-(\d+)$", re.IGNORECASE)


def format_detection_ref(detection_id: int) -> str:
    return f"DET-{int(detection_id):06d}"


def _parse_iso_utc(raw: str | None, *, field_name: str) -> datetime | None:
    if raw is None or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            f"Invalid ISO datetime for {field_name}.",
            {field_name: "Provide an ISO-8601 datetime."},
        ) from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def compute_score_context(similarity_score: float, calibration: dict[str, Any] | None) -> ScoreContextOut:
    if not calibration:
        return ScoreContextOut(calibrated=False, note="not calibrated")
    impostors: list[float] = list(calibration.get("impostor_scores") or [])
    genuines: list[float] = list(calibration.get("genuine_scores") or [])
    n_imp = len(impostors)
    n_gen = len(genuines)
    imp_ge = n_imp - bisect.bisect_left(impostors, float(similarity_score)) if n_imp else 0
    gen_lt = bisect.bisect_left(genuines, float(similarity_score)) if n_gen else 0
    return ScoreContextOut(
        calibrated=True,
        impostor_comparisons=n_imp,
        impostor_at_or_above=imp_ge,
        genuine_comparisons=n_gen,
        genuine_below=gen_lt,
        note="provisional; small sample; not a probability",
    )


def _has_active_person_reference(person: Person | None) -> bool:
    if person is None:
        return False
    for emb in person.embeddings or []:
        if emb.is_active and emb.source_media is not None and emb.source_media.is_active:
            return True
    return False


def _serialize_detection_base(row: Detection) -> dict[str, Any]:
    links = list(row.track_links or [])
    primary_track = links[0].track if links and links[0].track is not None else None
    track_summary = (
        {
            "local_track_id": int(primary_track.local_track_id),
            "processing_session_id": primary_track.processing_session_id,
            "camera_id": primary_track.camera_id,
            "frame_count": int(primary_track.frame_count),
            "started_at": to_utc_iso(primary_track.started_at),
            "ended_at": to_utc_iso(primary_track.ended_at),
            "first_pts_ms": primary_track.first_pts_ms,
            "last_pts_ms": primary_track.last_pts_ms,
            "scope_note": "Within-camera session track only; never a person identity.",
        }
        if primary_track is not None
        else None
    )
    return {
        "id": row.id,
        "detection_ref": format_detection_ref(row.id),
        "evidence_state": str(getattr(row, "evidence_state", "active") or "active"),
        "person_id": row.person_id,
        "case_ref_snapshot": row.case_ref_snapshot,
        "person_display_name": row.person.display_name if row.person else None,
        "camera_id": row.camera_id,
        "location_id": row.location_id,
        "camera_code_snapshot": row.camera_code_snapshot,
        "camera_name_snapshot": row.camera_name_snapshot,
        "facility_snapshot": row.facility_snapshot,
        "location_path_snapshot": row.location_path_snapshot,
        "processing_session_id": row.processing_session_id,
        "event_time": to_utc_iso(row.event_time),
        "first_seen_at": to_utc_iso(row.first_seen_at),
        "last_seen_at": to_utc_iso(row.last_seen_at),
        "video_pts_ms_first": row.video_pts_ms_first,
        "video_pts_ms_last": row.video_pts_ms_last,
        "timestamp_source": row.timestamp_source,
        "ingested_at": to_utc_iso(row.ingested_at) or "",
        "similarity_score": round(float(row.similarity_score), 6),
        "threshold_used": round(float(row.threshold_used), 6),
        "second_best_score": round(float(row.second_best_score), 6) if row.second_best_score is not None else None,
        "ambiguous": bool(row.ambiguous),
        "uncertain": bool(row.uncertain),
        "model_name": row.model_name,
        "model_version": row.model_version,
        "detector_version": row.detector_version,
        "alignment_spec": row.alignment_spec,
        "face_px": round(float(row.face_px), 2),
        "det_score": round(float(row.det_score), 4),
        "bbox_json": dict(row.bbox_json or {}),
        "sighting_count": int(row.sighting_count),
        "evidence_replacements": int(row.evidence_replacements),
        "track_conflict": bool(getattr(row, "track_conflict", False)),
        "local_track_id": int(primary_track.local_track_id) if primary_track is not None else None,
        "local_track_session_id": primary_track.processing_session_id if primary_track is not None else None,
        "track_summary": track_summary,
        "review_status": row.review_status,
        "reviewed_by": row.reviewed_by,
        "reviewed_by_username": row.reviewer.username if row.reviewer else None,
        "reviewed_at": to_utc_iso(row.reviewed_at),
        "review_reason": row.review_reason,
        "has_evidence": bool(
            row.media_id
            and row.media
            and row.media.is_active
            and getattr(row.media, "delete_state", "active") == "active"
            and getattr(row, "evidence_state", "active") == "active"
        ),
        "has_reference_image": _has_active_person_reference(row.person),
        "created_at": to_utc_iso(row.created_at) or "",
        "updated_at": to_utc_iso(row.updated_at) or "",
    }


def list_detections_sync(
    db: Session,
    *,
    q: str | None = None,
    person: str | None = None,
    camera_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    min_score: float | None = None,
    max_score: float | None = None,
    review_status: str | None = None,
    session_id: str | None = None,
    ambiguous: bool | None = None,
    uncertain: bool | None = None,
    sort: str = "newest",
    page: int = 1,
    page_size: int = 20,
    scope: Any = None,
) -> DetectionListResponse:
    filters: list[Any] = []
    if scope is not None and not scope.is_all:
        filters.append(scope.predicate(Detection.camera_id))

    if q and q.strip():
        raw_q = q.strip()
        det_match = _DET_REF_RE.fullmatch(raw_q)
        if det_match:
            filters.append(Detection.id == int(det_match.group(1)))
        elif raw_q.isdigit():
            filters.append(
                or_(
                    Detection.id == int(raw_q),
                    unicode_casefold_contains(Detection.case_ref_snapshot, raw_q),
                    unicode_casefold_contains(Detection.camera_code_snapshot, raw_q),
                    unicode_casefold_contains(Detection.camera_name_snapshot, raw_q),
                    unicode_casefold_contains(Detection.location_path_snapshot, raw_q),
                )
            )
        else:
            filters.append(
                or_(
                    unicode_casefold_contains(Detection.case_ref_snapshot, raw_q),
                    unicode_casefold_contains(Detection.camera_code_snapshot, raw_q),
                    unicode_casefold_contains(Detection.camera_name_snapshot, raw_q),
                    unicode_casefold_contains(Detection.location_path_snapshot, raw_q),
                )
            )

    if person and person.strip() and person.strip() != "all":
        needle = person.strip()
        if needle.isdigit():
            filters.append(
                or_(
                    Detection.person_id == int(needle),
                    func.lower(Detection.case_ref_snapshot) == needle.lower(),
                )
            )
        else:
            filters.append(unicode_casefold_contains(Detection.case_ref_snapshot, needle))

    if camera_id is not None:
        filters.append(Detection.camera_id == camera_id)
    dt_from = _parse_iso_utc(date_from, field_name="date_from")
    if dt_from is not None:
        filters.append(Detection.event_time >= dt_from)
    dt_to = _parse_iso_utc(date_to, field_name="date_to")
    if dt_to is not None:
        filters.append(Detection.event_time <= dt_to)
    if min_score is not None:
        filters.append(Detection.similarity_score >= min_score)
    if max_score is not None:
        filters.append(Detection.similarity_score <= max_score)
    if review_status and review_status != "all":
        filters.append(Detection.review_status == review_status)
    if session_id and session_id.strip():
        filters.append(Detection.processing_session_id == session_id.strip())
    if ambiguous is not None:
        filters.append(Detection.ambiguous.is_(ambiguous))
    if uncertain is not None:
        filters.append(Detection.uncertain.is_(uncertain))

    count_stmt = select(func.count(Detection.id)).where(*filters)
    total = int(db.scalar(count_stmt) or 0)

    capped_size = min(max(int(page_size), 1), 50)
    safe_page = max(int(page), 1)
    start = (safe_page - 1) * capped_size

    stmt = (
        select(Detection)
        .where(*filters)
        .options(
            selectinload(Detection.person).selectinload(Person.embeddings).selectinload(FaceEmbedding.source_media),
            joinedload(Detection.media),
            joinedload(Detection.reviewer),
            selectinload(Detection.track_links).joinedload(TrackEvent.track),
        )
    )

    if sort == "score_desc":
        stmt = stmt.order_by(desc(Detection.similarity_score), desc(Detection.id))
    elif sort == "uncertain_first":
        stmt = stmt.order_by(
            desc(case((Detection.uncertain.is_(True), 1), else_=0)),
            desc(case((Detection.ambiguous.is_(True), 1), else_=0)),
            desc(func.coalesce(Detection.event_time, Detection.ingested_at)),
            desc(Detection.id),
        )
    else:  # newest
        stmt = stmt.order_by(
            desc(func.coalesce(Detection.event_time, Detection.ingested_at)),
            desc(Detection.id),
        )

    rows = list(db.scalars(stmt.offset(start).limit(capped_size)).all())
    items = [DetectionListItemOut(**_serialize_detection_base(r)) for r in rows]
    return DetectionListResponse(items=items, total=total, page=safe_page, page_size=capped_size)


def _load_detection_full_or_404(db: Session, detection_id: int, *, scope: Any = None) -> Detection:
    row = db.scalar(
        select(Detection)
        .options(
            joinedload(Detection.person).joinedload(Person.embeddings).joinedload(FaceEmbedding.source_media),
            joinedload(Detection.media),
            joinedload(Detection.reviewer),
            joinedload(Detection.reviews).joinedload(DetectionReview.reviewer),
            joinedload(Detection.track_links).joinedload(TrackEvent.track),
        )
        .where(Detection.id == detection_id)
    )
    if row is None or (scope is not None and not scope.allows(row.camera_id)):
        raise AppError(404, "DETECTION_NOT_FOUND", "Detection event not found.")
    return row


def get_detection_detail_sync(
    db: Session,
    detection_id: int,
    *,
    storage_backend: str = "local",
    scope: Any = None,
) -> DetectionDetailOut:
    row = _load_detection_full_or_404(db, detection_id, scope=scope)
    calibration = MatchingSettingsManager.get_calibration(db)
    base = _serialize_detection_base(row)
    reviews = [
        DetectionReviewOut(
            id=rev.id,
            reviewer_id=rev.reviewer_id,
            reviewer_username=rev.reviewer.username if rev.reviewer else "",
            decision=rev.decision,
            reason=rev.reason,
            previous_status=rev.previous_status,
            created_at=to_utc_iso(rev.created_at) or "",
        )
        for rev in (row.reviews or [])
    ]
    stored_record = StoredRecordOut(
        detection_ref=base["detection_ref"],
        person_ref=row.case_ref_snapshot,
        timestamp_utc=base["event_time"] or base["ingested_at"],
        timestamp_source=row.timestamp_source,
        similarity_score=base["similarity_score"],
        threshold_used=base["threshold_used"],
        review_status=row.review_status,
        evidence_state=base["evidence_state"],
        storage_backend=storage_backend,
        review_history_count=len(reviews),
    )
    return DetectionDetailOut(
        **base,
        reviews=reviews,
        score_context=compute_score_context(row.similarity_score, calibration),
        stored_record=stored_record,
    )


def get_decrypted_detection_evidence_sync(
    db: Session,
    *,
    detection_id: int,
    actor: User,
    settings: Settings,
    scope: Any = None,
) -> bytes:
    row = _load_detection_full_or_404(db, detection_id, scope=scope)
    if row.media is None or not row.media.is_active:
        raise AppError(404, "MEDIA_MISSING", "Encrypted detection evidence is not available.")
    store = build_media_store(settings)
    try:
        enc_bytes = store.get_bytes("detection_evidence", row.media.storage_key)
    except (FileNotFoundError, InvalidStorageKeyError, MediaStorageError) as exc:
        raise AppError(404, "MEDIA_MISSING", "Encrypted evidence file is missing from storage.") from exc

    det_id = int(row.id)
    media_id = int(row.media.id)
    camera_id = int(row.camera_id)
    actor_id = int(actor.id)
    plaintext = decrypt_biometric_bytes(enc_bytes, settings)
    if db.in_transaction():
        db.commit()

    def _audit_ev_tx(session: Session) -> None:
        record_audit_log(
            session,
            user_id=actor_id,
            action="detection_evidence_viewed",
            entity_type="detection",
            entity_id=det_id,
            details={"media_id": media_id, "camera_id": camera_id},
        )

    write_with_retry(db, _audit_ev_tx, immediate=True)
    return plaintext


def review_detection_sync(
    db: Session,
    *,
    detection_id: int,
    payload: DetectionReviewRequest,
    actor: User,
    scope: Any = None,
) -> DetectionDetailOut:
    with immediate_transaction(db, auto_commit=False):
        row_state = db.execute(
            select(Detection.id, Detection.review_status, Detection.person_id, Detection.camera_id).where(
                Detection.id == detection_id
            )
        ).first()
        if row_state is None or (scope is not None and not scope.allows(row_state.camera_id)):
            raise AppError(404, "DETECTION_NOT_FOUND", "Detection event not found.")
        current_status = row_state.review_status
        expected_status = (
            payload.expected_review_status if payload.expected_review_status is not None else current_status
        )
        if current_status != expected_status:
            raise AppError(
                409,
                "REVIEW_CONFLICT",
                f"Detection review status changed to '{current_status}'; reload before submitting.",
            )

        now = utc_now()
        cas_res = db.execute(
            update(Detection)
            .where(Detection.id == detection_id, Detection.review_status == expected_status)
            .values(
                review_status=payload.decision,
                reviewed_by=actor.id,
                reviewed_at=now,
                review_reason=payload.reason,
                updated_at=now,
            )
        )
        if cas_res.rowcount != 1:
            latest_status = db.scalar(select(Detection.review_status).where(Detection.id == detection_id))
            raise AppError(
                409,
                "REVIEW_CONFLICT",
                f"Detection review status changed to '{latest_status}'; reload before submitting.",
            )

        rev = DetectionReview(
            detection_id=detection_id,
            reviewer_id=actor.id,
            decision=payload.decision,
            reason=payload.reason,
            previous_status=current_status,
            created_at=now,
        )
        db.add(rev)

        from app.services.alert_service import apply_detection_review_to_alert_sync

        apply_detection_review_to_alert_sync(
            db,
            detection_id=detection_id,
            decision=payload.decision,
            actor=actor,
            now=now,
        )

        record_audit_log(
            db,
            user_id=actor.id,
            action="detection_review",
            entity_type="detection",
            entity_id=detection_id,
            details={
                "detection_id": detection_id,
                "person_id": row_state.person_id,
                "camera_id": row_state.camera_id,
                "decision": payload.decision,
                "previous_status": current_status,
            },
        )
        db.commit()
        db.expire_all()

    return get_detection_detail_sync(db, detection_id, scope=scope)


def get_review_stats_sync(db: Session, *, since: str | None = None, scope: Any = None) -> ReviewStatsResponse:
    since_dt = _parse_iso_utc(since, field_name="since")
    stmt = select(Detection.similarity_score, Detection.review_status)
    if scope is not None and not scope.is_all:
        stmt = scope.filter(stmt, Detection.camera_id)
    if since_dt is not None:
        stmt = stmt.where(Detection.created_at >= since_dt)

    rows = db.execute(stmt).all()
    bands: list[dict[str, Any]] = []
    # Bands 0.05 wide from 0.20 to 1.00 (16 bands)
    for i in range(16):
        lo = round(0.20 + i * 0.05, 2)
        hi = round(min(1.00, lo + 0.05), 2)
        bands.append(
            {
                "band_start": lo,
                "band_end": hi,
                "label": f"{lo:.2f}–{hi:.2f}",
                "pending": 0,
                "verified": 0,
                "rejected": 0,
            }
        )

    total_reviewed = 0
    for score_val, status_val in rows:
        sc = float(score_val)
        if status_val in {"verified", "rejected"}:
            total_reviewed += 1
        if sc < 0.20:
            idx = 0
        elif sc >= 1.00:
            idx = len(bands) - 1
        else:
            idx = min(len(bands) - 1, max(0, int((sc - 0.20) / 0.05 + 1e-9)))
        if status_val in {"pending", "verified", "rejected"}:
            bands[idx][status_val] += 1

    return ReviewStatsResponse(
        bands=[ReviewStatsBandOut(**b) for b in bands],
        total_reviewed=total_reviewed,
        since=to_utc_iso(since_dt),
    )


def get_dashboard_detection_counts_sync(db: Session, *, scope: Any = None) -> dict[str, int]:
    from app.services import analytics_service

    return analytics_service.get_dashboard_detection_counts_sync(db, scope=scope)
