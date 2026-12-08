from __future__ import annotations

from datetime import timedelta
import hashlib
import logging
import math
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text as _sa_text, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import backend as db_backend
from app.database.base import ensure_utc, to_utc_iso, utc_now
from app.models.biometric import FaceEmbedding
from app.models.camera import Camera, MediaObject
from app.models.detection import Detection, SystemSetting
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.models.user import User
from app.services.audit_service import record_audit_log
from app.services.biometric_crypto import decrypt_biometric_bytes
from app.storage import InvalidStorageKeyError, MediaStore, VALID_MEDIA_KINDS, build_media_store, normalize_media_kind

logger = logging.getLogger(__name__)

INTEGRITY_SETTINGS_KEY = "last_integrity_run"


def _inspect_detection_samples_integrity(
    db: Session,
    *,
    store: MediaStore,
) -> dict[str, Any]:
    """Read-only consistency checks for detection_samples (counts + sample IDs only, zero PII)."""
    max_examples = 20
    allowed_kinds = {"candidate", "uncertain", "no_match", "low_quality"}

    det_map: dict[int, tuple[int | None, int | None]] = {}
    for row in db.execute(_sa_text("SELECT id, person_id, camera_id FROM detections")).all():
        det_map[int(row[0])] = (
            int(row[1]) if row[1] is not None else None,
            int(row[2]) if row[2] is not None else None,
        )

    sess_map: dict[str, int | None] = {}
    for row in db.execute(_sa_text("SELECT id, upload_media_id FROM processing_sessions")).all():
        sess_map[str(row[0])] = int(row[1]) if row[1] is not None else None

    media_map: dict[int, tuple[str, str, bool, str]] = {}
    for row in db.execute(
        _sa_text("SELECT id, media_type, delete_state, is_active, storage_key FROM media_objects")
    ).all():
        media_map[int(row[0])] = (
            str(row[1] or ""),
            str(row[2] or ""),
            bool(row[3]),
            str(row[4] or ""),
        )

    fault_ids: dict[str, list[int]] = {
        "missing_detection": [],
        "detection_mismatch": [],
        "missing_processing_session": [],
        "invalid_kind": [],
        "invalid_bbox": [],
        "negative_video_time": [],
        "missing_or_purged_source_video": [],
    }
    fault_counts: dict[str, int] = {k: 0 for k in fault_ids}
    total_samples = 0
    faulty_sample_ids: set[int] = set()

    def _flag(key: str, s_id: int) -> None:
        fault_counts[key] += 1
        faulty_sample_ids.add(s_id)
        if len(fault_ids[key]) < max_examples:
            fault_ids[key].append(s_id)

    sample_rows = db.execute(
        _sa_text(
            "SELECT id, processing_session_id, camera_id, person_id, detection_id, "
            "video_time_ms, kind, bbox_x1, bbox_y1, bbox_x2, bbox_y2 "
            "FROM detection_samples ORDER BY id ASC"
        )
    ).all()

    video_stat_cache: dict[str, bool] = {}

    for row in sample_rows:
        total_samples += 1
        s_id = int(row[0])
        sess_id = str(row[1]) if row[1] is not None else None
        s_cam_id = int(row[2]) if row[2] is not None else None
        s_person_id = int(row[3]) if row[3] is not None else None
        s_det_id = int(row[4]) if row[4] is not None else None
        s_time_raw = row[5]
        s_kind = str(row[6]) if row[6] is not None else ""
        x1_raw, y1_raw, x2_raw, y2_raw = row[7], row[8], row[9], row[10]

        # 4) Invalid kind
        if s_kind not in allowed_kinds:
            _flag("invalid_kind", s_id)

        # 1) Missing detection
        if s_det_id is not None:
            if s_det_id not in det_map:
                _flag("missing_detection", s_id)
            else:
                # 2) person_id or camera_id mismatch with linked detection
                d_person_id, d_cam_id = det_map[s_det_id]
                if s_person_id != d_person_id or s_cam_id != d_cam_id:
                    _flag("detection_mismatch", s_id)
        elif s_kind in ("candidate", "uncertain"):
            _flag("missing_detection", s_id)

        # 3) Missing processing_session & 7) missing/purged source video
        if sess_id is None or sess_id not in sess_map:
            _flag("missing_processing_session", s_id)
        else:
            up_media_id = sess_map[sess_id]
            if up_media_id is not None:
                mo_info = media_map.get(up_media_id)
                if mo_info is None:
                    _flag("missing_or_purged_source_video", s_id)
                else:
                    m_type, m_del_state, m_is_active, m_key = mo_info
                    file_exists = video_stat_cache.get(m_key)
                    if file_exists is None:
                        try:
                            file_exists = store.stat_bytes("video", m_key) is not None
                        except Exception:
                            file_exists = False
                        video_stat_cache[m_key] = file_exists
                    if m_type != "video" or m_del_state != "active" or not m_is_active or not file_exists:
                        _flag("missing_or_purged_source_video", s_id)

        # 5) Invalid normalized bbox (outside 0..1 or width/height <= 0 or non-finite)
        try:
            coords = [float(x1_raw), float(y1_raw), float(x2_raw), float(y2_raw)]
            if (
                any((not math.isfinite(c) or c < 0.0 or c > 1.0) for c in coords)
                or (coords[2] - coords[0]) <= 0.0
                or (coords[3] - coords[1]) <= 0.0
            ):
                _flag("invalid_bbox", s_id)
        except (TypeError, ValueError):
            _flag("invalid_bbox", s_id)

        # 6) Negative (or non-finite) video_time_ms
        try:
            t_ms = float(s_time_raw)
            if not math.isfinite(t_ms) or t_ms < 0.0:
                _flag("negative_video_time", s_id)
        except (TypeError, ValueError):
            _flag("negative_video_time", s_id)

    checks_out = {
        k: {"count": fault_counts[k], "example_ids": fault_ids[k]}
        for k in fault_ids
    }
    return {
        "total_samples": total_samples,
        "total_faults": sum(fault_counts.values()),
        "faulty_samples_count": len(faulty_sample_ids),
        "checks": checks_out,
    }


def check_integrity_sync(
    db: Session,
    *,
    settings: Settings,
    store: MediaStore | None = None,
    deep: bool = False,
    mark_missing: bool = False,
    record_result: bool = True,
    actor: User | None = None,
) -> dict[str, Any]:
    """Comprehensive read-only (unless mark_missing=True) database and media integrity verifier."""
    media_store = store or build_media_store(settings)
    started_at = utc_now()

    bind = db.get_bind()
    url_str = str(bind.url) if bind is not None else settings.DATABASE_URL
    sqlite_checks = db_backend.check_database_integrity(url_str)

    all_media = list(db.scalars(select(MediaObject).order_by(MediaObject.id.asc())).all())
    active_by_kind_keys: dict[str, set[str]] = {k: set() for k in VALID_MEDIA_KINDS}
    all_known_keys_by_kind: dict[str, set[str]] = {k: set() for k in VALID_MEDIA_KINDS}

    missing_files: list[dict[str, Any]] = []
    size_mismatches: list[dict[str, Any]] = []
    checksum_mismatches: list[dict[str, Any]] = []
    decrypt_failures: list[dict[str, Any]] = []
    pending_or_failed: list[dict[str, Any]] = []

    for mo in all_media:
        try:
            kind = normalize_media_kind(mo.media_type)
        except ValueError:
            kind = "detection_evidence"
        all_known_keys_by_kind[kind].add(mo.storage_key)

        if mo.delete_state in {"pending", "failed"}:
            pending_or_failed.append(
                {
                    "media_id": mo.id,
                    "kind": kind,
                    "delete_state": mo.delete_state,
                    "deleted_at": to_utc_iso(mo.deleted_at),
                }
            )
            continue

        if mo.delete_state != "active" or not mo.is_active:
            continue

        active_by_kind_keys[kind].add(mo.storage_key)
        try:
            stat_len = media_store.stat_bytes(kind, mo.storage_key)
        except InvalidStorageKeyError:
            stat_len = None

        if stat_len is None:
            missing_files.append({"media_id": mo.id, "media_type": kind, "storage_key": mo.storage_key})
            continue

        if int(stat_len) != int(mo.size_bytes):
            size_mismatches.append(
                {
                    "media_id": mo.id,
                    "media_type": kind,
                    "expected_bytes": int(mo.size_bytes),
                    "actual_bytes": int(stat_len),
                }
            )

        if deep:
            if mo.is_encrypted and kind in {"reference_face", "detection_evidence"}:
                try:
                    raw = media_store.get_bytes(kind, mo.storage_key)
                    cipher_sha = hashlib.sha256(raw).hexdigest()
                    plaintext = decrypt_biometric_bytes(raw, settings)
                    plain_sha = hashlib.sha256(plaintext).hexdigest()
                    if mo.checksum not in {cipher_sha, plain_sha}:
                        checksum_mismatches.append(
                            {"media_id": mo.id, "media_type": kind, "storage_key": mo.storage_key}
                        )
                except Exception as exc:
                    decrypt_failures.append(
                        {"media_id": mo.id, "media_type": kind, "error": str(exc)}
                    )
            elif kind == "video":
                try:
                    actual_sha = media_store.sha256("video", mo.storage_key)
                    if mo.checksum and actual_sha != mo.checksum:
                        checksum_mismatches.append(
                            {"media_id": mo.id, "media_type": kind, "storage_key": mo.storage_key}
                        )
                except Exception as exc:
                    checksum_mismatches.append(
                        {"media_id": mo.id, "media_type": kind, "error": str(exc)}
                    )

    orphan_files: list[dict[str, str]] = []
    temp_files: list[dict[str, str]] = []
    for kind in VALID_MEDIA_KINDS:
        for fname in media_store.list_keys(kind):
            if fname not in all_known_keys_by_kind[kind]:
                orphan_files.append({"media_type": kind, "filename": fname})
        for tmp_name in media_store.list_temp_files(kind):
            temp_files.append({"media_type": kind, "filename": tmp_name})

    # Stale active sessions check (> 12h old still marked active)
    stale_cutoff = started_at - timedelta(hours=12)
    stale_sessions = list(
        db.scalars(
            select(ProcessingSession.id).where(
                ProcessingSession.status.in_(("starting", "running", "reconnecting", "waiting_for_source", "stopping")),
                ProcessingSession.started_at <= stale_cutoff,
            )
        ).all()
    )

    # Dedup duplicates check (two non-rejected detections for same cam+person within DEDUP_WINDOW_SECONDS)
    dedup_window = float(settings.DEDUP_WINDOW_SECONDS)
    duplicate_pairs: list[tuple[int, int]] = []
    if dedup_window > 0.0:
        recent_dets = list(
            db.execute(
                select(Detection.id, Detection.camera_id, Detection.person_id, Detection.event_time)
                .where(
                    Detection.person_id.is_not(None),
                    Detection.event_time.is_not(None),
                    Detection.review_status != "rejected",
                )
                .order_by(Detection.camera_id.asc(), Detection.person_id.asc(), Detection.event_time.asc(), Detection.id.asc())
            ).all()
        )
        prev_row = None
        for cur in recent_dets:
            if prev_row is not None and cur[1] == prev_row[1] and cur[2] == prev_row[2]:
                t_prev = ensure_utc(prev_row[3])
                t_cur = ensure_utc(cur[3])
                if t_prev is not None and t_cur is not None and abs((t_cur - t_prev).total_seconds()) <= dedup_window:
                    duplicate_pairs.append((int(prev_row[0]), int(cur[0])))
            prev_row = cur

    # Active embeddings pointing to missing/purged media
    broken_embeddings = int(
        db.scalar(
            select(func.count(FaceEmbedding.id))
            .join(MediaObject, FaceEmbedding.source_media_id == MediaObject.id)
            .where(FaceEmbedding.is_active.is_(True), MediaObject.delete_state != "active")
        )
        or 0
    )

    # Read-only defensive enum domain check (guards DBs restored/copied with CHECKs bypassed)
    from sqlalchemy import text as _sa_text

    enum_domains: list[tuple[str, str, tuple[str, ...]]] = [
        ("users", "role", ("admin", "operator")),
        ("cameras", "status", ("configured", "online", "offline", "error", "disabled", "connecting", "reconnecting")),
        ("persons", "status", ("active", "inactive", "archived", "resolved")),
        ("detections", "review_status", ("pending", "verified", "rejected")),
        ("detection_samples", "kind", ("candidate", "uncertain", "no_match", "low_quality")),
        (
            "processing_sessions",
            "status",
            ("starting", "running", "reconnecting", "waiting_for_source", "stopping", "completed", "completed_with_errors", "failed", "stopped"),
        ),
        ("alerts", "alert_type", ("potential_match", "camera_offline")),
        ("alerts", "priority", ("normal", "elevated")),
        ("alerts", "status", ("open", "acknowledged", "resolved")),
    ]
    enum_violations: list[dict[str, Any]] = []
    for tbl, col, allowed in enum_domains:
        quoted = ", ".join(f"'{v}'" for v in allowed)
        bad_cnt = int(
            db.execute(_sa_text(f"SELECT COUNT(*) FROM {tbl} WHERE {col} IS NULL OR {col} NOT IN ({quoted})")).scalar() or 0
        )
        if bad_cnt > 0:
            enum_violations.append({"table": tbl, "column": col, "count": bad_cnt})

    # Phase 9 checks:
    # (a) Alerts referencing missing detections (when detection_id IS NOT NULL) or missing cameras
    alerts_broken_refs = int(
        db.execute(
            _sa_text(
                "SELECT COUNT(*) FROM alerts a "
                "WHERE NOT EXISTS (SELECT 1 FROM cameras c WHERE c.id = a.camera_id) "
                "OR (a.detection_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM detections d WHERE d.id = a.detection_id))"
            )
        ).scalar()
        or 0
    )

    # (b) Detections older than 24h without a covering potential_match alert (direct or cooldown grouped)
    cutoff_24h = started_at - timedelta(hours=24)
    all_pm_alerts = list(db.scalars(select(Alert).where(Alert.alert_type == "potential_match")).all())
    covered_det_ids: set[int] = set()
    for al in all_pm_alerts:
        if al.detection_id is not None:
            covered_det_ids.add(int(al.detection_id))
        if isinstance(al.payload_json, dict):
            for gid in al.payload_json.get("grouped_detection_ids") or []:
                try:
                    covered_det_ids.add(int(gid))
                except (TypeError, ValueError):
                    pass

    old_det_ids = [
        int(did)
        for did in db.scalars(select(Detection.id).where(Detection.created_at <= cutoff_24h)).all()
    ]
    potential_match_missing_alerts = sum(1 for did in old_det_ids if did not in covered_det_ids)

    marked_missing_count = 0
    if mark_missing and missing_files:
        missing_media_ids = [int(item["media_id"]) for item in missing_files]

        def _apply_mark_missing(session: Session) -> tuple[int, list[int]]:
            now = utc_now()
            affected_det_ids = [
                int(did)
                for did in session.scalars(
                    select(Detection.id).where(Detection.media_id.in_(missing_media_ids), Detection.evidence_state == "active")
                ).all()
            ]
            det_res = session.execute(
                update(Detection)
                .where(Detection.media_id.in_(missing_media_ids), Detection.evidence_state == "active")
                .values(evidence_state="missing", updated_at=now)
            )
            session.execute(
                update(MediaObject)
                .where(MediaObject.id.in_(missing_media_ids))
                .values(is_active=False)
            )
            if actor is not None:
                record_audit_log(
                    session,
                    user_id=actor.id,
                    action="integrity_mark_missing",
                    entity_type="system",
                    entity_id=None,
                    details={"marked_detections": int(det_res.rowcount or 0), "media_count": len(missing_media_ids)},
                )
            session.flush()
            return int(det_res.rowcount or 0), affected_det_ids

        marked_missing_count, marked_det_ids = db_backend.write_with_retry(db, _apply_mark_missing, immediate=True)
        if marked_det_ids:
            from app.services.thumb_cache import get_thumb_cache  # noqa: PLC0415

            tcache = get_thumb_cache()
            for did in marked_det_ids:
                tcache.evict_detection(did)

    from app.database.schema_expectations import (
        EXPECTED_INDEXES_BY_TABLE,
        EXPECTED_UNIQUE_SIGNATURES_BY_TABLE,
    )

    missing_required_indexes = db_backend.check_required_indexes(
        db,
        EXPECTED_INDEXES_BY_TABLE,
        EXPECTED_UNIQUE_SIGNATURES_BY_TABLE,
    )
    sample_integrity = _inspect_detection_samples_integrity(db, store=store)

    healthy = bool(
        sqlite_checks["integrity_ok"]
        and sqlite_checks["foreign_key_ok"]
        and len(missing_required_indexes) == 0
        and len(missing_files) == 0
        and len(size_mismatches) == 0
        and len(checksum_mismatches) == 0
        and len(decrypt_failures) == 0
        and broken_embeddings == 0
        and len(enum_violations) == 0
        and alerts_broken_refs == 0
        and potential_match_missing_alerts == 0
        and sample_integrity["total_faults"] == 0
    )

    report: dict[str, Any] = {
        "checked_at": to_utc_iso(started_at),
        "deep": bool(deep),
        "mark_missing": bool(mark_missing),
        "healthy": healthy,
        "required_indexes_present": len(missing_required_indexes) == 0,
        "missing_required_indexes_count": len(missing_required_indexes),
        "missing_required_indexes": missing_required_indexes[:50],
        "sqlite": sqlite_checks,
        "missing_files_count": len(missing_files),
        "missing_files": missing_files[:50],
        "orphan_files_count": len(orphan_files),
        "orphan_files": orphan_files[:50],
        "temp_files_count": len(temp_files),
        "temp_files": temp_files[:50],
        "size_mismatches_count": len(size_mismatches),
        "size_mismatches": size_mismatches[:50],
        "checksum_mismatches_count": len(checksum_mismatches),
        "checksum_mismatches": checksum_mismatches[:50],
        "decrypt_failures_count": len(decrypt_failures),
        "decrypt_failures": decrypt_failures[:50],
        "pending_purge_count": len(pending_or_failed),
        "stale_active_sessions_count": len(stale_sessions),
        "dedup_anomaly_pairs_count": len(duplicate_pairs),
        "broken_embeddings_count": broken_embeddings,
        "enum_violations_count": sum(v["count"] for v in enum_violations),
        "enum_violations": enum_violations,
        "alerts_broken_refs_count": alerts_broken_refs,
        "potential_match_missing_alerts_count": potential_match_missing_alerts,
        "marked_missing_detections": marked_missing_count,
        "detection_samples_checked": sample_integrity["total_samples"],
        "detection_samples_faults_count": sample_integrity["total_faults"],
        "detection_samples_faulty_rows_count": sample_integrity["faulty_samples_count"],
        "detection_samples_checks": sample_integrity["checks"],
    }

    # Record summary in system_settings (non-PII)
    summary_to_store = {
        "checked_at": report["checked_at"],
        "deep": bool(deep),
        "healthy": healthy,
        "missing_files_count": len(missing_files),
        "orphan_files_count": len(orphan_files),
        "size_mismatches_count": len(size_mismatches),
        "checksum_mismatches_count": len(checksum_mismatches),
        "decrypt_failures_count": len(decrypt_failures),
        "sqlite_integrity_ok": sqlite_checks["integrity_ok"],
        "sqlite_foreign_key_ok": sqlite_checks["foreign_key_ok"],
        "required_indexes_present": len(missing_required_indexes) == 0,
        "detection_samples_checked": sample_integrity["total_samples"],
        "detection_samples_faults_count": sample_integrity["total_faults"],
    }

    def _save_last_run(session: Session) -> None:
        now = utc_now()
        row = session.get(SystemSetting, INTEGRITY_SETTINGS_KEY)
        if row is None:
            session.add(
                SystemSetting(
                    key=INTEGRITY_SETTINGS_KEY,
                    value_json=summary_to_store,
                    updated_by=actor.id if actor else None,
                    updated_at=now,
                )
            )
        else:
            row.value_json = summary_to_store
            row.updated_by = actor.id if actor else None
            row.updated_at = now
        record_audit_log(
            session,
            user_id=actor.id if actor is not None else None,
            action="integrity_checked",
            entity_type="system",
            entity_id=None,
            details={"healthy": healthy, "deep": bool(deep)},
        )
        session.flush()

    if record_result:
        db_backend.write_with_retry(db, _save_last_run, immediate=True)
    return report
