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
            bbox_json={
                "x1": 0.123456789012,
                "y1": 0.2,
                "x2": 0.4,
                "y2": 0.6,
                "bbox_marker": "0.123456789012",
            },
            review_status="verified",
        )
        db.add(det)
        db.flush()

        import struct
        from app.models.detection import DetectionSample

        bbox_marker_str = "0.123456789012"
        bbox_marker_val = 0.123456789012
        det_keep = Detection(
            person_id=p_keep.id,
            case_ref_snapshot=p_keep.case_ref,
            camera_id=cam["id"],
            location_id=cam["location"]["id"],
            camera_code_snapshot=cam["camera_id"],
            camera_name_snapshot=cam["name"],
            facility_snapshot=cam["facility"]["name"],
            location_path_snapshot=cam["location"]["path"],
            processing_session_id="s-era-1",
            event_time=utc_now(),
            timestamp_source="recording_start",
            ingested_at=utc_now(),
            similarity_score=0.91,
            threshold_used=0.55,
            model_name="buffalo_l/w600k_r50",
            model_version="v1",
            detector_version="det",
            alignment_spec="arcface",
            face_px=110.0,
            det_score=0.90,
            bbox_json={"x1": 0.5, "y1": 0.5, "x2": 0.7, "y2": 0.8},
            review_status="verified",
        )
        db.add(det_keep)
        db.flush()

        smp_target_1 = DetectionSample(
            processing_session_id="s-era-1",
            camera_id=cam["id"],
            person_id=p_target.id,
            detection_id=det.id,
            video_time_ms=100.0,
            frame_index=1,
            kind="candidate",
            score=0.92,
            ambiguous=False,
            uncertain=False,
            bbox_x1=bbox_marker_val,
            bbox_y1=0.2,
            bbox_x2=0.4,
            bbox_y2=0.6,
        )
        smp_target_2 = DetectionSample(
            processing_session_id="s-era-1",
            camera_id=cam["id"],
            person_id=None,
            detection_id=det.id,
            video_time_ms=200.0,
            frame_index=2,
            kind="candidate",
            score=0.91,
            ambiguous=False,
            uncertain=False,
            bbox_x1=bbox_marker_val,
            bbox_y1=0.25,
            bbox_x2=0.45,
            bbox_y2=0.65,
        )
        smp_keep = DetectionSample(
            processing_session_id="s-era-1",
            camera_id=cam["id"],
            person_id=p_keep.id,
            detection_id=det_keep.id,
            video_time_ms=350.0,
            frame_index=3,
            kind="candidate",
            score=0.91,
            ambiguous=False,
            uncertain=False,
            bbox_x1=0.5,
            bbox_y1=0.5,
            bbox_x2=0.7,
            bbox_y2=0.8,
        )
        db.add_all([smp_target_1, smp_target_2, smp_keep])
        db.flush()
        smp_keep_id = smp_keep.id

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
        assert preview["samples_count"] == 2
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

        # Execute verified erasure with ASCII + Telugu markers inside typed reason (never stored in SQLite/WAL)
        reason_ascii_marker = "ASCII-REASON-MARKER-99"
        reason_telugu_marker = "తెలుగు-కారణం-గుర్తు-99"
        erase_res = erase_person_sync(
            db,
            person_id=p_target_id,
            confirm_case_ref=secret_case_ref,
            reason_category="court_order",
            reason=f"Court order {reason_ascii_marker} {reason_telugu_marker} request.",
            actor=admin_user,
            settings=settings,
            store=store,
            gallery_cache=rt.gallery_cache,
        )
        assert erase_res["embeddings_deleted"] == 1
        assert erase_res["media_marked"] == 2
        assert erase_res["detections_deleted"] == 1
        assert erase_res["samples_deleted"] == 2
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
        assert db.scalar(select(func.count(DetectionSample.id)).where(DetectionSample.person_id == p_target_id)) == 0
        assert db.scalar(select(func.count(DetectionSample.id)).where(DetectionSample.detection_id == det_id)) == 0
        assert db.get(DetectionSample, smp_keep_id) is not None
        assert not store.exists("reference_face", ref_obj.storage_key)
        assert not store.exists("detection_evidence", ev_obj.storage_key)

        # Tombstone stores 'redacted' only; tombstone & audit log contain ZERO personal data or reason markers
        tomb = db.scalar(select(ErasureRecord).where(ErasureRecord.erasure_ref == erase_res["erasure_ref"]))
        assert tomb is not None
        assert tomb.samples_deleted == 2
        assert tomb.reason == "redacted"
        aud = db.scalar(select(AuditLog).where(AuditLog.action == "person_erased", AuditLog.entity_id == tomb.erasure_ref))
        assert aud is not None
        assert aud.details["samples_deleted"] == 2
        for marker in (
            secret_case_ref,
            secret_name,
            secret_notes,
            ref_obj.storage_key,
            ev_obj.storage_key,
            reason_ascii_marker,
            reason_telugu_marker,
            bbox_marker_str,
        ):
            assert marker not in str(aud.details or "")
            assert marker not in (tomb.reason or "")

    # Independent raw file & WAL byte scan in UTF-8 + IEEE-754 float64 for seeded markers
    all_scan_needles: dict[str, bytes] = {
        tok: tok.encode("utf-8")
        for tok in (
            secret_case_ref,
            secret_name,
            secret_notes,
            ref_obj.storage_key,
            ev_obj.storage_key,
            reason_ascii_marker,
            reason_telugu_marker,
            bbox_marker_str,
        )
    }
    all_scan_needles["bbox_marker_f64_be"] = struct.pack(">d", bbox_marker_val)
    wal_file = Path(f"{db_file}-wal")
    scan_summary = {}
    for p_scan in (db_file, wal_file):
        if not p_scan.is_file():
            scan_summary[p_scan.name] = {"exists": False, "bytes": 0, "hits": {}}
            continue
        blob = p_scan.read_bytes()
        hits = {tok: blob.count(needle) for tok, needle in all_scan_needles.items()}
        scan_summary[p_scan.name] = {"exists": True, "bytes": len(blob), "hits": hits}
        for tok, cnt in hits.items():
            assert cnt == 0, f"Found {cnt} raw bytes match for {tok!r} in {p_scan.name}"
    print("ERASURE_RAW_BYTES_SCAN=" + str(scan_summary))


def test_phase8_transaction_fault_injection_and_erase_race(app_ctx, tmp_path: Path, monkeypatch) -> None:
    """Verify failed commits clean new files, pre-commit errors preserve existing files, and crash recovery works."""
    import asyncio
    import io
    from PIL import Image
    from app.services.analysis.event_writer import CandidateWriteTask, EventWriter
    from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera

    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    client: TestClient = app_ctx["client"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-FLT")
    store = build_media_store(settings)
    store.ensure_dirs()

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(buf, format="JPEG", quality=85)
    jpg = buf.getvalue()

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-FLT-1", display_name="Fault User")
        db.add(
            ProcessingSession(
                id="s-flt-1",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="LIVE",
                status="running",
                sample_fps=2.0,
                max_frame_side=960,
                started_by=admin_user.id,
            )
        )
        db.commit()
        p_id = p.id

    # 1) Pre-commit hook crash removes staged evidence file and leaves zero DB rows
    files_before = set(store.list_keys("detection_evidence"))

    def _boom(_db, _det, _file_path) -> None:
        raise RuntimeError("Injected commit fault")

    async def _run_boom() -> None:
        w = EventWriter(settings=settings, session_factory=SessionLocal, before_commit_hook=_boom)
        w.start()
        try:
            await w.enqueue(
                CandidateWriteTask(
                    session_id="s-flt-1",
                    camera_id=cam["id"],
                    person_id=p_id,
                    case_ref="CASE-FLT-1",
                    event_time=utc_now(),
                    first_seen_at=utc_now(),
                    last_seen_at=utc_now(),
                    video_pts_ms=100.0,
                    timestamp_source="server_receive",
                    ingested_at=utc_now(),
                    similarity_score=0.90,
                    threshold_used=0.55,
                    second_best_score=0.20,
                    ambiguous=False,
                    uncertain=False,
                    ambiguity_margin=0.05,
                    uncertain_margin=0.05,
                    dedup_window_seconds=30.0,
                    model_name="buffalo_l/w600k_r50",
                    model_version="v1",
                    detector_version="det",
                    alignment_spec="arcface",
                    face_px=120.0,
                    det_score=0.92,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                    evidence_jpeg=jpg,
                    seen_mono=1.0,
                )
            )
            await w.drain(timeout=5.0)
        finally:
            await w.stop()

    asyncio.run(_run_boom())
    assert set(store.list_keys("detection_evidence")) == files_before
    with SessionLocal() as db:
        assert db.scalar(select(func.count(Detection.id)).where(Detection.person_id == p_id)) == 0

    # 2) Simulated crash between DB commit (erase marking pending) and physical file purge -> next purge cleans up
    ref_obj = store.put_bytes("reference_face", b"enc-crash-recovery-ref", ext="bin")
    with SessionLocal() as db:
        emb = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p_id))
        mo = MediaObject(
            storage_key=ref_obj.storage_key,
            media_type="reference_face",
            mime_type="application/octet-stream",
            size_bytes=ref_obj.size_bytes,
            checksum="plain-sha-flt",
            is_encrypted=True,
            is_active=True,
        )
        db.add(mo)
        db.flush()
        old_mo = db.get(MediaObject, emb.source_media_id)
        emb.source_media_id = mo.id
        db.flush()
        if old_mo:
            db.delete(old_mo)
        db.commit()

        # Simulate purge crash during erasure by temporarily raising OSError on store.delete
        orig_del = store.delete

        def _crash_delete(_kind: str, _key: str) -> bool:
            raise OSError("Simulated crash after commit")

        monkeypatch.setattr(store, "delete", _crash_delete)
        erase_res = erase_person_sync(
            db,
            person_id=p_id,
            confirm_case_ref="CASE-FLT-1",
            reason_category="test_data",
            reason="Test crash recovery during erasure.",
            actor=db.scalar(select(User).where(User.username == "admin")),
            settings=settings,
            store=store,
            gallery_cache=rt.gallery_cache,
        )
        assert store.exists("reference_face", ref_obj.storage_key)

        monkeypatch.setattr(store, "delete", orig_del)
        rec = purge_pending_media_sync(db, store)
        assert rec["purged"] >= 1
        assert not store.exists("reference_face", ref_obj.storage_key)

    # 3) Running EventWriter session writes zero events for erased person
    async def _run_after_erase() -> None:
        w2 = EventWriter(settings=settings, session_factory=SessionLocal)
        w2.start()
        try:
            await w2.enqueue(
                CandidateWriteTask(
                    session_id="s-flt-1",
                    camera_id=cam["id"],
                    person_id=p_id,
                    case_ref="CASE-FLT-1",
                    event_time=utc_now(),
                    first_seen_at=utc_now(),
                    last_seen_at=utc_now(),
                    video_pts_ms=200.0,
                    timestamp_source="server_receive",
                    ingested_at=utc_now(),
                    similarity_score=0.95,
                    threshold_used=0.55,
                    second_best_score=0.20,
                    ambiguous=False,
                    uncertain=False,
                    ambiguity_margin=0.05,
                    uncertain_margin=0.05,
                    dedup_window_seconds=30.0,
                    model_name="buffalo_l/w600k_r50",
                    model_version="v1",
                    detector_version="det",
                    alignment_spec="arcface",
                    face_px=120.0,
                    det_score=0.92,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                    evidence_jpeg=jpg,
                    seen_mono=2.0,
                )
            )
            await w2.drain(timeout=5.0)
        finally:
            await w2.stop()

    asyncio.run(_run_after_erase())
    assert set(store.list_keys("detection_evidence")) == files_before
    with SessionLocal() as db:
        assert db.scalar(select(func.count(Detection.id)).where(Detection.case_ref_snapshot == "CASE-FLT-1")) == 0



def test_retention_detection_samples_lifecycle_and_rbac(app_ctx, tmp_path: Path, monkeypatch) -> None:
    """Enforce detection_samples retention lifecycle: (a) with detection, (b) with video, (c) orphaned, evidence-only keep, crash & RBAC."""
    import sqlite3
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import text as _sa_text
    from app.models.biometric import Person
    from app.models.camera import MediaObject
    from app.models.detection import Detection, DetectionSample
    from app.models.processing import ProcessingSession
    from app.services.retention_service import (
        evaluate_retention_dry_run_sync,
        execute_retention_sync,
        purge_pending_media_sync,
    )
    from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera

    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    # RBAC: operator cannot configure, dry-run, or execute retention
    assert client.put("/api/admin/retention", headers=op_hdr, json={"detections_days": 20}).status_code == 403
    assert client.post("/api/admin/retention/dry-run", headers=op_hdr).status_code == 403
    assert (
        client.post("/api/admin/retention/execute", headers=op_hdr, json={"confirm_phrase": "RUN RETENTION"}).status_code
        == 403
    )

    # Admin configures retention policy including detections_days=20
    put_res = client.put(
        "/api/admin/retention",
        headers=admin_hdr,
        json={
            "evidence_unverified_days": 5,
            "evidence_verified_days": 180,
            "evidence_rejected_days": 7,
            "uploaded_video_days": 10,
            "detections_days": 20,
        },
    )
    assert put_res.status_code == 200, put_res.text
    assert put_res.json()["policy"]["detections_days"] == 20

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-RETDS", source_mode="RECORDED")
    store = build_media_store(settings)
    store.ensure_dirs()

    t0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    vid_stay_obj = store.put_bytes("video", b"\x00\x00\x00\x18ftypmp42stay-active", ext="mp4")
    vid_exp_obj = store.put_bytes("video", b"\x00\x00\x00\x18ftypmp42expired-vid", ext="mp4")
    ev_keep_obj = store.put_bytes("detection_evidence", b"enc-evidence-crop-stays-only-crop-expires")
    ev_detexp_obj = store.put_bytes("detection_evidence", b"enc-evidence-crop-of-expired-det")

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        assert admin_user is not None
        p = Person(
            case_ref="CASE-RETDS-1",
            display_name="Retention Sample Person",
            case_type="missing_child",
            status="active",
            created_by=admin_user.id,
            created_at=t0,
        )
        db.add(p)
        db.flush()

        mo_vid_stay = MediaObject(
            storage_key=vid_stay_obj.storage_key,
            media_type="video",
            mime_type="video/mp4",
            size_bytes=vid_stay_obj.size_bytes,
            checksum=vid_stay_obj.checksum,
            original_filename="stay.mp4",
            is_encrypted=False,
            delete_state="active",
            is_active=True,
            created_at=t0 + timedelta(days=15),
        )
        mo_vid_exp = MediaObject(
            storage_key=vid_exp_obj.storage_key,
            media_type="video",
            mime_type="video/mp4",
            size_bytes=vid_exp_obj.size_bytes,
            checksum=vid_exp_obj.checksum,
            original_filename="expired.mp4",
            is_encrypted=False,
            delete_state="active",
            is_active=True,
            created_at=t0,
        )
        mo_ev_keep = MediaObject(
            storage_key=ev_keep_obj.storage_key,
            media_type="detection_evidence",
            mime_type="application/octet-stream",
            size_bytes=ev_keep_obj.size_bytes,
            checksum=ev_keep_obj.checksum,
            is_encrypted=True,
            delete_state="active",
            is_active=True,
            created_at=t0 + timedelta(days=2),
        )
        mo_ev_detexp = MediaObject(
            storage_key=ev_detexp_obj.storage_key,
            media_type="detection_evidence",
            mime_type="application/octet-stream",
            size_bytes=ev_detexp_obj.size_bytes,
            checksum=ev_detexp_obj.checksum,
            is_encrypted=True,
            delete_state="active",
            is_active=True,
            created_at=t0,
        )
        db.add_all([mo_vid_stay, mo_vid_exp, mo_ev_keep, mo_ev_detexp])
        db.flush()

        sess_stay = ProcessingSession(
            id="sess-retds-stay",
            camera_id=cam["id"],
            source_type="CCTV",
            source_mode="RECORDED",
            upload_media_id=mo_vid_stay.id,
            status="completed",
            sample_fps=2.0,
            max_frame_side=960,
            started_at=t0 + timedelta(days=15),
            ended_at=t0 + timedelta(days=15),
            started_by=admin_user.id,
        )
        sess_exp = ProcessingSession(
            id="sess-retds-exp",
            camera_id=cam["id"],
            source_type="CCTV",
            source_mode="RECORDED",
            upload_media_id=mo_vid_exp.id,
            status="completed",
            sample_fps=2.0,
            max_frame_side=960,
            started_at=t0,
            ended_at=t0,
            started_by=admin_user.id,
        )
        db.add_all([sess_stay, sess_exp])
        db.flush()

        # 1) Detection whose crop expires at t0+8d, while Detection & active video survive past t0+21d
        det_ev_only = Detection(
            person_id=p.id,
            case_ref_snapshot=p.case_ref,
            camera_id=cam["id"],
            location_id=cam["location"]["id"],
            camera_code_snapshot=cam["camera_id"],
            camera_name_snapshot=cam["name"],
            facility_snapshot=cam["facility"]["name"],
            location_path_snapshot=cam["location"]["path"],
            processing_session_id=sess_stay.id,
            media_id=mo_ev_keep.id,
            evidence_state="active",
            event_time=t0 + timedelta(days=2),
            timestamp_source="recording_start",
            ingested_at=t0 + timedelta(days=2),
            similarity_score=0.90,
            threshold_used=0.55,
            model_name="buffalo_l/w600k_r50",
            model_version="v1",
            detector_version="det",
            alignment_spec="arcface",
            face_px=120.0,
            det_score=0.95,
            bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.3},
            review_status="pending",
            created_at=t0 + timedelta(days=2),
        )
        # 2) Recent Detection recorded on expiring video -> Detection survives video purge, samples deleted!
        det_recent_on_exp_vid = Detection(
            person_id=p.id,
            case_ref_snapshot=p.case_ref,
            camera_id=cam["id"],
            location_id=cam["location"]["id"],
            camera_code_snapshot=cam["camera_id"],
            camera_name_snapshot=cam["name"],
            facility_snapshot=cam["facility"]["name"],
            location_path_snapshot=cam["location"]["path"],
            processing_session_id=sess_exp.id,
            media_id=None,
            evidence_state="purged",
            event_time=t0 + timedelta(days=19),
            timestamp_source="recording_start",
            ingested_at=t0 + timedelta(days=19),
            similarity_score=0.88,
            threshold_used=0.55,
            model_name="buffalo_l/w600k_r50",
            model_version="v1",
            detector_version="det",
            alignment_spec="arcface",
            face_px=110.0,
            det_score=0.91,
            bbox_json={"x1": 0.2, "y1": 0.2, "x2": 0.4, "y2": 0.4},
            review_status="verified",
            created_at=t0 + timedelta(days=19),
        )
        # 3) Expired Detection (t0) -> expires at t0+21d together with its sample (a)
        det_exp = Detection(
            person_id=p.id,
            case_ref_snapshot=p.case_ref,
            camera_id=cam["id"],
            location_id=cam["location"]["id"],
            camera_code_snapshot=cam["camera_id"],
            camera_name_snapshot=cam["name"],
            facility_snapshot=cam["facility"]["name"],
            location_path_snapshot=cam["location"]["path"],
            processing_session_id=sess_stay.id,
            media_id=mo_ev_detexp.id,
            evidence_state="active",
            event_time=t0,
            timestamp_source="recording_start",
            ingested_at=t0,
            similarity_score=0.86,
            threshold_used=0.55,
            model_name="buffalo_l/w600k_r50",
            model_version="v1",
            detector_version="det",
            alignment_spec="arcface",
            face_px=100.0,
            det_score=0.89,
            bbox_json={"x1": 0.3, "y1": 0.3, "x2": 0.5, "y2": 0.5},
            review_status="verified",
            created_at=t0,
        )
        db.add_all([det_ev_only, det_recent_on_exp_vid, det_exp])
        db.flush()

        s_ev_only = DetectionSample(
            processing_session_id=sess_stay.id,
            camera_id=cam["id"],
            person_id=p.id,
            detection_id=det_ev_only.id,
            video_time_ms=100.0,
            frame_index=1,
            kind="candidate",
            score=0.90,
            bbox_x1=0.1,
            bbox_y1=0.1,
            bbox_x2=0.3,
            bbox_y2=0.3,
        )
        s_det_exp = DetectionSample(
            processing_session_id=sess_stay.id,
            camera_id=cam["id"],
            person_id=p.id,
            detection_id=det_exp.id,
            video_time_ms=200.0,
            frame_index=2,
            kind="candidate",
            score=0.86,
            bbox_x1=0.3,
            bbox_y1=0.3,
            bbox_x2=0.5,
            bbox_y2=0.5,
        )
        s_vid_cand = DetectionSample(
            processing_session_id=sess_exp.id,
            camera_id=cam["id"],
            person_id=p.id,
            detection_id=det_recent_on_exp_vid.id,
            video_time_ms=300.0,
            frame_index=3,
            kind="candidate",
            score=0.88,
            bbox_x1=0.2,
            bbox_y1=0.2,
            bbox_x2=0.4,
            bbox_y2=0.4,
        )
        s_vid_nomatch = DetectionSample(
            processing_session_id=sess_exp.id,
            camera_id=cam["id"],
            person_id=None,
            detection_id=None,
            video_time_ms=400.0,
            frame_index=4,
            kind="no_match",
            score=None,
            bbox_x1=0.5,
            bbox_y1=0.5,
            bbox_x2=0.7,
            bbox_y2=0.7,
        )
        s_orphan_null = DetectionSample(
            processing_session_id=sess_stay.id,
            camera_id=cam["id"],
            person_id=None,
            detection_id=None,
            video_time_ms=500.0,
            frame_index=5,
            kind="candidate",
            score=0.80,
            bbox_x1=0.1,
            bbox_y1=0.2,
            bbox_x2=0.3,
            bbox_y2=0.4,
        )
        db.add_all([s_ev_only, s_det_exp, s_vid_cand, s_vid_nomatch, s_orphan_null])
        db.commit()
        s_ev_only_id = s_ev_only.id
        det_ev_only_id = det_ev_only.id
        det_recent_id = det_recent_on_exp_vid.id
        det_exp_id = det_exp.id
        mo_vid_exp_id = mo_vid_exp.id

        # Step A: Evidence-only purge at t0 + 8 days MUST KEEP s_ev_only!
        ev_dry = evaluate_retention_dry_run_sync(
            db, settings=settings, actor=admin_user, now=t0 + timedelta(days=8)
        )
        assert ev_dry["candidates"]["evidence_unverified"] == 1
        assert ev_dry["candidates"]["samples_to_delete"] == {
            "with_detections": 0,
            "with_video": 0,
            "orphaned": 1,
            "total": 1,
        }
        # Re-check keeping evidence-only separate by deferring orphan insertion until Step B!
        db.delete(db.get(DetectionSample, s_orphan_null.id))
        db.commit()

        ev_dry2 = evaluate_retention_dry_run_sync(
            db, settings=settings, actor=admin_user, now=t0 + timedelta(days=8)
        )
        assert ev_dry2["candidates"]["evidence_unverified"] == 1
        assert ev_dry2["candidates"]["samples_to_delete"] == {
            "with_detections": 0,
            "with_video": 0,
            "orphaned": 0,
            "total": 0,
        }
        ev_exec = execute_retention_sync(
            db,
            settings=settings,
            store=store,
            actor=admin_user,
            confirm_phrase="RUN RETENTION",
            now=t0 + timedelta(days=8),
        )
        assert ev_exec["purged_counts"]["samples_deleted"] == 0
        db.expire_all()
        d_ev = db.get(Detection, det_ev_only_id)
        assert d_ev is not None and d_ev.evidence_state == "purged" and d_ev.media_id is None
        assert not store.exists("detection_evidence", ev_keep_obj.storage_key)
        assert db.get(DetectionSample, s_ev_only_id) is not None

        # Step B: Inject both orphans (NULL detection on candidate + dangling FK bypass)
        s_orphan_null2 = DetectionSample(
            processing_session_id=sess_stay.id,
            camera_id=cam["id"],
            person_id=None,
            detection_id=None,
            video_time_ms=500.0,
            frame_index=5,
            kind="candidate",
            score=0.80,
            bbox_x1=0.1,
            bbox_y1=0.2,
            bbox_x2=0.3,
            bbox_y2=0.4,
        )
        db.add(s_orphan_null2)
        db.commit()

    # Insert dangling detection_id orphan via raw SQLite FK=OFF
    from app.database.sqlite_support import resolve_sqlite_db_path

    raw_db_path = resolve_sqlite_db_path(settings.DATABASE_URL)
    conn = sqlite3.connect(str(raw_db_path))
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            "INSERT INTO detection_samples "
            "(processing_session_id, camera_id, person_id, detection_id, video_time_ms, frame_index, "
            "kind, score, ambiguous, uncertain, bbox_x1, bbox_y1, bbox_x2, bbox_y2, created_at) "
            "VALUES (?, ?, NULL, 777777, 600.0, 6, 'candidate', 0.85, 0, 0, 0.1, 0.1, 0.2, 0.2, ?)",
            ("sess-retds-stay", cam["id"], "2026-01-01T12:00:00.000000Z"),
        )
        conn.commit()
    finally:
        conn.close()

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        assert admin_user is not None
        t_eval = t0 + timedelta(days=21)

        # Dry-run at t0+21d must report per-reason sample counts AND modify nothing
        dry_full = evaluate_retention_dry_run_sync(db, settings=settings, actor=admin_user, now=t_eval)
        assert dry_full["candidates"]["detections"] == 1
        assert dry_full["candidates"]["uploaded_videos"] == 1
        assert dry_full["candidates"]["samples_to_delete"] == {
            "with_detections": 1,
            "with_video": 2,
            "orphaned": 2,
            "total": 5,
        }
        assert db.scalar(select(func.count(DetectionSample.id))) == 6
        assert db.get(Detection, det_exp_id) is not None
        assert store.exists("video", vid_exp_obj.storage_key)

        # Simulate crash between DB commit and video file delete
        orig_del = store.delete

        def _crash_video_delete(kind: str, storage_key: str) -> bool:
            if kind == "video":
                raise OSError("Simulated crash after commit before video unlink")
            return orig_del(kind, storage_key)

        monkeypatch.setattr(store, "delete", _crash_video_delete)
        exec_crash = execute_retention_sync(
            db,
            settings=settings,
            store=store,
            actor=admin_user,
            confirm_phrase="RUN RETENTION",
            now=t_eval,
        )
        monkeypatch.setattr(store, "delete", orig_del)

        assert exec_crash["purged_counts"]["detections_deleted"] == 1
        assert exec_crash["purged_counts"]["samples_deleted"] == 5
        assert exec_crash["purged_counts"]["samples_deleted_by_reason"] == {
            "with_detections": 1,
            "with_video": 2,
            "orphaned": 2,
        }
        # File delete failed, YET ZERO samples remain for deleted video/detection/orphans!
        assert store.exists("video", vid_exp_obj.storage_key)
        assert db.get(MediaObject, mo_vid_exp_id).delete_state == "failed"
        assert db.get(Detection, det_exp_id) is None
        assert db.get(Detection, det_recent_id) is not None
        assert db.scalar(select(func.count(DetectionSample.id))) == 1
        assert db.get(DetectionSample, s_ev_only_id) is not None

        # Restore file deletion and re-run retention: completely idempotent + cleans up failed video file
        exec_retry = execute_retention_sync(
            db,
            settings=settings,
            store=store,
            actor=admin_user,
            confirm_phrase="RUN RETENTION",
            now=t_eval,
        )
        assert exec_retry["candidates"]["samples_to_delete"]["total"] == 0
        assert exec_retry["purged_counts"]["samples_deleted"] == 0
        assert not store.exists("video", vid_exp_obj.storage_key)
        assert db.scalar(select(func.count(DetectionSample.id))) == 1

        # Audit log contains counts only (zero PII)
        aud = db.scalar(
            select(AuditLog).where(AuditLog.action == "retention_executed").order_by(AuditLog.id.desc()).limit(1)
        )
        assert aud is not None
        prev_aud = db.scalars(
            select(AuditLog).where(AuditLog.action == "retention_executed").order_by(AuditLog.id.desc())
        ).all()[1]
        assert prev_aud.details["samples_deleted"] == 5
        assert prev_aud.details["samples_deleted_with_detections"] == 1
        assert prev_aud.details["samples_deleted_with_video"] == 2
        assert prev_aud.details["samples_deleted_orphaned"] == 2
        assert "Retention Sample Person" not in str(prev_aud.details)
        assert "CASE-RETDS-1" not in str(prev_aud.details)

        # Step C: Admin removes uploaded video -> crash between commit and file delete -> zero samples left!
        vid_admin_obj = store.put_bytes("video", b"\x00\x00\x00\x18ftypmp42admin-remove", ext="mp4")
        mo_vid_admin = MediaObject(
            storage_key=vid_admin_obj.storage_key,
            media_type="video",
            mime_type="video/mp4",
            size_bytes=vid_admin_obj.size_bytes,
            checksum=vid_admin_obj.checksum,
            original_filename="admin_remove.mp4",
            is_encrypted=False,
            delete_state="active",
            is_active=True,
            created_at=t0 + timedelta(days=18),
        )
        db.add(mo_vid_admin)
        db.flush()
        sess_admin = ProcessingSession(
            id="sess-retds-admin-del",
            camera_id=cam["id"],
            source_type="CCTV",
            source_mode="RECORDED",
            upload_media_id=mo_vid_admin.id,
            status="completed",
            sample_fps=2.0,
            max_frame_side=960,
            started_at=t0 + timedelta(days=18),
            ended_at=t0 + timedelta(days=18),
            started_by=admin_user.id,
        )
        db.add(sess_admin)
        db.flush()
        db.add(
            DetectionSample(
                processing_session_id=sess_admin.id,
                camera_id=cam["id"],
                person_id=None,
                detection_id=None,
                video_time_ms=50.0,
                frame_index=1,
                kind="no_match",
                bbox_x1=0.2,
                bbox_y1=0.2,
                bbox_x2=0.4,
                bbox_y2=0.4,
            )
        )
        db.commit()
        admin_vid_id = mo_vid_admin.id

    from app.storage.local_store import LocalMediaStore

    orig_cls_del = LocalMediaStore.delete

    def _crash_cls_video_delete(self_store, kind: str, storage_key: str) -> bool:
        if kind == "video":
            raise OSError("Crash during admin video delete")
        return orig_cls_del(self_store, kind, storage_key)

    monkeypatch.setattr(LocalMediaStore, "delete", _crash_cls_video_delete)
    del_resp = client.delete(f"/api/videos/{admin_vid_id}", headers=admin_hdr)
    monkeypatch.setattr(LocalMediaStore, "delete", orig_cls_del)
    assert del_resp.status_code == 200, del_resp.text
    assert store.exists("video", vid_admin_obj.storage_key)

    with SessionLocal() as db:
        assert (
            db.scalar(
                select(func.count(DetectionSample.id)).where(
                    DetectionSample.processing_session_id == "sess-retds-admin-del"
                )
            )
            == 0
        )
        rec_admin = purge_pending_media_sync(db, store)
        assert rec_admin["purged"] >= 1
        assert not store.exists("video", vid_admin_obj.storage_key)
