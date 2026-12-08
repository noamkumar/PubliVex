from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import time

import numpy as np
import pytest
from sqlalchemy import select

from ai_engine.face_matching.similarity import IncompatibleEmbeddingError
from ai_engine.worker import FakeFaceEngine, FaceEngineClient, FaceEngineConfig
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, MediaObject as BioMediaObject
from app.models.detection import Detection
from app.models.facility import Facility, Location
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.analysis.event_writer import CandidateWriteTask, EventWriter
from app.services.analysis.gallery_cache import GalleryCache, GallerySnapshot
from app.services.analysis.matcher import classify_probe_quality, match_probe_against_gallery
from app.services.biometric_crypto import encrypt_biometric_bytes, encrypt_embedding_vector


def _unit_vec(seed_idx: int, second_idx: int | None = None, ratio: float = 0.0, dim: int = 512) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[seed_idx] = 1.0
    if second_idx is not None:
        v[second_idx] = ratio
    v /= np.linalg.norm(v)
    return v


def _seed_person_with_embedding(
    db,
    settings,
    *,
    case_ref: str,
    display_name: str = "Test Person",
    status: str = "active",
    emb_active: bool = True,
    auth_confirmed: bool = True,
    model_name: str = "buffalo_l/w600k_r50",
    model_version: str = "buffalo_l-fake00000001",
    dimension: int = 512,
    vector: np.ndarray | None = None,
    raw_ciphertext: bytes | None = None,
) -> Person:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    now = datetime.now(timezone.utc)
    person = Person(
        case_ref=case_ref,
        display_name=display_name,
        case_type="other",
        status=status,
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(person)
    db.flush()

    m = BioMediaObject(
        storage_key=f"ref_{case_ref}.bin",
        media_type="person_reference",
        mime_type="image/jpeg",
        size_bytes=128,
        checksum="abc",
        is_encrypted=True,
        is_active=True,
        created_at=now,
    )
    db.add(m)
    db.flush()

    vec = vector if vector is not None else _unit_vec(0, dim=dimension)
    if raw_ciphertext is not None:
        vec_bytes = raw_ciphertext
    else:
        vec_bytes = encrypt_embedding_vector(np.asarray(vec, dtype="<f4").tobytes(), dimension, settings)

    emb = FaceEmbedding(
        person_id=person.id,
        source_media_id=m.id,
        model_name=model_name,
        model_version=model_version,
        detector_name="buffalo_l/det_10g",
        detector_version="fake-det-v1",
        alignment_spec="arcface_112_5pt_similarity",
        embedding_normalization="l2",
        similarity_metric="cosine",
        dimension=dimension,
        vector_data=vec_bytes,
        det_score=0.95,
        bbox_json={"x": 10, "y": 10, "w": 120, "h": 120, "face_px": 120.0},
        quality_json={"face_px": 120.0, "warnings": []},
        authorization_confirmed=auth_confirmed,
        warnings_acknowledged=False,
        is_active=emb_active,
        enrolled_by=user.id,
        created_at=now,
    )
    db.add(emb)
    db.commit()
    db.refresh(person)
    return person


def test_gallery_cache_filtering_counts_invalidation_reconcile_and_no_vector_logs(app_ctx, caplog) -> None:
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]

    fake_clock = {"t": 100.0}
    cache = GalleryCache(settings, reconcile_interval_seconds=30.0, clock=lambda: fake_clock["t"])
    engine_meta = {
        "model_name": "buffalo_l/w600k_r50",
        "model_version": "buffalo_l-fake00000001",
        "dimension": 512,
        "alignment_spec": "arcface_112_5pt_similarity",
        "embedding_normalization": "l2",
    }

    with SessionLocal() as db:
        p_valid = _seed_person_with_embedding(db, settings, case_ref="CASE-VALID", vector=_unit_vec(0))
        _seed_person_with_embedding(db, settings, case_ref="CASE-INACTIVE", status="inactive", vector=_unit_vec(1))
        _seed_person_with_embedding(db, settings, case_ref="CASE-DELETED-EMB", emb_active=False, vector=_unit_vec(3))
        _seed_person_with_embedding(
            db, settings, case_ref="CASE-OLD-VER", model_version="legacy-v0", vector=_unit_vec(4)
        )
        _seed_person_with_embedding(
            db, settings, case_ref="CASE-CORRUPT", raw_ciphertext=b"not-valid-fernet-ciphertext"
        )

    # DB constraint itself refuses unauthorized embeddings at rest
    from sqlalchemy.exc import IntegrityError

    with SessionLocal() as db_bad:
        with pytest.raises(IntegrityError):
            _seed_person_with_embedding(db_bad, settings, case_ref="CASE-UNAUTH", auth_confirmed=False, vector=_unit_vec(2))
        db_bad.rollback()

    snap1 = cache.get_snapshot(SessionLocal, engine_meta=engine_meta)
    assert snap1.size == 1
    assert snap1.case_refs == ("CASE-VALID",)
    assert snap1.excluded_inactive == 1
    # CASE-OLD-VER + CASE-CORRUPT both incompatible
    assert snap1.excluded_incompatible == 2

    # Out-of-band DB change not visible yet within 30s until invalidated OR 30s passes
    with SessionLocal() as db:
        row = db.scalar(select(Person).where(Person.id == p_valid.id))
        assert row is not None
        row.status = "inactive"
        db.commit()

    snap_cached = cache.get_snapshot(SessionLocal, engine_meta=engine_meta)
    assert snap_cached.size == 1

    # Periodic 30s reconcile picks up out-of-band DB edit
    fake_clock["t"] = 135.0
    snap_reconciled = cache.get_snapshot(SessionLocal, engine_meta=engine_meta)
    assert snap_reconciled.size == 0
    assert snap_reconciled.excluded_inactive == 2

    # Explicit invalidate sees reactivation immediately (< 30s)
    with SessionLocal() as db:
        row = db.scalar(select(Person).where(Person.id == p_valid.id))
        assert row is not None
        row.status = "active"
        db.commit()
    cache.invalidate()
    snap_inv = cache.get_snapshot(SessionLocal, engine_meta=engine_meta)
    assert snap_inv.size == 1
    assert snap_inv.version > snap_reconciled.version

    # Ensure logs never expose float vector payloads
    assert "0.0, 0.0, 0.0" not in caplog.text
    assert "not-valid-fernet-ciphertext" not in caplog.text


def test_probe_quality_matcher_thresholds_ambiguity_uncertainty_and_incompatibilities() -> None:
    assert classify_probe_quality(0.60, 50.0, min_det_score=0.60, min_face_px=50) is True
    assert classify_probe_quality(0.59, 60.0, min_det_score=0.60, min_face_px=50) is False
    assert classify_probe_quality(0.85, 49.9, min_det_score=0.60, min_face_px=50) is False

    meta = {
        "model_name": "buffalo_l/w600k_r50",
        "model_version": "fake-v1",
        "dimension": 512,
        "alignment_spec": "arcface_112_5pt_similarity",
        "embedding_normalization": "l2",
    }
    vec_a = _unit_vec(0, second_idx=1, ratio=0.0)
    vec_b = _unit_vec(0, second_idx=1, ratio=1.0)
    mat = np.stack([vec_a, vec_b]).astype(np.float32)

    snap = GallerySnapshot(
        version=1,
        model_meta=meta,
        dimension=512,
        matrix=mat,
        person_ids=(1, 2),
        case_refs=("P-A", "P-B"),
        size=2,
        excluded_incompatible=0,
        excluded_inactive=0,
        fingerprint=(),
    )

    # Clear single top-1 candidate (above threshold + uncertain_margin, far ahead of second_best)
    probe_clear = _unit_vec(0, second_idx=2, ratio=0.1)  # dot w/ A ~ 0.995, dot w/ B ~ 0.703
    out_clear = match_probe_against_gallery(
        probe_vec=probe_clear,
        probe_meta=meta,
        gallery=snap,
        match_threshold=0.55,
        ambiguity_margin=0.05,
        uncertain_margin=0.05,
    )
    assert out_clear.kind == "candidate"
    assert out_clear.best_case_ref == "P-A"
    assert out_clear.ambiguous is False
    assert out_clear.uncertain is False

    # Threshold boundary: below threshold -> no_match
    probe_orth = _unit_vec(10)
    out_none = match_probe_against_gallery(
        probe_vec=probe_orth,
        probe_meta=meta,
        gallery=snap,
        match_threshold=0.55,
        ambiguity_margin=0.05,
        uncertain_margin=0.05,
    )
    assert out_none.kind == "no_match"
    assert out_none.best_person_id is None

    # Uncertain without ambiguity: 0.56 with threshold=0.55, uncertain_margin=0.05, second_best=0.0
    # Construct single-person gallery where score is 0.57 (< 0.60)
    snap_one = GallerySnapshot(
        version=2,
        model_meta=meta,
        dimension=512,
        matrix=vec_a.reshape(1, 512),
        person_ids=(1,),
        case_refs=("P-A",),
        size=1,
        excluded_incompatible=0,
        excluded_inactive=0,
        fingerprint=(),
    )
    probe_unc = np.zeros(512, dtype=np.float32)
    probe_unc[0] = 0.57
    probe_unc[10] = float(np.sqrt(1.0 - 0.57 * 0.57))
    out_unc = match_probe_against_gallery(
        probe_vec=probe_unc,
        probe_meta=meta,
        gallery=snap_one,
        match_threshold=0.55,
        ambiguity_margin=0.05,
        uncertain_margin=0.05,
    )
    assert out_unc.kind == "candidate"
    assert out_unc.ambiguous is False
    assert out_unc.uncertain is True

    # Ambiguous when second_best within ambiguity_margin
    # With midpoint between vec_a (1,0) and vec_b (1/sqrt2, 1/sqrt2), ratio ~0.35 gives sim(A)~0.94, sim(B)~0.91
    probe_amb = np.zeros(512, dtype=np.float32)
    probe_amb[0] = 0.94
    probe_amb[1] = float(np.sqrt(1.0 - 0.94 * 0.94))
    out_amb = match_probe_against_gallery(
        probe_vec=probe_amb,
        probe_meta=meta,
        gallery=snap,
        match_threshold=0.55,
        ambiguity_margin=0.05,
        uncertain_margin=0.05,
    )
    assert out_amb.kind == "candidate"
    assert out_amb.ambiguous is True
    assert out_amb.uncertain is True

    # Empty gallery -> no_match
    empty_snap = GallerySnapshot(
        version=3,
        model_meta=meta,
        dimension=512,
        matrix=np.empty((0, 512), dtype=np.float32),
        person_ids=(),
        case_refs=(),
        size=0,
        excluded_incompatible=0,
        excluded_inactive=0,
        fingerprint=(),
    )
    out_empty = match_probe_against_gallery(
        probe_vec=vec_a,
        probe_meta=meta,
        gallery=empty_snap,
        match_threshold=0.55,
        ambiguity_margin=0.05,
        uncertain_margin=0.05,
    )
    assert out_empty.kind == "no_match"

    # Cross-model version / wrong dim / NaN / non-unit vectors MUST fail cleanly
    with pytest.raises(IncompatibleEmbeddingError):
        match_probe_against_gallery(
            probe_vec=vec_a,
            probe_meta={**meta, "model_version": "other-v2"},
            gallery=snap,
            match_threshold=0.55,
            ambiguity_margin=0.05,
            uncertain_margin=0.05,
        )

    with pytest.raises((IncompatibleEmbeddingError, ValueError)):
        match_probe_against_gallery(
            probe_vec=np.ones(128, dtype=np.float32) / np.sqrt(128.0),
            probe_meta={**meta, "dimension": 128},
            gallery=snap,
            match_threshold=0.55,
            ambiguity_margin=0.05,
            uncertain_margin=0.05,
        )

    bad_nan = vec_a.copy()
    bad_nan[5] = np.nan
    with pytest.raises(ValueError):
        match_probe_against_gallery(
            probe_vec=bad_nan,
            probe_meta=meta,
            gallery=snap,
            match_threshold=0.55,
            ambiguity_margin=0.05,
            uncertain_margin=0.05,
        )

    bad_norm = vec_a * 2.5
    with pytest.raises(ValueError):
        match_probe_against_gallery(
            probe_vec=bad_norm,
            probe_meta=meta,
            gallery=snap,
            match_threshold=0.55,
            ambiguity_margin=0.05,
            uncertain_margin=0.05,
        )


def test_event_writer_dedup_50_frames_replacement_caps_multi_cam_and_rejection_non_suppression(app_ctx) -> None:
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]

    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        fac = Facility(name="Dedup Site", facility_type="custom")
        db.add(fac)
        db.flush()
        loc = Location(facility_id=fac.id, name="Zone D", location_type="zone")
        db.add(loc)
        db.flush()
        cam1 = Camera(
            camera_code="CAM-D1",
            name="Cam 1",
            source_type="CCTV",
            source_mode="LIVE",
            location_id=loc.id,
            is_enabled=True,
            status="online",
        )
        cam2 = Camera(
            camera_code="CAM-D2",
            name="Cam 2",
            source_type="CCTV",
            source_mode="LIVE",
            location_id=loc.id,
            is_enabled=True,
            status="online",
        )
        db.add_all([cam1, cam2])
        db.flush()
        p1 = _seed_person_with_embedding(db, settings, case_ref="CASE-D1")
        p2 = _seed_person_with_embedding(db, settings, case_ref="CASE-D2", vector=_unit_vec(1))
        db.add(
            ProcessingSession(
                id="sess-d1",
                camera_id=cam1.id,
                source_type="CCTV",
                source_mode="LIVE",
                status="running",
                sample_fps=2.0,
                max_frame_side=640,
                started_by=admin.id,
            )
        )
        db.commit()
        cam1_id, cam2_id, p1_id, p2_id = cam1.id, cam2.id, p1.id, p2.id

    writer = EventWriter(settings=settings, session_factory=SessionLocal)
    t0 = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)

    def _task(*, cam_id: int, person_id: int, case_ref: str, ts: datetime, score: float) -> CandidateWriteTask:
        return CandidateWriteTask(
            session_id="sess-d1",
            camera_id=cam_id,
            person_id=person_id,
            case_ref=case_ref,
            event_time=ts,
            first_seen_at=ts,
            last_seen_at=ts,
            video_pts_ms=None,
            timestamp_source="server_receive",
            ingested_at=ts,
            similarity_score=score,
            threshold_used=0.55,
            second_best_score=None,
            ambiguous=False,
            uncertain=False,
            ambiguity_margin=0.05,
            uncertain_margin=0.05,
            dedup_window_seconds=30.0,
            model_name="buffalo_l/w600k_r50",
            model_version="fake-v1",
            detector_version="fake-det-v1",
            alignment_spec="arcface_112_5pt_similarity",
            face_px=100.0,
            det_score=0.90,
            bbox_json={"bbox_px": [10, 10, 110, 110]},
            evidence_jpeg=b"\xff\xd8\xff\xe0\x00\x10JFIFfakejpg",
            seen_mono=time.monotonic(),
        )

    # 1) 50 identical-window frames -> 1 DB row with sighting_count=50
    for i in range(50):
        writer._write_one_sync(  # noqa: SLF001
            _task(cam_id=cam1_id, person_id=p1_id, case_ref="CASE-D1", ts=t0 + timedelta(seconds=i * 0.4), score=0.60)
        )

    with SessionLocal() as db:
        dets = list(db.scalars(select(Detection).where(Detection.camera_id == cam1_id)).all())
        assert len(dets) == 1
        assert dets[0].sighting_count == 50
        assert dets[0].evidence_replacements == 0

    # 2) Evidence replacement (U4): score gain >= 0.03 AND larger face_px required, capped at MAX_EVIDENCE_REPLACEMENTS (5)
    # Score gain WITHOUT larger face_px must NOT replace snapshot
    from dataclasses import replace as _dc_replace

    def _make_face_task(
        *, cam_id: int, person_id: int, case_ref: str, ts: datetime, score: float, face_px: float = 100.0
    ) -> CandidateWriteTask:
        t_obj = _task(cam_id=cam_id, person_id=person_id, case_ref=case_ref, ts=ts, score=score)
        return _dc_replace(t_obj, face_px=face_px)

    writer._write_one_sync(  # noqa: SLF001
        _make_face_task(
            cam_id=cam1_id,
            person_id=p1_id,
            case_ref="CASE-D1",
            ts=t0 + timedelta(seconds=20),
            score=0.68,
            face_px=100.0,
        )
    )
    with SessionLocal() as db:
        det_no_replace = db.scalar(select(Detection).where(Detection.camera_id == cam1_id))
        assert det_no_replace is not None and det_no_replace.evidence_replacements == 0

    for k in range(1, 8):
        writer._write_one_sync(  # noqa: SLF001
            _make_face_task(
                cam_id=cam1_id,
                person_id=p1_id,
                case_ref="CASE-D1",
                ts=t0 + timedelta(seconds=20 + k),
                score=0.60 + k * 0.04,
                face_px=100.0 + k * 10.0,
            )
        )
    with SessionLocal() as db:
        det = db.scalar(select(Detection).where(Detection.camera_id == cam1_id))
        assert det is not None
        assert det.evidence_replacements == 5
        assert det.sighting_count == 58
        assert det.similarity_score == pytest.approx(0.80, abs=1e-4)

    # 3) Different person on same frame/timestamp -> separate row
    writer._write_one_sync(  # noqa: SLF001
        _task(cam_id=cam1_id, person_id=p2_id, case_ref="CASE-D2", ts=t0, score=0.72)
    )
    # 4) Different camera within same window -> separate row
    writer._write_one_sync(  # noqa: SLF001
        _task(cam_id=cam2_id, person_id=p1_id, case_ref="CASE-D1", ts=t0 + timedelta(seconds=5), score=0.70)
    )
    # 5) Same camera & person AFTER dedup window (> 30s) -> new row
    writer._write_one_sync(  # noqa: SLF001
        _task(cam_id=cam1_id, person_id=p1_id, case_ref="CASE-D1", ts=t0 + timedelta(seconds=65), score=0.68)
    )
    with SessionLocal() as db:
        all_dets = list(db.scalars(select(Detection).order_by(Detection.id.asc())).all())
        assert len(all_dets) == 4

    # 6) Rejecting an event must NEVER suppress a new sighting of the same person within the dedup window
    with SessionLocal() as db:
        latest_cam1_p1 = db.scalar(
            select(Detection)
            .where(Detection.camera_id == cam1_id, Detection.person_id == p1_id)
            .order_by(Detection.id.desc())
        )
        assert latest_cam1_p1 is not None
        latest_cam1_p1.review_status = "rejected"
        db.commit()
        rej_id = latest_cam1_p1.id

    writer._write_one_sync(  # noqa: SLF001
        _task(cam_id=cam1_id, person_id=p1_id, case_ref="CASE-D1", ts=t0 + timedelta(seconds=68), score=0.69)
    )
    with SessionLocal() as db:
        after_dets = list(
            db.scalars(
                select(Detection)
                .where(Detection.camera_id == cam1_id, Detection.person_id == p1_id)
                .order_by(Detection.id.asc())
            ).all()
        )
        assert len(after_dets) == 3
        assert after_dets[-1].id != rej_id
        assert after_dets[-1].review_status == "pending"
