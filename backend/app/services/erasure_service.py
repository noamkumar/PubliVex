from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import backend as db_backend
from app.database.base import to_utc_iso, utc_now
from app.errors import AppError
from app.models.audit import AuditLog
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import MediaObject
from app.models.detection import Detection, DetectionReview, Track, TrackEvent
from app.models.retention import Alert, ErasureRecord
from app.models.user import User
from app.services.audit_service import record_audit_log
from app.services.retention_service import purge_pending_media_sync
from app.storage import MediaStore

logger = logging.getLogger(__name__)

VALID_REASON_CATEGORIES = (
    "request",
    "error_entry",
    "court_order",
    "test_data",
    "retention_policy",
    "other",
)


def get_person_erasure_preview_sync(db: Session, person_id: int) -> dict[str, Any]:
    person = db.get(Person, person_id)
    if person is None:
        raise AppError(404, "PERSON_NOT_FOUND", "Person profile not found.")

    emb_ids = list(db.scalars(select(FaceEmbedding.id).where(FaceEmbedding.person_id == person_id)).all())
    ref_media_ids = list(
        db.scalars(select(FaceEmbedding.source_media_id).where(FaceEmbedding.person_id == person_id)).all()
    )
    det_rows = list(
        db.execute(select(Detection.id, Detection.media_id).where(Detection.person_id == person_id)).all()
    )
    det_ids = [int(r[0]) for r in det_rows]
    det_media_ids = [int(r[1]) for r in det_rows if r[1] is not None]
    unique_media_ids = set(int(x) for x in ref_media_ids if x is not None) | set(det_media_ids)

    reviews_cnt = (
        int(db.scalar(select(func.count(DetectionReview.id)).where(DetectionReview.detection_id.in_(det_ids))) or 0)
        if det_ids
        else 0
    )
    links_cnt = (
        int(db.scalar(select(func.count(TrackEvent.id)).where(TrackEvent.detection_id.in_(det_ids))) or 0)
        if det_ids
        else 0
    )
    alerts_where = or_(Alert.person_id == person_id, Alert.detection_id.in_(det_ids)) if det_ids else (Alert.person_id == person_id)
    alerts_cnt = int(db.scalar(select(func.count(Alert.id)).where(alerts_where)) or 0)

    return {
        "person_id": person.id,
        "case_ref": person.case_ref,
        "display_name": person.display_name,
        "status": person.status,
        "embeddings_count": len(emb_ids),
        "media_count": len(unique_media_ids),
        "detections_count": len(det_ids),
        "reviews_count": reviews_cnt,
        "track_links_count": links_cnt,
        "alerts_count": alerts_cnt,
    }


def _json_contains_exact_marker(obj: Any, markers: set[str]) -> bool:
    if isinstance(obj, str):
        return obj in markers or any(m in obj for m in markers if len(m) >= 5)
    if isinstance(obj, dict):
        return any(_json_contains_exact_marker(v, markers) for v in obj.values())
    if isinstance(obj, list):
        return any(_json_contains_exact_marker(v, markers) for v in obj)
    return False


def _audit_row_references_person(
    row: AuditLog,
    *,
    person_id: int,
    case_ref: str,
    det_str_ids: set[str],
    markers: set[str],
) -> bool:
    if row.entity_type in {"person", "face_enrollment"} and row.entity_id in {str(person_id), case_ref}:
        return True
    if row.entity_type == "detection" and row.entity_id in det_str_ids:
        return True
    if isinstance(row.details, dict):
        if row.details.get("person_id") == person_id or row.details.get("case_ref") == case_ref:
            return True
        if _json_contains_exact_marker(row.details, markers):
            return True
    return False


def _scan_db_and_raw_bytes_for_markers(
    db: Session,
    *,
    person_id: int,
    markers: list[str],
    media_keys: list[str],
    settings: Settings,
) -> tuple[bool, bool]:
    # 1) Logical DB column checks
    if db.get(Person, person_id) is not None:
        return False, False
    if (db.scalar(select(func.count(FaceEmbedding.id)).where(FaceEmbedding.person_id == person_id)) or 0) > 0:
        return False, False
    if (db.scalar(select(func.count(Detection.id)).where(Detection.person_id == person_id)) or 0) > 0:
        return False, False
    if (db.scalar(select(func.count(Alert.id)).where(Alert.person_id == person_id)) or 0) > 0:
        return False, False
    if media_keys:
        if (db.scalar(select(func.count(MediaObject.id)).where(MediaObject.storage_key.in_(media_keys))) or 0) > 0:
            return False, False

    clean_markers = [m for m in markers if m and len(m) >= 3]
    audit_rows = list(db.scalars(select(AuditLog)).all())
    for a_row in audit_rows:
        haystack = f"{a_row.entity_id or ''} {a_row.details or ''}"
        for m in clean_markers:
            if m in haystack:
                return False, False

    # 2) Delegate storage-engine checkpoint & raw byte residue verification to database backend
    byte_needles = [m.encode("utf-8") for m in clean_markers] + [k.encode("utf-8") for k in media_keys if k]
    raw_clean = db_backend.verify_erasure_raw_bytes(
        db,
        settings=settings,
        needles=byte_needles,
    )
    return True, raw_clean


def erase_person_sync(
    db: Session,
    *,
    person_id: int,
    confirm_case_ref: str,
    reason_category: str,
    reason: str,
    actor: User,
    settings: Settings,
    store: MediaStore,
    gallery_cache: Any = None,
) -> dict[str, Any]:
    if actor.role != "admin":
        raise AppError(403, "FORBIDDEN", "Only administrators can erase person records.")
    if reason_category not in VALID_REASON_CATEGORIES:
        raise AppError(
            422,
            "INVALID_REASON_CATEGORY",
            f"Reason category must be one of: {', '.join(VALID_REASON_CATEGORIES)}.",
            {"reason_category": "Select a valid erasure reason category."},
        )
    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 10:
        raise AppError(
            422,
            "REASON_TOO_SHORT",
            "Provide an erasure justification of at least 10 characters.",
            {"reason": "Must be at least 10 characters."},
        )

    erasure_ref = str(uuid.uuid4())
    captured_markers: list[str] = []
    captured_media_ids: list[int] = []
    captured_media_keys: list[str] = []
    erasure_counts: dict[str, int] = {}

    def _do_erase_tx(session: Session) -> int:
        # Enforce zeroing deleted pages directly on the connection before DELETEs
        db_backend.enforce_secure_delete(session)

        person = session.get(Person, person_id)
        if person is None:
            raise AppError(404, "PERSON_NOT_FOUND", "Person profile not found.")
        if (confirm_case_ref or "").strip() != person.case_ref:
            raise AppError(
                422,
                "CONFIRMATION_MISMATCH",
                "Confirmation text does not match the profile case_ref.",
                {"confirm_case_ref": f'Must match exact case_ref "{person.case_ref}".'},
            )

        case_ref_val = str(person.case_ref)
        captured_markers.extend(
            [
                case_ref_val,
                str(person.display_name),
            ]
        )
        if person.notes and len(person.notes.strip()) >= 6:
            captured_markers.append(person.notes.strip())

        # Collect linked IDs before deletion
        emb_rows = list(
            session.execute(
                select(FaceEmbedding.id, FaceEmbedding.source_media_id).where(FaceEmbedding.person_id == person_id)
            ).all()
        )
        emb_ids = [int(r[0]) for r in emb_rows]
        ref_media_ids = [int(r[1]) for r in emb_rows if r[1] is not None]

        det_rows = list(
            session.execute(select(Detection.id, Detection.media_id).where(Detection.person_id == person_id)).all()
        )
        det_ids = [int(r[0]) for r in det_rows]
        det_media_ids = [int(r[1]) for r in det_rows if r[1] is not None]

        all_media_ids = sorted(set(ref_media_ids) | set(det_media_ids))
        captured_media_ids.extend(all_media_ids)
        if all_media_ids:
            keys = list(session.scalars(select(MediaObject.storage_key).where(MediaObject.id.in_(all_media_ids))).all())
            captured_media_keys.extend(str(k) for k in keys if k)

        affected_track_ids: list[int] = []
        reviews_deleted = 0
        alerts_deleted = 0
        if det_ids:
            affected_track_ids = list(
                session.scalars(
                    select(TrackEvent.track_id).where(TrackEvent.detection_id.in_(det_ids)).distinct()
                ).all()
            )
            al_res = session.execute(delete(Alert).where(or_(Alert.person_id == person_id, Alert.detection_id.in_(det_ids))))
            alerts_deleted = int(al_res.rowcount or 0)
            rev_res = session.execute(delete(DetectionReview).where(DetectionReview.detection_id.in_(det_ids)))
            reviews_deleted = int(rev_res.rowcount or 0)
            session.execute(delete(TrackEvent).where(TrackEvent.detection_id.in_(det_ids)))
        else:
            al_res = session.execute(delete(Alert).where(Alert.person_id == person_id))
            alerts_deleted = int(al_res.rowcount or 0)

        det_del_res = session.execute(delete(Detection).where(Detection.person_id == person_id))
        detections_deleted = int(det_del_res.rowcount or 0)

        emb_del_res = session.execute(delete(FaceEmbedding).where(FaceEmbedding.person_id == person_id))
        embeddings_deleted = int(emb_del_res.rowcount or 0)

        # Clean up orphan Track rows left with zero TrackEvents
        tracks_deleted = 0
        if affected_track_ids:
            remaining_track_ids = set(
                session.scalars(
                    select(TrackEvent.track_id).where(TrackEvent.track_id.in_(affected_track_ids)).distinct()
                ).all()
            )
            orphan_track_ids = [tid for tid in affected_track_ids if tid not in remaining_track_ids]
            if orphan_track_ids:
                tr_res = session.execute(delete(Track).where(Track.id.in_(orphan_track_ids)))
                tracks_deleted = int(tr_res.rowcount or 0)

        now = utc_now()
        if all_media_ids:
            session.execute(
                update(MediaObject)
                .where(MediaObject.id.in_(all_media_ids))
                .values(
                    delete_state="pending",
                    is_active=False,
                    deleted_at=now,
                    purge_reason="admin_person_erasure",
                )
            )

        # Scrub prior AuditLogs referencing this erased person
        det_str_set = {str(d) for d in det_ids}
        marker_set = {m for m in captured_markers if m}
        audit_candidates = list(session.scalars(select(AuditLog)).all())
        for a in audit_candidates:
            if _audit_row_references_person(
                a,
                person_id=person_id,
                case_ref=case_ref_val,
                det_str_ids=det_str_set,
                markers=marker_set,
            ):
                session.delete(a)

        session.execute(delete(Person).where(Person.id == person_id))

        erasure_counts["embeddings_deleted"] = embeddings_deleted
        erasure_counts["media_marked"] = len(all_media_ids)
        erasure_counts["detections_deleted"] = detections_deleted
        erasure_counts["reviews_deleted"] = reviews_deleted
        erasure_counts["tracks_deleted"] = tracks_deleted
        erasure_counts["alerts_deleted"] = alerts_deleted

        rec = ErasureRecord(
            erasure_ref=erasure_ref,
            erased_person_id=person_id,
            erased_by=actor.id,
            reason_category=reason_category,
            reason="redacted",
            embeddings_deleted=embeddings_deleted,
            media_marked=len(all_media_ids),
            detections_deleted=detections_deleted,
            reviews_deleted=reviews_deleted,
            tracks_deleted=tracks_deleted,
            alerts_deleted=alerts_deleted,
            db_verified_clean=False,
            raw_bytes_verified_clean=False,
            created_at=now,
        )
        session.add(rec)
        session.flush()

        # Non-PII tombstone audit log (zero personal data!)
        record_audit_log(
            session,
            user_id=actor.id,
            action="person_erased",
            entity_type="erasure",
            entity_id=erasure_ref,
            details={
                "reason_category": reason_category,
                **erasure_counts,
            },
        )
        session.flush()
        return rec.id

    rec_id = db_backend.write_with_retry(db, _do_erase_tx, immediate=True)

    # Immediately evict erased person's template from in-memory gallery cache
    if gallery_cache is not None:
        gallery_cache.invalidate()

    # Physical file delete outside database lock + MediaObject row delete
    purge_res = purge_pending_media_sync(db, store, media_ids=captured_media_ids)

    # Verify zero occurrences of erased markers across DB columns and persisted database files
    db_clean, raw_clean = _scan_db_and_raw_bytes_for_markers(
        db,
        person_id=person_id,
        markers=captured_markers,
        media_keys=captured_media_keys,
        settings=settings,
    )

    def _update_verification(session: Session) -> dict[str, Any]:
        rec = session.get(ErasureRecord, rec_id)
        if rec is not None:
            rec.db_verified_clean = db_clean
            rec.raw_bytes_verified_clean = raw_clean
        session.flush()
        return {
            "erasure_ref": erasure_ref,
            "erased_person_id": person_id,
            "reason_category": reason_category,
            **erasure_counts,
            "media_files_purged": int(purge_res["purged"]),
            "media_files_failed": int(purge_res["failed"]),
            "db_verified_clean": db_clean,
            "raw_bytes_verified_clean": raw_clean,
            "created_at": to_utc_iso(rec.created_at) if rec else to_utc_iso(utc_now()),
        }

    return db_backend.write_with_retry(db, _update_verification, immediate=True)
