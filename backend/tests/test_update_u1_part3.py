from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import io
import math

import numpy as np
from PIL import Image
from pypdf import PdfReader
import pytest
from sqlalchemy import select

from app.database.base import utc_now
from app.models.biometric import Person
from app.models.camera import Camera, MediaObject
from app.models.detection import Detection
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.models.user import User
from app.services.analysis.event_writer import CandidateWriteTask, EventWriter
from app.services.analysis.gallery_cache import GallerySnapshot
from app.services.analysis.matcher import match_probe_against_gallery
from app.services.frame_hub import FramePreviewHub
from app.storage import build_media_store
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec


def _fake_jpeg_bytes() -> bytes:
    img = Image.new("RGB", (64, 64), (40, 120, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _make_candidate_task(
    *,
    session_id: str,
    camera_id: int,
    person_id: int,
    case_ref: str,
    event_time: datetime | None,
    video_pts_ms: float | None,
    seen_mono: float,
    source_mode: str,
    local_track_id: int | None,
    score: float = 0.78,
    uncertain: bool = False,
    ambiguous: bool = False,
    ev_jpeg: bytes = b"",
) -> CandidateWriteTask:
    return CandidateWriteTask(
        session_id=session_id,
        camera_id=camera_id,
        person_id=person_id,
        case_ref=case_ref,
        event_time=event_time,
        first_seen_at=event_time,
        last_seen_at=event_time,
        video_pts_ms=video_pts_ms,
        timestamp_source="recording_start_plus_pts" if event_time is not None else "recording_clock_unknown",
        ingested_at=utc_now(),
        similarity_score=score,
        threshold_used=0.55,
        second_best_score=0.20,
        ambiguous=ambiguous,
        uncertain=uncertain,
        ambiguity_margin=0.05,
        uncertain_margin=0.05,
        dedup_window_seconds=30.0,
        model_name="buffalo_l/w600k_r50",
        model_version="buffalo_l-fake00000001",
        detector_version="scrfd_10g",
        alignment_spec="arcface_112_5pt_similarity",
        face_px=96.0,
        det_score=0.92,
        bbox_json={"bbox_px": [10, 10, 106, 106], "bbox_norm": [0.1, 0.1, 0.4, 0.5]},
        evidence_jpeg=ev_jpeg or _fake_jpeg_bytes(),
        seen_mono=seen_mono,
        source_mode=source_mode,
        local_track_id=local_track_id,
        track_started_at=event_time,
        track_last_seen_at=event_time,
        track_first_pts_ms=video_pts_ms,
        track_last_pts_ms=video_pts_ms,
        track_frame_count=1,
        track_event_max_seconds=600.0,
    )


def test_uncertain_margin_classification_and_overlay_suppresses_names(app_ctx) -> None:
    meta = {
        "model_name": "buffalo_l/w600k_r50",
        "model_version": "fake-v1",
        "dimension": 512,
        "alignment_spec": "arcface_112_5pt_similarity",
        "embedding_normalization": "l2",
    }
    vec_a = _unit_vec(0)
    snap = GallerySnapshot(
        version=1,
        model_meta=meta,
        dimension=512,
        matrix=np.stack([vec_a]).astype(np.float32),
        person_ids=(1,),
        case_refs=("CASE-CERT",),
        display_names=("Alice Confident",),
        size=1,
        excluded_incompatible=0,
        excluded_inactive=0,
        fingerprint=(),
    )

    # Probe with cosine similarity ~0.57 (above 0.55 threshold, below 0.55 + 0.05 = 0.60)
    probe_unc = _unit_vec(0, second_idx=3, ratio=math.sqrt((1.0 / (0.57 ** 2)) - 1.0))
    out_unc = match_probe_against_gallery(
        probe_vec=probe_unc,
        probe_meta=meta,
        gallery=snap,
        match_threshold=0.55,
        ambiguity_margin=0.05,
        uncertain_margin=0.05,
    )
    assert out_unc.kind == "candidate"
    assert 0.55 <= float(out_unc.similarity_score or 0) < 0.60
    assert out_unc.uncertain is True
    assert out_unc.ambiguous is False

    # Probe with cosine similarity ~0.62 (above 0.60, not ambiguous)
    probe_conf = _unit_vec(0, second_idx=3, ratio=math.sqrt((1.0 / (0.62 ** 2)) - 1.0))
    out_conf = match_probe_against_gallery(
        probe_vec=probe_conf,
        probe_meta=meta,
        gallery=snap,
        match_threshold=0.55,
        ambiguity_margin=0.05,
        uncertain_margin=0.05,
    )
    assert out_conf.kind == "candidate"
    assert float(out_conf.similarity_score or 0) >= 0.60
    assert out_conf.uncertain is False

    # Overlay personalization: biometric viewer with show_names=True sees name ONLY for confident candidate, NEVER for uncertain
    personalized = FramePreviewHub._personalize_analysis_payload(
        {
            "type": "analysis_result",
            "faces": [
                {
                    "bbox_norm": [0.1, 0.1, 0.3, 0.3],
                    "kind": "uncertain",
                    "score": 0.57,
                    "uncertain": True,
                    "ambiguous": False,
                    "_candidate_display_name": "Should Never Appear",
                    "_candidate_person_ref": "CASE-CERT",
                },
                {
                    "bbox_norm": [0.4, 0.1, 0.7, 0.3],
                    "kind": "candidate",
                    "score": 0.62,
                    "uncertain": False,
                    "ambiguous": False,
                    "_candidate_display_name": "Alice Confident",
                    "_candidate_person_ref": "CASE-CERT",
                },
            ],
        },
        can_view_biometric=True,
        overlay_cfg={"show_names": True, "show_landmarks": False},
    )
    unc_face, conf_face = personalized["faces"]
    assert unc_face["kind"] == "uncertain"
    assert unc_face["label"] is None
    assert unc_face["person_ref"] is None
    assert conf_face["kind"] == "candidate"
    assert conf_face["label"] == "Alice Confident"
    assert conf_face["person_ref"] == "CASE-CERT"


def test_continuous_60s_appearance_1fps_and_2fps_with_tracker_fragmentation_dedups_to_one_detection(app_ctx) -> None:
    settings = app_ctx["settings"]
    SessionLocal = app_ctx["SessionLocal"]
    client = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-60S", source_type="CCTV", source_mode="RECORDED")
    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        assert admin_user is not None
        person = _seed_person_with_embedding(
            db,
            settings,
            case_ref="CASE-60S-A",
            display_name="Continuous Person",
            vector=_unit_vec(0),
        )
        sess_1fps = ProcessingSession(
            id="sess-60s-1fps",
            camera_id=cam["id"],
            source_type="CCTV",
            source_mode="RECORDED",
            status="running",
            sample_fps=1.0,
            max_frame_side=960,
            playback_speed="1.0",
            started_by=admin_user.id,
            recording_started_at=datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc),
            recording_time_unknown=False,
        )
        db.add(sess_1fps)
        db.commit()
        person_id = int(person.id)
        admin_user_id = int(admin_user.id)

    ev_bytes = _fake_jpeg_bytes()
    writer = EventWriter(settings=settings, session_factory=SessionLocal)
    base_t = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)

    # 1 fps for 60s with tracker fragmentation every 15s (track 1 -> 2 -> 3 -> 4)
    results_1fps = []
    for sec in range(60):
        frag_track_id = (sec // 15) + 1
        res = writer._write_one_sync(
            _make_candidate_task(
                session_id="sess-60s-1fps",
                camera_id=cam["id"],
                person_id=person_id,
                case_ref="CASE-60S-A",
                event_time=base_t + timedelta(seconds=sec),
                video_pts_ms=float(sec * 1000),
                seen_mono=100.0 + float(sec),
                source_mode="RECORDED",
                local_track_id=frag_track_id,
                ev_jpeg=ev_bytes,
            )
        )
        results_1fps.append(res)

    assert len({r["detection_id"] for r in results_1fps}) == 1
    assert [r["sighting_count"] for r in results_1fps] == list(range(1, 61))

    with SessionLocal() as db:
        s1 = db.get(ProcessingSession, "sess-60s-1fps")
        assert s1 is not None
        s1.status = "completed"
        s1.ended_at = utc_now()
        sess_2fps = ProcessingSession(
            id="sess-60s-2fps",
            camera_id=cam["id"],
            source_type="CCTV",
            source_mode="RECORDED",
            status="running",
            sample_fps=2.0,
            max_frame_side=960,
            playback_speed="1.0",
            started_by=admin_user_id,
            recording_time_unknown=True,
        )
        db.add(sess_2fps)
        db.commit()

    # 2 fps for 60s with Unknown clock (event_time=None, PTS only) and tracker fragmentation every 10s
    results_2fps = []
    for idx in range(120):
        pts_ms = float(idx * 500)
        frag_track_id = (idx // 20) + 1
        res = writer._write_one_sync(
            _make_candidate_task(
                session_id="sess-60s-2fps",
                camera_id=cam["id"],
                person_id=person_id,
                case_ref="CASE-60S-A",
                event_time=None,
                video_pts_ms=pts_ms,
                seen_mono=500.0 + (idx * 0.5),
                source_mode="RECORDED",
                local_track_id=frag_track_id,
                ev_jpeg=ev_bytes,
            )
        )
        results_2fps.append(res)

    assert len({r["detection_id"] for r in results_2fps}) == 1
    assert results_2fps[0]["detection_id"] != results_1fps[0]["detection_id"]  # distinct RECORDED sessions never merge
    assert [r["sighting_count"] for r in results_2fps] == list(range(1, 121))

    with SessionLocal() as db:
        dets = list(db.scalars(select(Detection).where(Detection.person_id == person_id).order_by(Detection.id.asc())).all())
        assert len(dets) == 2
        assert dets[0].sighting_count == 60
        assert dets[1].sighting_count == 120


def test_source_labels_recorded_toast_suppression_latest_detections_video_availability_and_reports(app_ctx) -> None:
    settings = app_ctx["settings"]
    SessionLocal = app_ctx["SessionLocal"]
    client = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")
    assert client.patch("/api/settings/review-policy", headers=admin_hdr, json={"review_policy": "required"}).status_code == 200

    _, _, cam_live_cctv = _setup_site_and_camera(client, admin_hdr, code="CAM-L-CCTV", source_type="CCTV", source_mode="LIVE")
    _, _, cam_live_mob = _setup_site_and_camera(client, admin_hdr, code="CAM-L-MOB", source_type="MOBILE", source_mode="LIVE")
    _, _, cam_rec_cctv = _setup_site_and_camera(client, admin_hdr, code="CAM-R-CCTV", source_type="CCTV", source_mode="RECORDED")
    _, _, cam_rec_mob = _setup_site_and_camera(client, admin_hdr, code="CAM-R-MOB", source_type="MOBILE", source_mode="RECORDED")

    store = build_media_store(settings)
    vid_cctv_stored = store.put_bytes("video", b"fake-mp4-cctv", ext="mp4")
    vid_mob_stored = store.put_bytes("video", b"fake-mp4-mob", ext="mp4")

    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        assert admin_user is not None
        person = _seed_person_with_embedding(
            db,
            settings,
            case_ref="CASE-SRC-4",
            display_name="Four Source Subject",
            vector=_unit_vec(1),
        )
        m_cctv = MediaObject(
            storage_key=vid_cctv_stored.storage_key,
            media_type="video",
            mime_type="video/mp4",
            size_bytes=vid_cctv_stored.size_bytes,
            checksum=vid_cctv_stored.checksum,
            original_filename="gate_clip.mp4",
            title="Gate Morning Clip",
            duration_seconds=12.0,
            is_encrypted=False,
            is_active=True,
            created_at=utc_now(),
        )
        m_mob = MediaObject(
            storage_key=vid_mob_stored.storage_key,
            media_type="video",
            mime_type="video/mp4",
            size_bytes=vid_mob_stored.size_bytes,
            checksum=vid_mob_stored.checksum,
            original_filename="phone_clip.mp4",
            title="Phone Walk Clip",
            duration_seconds=10.0,
            is_encrypted=False,
            is_active=True,
            created_at=utc_now(),
        )
        db.add_all([m_cctv, m_mob])
        db.flush()

        s_lc = ProcessingSession(
            id="sess-lc", camera_id=cam_live_cctv["id"], source_type="CCTV", source_mode="LIVE",
            status="running", sample_fps=2.0, max_frame_side=960, playback_speed="1.0", started_by=admin_user.id, recording_time_unknown=False,
        )
        s_lm = ProcessingSession(
            id="sess-lm", camera_id=cam_live_mob["id"], source_type="MOBILE", source_mode="LIVE",
            status="running", sample_fps=2.0, max_frame_side=960, playback_speed="1.0", started_by=admin_user.id, recording_time_unknown=False,
        )
        s_rc = ProcessingSession(
            id="sess-rc", camera_id=cam_rec_cctv["id"], source_type="CCTV", source_mode="RECORDED",
            upload_media_id=m_cctv.id,
            status="completed", sample_fps=2.0, max_frame_side=960, playback_speed="1.0", started_by=admin_user.id, recording_time_unknown=False,
        )
        s_rm = ProcessingSession(
            id="sess-rm", camera_id=cam_rec_mob["id"], source_type="MOBILE", source_mode="RECORDED",
            upload_media_id=m_mob.id,
            status="completed", sample_fps=2.0, max_frame_side=960, playback_speed="1.0", started_by=admin_user.id, recording_time_unknown=False,
        )
        db.add_all([s_lc, s_lm, s_rc, s_rm])
        db.commit()
        person_id = int(person.id)
        m_mob_id = int(m_mob.id)
        m_mob_key = vid_mob_stored.storage_key

    writer = EventWriter(settings=settings, session_factory=SessionLocal)
    t0 = datetime(2026, 12, 2, 9, 0, 0, tzinfo=timezone.utc)
    ev_jpeg = _fake_jpeg_bytes()
    specs = [
        ("sess-lc", cam_live_cctv["id"], "LIVE", t0, False),
        ("sess-lm", cam_live_mob["id"], "LIVE", t0 + timedelta(seconds=20), False),
        ("sess-rc", cam_rec_cctv["id"], "RECORDED", t0 + timedelta(seconds=40), True),
        ("sess-rm", cam_rec_mob["id"], "RECORDED", t0 + timedelta(seconds=60), True),
    ]
    created_res = []
    for idx, (sid, cid, smode, ev_t, expect_suppress) in enumerate(specs, start=1):
        res = writer._write_one_sync(
            _make_candidate_task(
                session_id=sid,
                camera_id=cid,
                person_id=person_id,
                case_ref="CASE-SRC-4",
                event_time=ev_t,
                video_pts_ms=float(idx * 1000) if smode == "RECORDED" else None,
                seen_mono=10.0 + idx,
                source_mode=smode,
                local_track_id=idx,
                ev_jpeg=ev_jpeg,
            )
        )
        assert res["detection_ws_payload"]["suppress_live_toast"] is expect_suppress
        assert res["alert_ws_payload"]["alert"]["suppress_live_toast"] is expect_suppress
        created_res.append(res)

    # Recorded detections MUST still create Alert rows in DB, flagged suppress_live_toast=True
    alerts_resp = client.get("/api/alerts?page_size=20", headers=op_hdr).json()
    assert len(alerts_resp["items"]) == 4
    by_cam_code = {al["camera_code"]: al for al in alerts_resp["items"]}
    assert by_cam_code["CAM-L-CCTV"]["source_label"] == "Live CCTV"
    assert by_cam_code["CAM-L-CCTV"]["suppress_live_toast"] is False
    assert by_cam_code["CAM-L-MOB"]["source_label"] == "Live mobile camera"
    assert by_cam_code["CAM-L-MOB"]["suppress_live_toast"] is False
    assert by_cam_code["CAM-R-CCTV"]["source_label"] == "Offline video (uploaded file)"
    assert by_cam_code["CAM-R-CCTV"]["suppress_live_toast"] is True
    assert by_cam_code["CAM-R-MOB"]["source_label"] == "Offline video (uploaded file)"
    assert by_cam_code["CAM-R-MOB"]["suppress_live_toast"] is True

    # GET /api/dashboard/latest-detections shares list_detections contract cleanly
    top_resp = client.get("/api/dashboard/latest-detections?limit=10", headers=op_hdr)
    assert top_resp.status_code == 200
    top_items = top_resp.json()["items"]
    assert len(top_items) == 4
    assert [it["camera_code_snapshot"] for it in top_items] == [
        "CAM-R-MOB",
        "CAM-R-CCTV",
        "CAM-L-MOB",
        "CAM-L-CCTV",
    ]
    labels_seen = {it["camera_code_snapshot"]: it["source_label"] for it in top_items}
    assert labels_seen == {
        "CAM-L-CCTV": "Live CCTV",
        "CAM-L-MOB": "Live mobile camera",
        "CAM-R-CCTV": "Offline video (uploaded file)",
        "CAM-R-MOB": "Offline video (uploaded file)",
    }

    # Check source filter and video availability before & after file deletion
    r_mob_only = client.get("/api/detections?source=recorded_mobile", headers=op_hdr).json()
    assert r_mob_only["total"] == 1
    mob_det = r_mob_only["items"][0]
    assert mob_det["source"]["label"] == "Offline video (uploaded file)"
    assert mob_det["source"]["video"]["media_id"] == m_mob_id
    assert mob_det["source"]["video"]["title"] == "Phone Walk Clip"
    assert mob_det["source"]["video"]["available"] is True

    r_live_only = client.get("/api/detections?source=live_cctv", headers=op_hdr).json()
    assert r_live_only["total"] == 1
    assert r_live_only["items"][0]["source"]["video"] is None
    assert client.get("/api/detections?source=bogus", headers=op_hdr).status_code == 422

    store.delete("video", m_mob_key)
    detail_after_del = client.get(f"/api/detections/{mob_det['id']}", headers=op_hdr).json()
    assert detail_after_del["source"]["video"]["available"] is False

    # Timeline & Reports JSON + CSV + PDF include human-readable source labels
    tl = client.get(f"/api/persons/{person_id}/timeline", headers=op_hdr).json()
    tl_labels = {v["camera_code"]: v["source_label"] for v in tl["visits"]}
    assert tl_labels == labels_seen

    rep_cam = client.get("/api/reports/camera", headers=op_hdr).json()
    assert {r["camera_code"]: r["source_label"] for r in rep_cam["rows"]} == labels_seen

    r_csv_person = client.post(
        "/api/reports/export",
        headers=admin_hdr,
        json={"report_type": "person", "filters": {"person_id": person_id}, "format": "csv", "reason_category": "audit"},
    )
    assert r_csv_person.status_code == 200
    csv_lines = [ln for ln in r_csv_person.content.decode("utf-8-sig").splitlines() if ln and not ln.startswith("#")]
    parsed = list(csv.reader(io.StringIO("\n".join(csv_lines))))
    src_col_idx = parsed[0].index("source_label")
    exported_sources = {row[src_col_idx] for row in parsed[1:] if row[src_col_idx]}
    assert exported_sources == set(labels_seen.values())

    r_pdf_fl = client.post(
        "/api/reports/export",
        headers=admin_hdr,
        json={"report_type": "first_last", "filters": {"person_ids": [person_id]}, "format": "pdf", "reason_category": "audit"},
    )
    assert r_pdf_fl.status_code == 200
    pdf_txt = "\n".join(pg.extract_text() for pg in PdfReader(io.BytesIO(r_pdf_fl.content)).pages)
    assert "Live CCTV" in pdf_txt
