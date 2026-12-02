from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.database.base import utc_now
from app.errors import AppError
from app.models.audit import AuditLog
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import MediaObject, VideoSource
from app.models.detection import Detection, DetectionReview, Track, TrackEvent
from app.models.processing import ProcessingSession
from app.models.retention import ErasureRecord, RetentionRun
from app.models.user import User
from app.services.erasure_service import erase_person_sync, get_person_erasure_preview_sync
from app.services.retention_service import (
    evaluate_retention_dry_run_sync,
    execute_retention_sync,
    get_purge_backlog_summary_sync,
    get_retention_policy_sync,
    purge_pending_media_sync,
    update_retention_policy_sync,
)
from app.storage import build_media_store
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec


def test_retention_dry_run_confirmation_active_video_guard_and_purge_failure_retry(
    app_ctx,
    monkeypatch,
) -> None:
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    client: TestClient = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")
    store = build_media_store(settings)
    store.ensure_dirs()

    _, _, cam_idle = _setup_site_and_camera(client, admin_hdr, code="CAM-RET-IDLE", source_mode="RECORDED")
    _, _, cam_busy = _setup_site_and_camera(client, admin_hdr, code="CAM-RET-BUSY", source_mode="RECORDED")

    now = utc_now()
    old_40d = now - timedelta(days=40)
    old_20d = now - timedelta(days=20)
    old_10d = now - timedelta(days=10)
    old_400d = now - timedelta(days=400)
    recent_2d = now - timedelta(days=2)

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        # Default policy: autorun OFF
        pol = get_retention_policy_sync(db, settings)
        assert pol["autorun"] is False

        # Enrolled person MUST NOT be deleted by retention
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-RET-KEEP", display_name="Keep Enrolled")

        # Expired unverified crop (40d > 30d), expired rejected crop (10d > 7d), and fresh verified crop (2d < 180d)
        m_unv = store.put_bytes("detection_evidence", b"enc-unverified-bytes", ext="bin")
        m_rej = store.put_bytes("detection_evidence", b"enc-rejected-bytes", ext="bin")
        m_ver = store.put_bytes("detection_evidence", b"enc-verified-bytes", ext="bin")

        mo_unv = MediaObject(
            storage_key=m_unv.storage_key,
            media_type="detection_evidence",
            mime_type="image/jpeg",
            size_bytes=m_unv.size_bytes,
            checksum=m_unv.checksum,
            is_encrypted=True,
            is_active=True,
            created_at=old_40d,
        )
        mo_rej = MediaObject(
            storage_key=m_rej.storage_key,
            media_type="detection_evidence",
            mime_type="image/jpeg",
            size_bytes=m_rej.size_bytes,
            checksum=m_rej.checksum,
            is_encrypted=True,
            is_active=True,
            created_at=old_10d,
        )
        mo_ver = MediaObject(
            storage_key=m_ver.storage_key,
            media_type="detection_evidence",
            mime_type="image/jpeg",
            size_bytes=m_ver.size_bytes,
            checksum=m_ver.checksum,
            is_encrypted=True,
            is_active=True,
            created_at=recent_2d,
        )
        db.add_all([mo_unv, mo_rej, mo_ver])

        # Idle uploaded video (20d > 14d) vs busy camera uploaded video (20d > 14d, active ProcessingSession!)
        v_idle = store.put_bytes("video", b"old-idle-video", ext="mp4")
        v_busy = store.put_bytes("video", b"old-busy-video", ext="mp4")
        mo_vid_idle = MediaObject(
            storage_key=v_idle.storage_key,
            media_type="video",
            mime_type="video/mp4",
            size_bytes=v_idle.size_bytes,
            checksum=v_idle.checksum,
            original_filename="idle.mp4",
            is_active=True,
            created_at=old_20d,
        )
        mo_vid_busy = MediaObject(
            storage_key=v_busy.storage_key,
            media_type="video",
            mime_type="video/mp4",
            size_bytes=v_busy.size_bytes,
            checksum=v_busy.checksum,
            original_filename="busy.mp4",
            is_active=True,
            created_at=old_20d,
        )
        db.add_all([mo_vid_idle, mo_vid_busy])
        db.flush()

        vs_idle = db.scalar(select(VideoSource).where(VideoSource.camera_id == cam_idle["id"]))
        vs_idle.protocol = "UPLOAD"
        vs_idle.upload_media_id = mo_vid_idle.id
        vs_busy = db.scalar(select(VideoSource).where(VideoSource.camera_id == cam_busy["id"]))
        vs_busy.protocol = "UPLOAD"
        vs_busy.upload_media_id = mo_vid_busy.id
        db.add_all(
            [
                ProcessingSession(
                    id="s-ret-done",
                    camera_id=cam_idle["id"],
                    source_type="CCTV",
                    source_mode="RECORDED",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=960,
                    started_at=old_40d,
                    ended_at=old_40d,
                    started_by=admin_user.id,
                ),
                ProcessingSession(
                    id="s-ret-busy",
                    camera_id=cam_busy["id"],
                    source_type="CCTV",
                    source_mode="RECORDED",
                    status="running",
                    sample_fps=2.0,
                    max_frame_side=960,
                    started_at=now,
                    started_by=admin_user.id,
                ),
            ]
        )

        common_det = dict(
            person_id=p.id,
            case_ref_snapshot=p.case_ref,
            camera_id=cam_idle["id"],
            location_id=cam_idle["location"]["id"],
            camera_code_snapshot=cam_idle["camera_id"],
            camera_name_snapshot=cam_idle["name"],
            facility_snapshot=cam_idle["facility"]["name"],
            location_path_snapshot=cam_idle["location"]["path"],
            processing_session_id="s-ret-done",
            timestamp_source="recording_start",
            similarity_score=0.80,
            threshold_used=0.55,
            model_name="buffalo_l/w600k_r50",
            model_version="v1",
            detector_version="det",
            alignment_spec="arcface",
            face_px=112.0,
            det_score=0.91,
            bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
        )
        d_unv = Detection(
            **common_det,
            media_id=mo_unv.id,
            event_time=old_40d,
            ingested_at=old_40d,
            review_status="pending",
            created_at=old_40d,
            updated_at=old_40d,
        )
        d_rej = Detection(
            **common_det,
            media_id=mo_rej.id,
            event_time=old_10d,
            ingested_at=old_10d,
            review_status="rejected",
            created_at=old_10d,
            updated_at=old_10d,
        )
        d_ver = Detection(
            **common_det,
            media_id=mo_ver.id,
            event_time=recent_2d,
            ingested_at=recent_2d,
            review_status="verified",
            created_at=recent_2d,
            updated_at=recent_2d,
        )
        db.add_all([d_unv, d_rej, d_ver])

        # 1 old audit log (400d > 365d)
        db.add(AuditLog(user_id=admin_user.id, action="old_test_audit", entity_type="system", event_time=old_400d))
        db.commit()
        p_id = p.id
        d_unv_id, d_rej_id, d_ver_id = d_unv.id, d_rej.id, d_ver.id

        # 1) Dry-run never mutates or deletes anything
        dry = evaluate_retention_dry_run_sync(db, settings=settings, actor=admin_user, now=now)
        assert dry["candidates"]["evidence_unverified"] == 1
        assert dry["candidates"]["evidence_rejected"] == 1
        assert dry["candidates"]["evidence_verified"] == 0
        assert dry["candidates"]["uploaded_videos"] == 1  # busy camera video excluded!
        assert dry["candidates"]["audit_logs"] == 1
        assert store.exists("detection_evidence", m_unv.storage_key)

        # 2) Execute requires exact typed "RUN RETENTION"
        with pytest.raises(AppError) as bad_conf:
            execute_retention_sync(db, settings=settings, store=store, actor=admin_user, confirm_phrase="WRONG")
        assert bad_conf.value.status_code == 422

        # 3) Simulate physical deletion failure once -> row stays in 'failed' state & visible in health/backlog
        orig_delete = store.delete

        def _flaky_delete(kind: str, key: str) -> bool:
            if key == m_unv.storage_key:
                raise OSError("Simulated file lock")
            return orig_delete(kind, key)

        monkeypatch.setattr(store, "delete", _flaky_delete)
        exec_res = execute_retention_sync(
            db, settings=settings, store=store, actor=admin_user, confirm_phrase="RUN RETENTION", now=now
        )
        assert exec_res["purge_result"]["purged"] == 2  # m_rej + v_idle
        assert exec_res["purge_result"]["failed"] == 1  # m_unv failed

        backlog = get_purge_backlog_summary_sync(db)
        assert backlog["failed_purge_count"] == 1
        assert backlog["last_run"]["status"] == "failed"

        # 4) Clear simulated failure & run startup/worker purge retry -> cleans up remaining file & MediaObject row
        monkeypatch.setattr(store, "delete", orig_delete)
        retry_res = purge_pending_media_sync(db, store)
        assert retry_res["purged"] == 1
        assert retry_res["failed"] == 0
        assert get_purge_backlog_summary_sync(db)["failed_purge_count"] == 0

        # Verify detection rows preserved with evidence_state='purged' while enrolled person + verified crop intact
        assert db.get(Detection, d_unv_id).evidence_state == "purged"
        assert db.get(Detection, d_unv_id).media_id is None
        assert db.get(Detection, d_rej_id).evidence_state == "purged"
        assert db.get(Detection, d_ver_id).evidence_state == "active"
        assert db.get(Person, p_id) is not None
        assert not store.exists("detection_evidence", m_unv.storage_key)
        assert not store.exists("detection_evidence", m_rej.storage_key)
        assert not store.exists("video", v_idle.storage_key)
        assert store.exists("detection_evidence", m_ver.storage_key)
        assert store.exists("video", v_busy.storage_key)

        # Verify zero PII in retention_runs and retention AuditLogs
        runs_text = str(list(db.scalars(select(RetentionRun)).all()))
        assert "CASE-RET-KEEP" not in runs_text
        ret_audits = list(db.scalars(select(AuditLog).where(AuditLog.action.like("retention_%"))).all())
        assert all("CASE-RET-KEEP" not in str(a.details or "") for a in ret_audits)


def test_admin_person_erasure_removes_all_records_files_gallery_and_raw_sqlite_bytes(
    app_ctx,
) -> None:
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    db_file: Path = app_ctx["db_file"]
    client: TestClient = app_ctx["client"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    store = build_media_store(settings)
    store.ensure_dirs()

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-ERA")

    # Enroll target person with non-ASCII Telugu + Hindi markers & secret notes
    secret_case_ref = "CASE-ERASE-తెలుగు-99"
    secret_name = "అనన్య हिन्दि ErasureTarget"
    secret_notes = "UniqueConfidentialNoteMarkerXYZ987"
    keep_case_ref = "CASE-KEEP-200"

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        p_target = _seed_person_with_embedding(
            db, settings, case_ref=secret_case_ref, display_name=secret_name, vector=_unit_vec(1)
        )
        p_target.notes = secret_notes
        p_keep = _seed_person_with_embedding(
            db, settings, case_ref=keep_case_ref, display_name="Retained Profile", vector=_unit_vec(2)
        )
        db.flush()

        # Replace dummy reference_face MediaObject with real encrypted file in MediaStore cleanly
        emb_target = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p_target.id))
        dummy_mo = db.get(MediaObject, emb_target.source_media_id)
        ref_obj = store.put_bytes("reference_face", b"enc-ref-face-target", ext="bin")
        ref_mo = MediaObject(
            storage_key=ref_obj.storage_key,
            media_type="reference_face",
            mime_type="application/octet-stream",
            size_bytes=ref_obj.size_bytes,
            checksum="plain-sha",
            is_encrypted=True,
            is_active=True,
        )
        db.add(ref_mo)
        db.flush()
        emb_target.source_media_id = ref_mo.id
        db.flush()
        if dummy_mo is not None:
            db.delete(dummy_mo)
            db.flush()

        # Evidence crop + Track + TrackEvent + DetectionReview + historical AuditLogs referencing person
        ev_obj = store.put_bytes("detection_evidence", b"enc-det-evidence-target", ext="bin")
        ev_mo = MediaObject(
            storage_key=ev_obj.storage_key,
            media_type="detection_evidence",
            mime_type="image/jpeg",
            size_bytes=ev_obj.size_bytes,
            checksum=ev_obj.checksum,
            is_encrypted=True,
            is_active=True,
        )
        db.add(ev_mo)
        db.add(
            ProcessingSession(
                id="s-era-1",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="RECORDED",
                status="completed",
                sample_fps=2.0,
                max_frame_side=960,
                started_by=admin_user.id,
            )
        )
        db.flush()

        det = Detection(
            person_id=p_target.id,
            case_ref_snapshot=p_target.case_ref,
            camera_id=cam["id"],
            location_id=cam["location"]["id"],
            camera_code_snapshot=cam["camera_id"],
            camera_name_snapshot=cam["name"],
            facility_snapshot=cam["facility"]["name"],
            location_path_snapshot=cam["location"]["path"],
            processing_session_id="s-era-1",
            media_id=ev_mo.id,
            event_time=utc_now(),
            timestamp_source="recording_start",
            ingested_at=utc_now(),
            similarity_score=0.91,
            threshold_used=0.55,
            model_name="buffalo_l/w600k_r50",
            model_version="v1",
            detector_version="det",
            alignment_spec="arcface",
            face_px=120.0,
            det_score=0.92,
            bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
            review_status="verified",
        )
        db.add(det)
        db.flush()

        trk = Track(processing_session_id="s-era-1", camera_id=cam["id"], local_track_id=1)
        db.add(trk)
        db.flush()
        db.add(TrackEvent(track_id=trk.id, detection_id=det.id))
        db.add(
            DetectionReview(
                detection_id=det.id,
                reviewer_id=admin_user.id,
                decision="verified",
                reason="Confirmed target match",
                previous_status="pending",
            )
        )
        db.add(
            AuditLog(
                user_id=admin_user.id,
                action="person_created",
                entity_type="person",
                entity_id=str(p_target.id),
                details={"case_ref": p_target.case_ref, "display_name": p_target.display_name},
            )
        )
        db.commit()
        p_target_id = p_target.id
        p_keep_id = p_keep.id
        det_id = det.id
        trk_id = trk.id

        # Warm gallery cache so p_target is loaded in memory
        emb_row = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p_target_id))
        eng_meta = {
            "model_name": emb_row.model_name,
            "model_version": emb_row.model_version,
            "dimension": emb_row.dimension,
            "alignment_spec": emb_row.alignment_spec,
            "embedding_normalization": emb_row.embedding_normalization,
        }
        snap_before = rt.gallery_cache.get_snapshot(SessionLocal, engine_meta=eng_meta)
        assert p_target_id in snap_before.person_ids

        preview = get_person_erasure_preview_sync(db, p_target_id)
        assert preview["embeddings_count"] == 1
        assert preview["detections_count"] == 1
        assert preview["media_count"] == 2
        assert preview["reviews_count"] == 1

        # Reject mismatched confirmation or short reason or operator role
        op_user = db.scalar(select(User).where(User.username == "operator"))
        with pytest.raises(AppError) as exc_rbac:
            erase_person_sync(
                db,
                person_id=p_target_id,
                confirm_case_ref=secret_case_ref,
                reason_category="request",
                reason="Valid operator reason",
                actor=op_user,
                settings=settings,
                store=store,
                gallery_cache=rt.gallery_cache,
            )
        assert exc_rbac.value.status_code == 403

        with pytest.raises(AppError) as exc_short:
            erase_person_sync(
                db,
                person_id=p_target_id,
                confirm_case_ref=secret_case_ref,
                reason_category="request",
                reason="short",
                actor=admin_user,
                settings=settings,
                store=store,
            )
        assert exc_short.value.status_code == 422

        with pytest.raises(AppError) as exc_mismatch:
            erase_person_sync(
                db,
                person_id=p_target_id,
                confirm_case_ref="WRONG-REF",
                reason_category="request",
                reason="Valid erasure justification text",
                actor=admin_user,
                settings=settings,
                store=store,
            )
        assert exc_mismatch.value.status_code == 422

        # Execute verified erasure
        erase_res = erase_person_sync(
            db,
            person_id=p_target_id,
            confirm_case_ref=secret_case_ref,
            reason_category="court_order",
            reason="Verified court order erasure request.",
            actor=admin_user,
            settings=settings,
            store=store,
            gallery_cache=rt.gallery_cache,
        )
        assert erase_res["embeddings_deleted"] == 1
        assert erase_res["media_marked"] == 2
        assert erase_res["detections_deleted"] == 1
        assert erase_res["reviews_deleted"] == 1
        assert erase_res["tracks_deleted"] == 1
        assert erase_res["media_files_purged"] == 2
        assert erase_res["db_verified_clean"] is True
        assert erase_res["raw_bytes_verified_clean"] is True

        # Re-check gallery snapshot rebuilt without p_target, p_keep untouched
        snap_after = rt.gallery_cache.get_snapshot(SessionLocal, engine_meta=eng_meta)
        assert p_target_id not in snap_after.person_ids
        assert p_keep_id in snap_after.person_ids
        assert db.get(Person, p_keep_id) is not None
        assert db.get(Track, trk_id) is None
        assert db.get(Detection, det_id) is None
        assert not store.exists("reference_face", ref_obj.storage_key)
        assert not store.exists("detection_evidence", ev_obj.storage_key)

        # Tombstone & audit log contain ZERO personal data markers
        tomb = db.scalar(select(ErasureRecord).where(ErasureRecord.erasure_ref == erase_res["erasure_ref"]))
        assert tomb is not None
        aud = db.scalar(select(AuditLog).where(AuditLog.action == "person_erased", AuditLog.entity_id == tomb.erasure_ref))
        assert aud is not None
        for marker in (secret_case_ref, secret_name, secret_notes, ref_obj.storage_key, ev_obj.storage_key):
            assert marker not in str(aud.details or "")
            assert marker not in (tomb.reason or "")

    # Independent raw file & WAL byte scan in UTF-8
    wal_file = Path(f"{db_file}-wal")
    for p_scan in (db_file, wal_file):
        if not p_scan.is_file():
            continue
        blob = p_scan.read_bytes()
        for token in (secret_case_ref, secret_name, secret_notes, ref_obj.storage_key, ev_obj.storage_key):
            assert token.encode("utf-8") not in blob
