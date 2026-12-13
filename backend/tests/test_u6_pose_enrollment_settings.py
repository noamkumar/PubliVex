from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from fractions import Fraction
import io
from pathlib import Path
import time
from typing import Any

import cv2
from fastapi.testclient import TestClient
import httpx
import numpy as np
from PIL import Image
import pytest
from sqlalchemy import select

from ai_engine.face_detection.detector import DetectedFace
from ai_engine.feature_extraction.pipeline import (
    QualityThresholds,
    compute_pose_metrics,
    compute_yaw_ratio,
    run_face_pipeline,
)
from ai_engine.worker import FaceEngineClient, FaceEngineConfig
from app.config import get_settings
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import MediaObject
from app.models.detection import Detection
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.services.analysis.event_writer import CandidateWriteTask, EventWriter
from app.services.analysis.settings_store import get_effective_review_policy
from app.services.analysis.tracker import TrackerConfig, WithinCameraTracker
from app.services.authorization_service import validate_operational_startup_gates
from app.services.person_service import _get_active_embeddings
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec
from tests.test_webrtc_integration import _gather_complete, _require_webrtc_imports
from tools.make_synthetic_multicam import _blank_background, _load_face_patch, _paste_patch, _write_clip

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "faces"


def _require_model_and_fixtures(*names: str) -> tuple[Path, dict[str, Path]]:
    base_settings = get_settings()
    model_pack_dir = base_settings.face_model_dir_path / "models" / base_settings.FACE_MODEL_NAME
    if not model_pack_dir.is_dir() or not list(model_pack_dir.glob("*.onnx")):
        pytest.skip(f"Missing InsightFace model pack in {model_pack_dir}")
    missing = [n for n in names if not (FIXTURES_DIR / n).is_file()]
    if missing:
        pytest.skip(f"Missing consenting-adult fixture(s) in {FIXTURES_DIR}: {', '.join(missing)}")
    return model_pack_dir, {n: FIXTURES_DIR / n for n in names}


def _sharp_portrait_rgb(width: int = 320, height: int = 320) -> np.ndarray:
    rng = np.random.default_rng(7)
    arr = rng.integers(55, 200, size=(height, width, 3), dtype=np.uint8)
    # High-frequency checkerboard pattern inside central face area for clean Laplacian sharpness > 50
    for y in range(60, 220, 4):
        for x in range(80, 240, 4):
            if ((x + y) // 4) % 2 == 0:
                arr[y : y + 4, x : x + 4] = (230, 210, 195)
            else:
                arr[y : y + 4, x : x + 4] = (95, 75, 65)
    return arr


def _perspective_yaw(img_bgr: np.ndarray, shift_frac: float) -> np.ndarray:
    h, w = img_bgr.shape[:2]
    src = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    dx = abs(shift_frac) * w * 0.22
    dy = abs(shift_frac) * h * 0.08
    if shift_frac >= 0:
        dst = np.float32([[dx, dy], [w - 1, 0], [w - 1, h - 1], [dx, h - 1 - dy]])
    else:
        dst = np.float32([[0, 0], [w - 1 - dx, dy], [w - 1 - dx, h - 1 - dy], [0, h - 1]])
    M = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(img_bgr, M, (w, h), borderMode=cv2.BORDER_REPLICATE)


def test_u6_roll_invariant_yaw_and_quality_tier_primary_preservation(app_ctx) -> None:
    """Verify roll-invariant yaw, sharp 56.9px medium provisional acceptance, 50px rejection, and primary ref ordering."""
    # Rolled 45 deg symmetric frontal landmarks must stay frontal rather than triggering mirror flip
    cos45 = np.cos(np.radians(45.0))
    sin45 = np.sin(np.radians(45.0))
    cx, cy = 150.0, 150.0
    base_pts = [(-30.0, -25.0), (30.0, -25.0), (0.0, 0.0), (-20.0, 28.0), (20.0, 28.0)]
    rolled_pts = [
        (cx + px * cos45 - py * sin45, cy + px * sin45 + py * cos45) for px, py in base_pts
    ]
    pose_rolled = compute_pose_metrics(rolled_pts)
    assert pose_rolled["yaw_ratio"] < 0.08, pose_rolled
    assert pose_rolled["pose_category"] == "frontal", pose_rolled
    assert compute_yaw_ratio(rolled_pts) < 0.08

    # Asymmetric three-quarter landmarks still classify accurately
    side_pts = [(110.0, 120.0), (168.0, 120.0), (156.0, 145.0), (118.0, 170.0), (158.0, 170.0)]
    pose_side = compute_pose_metrics(side_pts)
    assert pose_side["yaw_ratio"] >= 0.25, pose_side
    assert pose_side["pose_category"] in {"left_three_quarter", "right_three_quarter", "three_quarter", "left_profile", "right_profile", "profile"}

    # Pipeline quality tiers: 56.9px sharp side-angle = MEDIUM (accepted); 50.0px = LOW (rejected)
    rgb = _sharp_portrait_rgb(640, 480)
    thresholds = QualityThresholds()

    class _StubDetector:
        def __init__(self, px: float, det_score: float, lms: list[tuple[float, float]]) -> None:
            self._px = px
            self._det = det_score
            self._lms = lms

        def detect(self, _bgr: np.ndarray, **kwargs):
            w = float(self._px)
            h = float(self._px * 1.15)
            return [
                DetectedFace(
                    bbox=(100.0, 100.0, 100.0 + w, 100.0 + h),
                    det_score=self._det,
                    landmarks=self._lms,
                    face_px=w,
                    area=w * h,
                )
            ]

    class _StubRecognizer:
        def align_and_extract(self, bgr: np.ndarray, _lms) -> tuple[np.ndarray, np.ndarray]:
            patch = bgr[80:192, 100:212]
            aligned = np.ascontiguousarray(patch) if patch.shape[:2] == (112, 112) else cv2.resize(bgr, (112, 112))
            return aligned, _unit_vec(12)

    meta = {"model_name": "buffalo_l/w600k_r50", "model_version": "v1", "dimension": 512}
    res_med = run_face_pipeline(
        bgr_image=cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR),
        detector=_StubDetector(56.9, 0.702, [(112.0, 122.0), (144.0, 122.0), (138.0, 138.0), (116.0, 152.0), (142.0, 152.0)]),
        recognizer=_StubRecognizer(),
        thresholds=thresholds,
        model_meta=meta,
    )
    assert res_med["can_enroll"] is True, res_med.get("hard_failures")
    assert res_med["quality_summary"]["quality_tier"] == "medium"
    assert res_med["quality_summary"]["recommended_role"] in {"provisional", "supplementary"}

    res_low = run_face_pipeline(
        bgr_image=cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR),
        detector=_StubDetector(50.0, 0.85, [(112.0, 122.0), (138.0, 122.0), (125.0, 136.0), (116.0, 148.0), (134.0, 148.0)]),
        recognizer=_StubRecognizer(),
        thresholds=thresholds,
        model_meta=meta,
    )
    assert res_low["can_enroll"] is False
    assert res_low["quality_summary"]["quality_tier"] == "low"
    assert any(hf["code"] == "FACE_TOO_SMALL" for hf in res_low["hard_failures"])

    # Primary reference preservation: a later MEDIUM side photo must NOT displace an earlier HIGH frontal primary
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    with SessionLocal() as db:
        person = _seed_person_with_embedding(db, settings, case_ref="CASE-U6-ORD", display_name="Order Subject")
        db.flush()
        high_emb = person.embeddings[0]
        high_emb.det_score = 0.95
        high_emb.quality_json = {
            "quality_tier": "high",
            "pose_category": "frontal",
            "yaw_ratio": 0.03,
            "face_px": 135.0,
            "sharpness_laplacian": 110.0,
        }
        src_mo = db.get(MediaObject, high_emb.source_media_id)
        mo2 = MediaObject(
            media_type=src_mo.media_type,
            storage_key=f"{src_mo.storage_key}.u6med",
            mime_type=src_mo.mime_type,
            checksum="u6-ord-med-2-sha256",
            size_bytes=512,
            is_encrypted=True,
            is_active=True,
            delete_state="active",
        )
        db.add(mo2)
        db.flush()
        med_emb = FaceEmbedding(
            person_id=person.id,
            vector_data=high_emb.vector_data,
            dimension=512,
            model_name=high_emb.model_name,
            model_version=high_emb.model_version,
            detector_name=high_emb.detector_name,
            detector_version=high_emb.detector_version,
            alignment_spec=high_emb.alignment_spec,
            det_score=0.71,
            bbox_json={"x": 0.2, "y": 0.2, "w": 0.1, "h": 0.12},
            quality_json={
                "quality_tier": "medium",
                "pose_category": "left_three_quarter",
                "yaw_ratio": 0.42,
                "face_px": 57.0,
                "sharpness_laplacian": 85.0,
            },
            source_media_id=mo2.id,
            enrolled_by=high_emb.enrolled_by,
            authorization_confirmed=True,
            is_active=True,
        )
        db.add(med_emb)
        db.commit()
        db.refresh(person)
        ordered = _get_active_embeddings(person)
        assert len(ordered) == 2
        assert ordered[0].id == high_emb.id


def test_u6_settings_threshold_decoupling_uncertain_only_triage_and_no_silent_caps(app_ctx, tmp_path: Path) -> None:
    """Presets never drop match_threshold below 0.55; max_frame_side isn't silently 640-clamped; uncertain_only triages safely."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    # Raise custom match_threshold to 0.66, then switch to cctv_relaxed -> custom threshold must stay >= 0.66 (never drops to 0.45!)
    assert (
        client.patch(
            "/api/settings/matching",
            headers=admin_hdr,
            json={"match_threshold": 0.66},
        ).status_code
        == 200
    )
    sw = client.patch(
        "/api/settings/matching",
        headers=admin_hdr,
        json={"match_profile": "cctv_relaxed"},
    )
    assert sw.status_code == 200, sw.text
    s_json = sw.json()["settings"]
    assert s_json["match_threshold"] >= 0.66
    assert s_json["probe_min_face_px"] == 32
    assert s_json["det_size"] == 960
    assert s_json["max_frame_side"] == 1920

    # Reset cleanly to balanced defaults and enable uncertain_only review policy in demo mode
    upd = client.patch(
        "/api/settings/matching",
        headers=admin_hdr,
        json={
            "match_profile": "balanced",
            "match_threshold": 0.55,
            "det_size": 800,
            "max_frame_side": 1280,
            "review_policy": "uncertain_only",
        },
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["settings"]["review_policy"] == "uncertain_only"

    # Operational startup gate refuses non-'required' review policy ('uncertain_only' included)
    with SessionLocal() as db:
        assert get_effective_review_policy(db, settings) == "uncertain_only"
        op_settings = settings.model_copy(update={"DEPLOYMENT_MODE": "operational"})
        gate_errors = validate_operational_startup_gates(db, op_settings)
        assert any("review_policy" in err for err in gate_errors)

    # Start processing on an uploaded clip -> max_frame_side must NOT be clamped to 640
    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-U6-CAP", source_mode="RECORDED")
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (100, 120, 140)).save(buf, format="JPEG")
    cap_clip = tmp_path / "u6_cap.mp4"
    writer_mp4 = cv2.VideoWriter(
        str(cap_clip),
        cv2.VideoWriter_fourcc(*"mp4v"),
        4.0,
        (320, 240),
    )
    for _ in range(4):
        writer_mp4.write(np.full((240, 320, 3), 90, dtype=np.uint8))
    writer_mp4.release()
    with cap_clip.open("rb") as fh:
        assert (
            client.post(
                f"/api/cameras/{cam['id']}/source-upload",
                headers=admin_hdr,
                files={"file": ("u6_cap.mp4", fh, "video/mp4")},
            ).status_code
            == 200
        )

    st_res = client.post(
        f"/api/cameras/{cam['id']}/processing/start",
        headers=admin_hdr,
        json={"recording_time_unknown": True, "sample_fps": 2.0, "analysis_enabled": True},
    )
    assert st_res.status_code == 200, st_res.text
    assert int(st_res.json()["max_frame_side"]) >= 1280

    # Wait briefly for session to settle
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        st_chk = client.get(f"/api/cameras/{cam['id']}/processing/status", headers=admin_hdr).json()
        if st_chk["processing"]["state"] == "idle":
            break
        time.sleep(0.05)

    # Seed one confident detection and one uncertain detection -> ONLY uncertain generates alert & allows /review
    with SessionLocal() as db:
        p = _seed_person_with_embedding(db, settings, case_ref="CASE-U6-UNC", display_name="Uncertain Policy Person")
        pid = int(p.id)
        if db.get(ProcessingSession, "sess-u6-triage") is None:
            db.add(
                ProcessingSession(
                    id="sess-u6-triage",
                    camera_id=cam["id"],
                    source_type="CCTV",
                    source_mode="RECORDED",
                    session_mode="batch",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=1280,
                    started_by=1,
                )
            )
        db.commit()

    ew = EventWriter(settings=settings, session_factory=SessionLocal)
    now = datetime.now(timezone.utc)
    res_clear = ew._write_one_sync(  # noqa: SLF001
        CandidateWriteTask(
            session_id="sess-u6-triage",
            camera_id=cam["id"],
            person_id=pid,
            case_ref="CASE-U6-UNC",
            event_time=now,
            first_seen_at=now,
            last_seen_at=now,
            video_pts_ms=100.0,
            timestamp_source="recording_start",
            ingested_at=now,
            similarity_score=0.81,
            threshold_used=0.55,
            second_best_score=0.30,
            ambiguous=False,
            uncertain=False,
            ambiguity_margin=0.05,
            uncertain_margin=0.05,
            dedup_window_seconds=30.0,
            model_name="buffalo_l/w600k_r50",
            model_version="v1",
            detector_version="det10g",
            alignment_spec="arcface_112_5pt_similarity",
            face_px=96.0,
            det_score=0.93,
            bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.3},
            evidence_jpeg=buf.getvalue(),
            seen_mono=time.monotonic(),
        )
    )
    res_unc = ew._write_one_sync(  # noqa: SLF001
        CandidateWriteTask(
            session_id="sess-u6-triage",
            camera_id=cam["id"],
            person_id=pid,
            case_ref="CASE-U6-UNC",
            event_time=now,
            first_seen_at=now,
            last_seen_at=now,
            video_pts_ms=400.0,
            timestamp_source="recording_start",
            ingested_at=now,
            similarity_score=0.57,
            threshold_used=0.55,
            second_best_score=0.53,
            ambiguous=True,
            uncertain=True,
            ambiguity_margin=0.05,
            uncertain_margin=0.05,
            dedup_window_seconds=0.0,
            model_name="buffalo_l/w600k_r50",
            model_version="v1",
            detector_version="det10g",
            alignment_spec="arcface_112_5pt_similarity",
            face_px=84.0,
            det_score=0.81,
            bbox_json={"x1": 0.4, "y1": 0.1, "x2": 0.6, "y2": 0.3},
            evidence_jpeg=buf.getvalue(),
            seen_mono=time.monotonic(),
        )
    )
    assert res_clear and res_unc
    det_clear_id = int(res_clear["detection_id"])
    det_unc_id = int(res_unc["detection_id"])

    with SessionLocal() as db:
        alerts = list(db.scalars(select(Alert).where(Alert.alert_type == "potential_match")).all())
        alert_det_ids = {int(a.detection_id) for a in alerts if a.detection_id is not None}
        assert det_clear_id not in alert_det_ids
        assert det_unc_id in alert_det_ids

    r_clear_rev = client.post(
        f"/api/detections/{det_clear_id}/review",
        headers=op_hdr,
        json={"decision": "verified", "expected_review_status": "pending", "reason": "Routine clear hit"},
    )
    assert r_clear_rev.status_code == 409
    assert r_clear_rev.json()["error"]["code"] == "REVIEW_NOT_REQUIRED"

    r_unc_rev = client.post(
        f"/api/detections/{det_unc_id}/review",
        headers=op_hdr,
        json={"decision": "verified", "expected_review_status": "pending", "reason": "Verified uncertain hit"},
    )
    assert r_unc_rev.status_code == 200, r_unc_rev.text
    assert r_unc_rev.json()["review_status"] == "verified"


def test_u6_tracker_temporal_blur_survival_and_crossing_id_protection() -> None:
    """Verify isolated blurred/low-det frames preserve tracks and quality-weighted means while crossings never swap IDs."""
    tracker = WithinCameraTracker(
        TrackerConfig(
            enabled=True,
            high_score=0.35,
            match_iou=0.20,
            lost_seconds=5.0,
            track_agg_max_frames=8,
            track_agg_min_consistency=0.42,
        )
    )
    tracker.register_session(session_id="s-u6", camera_id=1)
    vec_a = _unit_vec(1)
    vec_b = _unit_vec(2)

    # Frame 1 & 2: isolated off-angle clear track frames with det_score 0.48 (now >= 0.35 high_score!)
    tr1 = tracker.update_frame(
        session_id="s-u6",
        camera_id=1,
        seq=1,
        frame_time_s=0.0,
        captured_at=None,
        pts_ms=0.0,
        faces=[
            {
                "bbox_norm": [0.20, 0.20, 0.36, 0.44],
                "det_score": 0.48,
                "blur_laplacian": 115.0,
                "embedding_bytes": vec_a.tobytes(),
            }
        ],
    )
    tid = tr1[0].local_track_id
    assert tid is not None
    tracker.record_track_embedding(
        "s-u6",
        tid,
        emb_bytes=vec_a.tobytes(),
        det_score=0.48,
        face_px=92.0,
        blur_laplacian=115.0,
        yaw_ratio=0.10,
    )

    tr1b = tracker.update_frame(
        session_id="s-u6",
        camera_id=1,
        seq=2,
        frame_time_s=0.25,
        captured_at=None,
        pts_ms=250.0,
        faces=[
            {
                "bbox_norm": [0.205, 0.205, 0.365, 0.445],
                "det_score": 0.52,
                "blur_laplacian": 120.0,
                "embedding_bytes": vec_a.tobytes(),
            }
        ],
    )
    assert tr1b[0].local_track_id == tid
    tracker.record_track_embedding(
        "s-u6",
        tid,
        emb_bytes=vec_a.tobytes(),
        det_score=0.52,
        face_px=92.0,
        blur_laplacian=120.0,
        yaw_ratio=0.08,
    )

    # Frame 3: transient severe blur on same isolated face -> high IoU keeps track alive, severe blur (<25) doesn't dilute vector
    tr2 = tracker.update_frame(
        session_id="s-u6",
        camera_id=1,
        seq=3,
        frame_time_s=0.50,
        captured_at=None,
        pts_ms=500.0,
        faces=[
            {
                "bbox_norm": [0.21, 0.21, 0.37, 0.45],
                "det_score": 0.39,
                "blur_laplacian": 14.0,
                "embedding_bytes": (-vec_a).tobytes(),  # corrupted blur embedding
            }
        ],
    )
    assert tr2[0].local_track_id == tid
    _, cnt_after_blur = tracker.record_track_embedding(
        "s-u6",
        tid,
        emb_bytes=(-vec_a).tobytes(),
        det_score=0.39,
        face_px=92.0,
        blur_laplacian=14.0,
        yaw_ratio=0.10,
    )
    assert cnt_after_blur == 2
    mean_bytes, mean_cnt = tracker.get_track_mean_embedding("s-u6", tid)
    assert mean_bytes is not None and mean_cnt == 2
    mean_after = np.frombuffer(mean_bytes, dtype=np.float32)
    assert float(np.dot(mean_after, vec_a)) > 0.99

    # Frame 4: sharp high-conf opposing face B overlaps cleanly -> MUST break into new track (anti-ID-swap guard!)
    tr3 = tracker.update_frame(
        session_id="s-u6",
        camera_id=1,
        seq=4,
        frame_time_s=0.75,
        captured_at=None,
        pts_ms=750.0,
        faces=[
            {
                "bbox_norm": [0.22, 0.22, 0.38, 0.46],
                "det_score": 0.92,
                "blur_laplacian": 140.0,
                "embedding_bytes": vec_b.tobytes(),
            }
        ],
    )
    assert tr3[0].local_track_id is not None
    assert tr3[0].local_track_id != tid


@pytest.mark.model
def test_u6_real_model_single_photo_enrollment_multi_angle_multi_face_and_e2e(app_ctx, tmp_path: Path) -> None:
    """Real buffalo_l test: 1-photo enrollment -> frontal, left/right side & 3/4 recognition, unknown rejection, multi-person & E2E."""
    _, fixtures = _require_model_and_fixtures(
        "person_a_front_enroll.jpg",
        "person_a_front.jpg",
        "person_a_front_2.jpg",
        "person_a_side.jpg",
        "person_b_front.JPG",
        "two_people.jpg",
        "no_face.jpg",
    )
    base_settings = get_settings()
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    real_engine = FaceEngineClient(
        FaceEngineConfig(
            model_name=base_settings.FACE_MODEL_NAME,
            model_dir=str(base_settings.face_model_dir_path),
            device=base_settings.FACE_DEVICE,
            det_size=800,
            min_det_score=0.18,
            job_timeout_seconds=max(60.0, float(base_settings.FACE_JOB_TIMEOUT_SECONDS)),
            max_pending_jobs=4,
            preload=False,
            ort_intra_op_threads=4,
            ort_inter_op_threads=1,
        )
    )
    orig_engine = rt.face_engine
    orig_sched_engine = rt.analysis_scheduler._face_engine if rt.analysis_scheduler is not None else None
    rt.face_engine = real_engine
    if rt.analysis_scheduler is not None:
        rt.analysis_scheduler._face_engine = real_engine

    try:
        real_engine.warmup()

        # 1) Mandatory single-photo enrollment for Person A (ONLY 1 reference image stored, zero synthetic references)
        with fixtures["person_a_front_enroll.jpg"].open("rb") as fh_a:
            reg_a = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": ("person_a_enroll.jpg", fh_a, "image/jpeg")},
                data={
                    "case_ref": "CASE-U6-SINGLE",
                    "display_name": "Real Single Photo A",
                    "case_type": "other",
                    "authorization_confirmed": "true",
                    "acknowledge_warnings": "true",
                },
            )
            assert reg_a.status_code == 201, reg_a.text
            person_a_id = int(reg_a.json()["person"]["id"])

        with SessionLocal() as db:
            emb_rows = list(db.scalars(select(FaceEmbedding).where(FaceEmbedding.person_id == person_a_id)).all())
            assert len(emb_rows) == 1

        # 2) Test that exact 1-photo enrollment against:
        #    (a) Frontal (person_a_front.jpg)
        #    (b) Left side (person_a_side.jpg)
        #    (c) Right side (horizontally mirrored real person_a_side.jpg)
        #    (d) Three-quarter (+30 deg yaw warp of person_a_front.jpg)
        #    (e) Unknown impostor (person_b_front.JPG -> must NOT match Person A)
        #    (f) Non-face background (no_face.jpg -> 0 faces detected)
        img_front = cv2.imread(str(fixtures["person_a_front.jpg"]))
        img_side_left = cv2.imread(str(fixtures["person_a_side.jpg"]))
        img_side_right = cv2.flip(img_side_left, 1)
        img_three_quarter = _perspective_yaw(img_front, 0.85)
        img_unknown = cv2.imread(str(fixtures["person_b_front.JPG"]))
        img_empty = cv2.imread(str(fixtures["no_face.jpg"]))
        img_two = cv2.imread(str(fixtures["two_people.jpg"]))

        from app.services.analysis.gallery_cache import GalleryCache
        from app.services.analysis.matcher import match_probe_against_gallery

        gallery = None
        for label, bgr, expect_match in [
            ("frontal", img_front, True),
            ("left_side", img_side_left, True),
            ("right_side", img_side_right, True),
            ("three_quarter", img_three_quarter, True),
            ("unknown_b", img_unknown, False),
        ]:
            # Shrink very large 12MP phone photos to 1280px max side like production pipeline
            h, w = bgr.shape[:2]
            if max(h, w) > 1280:
                sc = 1280.0 / float(max(h, w))
                bgr = cv2.resize(bgr, (int(w * sc), int(h * sc)))
            fr = real_engine.analyze_frame(bgr, det_thresh=0.18, det_size=800)
            if gallery is None:
                gallery = rt.gallery_cache.get_snapshot(SessionLocal, engine_meta=fr["engine"], force=True)
            assert fr["faces_detected"] >= 1, f"{label} failed face detection"
            f0 = fr["faces"][0]
            probe = np.frombuffer(f0["embedding_bytes"], dtype=np.float32)
            flip_bytes = f0.get("flip_embedding_bytes")
            flip_probe = np.frombuffer(flip_bytes, dtype=np.float32) if flip_bytes else None
            out = match_probe_against_gallery(
                probe_vec=probe,
                probe_meta=fr["engine"],
                gallery=gallery,
                match_threshold=0.55,
                ambiguity_margin=0.05,
                uncertain_margin=0.05,
                flip_probe_vec=flip_probe,
            )
            if expect_match:
                assert out.best_person_id == person_a_id and out.kind in {"candidate", "uncertain"}, (
                    f"{label}: score={out.similarity_score} kind={out.kind}"
                )
            else:
                assert out.kind == "no_match", f"Unknown false match on {label}: score={out.similarity_score}"

        fr_empty = real_engine.analyze_frame(cv2.resize(img_empty, (960, 720)), det_thresh=0.18, det_size=800)
        assert fr_empty["faces_detected"] == 0

        # 3) Real multi-person photo (two_people.jpg) detects >= 2 distinct faces simultaneously without false-matching Person B/unknown
        h2, w2 = img_two.shape[:2]
        if max(h2, w2) > 1280:
            sc2 = 1280.0 / float(max(h2, w2))
            img_two = cv2.resize(img_two, (int(w2 * sc2), int(h2 * sc2)))
        fr_two = real_engine.analyze_frame(img_two, det_thresh=0.18, det_size=800)
        assert fr_two["faces_detected"] >= 2

        # 4) Recorded CCTV E2E clip: Person A crossing frontal + side view together with unknown Person B -> only Person A creates detections
        patch_front = _load_face_patch(fixtures["person_a_front.jpg"], size=(140, 170))
        patch_side = _load_face_patch(fixtures["person_a_side.jpg"], size=(140, 170))
        patch_unk = _load_face_patch(fixtures["person_b_front.JPG"], size=(140, 170))
        clip_frames = []
        for idx in range(10):
            bg = _blank_background(960, 540, "CAM-U6-E2E", seed=900 + idx)
            p_a = patch_side if idx % 2 == 1 else patch_front
            bg = _paste_patch(bg, p_a, 140 + idx * 14, 150)
            bg = _paste_patch(bg, patch_unk, 680 - idx * 12, 150)
            clip_frames.append(bg)
        clip_path = tmp_path / "u6_multi_pose_crossing.mp4"
        _write_clip(clip_path, clip_frames, fps=4.0)

        assert (
            client.patch(
                "/api/settings/matching",
                headers=admin_hdr,
                json={"match_profile": "balanced", "match_threshold": 0.55, "det_size": 800, "max_frame_side": 1280},
            ).status_code
            == 200
        )
        _, _, cam_rec = _setup_site_and_camera(client, admin_hdr, code="CAM-U6-REC", source_mode="RECORDED")
        with clip_path.open("rb") as cf:
            assert (
                client.post(
                    f"/api/cameras/{cam_rec['id']}/source-upload",
                    headers=admin_hdr,
                    files={"file": (clip_path.name, cf, "video/mp4")},
                ).status_code
                == 200
            )
        st = client.post(
            f"/api/cameras/{cam_rec['id']}/processing/start",
            headers=admin_hdr,
            json={
                "sample_fps": 4.0,
                "max_frame_side": 1280,
                "playback_speed": "as_fast_as_possible",
                "recording_time_unknown": True,
                "analysis_enabled": True,
            },
        )
        assert st.status_code == 200, st.text
        sid = st.json()["id"]

        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            cur = client.get(f"/api/cameras/{cam_rec['id']}/processing/status", headers=op_hdr).json()
            if cur["processing"]["state"] == "idle":
                if rt.event_writer is None or rt.event_writer.queue_depth() == 0:
                    break
            time.sleep(0.2)

        with SessionLocal() as db:
            dets = list(db.scalars(select(Detection).where(Detection.processing_session_id == sid)).all())
            assert len(dets) >= 1
            assert all(int(d.person_id) == person_a_id for d in dets)

        # 5) Check live Mobile/CCTV scheduler frame analysis path directly at 1280x720 with real Person A + Person B
        live_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        live_frame[:, :] = (70, 85, 95)
        live_frame = _paste_patch(live_frame, patch_side, 220, 220)
        live_frame = _paste_patch(live_frame, patch_unk, 820, 220)
        fr_live = real_engine.analyze_frame(live_frame, det_thresh=0.18, det_size=800)
        assert fr_live["faces_detected"] >= 2
        matched_ids = set()
        for f in fr_live["faces"]:
            pvec = np.frombuffer(f["embedding_bytes"], dtype=np.float32)
            fbytes = f.get("flip_embedding_bytes")
            fvec = np.frombuffer(fbytes, dtype=np.float32) if fbytes else None
            m = match_probe_against_gallery(
                probe_vec=pvec,
                probe_meta=fr_live["engine"],
                gallery=gallery,
                match_threshold=0.55,
                ambiguity_margin=0.05,
                uncertain_margin=0.05,
                flip_probe_vec=fvec,
            )
            if m.kind in {"candidate", "uncertain"} and m.best_person_id is not None:
                matched_ids.add(int(m.best_person_id))
        assert matched_ids == {person_a_id}
    finally:
        rt.face_engine = orig_engine
        if rt.analysis_scheduler is not None:
            rt.analysis_scheduler._face_engine = orig_sched_engine
        real_engine.close()


@pytest.mark.model
@pytest.mark.webrtc
def test_u6_real_model_mobile_webrtc_live_recognition_and_no_clamp(tmp_path: Path) -> None:
    """Verify real aiortc Mobile WebRTC 720p stream recognizes single-photo enrolled Person A under U6 settings."""
    _, fixtures = _require_model_and_fixtures("person_a_front_enroll.jpg", "person_a_front.jpg")
    _ = _require_webrtc_imports()
    from aiortc import RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
    from av import VideoFrame
    from alembic import command as alembic_cmd
    from alembic.config import Config as AlembicConfig
    from cryptography.fernet import Fernet
    from sqlalchemy.orm import sessionmaker
    from app.config import Settings
    from app.database.session import build_engine, get_db
    from app.main import create_app
    from app.services.seed_service import seed_initial_data
    from tests.conftest import clear_test_must_change_password

    base = get_settings()
    db_file = tmp_path / "u6_webrtc.db"
    alembic_cfg = AlembicConfig(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file.as_posix()}")
    alembic_cmd.upgrade(alembic_cfg, "head")

    u6_settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="u6-webrtc-secret-key-at-least-32-chars-ok",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        LOG_DIR=str(tmp_path / "logs"),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        FACE_MODEL_NAME=base.FACE_MODEL_NAME,
        FACE_MODEL_DIR=str(base.face_model_dir_path),
        FACE_DEVICE=base.FACE_DEVICE,
        FACE_DET_SIZE=800,
        FACE_WORKERS=1,
    )
    engine = build_engine(u6_settings.DATABASE_URL, settings=u6_settings)
    SL = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with SL() as db:
        seed_initial_data(db, u6_settings)
        clear_test_must_change_password(db)

    app = create_app(u6_settings)
    app.dependency_overrides[get_db] = lambda: (yield from _session_gen(SL))

    patch_a = _load_face_patch(fixtures["person_a_front.jpg"], size=(220, 260))
    frame_rgb = _paste_patch(_blank_background(1280, 720, "U6-MOB-LIVE", seed=44), patch_a, 520, 210)
    frame_rgb = cv2.cvtColor(frame_rgb, cv2.COLOR_BGR2RGB)

    class _MobTrack(VideoStreamTrack):
        kind = "video"

        def __init__(self) -> None:
            super().__init__()
            self._n = 0
            self._t0 = time.monotonic()

        async def recv(self):
            target = self._t0 + self._n * (1.0 / 6.0)
            if target > time.monotonic():
                await asyncio.sleep(target - time.monotonic())
            vf = VideoFrame.from_ndarray(frame_rgb, format="rgb24")
            vf.pts = self._n * 15000
            vf.time_base = Fraction(1, 90000)
            self._n += 1
            return vf

    async def _run() -> None:
        pc = RTCPeerConnection()
        track = _MobTrack()
        async with app.router.lifespan_context(app):
            rt = app.state.mobile_runtime
            rt.face_engine.warmup()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                admin_tok = (await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})).json()["access_token"]
                op_tok = (await client.post("/api/auth/login", json={"username": "operator", "password": "operator123"})).json()["access_token"]
                ah = {"Authorization": f"Bearer {admin_tok}"}
                oh = {"Authorization": f"Bearer {op_tok}"}
                fac_id = (await client.post("/api/facilities", headers=ah, json={"name": "Mob Site", "facility_type": "custom"})).json()["id"]
                loc_id = (await client.post(f"/api/facilities/{fac_id}/locations", headers=ah, json={"name": "Mob Zone", "location_type": "zone"})).json()["id"]
                cam_id = (
                    await client.post(
                        "/api/cameras",
                        headers=ah,
                        json={"camera_code": "CAM-U6-MOB", "name": "Phone U6", "source_type": "MOBILE", "source_mode": "LIVE", "facility_id": fac_id, "location_id": loc_id},
                    )
                ).json()["id"]
                users = (await client.get("/api/users", headers=ah)).json()
                op_id = next(u["id"] for u in users if u["username"] == "operator")
                await client.put(f"/api/cameras/{cam_id}/operators", headers=ah, json={"user_ids": [op_id]})

                with fixtures["person_a_front_enroll.jpg"].open("rb") as fh_a:
                    reg = await client.post(
                        "/api/persons/register",
                        headers=oh,
                        files={"photo": ("enroll.jpg", fh_a, "image/jpeg")},
                        data={
                            "case_ref": "CASE-U6-MOB",
                            "display_name": "Mobile U6 Subject",
                            "case_type": "other",
                            "authorization_confirmed": "true",
                            "acknowledge_warnings": "true",
                        },
                    )
                    assert reg.status_code == 201, reg.text
                    person_id = int(reg.json()["person"]["id"])

                pc.addTransceiver(track, direction="sendonly")
                offer = await pc.createOffer()
                await pc.setLocalDescription(offer)
                await _gather_complete(pc)
                ans = (
                    await client.post(
                        f"/api/cameras/{cam_id}/mobile/offer",
                        headers=oh,
                        json={"sdp": pc.localDescription.sdp, "type": pc.localDescription.type, "facing_mode": "environment"},
                    )
                ).json()
                await pc.setRemoteDescription(RTCSessionDescription(sdp=ans["sdp"], type=ans["type"]))

                deadline = time.monotonic() + 30.0
                found = []
                while time.monotonic() < deadline:
                    found = (await client.get("/api/dashboard/latest-detections?limit=10", headers=oh)).json()["items"]
                    if found:
                        break
                    await asyncio.sleep(0.25)
                assert found and int(found[0]["person_id"]) == person_id
                await client.post(f"/api/cameras/{cam_id}/processing/stop", headers=oh)
        await pc.close()

    asyncio.run(_run())
    engine.dispose()


def _session_gen(SL):
    with SL() as db:
        yield db
