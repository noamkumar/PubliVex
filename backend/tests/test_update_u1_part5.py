from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import io
import logging
from pathlib import Path
import subprocess
import time

from PIL import Image
import pytest
from sqlalchemy import select

from ai_engine.worker import FakeFaceEngine, FaceEngineClient, FaceEngineConfig
from app.models.camera import MediaObject
from app.models.detection import Detection, DetectionSample
from app.models.processing import ProcessingSession
from app.services import erasure_service
from app.services.analysis.event_writer import (
    CandidateWriteTask,
    EventWriter,
    FrameSampleItem,
    FrameSamplesWriteTask,
)
from camera_engine.common import find_executable
from camera_engine.recorded.validate import validate_recorded_video
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec
from tests.test_processing_api_and_security import _make_sample_mp4


def _tag_creation_time_mp4(src: Path, dst: Path, creation_time: str) -> Path:
    ffmpeg_bin = find_executable("ffmpeg")
    assert ffmpeg_bin, "ffmpeg required"
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-i",
            str(src),
            "-c",
            "copy",
            "-metadata",
            f"creation_time={creation_time}",
            str(dst),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return dst


def test_validate_recorded_video_extracts_creation_time_suggestion(tmp_path: Path) -> None:
    raw = _make_sample_mp4(tmp_path / "plain.mp4", duration=1.5, fps=6)
    res_plain = validate_recorded_video(raw, timeout_seconds=10)
    assert res_plain.status == "online"
    assert res_plain.details is not None
    assert res_plain.details["suggested_recording_started_at"] is None

    tagged = _tag_creation_time_mp4(raw, tmp_path / "tagged.mp4", "2026-11-30T09:15:00Z")
    res_tagged = validate_recorded_video(tagged, timeout_seconds=10)
    assert res_tagged.status == "online"
    assert res_tagged.details is not None
    assert res_tagged.details["suggested_recording_started_at"] == "2026-11-30T09:15:00Z"


def test_event_writer_persists_samples_atomically_and_isolates_recorded_sessions(
    app_ctx, tmp_path: Path
) -> None:
    client = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    _fac_id, _loc_id, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-REC-EW", source_mode="RECORDED")
    cam_id = int(cam["id"])

    with SessionLocal() as db:
        from app.models.biometric import Person

        p_res = db.scalar(select(Person))
        if p_res is None:
            person_obj = _seed_person_with_embedding(
                db,
                settings,
                case_ref="EW-CASE-1",
                display_name="Sample Person",
                vector=_unit_vec(1),
            )
            person_id = int(person_obj.id)
        else:
            person_id = int(p_res.id)
        db.add_all(
            [
                ProcessingSession(
                    id="sess-rec-1",
                    camera_id=cam_id,
                    source_type="CCTV",
                    source_mode="RECORDED",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=640,
                    recording_time_unknown=True,
                    started_at=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
                    started_by=1,
                    analysis_enabled=True,
                    analysis_state="completed",
                ),
                ProcessingSession(
                    id="sess-rec-2",
                    camera_id=cam_id,
                    source_type="CCTV",
                    source_mode="RECORDED",
                    status="completed",
                    sample_fps=2.0,
                    max_frame_side=640,
                    recording_time_unknown=True,
                    started_at=datetime(2026, 12, 1, 10, 5, tzinfo=timezone.utc),
                    started_by=1,
                    analysis_enabled=True,
                    analysis_state="completed",
                ),
            ]
        )
        db.commit()

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(110, 120, 130)).save(buf, format="JPEG")
    ev_jpeg = buf.getvalue()
    ev_ts = datetime(2026, 12, 1, 10, 1, 0, tzinfo=timezone.utc)

    async def _run_writes() -> None:
        writer = EventWriter(settings=settings, session_factory=SessionLocal)
        writer.start()
        try:
            for sid in ("sess-rec-1", "sess-rec-2"):
                await writer.enqueue(
                    CandidateWriteTask(
                        session_id=sid,
                        camera_id=cam_id,
                        person_id=person_id,
                        case_ref="EW-CASE-1",
                        event_time=ev_ts,
                        first_seen_at=ev_ts,
                        last_seen_at=ev_ts,
                        video_pts_ms=500.0,
                        timestamp_source="recording_start_plus_pts",
                        ingested_at=datetime.now(timezone.utc),
                        similarity_score=0.72,
                        threshold_used=0.55,
                        second_best_score=0.30,
                        ambiguous=False,
                        uncertain=False,
                        ambiguity_margin=0.05,
                        uncertain_margin=0.05,
                        dedup_window_seconds=30.0,
                        model_name="buffalo_l/w600k_r50",
                        model_version="v1",
                        detector_version="det1",
                        alignment_spec="5pt",
                        face_px=90.0,
                        det_score=0.92,
                        bbox_json={"bbox_norm": {"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.3}},
                        evidence_jpeg=ev_jpeg,
                        seen_mono=1.0,
                        source_mode="RECORDED",
                    )
                )
                await writer.enqueue_samples(
                    FrameSamplesWriteTask(
                        session_id=sid,
                        camera_id=cam_id,
                        video_time_ms=500.0,
                        frame_index=1,
                        samples=[
                            FrameSampleItem(
                                kind="candidate",
                                bbox_norm={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.3},
                                score=0.72,
                                person_id=person_id,
                            ),
                            FrameSampleItem(
                                kind="uncertain",
                                bbox_norm={"x1": 0.5, "y1": 0.2, "x2": 0.7, "y2": 0.5},
                                score=0.57,
                                person_id=person_id,
                                uncertain=True,
                            ),
                        ],
                    )
                )
            await writer.drain(timeout=10.0)
        finally:
            await writer.stop()

    asyncio.run(_run_writes())

    with SessionLocal() as db:
        dets = list(db.scalars(select(Detection).order_by(Detection.id.asc())).all())
        assert len(dets) == 2
        assert {d.processing_session_id for d in dets} == {"sess-rec-1", "sess-rec-2"}

        samples = list(db.scalars(select(DetectionSample).order_by(DetectionSample.id.asc())).all())
        assert len(samples) == 4
        assert all(s.detection_id is not None for s in samples)

    erase_resp = client.post(
        f"/api/persons/{person_id}/erase",
        headers=admin_hdr,
        json={
            "confirm_case_ref": "EW-CASE-1",
            "reason_category": "test_data",
            "reason": "Erase synthetic test subject cleanly",
        },
    )
    assert erase_resp.status_code == 200, erase_resp.text
    with SessionLocal() as db:
        assert list(db.scalars(select(DetectionSample).where(DetectionSample.person_id == person_id)).all()) == []


def test_video_library_upload_ticket_range_process_overlay_reprocess_and_scope(
    app_ctx, tmp_path: Path, caplog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESTING", "1")
    caplog.set_level(logging.INFO)
    client = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    fac_id, loc_id, cam1 = _setup_site_and_camera(client, admin_hdr, code="CAM-VP-1", source_mode="RECORDED")
    _, _, cam2 = _setup_site_and_camera(client, admin_hdr, code="CAM-VP-2", source_mode="RECORDED")

    # Seed an enrolled person + configure fast matching engine
    with SessionLocal() as db:
        vec = _unit_vec(7)
        person_obj = _seed_person_with_embedding(
            db,
            settings,
            case_ref="VP-CASE-1",
            display_name="Maya Replay",
            vector=vec,
        )
        person_id = int(person_obj.id)
        db.commit()

    # Fake engine returns 1 confident match (score >= 0.85) and 1 uncertain match (score ~ 0.57 < 0.60)
    v_conf = vec.copy()
    ortho = _unit_vec(9)
    v_unc = (0.57 * vec + (1.0 - 0.57**2) ** 0.5 * ortho).astype(vec.dtype)

    def _dual_face_handler(_img):
        return {
            "faces": [
                {
                    "bbox": [40.0, 30.0, 120.0, 110.0],
                    "det_score": 0.95,
                    "landmarks": [(62.0, 56.0), (98.0, 56.0), (80.0, 72.0), (66.0, 92.0), (94.0, 92.0)],
                    "embedding": v_conf,
                },
                {
                    "bbox": [160.0, 30.0, 240.0, 110.0],
                    "det_score": 0.91,
                    "landmarks": [(182.0, 56.0), (218.0, 56.0), (200.0, 72.0), (186.0, 92.0), (214.0, 92.0)],
                    "embedding": v_unc,
                },
            ]
        }

    fake_eng = FakeFaceEngine(handler=_dual_face_handler)
    orig_engine = rt.face_engine
    orig_sched_eng = rt.analysis_scheduler._face_engine
    rt.face_engine = FaceEngineClient(FaceEngineConfig(), testing_fake=fake_eng)
    rt.analysis_scheduler._face_engine = rt.face_engine

    try:
        raw_clip = _make_sample_mp4(tmp_path / "vp_src.mp4", duration=2.0, fps=5, width=320, height=180)
        tagged_clip = _tag_creation_time_mp4(raw_clip, tmp_path / "vp_tagged.mp4", "2026-11-30T08:30:00Z")

        # 1. Upload to library -> defaults to recording_time_unknown=True even though creation_time tag exists
        with tagged_clip.open("rb") as fh:
            up = client.post(
                "/api/videos/upload",
                headers=admin_hdr,
                files={"file": ("evidence_clip.mp4", fh, "video/mp4")},
                data={"camera_id": str(cam1["id"]), "title": "Gate Morning Clip"},
            )
        assert up.status_code == 201, up.text
        vid = up.json()
        media_id = vid["id"]
        assert vid["title"] == "Gate Morning Clip"
        assert vid["recording_time_unknown"] is True
        assert vid["recording_started_at"] is None
        assert vid["suggested_recording_started_at"] == "2026-11-30T08:30:00Z"

        # 2. Restrict operator to ONLY cam2 -> operator must NOT see/stream cam1's video
        users = client.get("/api/users", headers=admin_hdr).json()
        op_id = next(u["id"] for u in users if u["username"] == "operator")
        assert (
            client.patch(
                f"/api/users/{op_id}",
                headers=admin_hdr,
                json={"camera_scope": "restricted", "camera_ids": [cam2["id"]]},
            ).status_code
            == 200
        )
        # Re-login operator after session revocation
        op_hdr_restricted = auth_header(client, "operator", "operator123")
        assert [v["id"] for v in client.get("/api/videos", headers=op_hdr_restricted).json()] == []
        assert client.post(f"/api/videos/{media_id}/playback-ticket", headers=op_hdr_restricted).status_code == 404

        # Restore operator full scope with NO biometric_view to verify overlay name suppression
        assert (
            client.patch(
                f"/api/users/{op_id}",
                headers=admin_hdr,
                json={
                    "camera_scope": "all",
                    "permissions": ["enroll", "review", "processing_control"],
                },
            ).status_code
            == 200
        )
        op_hdr_nobio = auth_header(client, "operator", "operator123")

        # 3. Validate timestamp reject rules on PATCH /api/videos/{id}, then update cleanly
        bad_patch = client.patch(
            f"/api/videos/{media_id}",
            headers=admin_hdr,
            json={"recording_started_at": "1980-01-01T00:00:00Z", "recording_time_unknown": False},
        )
        assert bad_patch.status_code == 422

        good_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        ok_patch = client.patch(
            f"/api/videos/{media_id}",
            headers=admin_hdr,
            json={"title": "Gate Confirmed Start", "recording_started_at": good_ts, "recording_time_unknown": False},
        )
        assert ok_patch.status_code == 200, ok_patch.text
        assert ok_patch.json()["recording_time_unknown"] is False

        # 4. Playback ticket security + HTTP Range 206 + no ?ticket= log leak
        assert client.get(f"/api/videos/{media_id}/stream").status_code == 401
        tk_res = client.post(f"/api/videos/{media_id}/playback-ticket", headers=admin_hdr)
        assert tk_res.status_code == 200, tk_res.text
        ticket = tk_res.json()["ticket"]

        # Playback ticket rejected as normal bearer JWT and on mismatched media_id
        assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {ticket}"}).status_code == 401
        assert client.get(f"/api/videos/{media_id + 999}/stream?ticket={ticket}").status_code == 403

        rng = client.get(
            f"/api/videos/{media_id}/stream?ticket={ticket}",
            headers={"Range": "bytes=0-127"},
        )
        assert rng.status_code == 206
        assert rng.headers.get("cache-control") == "no-store"
        assert rng.headers.get("content-range", "").startswith("bytes 0-127/")
        assert len(rng.content) == 128

        # Confirm secret ?ticket= was scrubbed from any log messages
        assert all(ticket not in rec.getMessage() for rec in caplog.records)

        # 5. Process video (using strict profile so 0.57 falls in uncertain band [0.55, 0.60)) -> wait for completion -> verify DB DetectionSamples & overlay
        proc1 = client.post(
            f"/api/videos/{media_id}/process",
            headers=admin_hdr,
            json={"camera_id": cam1["id"], "sample_fps": 3.0, "playback_speed": "as_fast_as_possible", "match_profile": "strict"},
        )
        assert proc1.status_code == 200, proc1.text
        sess1_id = proc1.json()["id"]
        assert proc1.json()["upload_media_id"] == media_id

        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            cur = client.get(f"/api/processing/sessions/{sess1_id}", headers=admin_hdr).json()
            if cur["status"] in {"completed", "completed_with_errors", "failed", "stopped"}:
                break
            time.sleep(0.15)
        assert cur["status"] == "completed", cur

        # Clear in-memory frame_hub overlays to prove DB DetectionSample persistence serves replay across reloads!
        rt.frame_hub.clear_camera_overlays(cam1["id"])

        ov_admin = client.get(f"/api/videos/{media_id}/overlay?session_id={sess1_id}", headers=admin_hdr)
        assert ov_admin.status_code == 200, ov_admin.text
        ov_data = ov_admin.json()
        assert ov_data["source"] == "database"
        assert len(ov_data["frames"]) >= 1
        first_faces = ov_data["frames"][0]["faces"]
        cand_faces = [f for f in first_faces if f["kind"] == "candidate"]
        unc_faces = [f for f in first_faces if f["kind"] == "uncertain"]
        assert cand_faces and cand_faces[0]["label"] == "Maya Replay"
        # U2 Override #1: demo overlay default shows candidate name on uncertain faces too (rendered amber with '?')
        assert unc_faces and unc_faces[0]["label"] == "Maya Replay" and unc_faces[0]["person_ref"] == "VP-CASE-1"
        assert unc_faces[0]["score"] is not None

        # Without biometric_view -> zero names on BOTH candidate and uncertain faces
        ov_nobio = client.get(f"/api/videos/{media_id}/overlay?session_id={sess1_id}", headers=op_hdr_nobio)
        assert ov_nobio.status_code == 200
        for f in ov_nobio.json()["frames"][0]["faces"]:
            assert f["label"] is None
            assert f["person_ref"] is None

        # 6. Reprocessing without confirm_reprocess=True returns 409 REPROCESS_CONFIRMATION_REQUIRED;
        #    confirming starts a NEW session and never merges Detection rows across sessions!
        reproc_409 = client.post(
            f"/api/videos/{media_id}/process",
            headers=admin_hdr,
            json={"camera_id": cam1["id"], "sample_fps": 3.0},
        )
        assert reproc_409.status_code == 409
        assert reproc_409.json()["error"]["code"] == "REPROCESS_CONFIRMATION_REQUIRED"

        reproc_ok = client.post(
            f"/api/videos/{media_id}/process",
            headers=admin_hdr,
            json={"camera_id": cam1["id"], "sample_fps": 3.0, "playback_speed": "as_fast_as_possible", "confirm_reprocess": True},
        )
        assert reproc_ok.status_code == 200, reproc_ok.text
        sess2_id = reproc_ok.json()["id"]
        assert sess2_id != sess1_id

        deadline2 = time.monotonic() + 20.0
        while time.monotonic() < deadline2:
            cur2 = client.get(f"/api/processing/sessions/{sess2_id}", headers=admin_hdr).json()
            if cur2["status"] in {"completed", "completed_with_errors", "failed", "stopped"}:
                break
            time.sleep(0.15)
        assert cur2["status"] == "completed", cur2

        with SessionLocal() as db:
            det_sids = {
                d.processing_session_id
                for d in db.scalars(select(Detection).where(Detection.camera_id == cam1["id"])).all()
            }
            assert {sess1_id, sess2_id}.issubset(det_sids)

        # 7. Select active onto cam2 + delete video removes media object cleanly
        sel2 = client.post(
            f"/api/videos/{media_id}/select-active",
            headers=admin_hdr,
            json={"camera_id": cam2["id"]},
        )
        assert sel2.status_code == 200
        assert cam2["id"] in sel2.json()["attached_camera_ids"]

        # Revoking admin session immediately invalidates previously issued playback ticket
        assert client.post("/api/auth/logout", headers=admin_hdr).status_code == 200
        assert client.get(f"/api/videos/{media_id}/stream?ticket={ticket}").status_code == 401

        admin_hdr2 = auth_header(client, "admin", "admin123")
        d_res = client.delete(f"/api/videos/{media_id}", headers=admin_hdr2)
        assert d_res.status_code == 200
        assert client.get(f"/api/videos", headers=admin_hdr2).json() == []
    finally:
        rt.face_engine = orig_engine
        rt.analysis_scheduler._face_engine = orig_sched_eng
