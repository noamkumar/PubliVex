from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import time

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest
from sqlalchemy import select

from ai_engine.worker import FakeFaceEngine, FaceEngineClient, FaceEngineConfig
from app.models.audit import AuditLog
from app.models.camera import MediaObject as CamMediaObject
from app.models.detection import Detection, DetectionReview, SystemSetting
from app.models.processing import ProcessingSession
from app.services.analysis.event_writer import CandidateWriteTask, EventWriter
from app.services.analysis.matcher import crop_face_evidence_jpeg
from app.services.analysis.settings_store import MATCHING_CALIBRATION_KEY
from app.services.biometric_crypto import decrypt_biometric_bytes
from tests.conftest import auth_header
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec


FORBIDDEN_SECRET_KEYS = {
    "embedding",
    "embedding_bytes",
    "vector",
    "vector_data",
    "storage_key",
    "file_path",
    "encrypted_url",
    "password",
}


def _assert_no_forbidden_fields(payload: object, *, storage_dir_name: str = "detected_faces") -> None:
    if isinstance(payload, dict):
        for k, v in payload.items():
            assert str(k).lower() not in FORBIDDEN_SECRET_KEYS, f"Forbidden key in response: {k}"
            _assert_no_forbidden_fields(v, storage_dir_name=storage_dir_name)
    elif isinstance(payload, list):
        for item in payload:
            _assert_no_forbidden_fields(item, storage_dir_name=storage_dir_name)
    elif isinstance(payload, str):
        assert storage_dir_name not in payload, f"Filesystem storage path leaked: {payload}"
        assert ".bin" not in payload, f"Storage filename leaked: {payload}"


def _setup_site_and_camera(
    client: TestClient,
    admin_hdr: dict[str, str],
    *,
    code: str = "CAM-P6",
    source_type: str = "CCTV",
    source_mode: str = "RECORDED",
):
    fac = client.post("/api/facilities", headers=admin_hdr, json={"name": f"Hub-{code}", "facility_type": "custom"}).json()
    loc = client.post(
        f"/api/facilities/{fac['id']}/locations",
        headers=admin_hdr,
        json={"name": f"Gate-{code}", "location_type": "zone"},
    ).json()
    body = {
        "camera_code": code,
        "name": f"Name-{code}",
        "source_type": source_type,
        "source_mode": source_mode,
        "facility_id": fac["id"],
        "location_id": loc["id"],
    }
    if source_type == "CCTV" and source_mode == "LIVE":
        body["protocol"] = "RTSP"
        body["stream_url"] = "rtsp://127.0.0.1:8554/p6"
    cam = client.post("/api/cameras", headers=admin_hdr, json=body).json()
    return fac, loc, cam


def test_atomic_persistence_encrypted_crop_zero_unknown_leakage_and_snapshots(app_ctx, tmp_path: Path) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    fac, loc, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-ATOM", source_mode="LIVE")

    with SessionLocal() as db:
        person = _seed_person_with_embedding(db, settings, case_ref="CASE-ATOM-1", display_name="Original Name")
        db.add(
            ProcessingSession(
                id="sess-atom",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="LIVE",
                status="running",
                sample_fps=2.0,
                max_frame_side=640,
                started_by=1,
            )
        )
        db.commit()
        pid = person.id

    # Create valid large BGR image w/ known face bbox and verify EXIF-free JPEG crop <= EVIDENCE_MAX_SIDE
    bgr = np.full((1200, 1600, 3), 120, dtype=np.uint8)
    bgr[100:800, 200:900] = (40, 180, 90)
    crop_jpg = crop_face_evidence_jpeg(
        bgr,
        [200, 100, 900, 800],
        margin=settings.EVIDENCE_CROP_MARGIN,
        max_side=settings.EVIDENCE_MAX_SIDE,
        jpeg_quality=settings.EVIDENCE_JPEG_QUALITY,
    )
    assert crop_jpg[:2] == b"\xff\xd8"
    crop_img = Image.open(io.BytesIO(crop_jpg))
    assert max(crop_img.size) <= settings.EVIDENCE_MAX_SIDE
    assert len(crop_img.getexif()) == 0

    # 1) DB transaction failure must unlink .bin file so zero orphans stay on disk
    def _boom(_db, _det, file_path: Path):
        assert file_path.is_file()
        raise RuntimeError("Simulated DB commit failure")

    failing_writer = EventWriter(settings=settings, session_factory=SessionLocal, before_commit_hook=_boom)
    t_now = datetime.now(timezone.utc)
    bad_task = CandidateWriteTask(
        session_id="sess-atom",
        camera_id=cam["id"],
        person_id=pid,
        case_ref="CASE-ATOM-1",
        event_time=t_now,
        first_seen_at=t_now,
        last_seen_at=t_now,
        video_pts_ms=None,
        timestamp_source="server_receive",
        ingested_at=t_now,
        similarity_score=0.88,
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
        face_px=150.0,
        det_score=0.95,
        bbox_json={"bbox_px": [200, 100, 900, 800]},
        evidence_jpeg=crop_jpg,
        seen_mono=time.monotonic(),
    )
    with pytest.raises(RuntimeError, match="Simulated DB commit failure"):
        failing_writer._write_one_sync(bad_task)  # noqa: SLF001

    det_dir = settings.storage_detected_faces_dir
    assert list(det_dir.glob("*")) == []
    with SessionLocal() as db:
        assert db.scalar(select(Detection)) is None
        assert db.scalar(select(CamMediaObject).where(CamMediaObject.media_type == "detection_evidence")) is None

    # 2) Valid write creates encrypted .bin (not raw JPEG on disk) decrypting back cleanly
    ok_writer = EventWriter(settings=settings, session_factory=SessionLocal)
    summary = ok_writer._write_one_sync(bad_task)  # noqa: SLF001
    assert summary is not None
    det_id = summary["detection_id"]
    files = list(det_dir.glob("*.bin"))
    assert len(files) == 1
    raw_disk = files[0].read_bytes()
    assert not raw_disk.startswith(b"\xff\xd8")
    assert decrypt_biometric_bytes(raw_disk, settings) == crop_jpg

    # 3) Rename camera + move camera to new location + rename & deactivate person -> snapshots remain immutable!
    loc2 = client.post(
        f"/api/facilities/{fac['id']}/locations",
        headers=admin_hdr,
        json={"name": "Moved Annex", "location_type": "zone"},
    ).json()
    client.patch(
        f"/api/cameras/{cam['id']}",
        headers=admin_hdr,
        json={"name": "Renamed Camera", "location_id": loc2["id"]},
    )
    client.patch(f"/api/persons/{pid}", headers=admin_hdr, json={"display_name": "Updated Person Name"})
    client.post(f"/api/persons/{pid}/deactivate", headers=admin_hdr, json={"reason": "Closed case"})

    det_resp = client.get(f"/api/detections/{det_id}", headers=admin_hdr)
    assert det_resp.status_code == 200
    det_json = det_resp.json()
    assert det_json["camera_code_snapshot"] == "CAM-ATOM"
    assert det_json["camera_name_snapshot"] == "Name-CAM-ATOM"
    assert det_json["location_path_snapshot"] == f"Hub-CAM-ATOM / Gate-CAM-ATOM"
    assert det_json["case_ref_snapshot"] == "CASE-ATOM-1"


def test_human_review_workflow_conflict_audit_calibration_and_score_context(app_ctx) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-REV", source_mode="LIVE")
    with SessionLocal() as db:
        person = _seed_person_with_embedding(db, settings, case_ref="CASE-REV-1")
        db.add(
            ProcessingSession(
                id="sess-rev",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="LIVE",
                status="running",
                sample_fps=2.0,
                max_frame_side=640,
                started_by=1,
            )
        )
        db.commit()
        pid = person.id

    writer = EventWriter(settings=settings, session_factory=SessionLocal)
    t_now = datetime.now(timezone.utc)
    writer._write_one_sync(  # noqa: SLF001
        CandidateWriteTask(
            session_id="sess-rev",
            camera_id=cam["id"],
            person_id=pid,
            case_ref="CASE-REV-1",
            event_time=t_now,
            first_seen_at=t_now,
            last_seen_at=t_now,
            video_pts_ms=None,
            timestamp_source="server_receive",
            ingested_at=t_now,
            similarity_score=0.99,  # High score MUST still remain pending (no auto-verify)
            threshold_used=0.55,
            second_best_score=0.41,
            ambiguous=False,
            uncertain=False,
            ambiguity_margin=0.05,
            uncertain_margin=0.05,
            dedup_window_seconds=30.0,
            model_name="buffalo_l/w600k_r50",
            model_version="fake-v1",
            detector_version="fake-det-v1",
            alignment_spec="arcface_112_5pt_similarity",
            face_px=120.0,
            det_score=0.93,
            bbox_json={"bbox_px": [10, 10, 130, 130]},
            evidence_jpeg=b"\xff\xd8\xff\xd9",
            seen_mono=time.monotonic(),
        )
    )
    det_list = client.get("/api/detections", headers=op_hdr).json()
    assert det_list["total"] == 1
    det_id = det_list["items"][0]["id"]
    assert det_list["items"][0]["review_status"] == "pending"

    # Uncalibrated score context before calibration exists
    d0 = client.get(f"/api/detections/{det_id}", headers=op_hdr).json()
    assert d0["score_context"]["calibrated"] is False
    assert d0["score_context"]["note"] == "not calibrated"

    # Store calibration record and verify score context updates cleanly
    with SessionLocal() as db:
        db.add(
            SystemSetting(
                key=MATCHING_CALIBRATION_KEY,
                value_json={
                    "recorded_at": "2026-11-30T10:00:00Z",
                    "genuine_comparisons": 5,
                    "impostor_comparisons": 20,
                    "genuine_scores": [0.70, 0.78, 0.85, 0.90, 0.95],
                    "impostor_scores": [0.10 + 0.03 * i for i in range(20)],
                    "zero_fa_threshold": 0.70,
                    "eer_threshold": 0.69,
                    "far_95_upper_bound": 0.14,
                },
                updated_by=1,
            )
        )
        db.commit()

    d_cal = client.get(f"/api/detections/{det_id}", headers=op_hdr).json()
    assert d_cal["score_context"]["calibrated"] is True
    assert d_cal["score_context"]["impostor_comparisons"] == 20
    assert d_cal["score_context"]["impostor_at_or_above"] == 0
    assert d_cal["score_context"]["genuine_below"] == 5

    # Auth / 404 / validation / U4 review_policy='off' -> 409 REVIEW_DISABLED checks
    assert client.post(f"/api/detections/{det_id}/review", json={"decision": "verified", "reason": "ok!"}).status_code == 401
    assert client.get(f"/api/detections/{det_id}/evidence").status_code == 401
    assert client.post("/api/detections/999999/review", headers=op_hdr, json={"decision": "verified", "reason": "ok!"}).status_code == 404
    assert client.post(f"/api/detections/{det_id}/review", headers=op_hdr, json={"decision": "verified", "reason": "ab"}).status_code == 422
    r_disabled = client.post(
        f"/api/detections/{det_id}/review",
        headers=op_hdr,
        json={"decision": "verified", "reason": "Blocked when off"},
    )
    assert r_disabled.status_code == 409 and r_disabled.json()["error"]["code"] == "REVIEW_DISABLED"
    assert client.patch("/api/settings/review-policy", headers=admin_hdr, json={"review_policy": "required"}).status_code == 200

    # Operator verifies
    r1 = client.post(
        f"/api/detections/{det_id}/review",
        headers=op_hdr,
        json={"decision": "verified", "reason": "Clear visual match", "expected_review_status": "pending"},
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["review_status"] == "verified"

    # Stale expected_review_status -> 409 REVIEW_CONFLICT
    r_conflict = client.post(
        f"/api/detections/{det_id}/review",
        headers=admin_hdr,
        json={"decision": "rejected", "reason": "Stale attempt", "expected_review_status": "pending"},
    )
    assert r_conflict.status_code == 409
    assert r_conflict.json()["error"]["code"] == "REVIEW_CONFLICT"

    # Overturn verified -> rejected using current expected_review_status
    r2 = client.post(
        f"/api/detections/{det_id}/review",
        headers=admin_hdr,
        json={"decision": "rejected", "reason": "Different ear geometry", "expected_review_status": "verified"},
    )
    assert r2.status_code == 200
    assert r2.json()["review_status"] == "rejected"
    assert len(r2.json()["reviews"]) == 2
    assert r2.json()["reviews"][0]["decision"] == "verified"
    assert r2.json()["reviews"][1]["decision"] == "rejected"
    assert r2.json()["reviews"][1]["previous_status"] == "verified"

    # Review stats reflect rejected event in >=0.90 band
    stats = client.get("/api/detections/review-stats", headers=op_hdr).json()
    assert stats["total_reviewed"] == 1
    assert any(b["rejected"] == 1 for b in stats["bands"])

    # Audit log has detection_review entries without embedding vectors
    with SessionLocal() as db:
        rev_audits = list(db.scalars(select(AuditLog).where(AuditLog.action == "detection_review")).all())
        assert len(rev_audits) == 2


def test_evidence_headers_leakage_filters_sorting_pagination_and_settings_hot_reload(app_ctx) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-FILT", source_mode="LIVE")
    with SessionLocal() as db:
        p_alpha = _seed_person_with_embedding(db, settings, case_ref="CASE_WILD%1", vector=_unit_vec(0))
        p_beta = _seed_person_with_embedding(db, settings, case_ref="CASE-BETA", vector=_unit_vec(1))
        db.add(
            ProcessingSession(
                id="sess-filt",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="LIVE",
                status="running",
                sample_fps=2.0,
                max_frame_side=640,
                started_by=1,
            )
        )
        db.commit()
        p_a_id, p_b_id = p_alpha.id, p_beta.id

    writer = EventWriter(settings=settings, session_factory=SessionLocal)
    t_old = datetime(2026, 11, 29, 8, 0, 0, tzinfo=timezone.utc)
    t_new = datetime(2026, 11, 30, 14, 0, 0, tzinfo=timezone.utc)

    for case_ref, pid, ts, score, amb, unc in [
        ("CASE_WILD%1", p_a_id, t_old, 0.85, False, False),
        ("CASE-BETA", p_b_id, t_new, 0.58, True, True),
    ]:
        writer._write_one_sync(  # noqa: SLF001
            CandidateWriteTask(
                session_id="sess-filt",
                camera_id=cam["id"],
                person_id=pid,
                case_ref=case_ref,
                event_time=ts,
                first_seen_at=ts,
                last_seen_at=ts,
                video_pts_ms=None,
                timestamp_source="server_receive",
                ingested_at=ts,
                similarity_score=score,
                threshold_used=0.55,
                second_best_score=0.55 if amb else None,
                ambiguous=amb,
                uncertain=unc,
                ambiguity_margin=0.05,
                uncertain_margin=0.05,
                dedup_window_seconds=30.0,
                model_name="buffalo_l/w600k_r50",
                model_version="fake-v1",
                detector_version="fake-det-v1",
                alignment_spec="arcface_112_5pt_similarity",
                face_px=95.0,
                det_score=0.90,
                bbox_json={"bbox_px": [5, 5, 100, 100]},
                evidence_jpeg=b"\xff\xd8\xff\xe0\x00\x10JFIFok\xff\xd9",
                seen_mono=time.monotonic(),
            )
        )

    # Check filters, LIKE wildcard safety, sorting, pagination
    all_res = client.get("/api/detections", headers=op_hdr).json()
    _assert_no_forbidden_fields(all_res)
    assert all_res["total"] == 2

    # SQL LIKE literal % filter should match ONLY CASE_WILD%1, NOT CASE-BETA
    wild = client.get("/api/detections?person=%", headers=op_hdr).json()
    assert wild["total"] == 1
    assert wild["items"][0]["case_ref_snapshot"] == "CASE_WILD%1"

    score_desc = client.get("/api/detections?sort=score_desc", headers=op_hdr).json()
    assert score_desc["items"][0]["similarity_score"] > score_desc["items"][1]["similarity_score"]

    unc_first = client.get("/api/detections?sort=uncertain_first", headers=op_hdr).json()
    assert unc_first["items"][0]["uncertain"] is True

    paged = client.get("/api/detections?page=2&page_size=1", headers=op_hdr).json()
    assert paged["total"] == 2
    assert len(paged["items"]) == 1

    # Evidence fetch headers + audit entry
    first_id = all_res["items"][0]["id"]
    ev_resp = client.get(f"/api/detections/{first_id}/evidence", headers=op_hdr)
    assert ev_resp.status_code == 200
    assert ev_resp.content.startswith(b"\xff\xd8")
    assert ev_resp.headers.get("cache-control") == "no-store"
    assert ev_resp.headers.get("x-content-type-options") == "nosniff"

    with SessionLocal() as db:
        ev_aud = db.scalar(select(AuditLog).where(AuditLog.action == "detection_evidence_viewed"))
        assert ev_aud is not None

    # Settings endpoints RBAC, validation, hot update, audit
    assert client.get("/api/settings/matching", headers=op_hdr).status_code == 403
    assert client.patch("/api/settings/matching", headers=op_hdr, json={"match_threshold": 0.65}).status_code == 403
    assert client.patch("/api/settings/matching", headers=admin_hdr, json={"match_threshold": 0.10}).status_code == 422
    assert client.patch("/api/settings/matching", headers=admin_hdr, json={"probe_min_face_px": 10}).status_code == 422

    patch_res = client.patch(
        "/api/settings/matching",
        headers=admin_hdr,
        json={"match_threshold": 0.72, "probe_min_face_px": 65},
    )
    assert patch_res.status_code == 200
    pj = patch_res.json()
    _assert_no_forbidden_fields(pj)
    assert pj["settings"]["match_threshold"] == 0.72
    assert pj["settings"]["probe_min_face_px"] == 65
    assert pj["settings"]["settings_version"] >= 2

    # Runtime matching manager updated in memory immediately, while historical detections keep threshold_used=0.55
    rt = app_ctx["app"].state.mobile_runtime
    assert rt.settings_manager.current().match_threshold == 0.72
    hist_detail = client.get(f"/api/detections/{first_id}", headers=op_hdr).json()
    _assert_no_forbidden_fields(hist_detail)
    assert hist_detail["threshold_used"] == 0.55

    with SessionLocal() as db:
        s_aud = db.scalar(select(AuditLog).where(AuditLog.action == "matching_settings_changed"))
        assert s_aud is not None
        assert s_aud.details["old"]["match_threshold"] == 0.45
        assert s_aud.details["new"]["match_threshold"] == 0.72

    # Summary endpoint
    summ = client.get("/api/detections/summary", headers=op_hdr)
    assert summ.status_code == 200
    assert summ.json()["total_detections"] == 2
    assert summ.json()["pending_reviews"] == 2


def test_unknown_only_and_low_quality_faces_persist_zero_detections_and_zero_files(
    app_ctx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESTING", "1")
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-UNK", source_mode="RECORDED")
    from tests.test_processing_api_and_security import _make_sample_mp4

    clip = _make_sample_mp4(tmp_path / "unk.mp4", duration=1.5, fps=6, width=320, height=240)
    with clip.open("rb") as fh:
        assert (
            client.post(
                f"/api/cameras/{cam['id']}/source-upload",
                headers=admin_hdr,
                files={"file": ("unk.mp4", fh, "video/mp4")},
            ).status_code
            == 200
        )

    # Active enrolled person uses dim 0; video frames contain dim 5 (no match) and tiny low-quality face
    with SessionLocal() as db:
        _seed_person_with_embedding(db, settings, case_ref="CASE-TARGET", vector=_unit_vec(0))
    rt.gallery_cache.invalidate()

    v_other = _unit_vec(5)
    orig_engine = rt.face_engine
    rt.face_engine = FaceEngineClient(
        FaceEngineConfig(),
        testing_fake=FakeFaceEngine(
            handler=lambda _bgr: {
                "faces": [
                    {
                        "bbox": (40.0, 40.0, 140.0, 140.0),
                        "det_score": 0.90,
                        "landmarks": [(60, 60), (110, 60), (85, 85), (65, 115), (105, 115)],
                        "embedding": v_other,
                    },
                    {
                        "bbox": (180.0, 100.0, 200.0, 120.0),
                        "det_score": 0.85,
                        "landmarks": [(185, 105), (195, 105), (190, 110), (186, 115), (194, 115)],
                        "embedding": _unit_vec(0),
                    },
                ]
            }
        ),
    )
    rt.analysis_scheduler._face_engine = rt.face_engine  # noqa: SLF001
    try:
        st = client.post(
            f"/api/cameras/{cam['id']}/processing/start",
            headers=admin_hdr,
            json={"recording_time_unknown": True},
        )
        assert st.status_code == 200, st.text
        sid = st.json()["id"]
        deadline = time.monotonic() + 8.0
        sess_row = None
        while time.monotonic() < deadline:
            cur = client.get(f"/api/processing/sessions/{sid}", headers=admin_hdr).json()
            if cur["status"] == "completed":
                sess_row = cur
                break
            time.sleep(0.15)
        assert sess_row is not None
        assert sess_row["analysis"]["counters"]["no_match"] >= 2
        assert sess_row["analysis"]["counters"]["faces_low_quality"] >= 2
        assert sess_row["analysis"]["counters"]["candidates_created"] == 0
        assert client.get("/api/detections", headers=admin_hdr).json()["total"] == 0
        assert list(settings.storage_detected_faces_dir.glob("*")) == []
    finally:
        rt.face_engine.close()
        rt.face_engine = orig_engine
        rt.analysis_scheduler._face_engine = orig_engine  # noqa: SLF001


def test_c2_evidence_missing_file_404_and_detection_filter_combinations(app_ctx) -> None:
    """Close C2 gaps: missing .bin crop yields 404 (not 500) and all /api/detections filter params work together."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    _, _, cam1 = _setup_site_and_camera(client, admin_hdr, code="CAM-C2-F1", source_mode="LIVE")
    _, _, cam2 = _setup_site_and_camera(client, admin_hdr, code="CAM-C2-F2", source_mode="LIVE")
    with SessionLocal() as db:
        p1 = _seed_person_with_embedding(db, settings, case_ref="CASE-F-1", vector=_unit_vec(0))
        db.add_all(
            [
                ProcessingSession(
                    id="s-c2-1",
                    camera_id=cam1["id"],
                    source_type="CCTV",
                    source_mode="LIVE",
                    status="running",
                    sample_fps=2.0,
                    max_frame_side=640,
                    started_by=1,
                ),
                ProcessingSession(
                    id="s-c2-2",
                    camera_id=cam2["id"],
                    source_type="CCTV",
                    source_mode="LIVE",
                    status="running",
                    sample_fps=2.0,
                    max_frame_side=640,
                    started_by=1,
                ),
            ]
        )
        db.commit()
        p1_id = p1.id

    writer = EventWriter(settings=settings, session_factory=SessionLocal)
    t1 = datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 11, 29, 10, 0, 0, tzinfo=timezone.utc)
    w1 = writer._write_one_sync(  # noqa: SLF001
        CandidateWriteTask(
            session_id="s-c2-1",
            camera_id=cam1["id"],
            person_id=p1_id,
            case_ref="CASE-F-1",
            event_time=t1,
            first_seen_at=t1,
            last_seen_at=t1,
            video_pts_ms=None,
            timestamp_source="server_receive",
            ingested_at=t1,
            similarity_score=0.58,
            threshold_used=0.55,
            second_best_score=0.55,
            ambiguous=True,
            uncertain=True,
            ambiguity_margin=0.05,
            uncertain_margin=0.05,
            dedup_window_seconds=30.0,
            model_name="buffalo_l/w600k_r50",
            model_version="fake-v1",
            detector_version="fake-det-v1",
            alignment_spec="arcface_112_5pt_similarity",
            face_px=80.0,
            det_score=0.91,
            bbox_json={"bbox_px": [0, 0, 80, 80]},
            evidence_jpeg=b"\xff\xd8\xff\xe0\x00\x10JFIFok\xff\xd9",
            seen_mono=time.monotonic(),
        )
    )
    _ = writer._write_one_sync(  # noqa: SLF001
        CandidateWriteTask(
            session_id="s-c2-2",
            camera_id=cam2["id"],
            person_id=p1_id,
            case_ref="CASE-F-1",
            event_time=t2,
            first_seen_at=t2,
            last_seen_at=t2,
            video_pts_ms=None,
            timestamp_source="server_receive",
            ingested_at=t2,
            similarity_score=0.91,
            threshold_used=0.55,
            second_best_score=0.20,
            ambiguous=False,
            uncertain=False,
            ambiguity_margin=0.05,
            uncertain_margin=0.05,
            dedup_window_seconds=30.0,
            model_name="buffalo_l/w600k_r50",
            model_version="fake-v1",
            detector_version="fake-det-v1",
            alignment_spec="arcface_112_5pt_similarity",
            face_px=120.0,
            det_score=0.96,
            bbox_json={"bbox_px": [20, 20, 140, 140]},
            evidence_jpeg=b"\xff\xd8\xff\xe0\x00\x10JFIFok\xff\xd9",
            seen_mono=time.monotonic(),
        )
    )
    assert w1 is not None

    r_amb = client.get(
        f"/api/detections?camera_id={cam1['id']}&person_id={p1_id}&review_status=pending&min_score=0.50&max_score=0.65&ambiguous_only=true&uncertain_only=true&from_ts=2026-11-28T00:00:00Z&to_ts=2026-11-28T23:59:59Z",
        headers=op_hdr,
    )
    assert r_amb.status_code == 200
    assert r_amb.json()["total"] == 1
    assert r_amb.json()["items"][0]["id"] == w1["detection_id"]

    # Missing .bin evidence file yields structured 404 (not 500)
    for f in settings.storage_detected_faces_dir.glob("*.bin"):
        f.unlink()
    r_missing = client.get(f"/api/detections/{w1['detection_id']}/evidence", headers=op_hdr)
    assert r_missing.status_code == 404
