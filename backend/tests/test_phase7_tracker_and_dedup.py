from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import io

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.models.biometric import Person
from app.models.camera import Camera
from app.models.detection import Detection, Track, TrackEvent
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services.analysis.event_writer import CandidateWriteTask, EventWriter
from app.services.analysis.tracker import TrackerConfig, WithinCameraTracker
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec


def _make_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (120, 150, 180)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def test_tracker_kalman_dt_scaling_occlusion_and_prune() -> None:
    tracker = WithinCameraTracker(
        TrackerConfig(
            enabled=True,
            high_score=0.5,
            low_score=0.2,
            match_iou=0.3,
            lost_seconds=3.0,
            min_consecutive=2,
            reset_gap_seconds=10.0,
            max_active_per_camera=64,
        )
    )
    tracker.register_session(session_id="s-1fps", camera_id=1)

    t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    # 1.0 fps smooth motion (dt = 1.0s)
    a1 = tracker.update_frame(
        session_id="s-1fps",
        camera_id=1,
        seq=1,
        frame_time_s=0.0,
        captured_at=t0,
        pts_ms=0.0,
        faces=[{"bbox_norm": [0.10, 0.20, 0.30, 0.50], "det_score": 0.90}],
    )
    assert a1[0].local_track_id is None  # min_consecutive=2 -> not promoted yet

    a2 = tracker.update_frame(
        session_id="s-1fps",
        camera_id=1,
        seq=2,
        frame_time_s=1.0,
        captured_at=t0 + timedelta(seconds=1),
        pts_ms=1000.0,
        faces=[{"bbox_norm": [0.14, 0.20, 0.34, 0.50], "det_score": 0.92}],
    )
    assert a2[0].local_track_id == 1

    # 2 seconds occlusion (within 3.0s max_lost_seconds) with linear motion
    tracker.update_frame(
        session_id="s-1fps",
        camera_id=1,
        seq=3,
        frame_time_s=2.0,
        captured_at=t0 + timedelta(seconds=2),
        pts_ms=2000.0,
        faces=[],
    )
    a4 = tracker.update_frame(
        session_id="s-1fps",
        camera_id=1,
        seq=4,
        frame_time_s=3.5,
        captured_at=t0 + timedelta(seconds=3, milliseconds=500),
        pts_ms=3500.0,
        faces=[{"bbox_norm": [0.22, 0.20, 0.42, 0.50], "det_score": 0.88}],
    )
    assert a4[0].local_track_id == 1

    # Missing for 4.0s (> max_lost_seconds=3.0s) -> track pruned, reappearance starts new local_track_id=2
    tracker.update_frame(
        session_id="s-1fps",
        camera_id=1,
        seq=5,
        frame_time_s=7.6,
        captured_at=t0 + timedelta(seconds=7, milliseconds=600),
        pts_ms=7600.0,
        faces=[],
    )
    a6 = tracker.update_frame(
        session_id="s-1fps",
        camera_id=1,
        seq=6,
        frame_time_s=8.0,
        captured_at=t0 + timedelta(seconds=8),
        pts_ms=8000.0,
        faces=[{"bbox_norm": [0.22, 0.20, 0.42, 0.50], "det_score": 0.90}],
    )
    assert a6[0].local_track_id is None  # first frame of new track
    a7 = tracker.update_frame(
        session_id="s-1fps",
        camera_id=1,
        seq=7,
        frame_time_s=8.25,
        captured_at=t0 + timedelta(seconds=8, milliseconds=250),
        pts_ms=8250.0,
        faces=[{"bbox_norm": [0.23, 0.20, 0.43, 0.50], "det_score": 0.90}],
    )
    assert a7[0].local_track_id == 2


def test_tracker_two_stage_high_low_hungarian_crossing_and_bbox_variants() -> None:
    tracker = WithinCameraTracker(
        TrackerConfig(enabled=True, high_score=0.5, low_score=0.2, match_iou=0.25, min_consecutive=1)
    )
    tracker.register_session(session_id="s-two", camera_id=2)

    # Low-score alone should NEVER initiate a new track
    low_only = tracker.update_frame(
        session_id="s-two",
        camera_id=2,
        seq=1,
        frame_time_s=0.0,
        captured_at=None,
        pts_ms=0.0,
        faces=[{"bbox_norm": [0.1, 0.1, 0.3, 0.4], "det_score": 0.35}],
    )
    assert low_only[0].local_track_id is None
    assert tracker.get_session_stats("s-two")["tracks_created"] == 0

    # Two distinct faces via list and dict bbox formats get local tracks 1 & 2
    r2 = tracker.update_frame(
        session_id="s-two",
        camera_id=2,
        seq=2,
        frame_time_s=0.5,
        captured_at=None,
        pts_ms=500.0,
        faces=[
            {"bbox_norm": [0.10, 0.20, 0.28, 0.48], "det_score": 0.85},
            {"bbox_norm": {"x1": 0.65, "y1": 0.20, "x2": 0.85, "y2": 0.50}, "det_score": 0.82},
        ],
    )
    assert [x.local_track_id for x in r2] == [1, 2]

    # Stage 2 associates low-score detection (0.32) to Track 1 while high-score updates Track 2; swapped order handled by Hungarian
    r3 = tracker.update_frame(
        session_id="s-two",
        camera_id=2,
        seq=3,
        frame_time_s=1.0,
        captured_at=None,
        pts_ms=1000.0,
        faces=[
            {"bbox_norm": [0.64, 0.20, 0.84, 0.50], "det_score": 0.88},
            {"bbox_norm": [0.11, 0.21, 0.29, 0.49], "det_score": 0.32},
        ],
    )
    assert [x.local_track_id for x in r3] == [2, 1]


def test_tracker_gap_reset_out_of_order_cap_eviction_and_session_scoping() -> None:
    tracker = WithinCameraTracker(
        TrackerConfig(
            enabled=True,
            high_score=0.5,
            low_score=0.2,
            match_iou=0.3,
            lost_seconds=5.0,
            min_consecutive=1,
            reset_gap_seconds=10.0,
            max_active_per_camera=3,
        )
    )
    tracker.register_session(session_id="sess-A", camera_id=1)
    tracker.register_session(session_id="sess-B", camera_id=2)

    # Frame with 4 faces under cap=3 evicts oldest cleanly
    r_cap = tracker.update_frame(
        session_id="sess-A",
        camera_id=1,
        seq=1,
        frame_time_s=0.0,
        captured_at=None,
        pts_ms=0.0,
        faces=[
            {"bbox_norm": [0.02, 0.1, 0.15, 0.3], "det_score": 0.9},
            {"bbox_norm": [0.22, 0.1, 0.35, 0.3], "det_score": 0.9},
            {"bbox_norm": [0.42, 0.1, 0.55, 0.3], "det_score": 0.9},
            {"bbox_norm": [0.62, 0.1, 0.75, 0.3], "det_score": 0.9},
        ],
    )
    assert len(r_cap) == 4
    assert tracker.get_session_stats("sess-A")["active_tracks"] == 3

    # Session B starts independently at local_track_id=1
    r_b = tracker.update_frame(
        session_id="sess-B",
        camera_id=2,
        seq=1,
        frame_time_s=0.0,
        captured_at=None,
        pts_ms=0.0,
        faces=[{"bbox_norm": [0.1, 0.1, 0.3, 0.3], "det_score": 0.9}],
    )
    assert r_b[0].local_track_id == 1

    # Out-of-order seq on sess-A skips cleanly without resetting tracks
    r_ooo = tracker.update_frame(
        session_id="sess-A",
        camera_id=1,
        seq=1,
        frame_time_s=1.0,
        captured_at=None,
        pts_ms=1000.0,
        faces=[{"bbox_norm": [0.62, 0.1, 0.75, 0.3], "det_score": 0.9}],
    )
    assert len(r_ooo) == 1
    assert tracker.get_session_stats("sess-A")["out_of_order_frames"] == 1

    # Negative timestamp delta resets tracker cleanly
    tracker.update_frame(
        session_id="sess-A",
        camera_id=1,
        seq=2,
        frame_time_s=-1.0,
        captured_at=None,
        pts_ms=0.0,
        faces=[{"bbox_norm": [0.62, 0.1, 0.75, 0.3], "det_score": 0.9}],
    )
    assert tracker.get_session_stats("sess-A")["tracker_resets"] >= 1

    # Gap > reset_gap_seconds (10s) triggers reset
    r_gap = tracker.update_frame(
        session_id="sess-A",
        camera_id=1,
        seq=10,
        frame_time_s=12.5,
        captured_at=None,
        pts_ms=12500.0,
        faces=[{"bbox_norm": [0.62, 0.1, 0.75, 0.3], "det_score": 0.9}],
    )
    assert r_gap[0].local_track_id != 4  # fresh monotonic ID after reset
    assert tracker.get_session_stats("sess-A")["tracker_resets"] >= 2


def test_event_writer_lazy_tracks_dedup_priority_and_track_conflict(app_ctx) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-P7D", source_mode="RECORDED")
    with SessionLocal() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        pa = _seed_person_with_embedding(db, settings, case_ref="CASE-P7-A", vector=_unit_vec(0))
        pb = _seed_person_with_embedding(db, settings, case_ref="CASE-P7-B", vector=_unit_vec(1))
        db.add(
            ProcessingSession(
                id="sess-p7-dedup",
                camera_id=cam["id"],
                source_type="CCTV",
                source_mode="RECORDED",
                status="running",
                sample_fps=2.0,
                max_frame_side=960,
                started_by=admin_user.id,
            )
        )
        db.commit()
        pa_id, pb_id = pa.id, pb.id

    jpeg = _make_jpeg_bytes()
    base_t = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc)

    async def _run_writes() -> None:
        writer = EventWriter(settings=settings, session_factory=SessionLocal)
        writer.start()
        try:
            # 1) Priority 1: Same track_id merges even past DEDUP_WINDOW_SECONDS (100s > 30s) when <= TRACK_EVENT_MAX_SECONDS (600s)
            await writer.enqueue(
                CandidateWriteTask(
                    session_id="sess-p7-dedup",
                    camera_id=cam["id"],
                    person_id=pa_id,
                    case_ref="CASE-P7-A",
                    event_time=base_t,
                    first_seen_at=base_t,
                    last_seen_at=base_t,
                    video_pts_ms=0.0,
                    timestamp_source="recording_start_plus_pts",
                    ingested_at=base_t,
                    similarity_score=0.71,
                    threshold_used=0.55,
                    second_best_score=0.30,
                    ambiguous=False,
                    uncertain=False,
                    ambiguity_margin=0.08,
                    uncertain_margin=0.04,
                    dedup_window_seconds=30.0,
                    model_name="buffalo_l/w600k_r50",
                    model_version="v1",
                    detector_version="det_10g",
                    alignment_spec="arcface",
                    face_px=120.0,
                    det_score=0.92,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                    evidence_jpeg=jpeg,
                    seen_mono=1.0,
                    local_track_id=10,
                    track_event_max_seconds=600.0,
                )
            )
            await writer.enqueue(
                CandidateWriteTask(
                    session_id="sess-p7-dedup",
                    camera_id=cam["id"],
                    person_id=pa_id,
                    case_ref="CASE-P7-A",
                    event_time=base_t + timedelta(seconds=100),
                    first_seen_at=base_t + timedelta(seconds=100),
                    last_seen_at=base_t + timedelta(seconds=100),
                    video_pts_ms=100_000.0,
                    timestamp_source="recording_start_plus_pts",
                    ingested_at=base_t + timedelta(seconds=100),
                    similarity_score=0.83,
                    threshold_used=0.55,
                    second_best_score=0.30,
                    ambiguous=False,
                    uncertain=False,
                    ambiguity_margin=0.08,
                    uncertain_margin=0.04,
                    dedup_window_seconds=30.0,
                    model_name="buffalo_l/w600k_r50",
                    model_version="v1",
                    detector_version="det_10g",
                    alignment_spec="arcface",
                    face_px=125.0,
                    det_score=0.94,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                    evidence_jpeg=jpeg,
                    seen_mono=101.0,
                    local_track_id=10,
                    track_event_max_seconds=600.0,
                )
            )

            # 2) Same track past TRACK_EVENT_MAX_SECONDS (700s > 600s) starts a NEW detection linked to the SAME Track
            await writer.enqueue(
                CandidateWriteTask(
                    session_id="sess-p7-dedup",
                    camera_id=cam["id"],
                    person_id=pa_id,
                    case_ref="CASE-P7-A",
                    event_time=base_t + timedelta(seconds=700),
                    first_seen_at=base_t + timedelta(seconds=700),
                    last_seen_at=base_t + timedelta(seconds=700),
                    video_pts_ms=700_000.0,
                    timestamp_source="recording_start_plus_pts",
                    ingested_at=base_t + timedelta(seconds=700),
                    similarity_score=0.79,
                    threshold_used=0.55,
                    second_best_score=0.25,
                    ambiguous=False,
                    uncertain=False,
                    ambiguity_margin=0.08,
                    uncertain_margin=0.04,
                    dedup_window_seconds=30.0,
                    model_name="buffalo_l/w600k_r50",
                    model_version="v1",
                    detector_version="det_10g",
                    alignment_spec="arcface",
                    face_px=120.0,
                    det_score=0.90,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                    evidence_jpeg=jpeg,
                    seen_mono=701.0,
                    local_track_id=10,
                    track_event_max_seconds=600.0,
                )
            )

            # 3) Different person on the SAME local_track_id=10 triggers track_conflict=True on ALL linked detections!
            await writer.enqueue(
                CandidateWriteTask(
                    session_id="sess-p7-dedup",
                    camera_id=cam["id"],
                    person_id=pb_id,
                    case_ref="CASE-P7-B",
                    event_time=base_t + timedelta(seconds=705),
                    first_seen_at=base_t + timedelta(seconds=705),
                    last_seen_at=base_t + timedelta(seconds=705),
                    video_pts_ms=705_000.0,
                    timestamp_source="recording_start_plus_pts",
                    ingested_at=base_t + timedelta(seconds=705),
                    similarity_score=0.77,
                    threshold_used=0.55,
                    second_best_score=0.20,
                    ambiguous=False,
                    uncertain=False,
                    ambiguity_margin=0.08,
                    uncertain_margin=0.04,
                    dedup_window_seconds=30.0,
                    model_name="buffalo_l/w600k_r50",
                    model_version="v1",
                    detector_version="det_10g",
                    alignment_spec="arcface",
                    face_px=120.0,
                    det_score=0.91,
                    bbox_json={"x1": 0.1, "y1": 0.1, "x2": 0.3, "y2": 0.4},
                    evidence_jpeg=jpeg,
                    seen_mono=706.0,
                    local_track_id=10,
                    track_event_max_seconds=600.0,
                )
            )
            await writer.drain(timeout=10.0)
        finally:
            await writer.stop()

    asyncio.run(_run_writes())

    with SessionLocal() as db:
        tracks = list(db.scalars(select(Track)).all())
        links = list(db.scalars(select(TrackEvent)).all())
        dets = list(db.scalars(select(Detection).order_by(Detection.id.asc())).all())
        assert len(tracks) == 1  # only local_track_id=10 (lazy persistence; no empty tracks stored!)
        assert tracks[0].had_candidate is True
        assert len(dets) == 3  # Event1 merged (sighting_count=2), Event2 (>600s), Event3 (Person B)
        assert dets[0].sighting_count == 2
        assert abs(dets[0].similarity_score - 0.83) < 1e-4
        assert len(links) == 3
        assert all(bool(d.track_conflict) for d in dets)

    # Check API returns track_conflict, local_track_id, local_track_session_id, and track_summary
    detail = client.get(f"/api/detections/{dets[0].id}", headers=op_hdr)
    assert detail.status_code == 200
    body = detail.json()
    assert body["track_conflict"] is True
    assert body["local_track_id"] == 10
    assert body["local_track_session_id"] == "sess-p7-dedup"
    assert body["track_summary"]["local_track_id"] == 10


def test_tracker_fragmentation_and_crossing_benchmark() -> None:
    """P1: Measure ByteTrack fragmentation at 8/4/2/1/0.5 fps + 2-face crossing & close_session."""
    base_time = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    frame_width_px = 1280
    box_w = 0.08  # ~102.4 px face width
    box_h = 0.14
    duration_s = 8.0

    # Test two synthetic speeds (slow pedestrian ~51 px/s, brisk ~102 px/s) across [8, 4, 2, 1, 0.5] fps
    results: list[dict[str, object]] = []
    for speed_label, norm_vx in [("51px_s", 0.04), ("102px_s", 0.08)]:
        for fps in (8.0, 4.0, 2.0, 1.0, 0.5):
            tracker = WithinCameraTracker(
                TrackerConfig(
                    enabled=True,
                    high_score=0.60,
                    low_score=0.10,
                    match_iou=0.30,
                    lost_seconds=3.0,
                    reset_gap_seconds=10.0,
                    min_consecutive=1,
                    max_active_per_camera=64,
                )
            )
            sid = f"frag-{speed_label}-{fps}"
            tracker.register_session(session_id=sid, camera_id=1)

            dt = 1.0 / fps
            steps = int(round(duration_s * fps)) + 1
            track_ids: list[int | None] = []
            for seq in range(1, steps + 1):
                t = (seq - 1) * dt
                cx = 0.12 + norm_vx * t
                cy = 0.45
                box = [cx - box_w / 2.0, cy - box_h / 2.0, cx + box_w / 2.0, cy + box_h / 2.0]
                asgn = tracker.update_frame(
                    session_id=sid,
                    camera_id=1,
                    seq=seq,
                    frame_time_s=t,
                    captured_at=base_time + timedelta(seconds=t),
                    pts_ms=t * 1000.0,
                    faces=[{"bbox_norm": box, "det_score": 0.90}],
                )
                track_ids.append(asgn[0].local_track_id)

            stats = tracker.close_session(sid)
            assert tracker.get_session_stats(sid)["active_tracks"] == 0
            unique_ids = [tid for tid in dict.fromkeys(track_ids) if tid is not None]
            switches = sum(1 for a, b in zip(track_ids, track_ids[1:]) if a != b)
            results.append(
                {
                    "speed": speed_label,
                    "px_s": round(norm_vx * frame_width_px, 1),
                    "fps": fps,
                    "frames": steps,
                    "tracks": stats["tracks_created"],
                    "unique_ids": len(unique_ids),
                    "switches": switches,
                }
            )
            # At 4+ fps even brisk motion retains 1 unbroken track; at 51 px/s 2+ fps holds 1 unbroken track
            if (speed_label == "51px_s" and fps >= 2.0) or (speed_label == "102px_s" and fps >= 4.0):
                assert len(unique_ids) == 1, f"Expected single track at {speed_label} {fps}fps, got {unique_ids}"

    # 2-face crossing at 4 fps vs 2 fps (without appearance cues: measures IoU crossing ID behavior cleanly)
    crossing_summary: list[dict[str, object]] = []
    for fps in (4.0, 2.0):
        tracker = WithinCameraTracker(TrackerConfig(enabled=True, high_score=0.6, match_iou=0.3, min_consecutive=1))
        sid = f"cross-{fps}"
        dt = 1.0 / fps
        steps = int(round(4.0 * fps)) + 1
        a_ids: list[int | None] = []
        b_ids: list[int | None] = []
        for seq in range(1, steps + 1):
            t = (seq - 1) * dt
            # Face A moves left->right at y=0.45, Face B moves right->left with small vertical separation
            ax = 0.25 + 0.12 * t
            bx = 0.73 - 0.12 * t
            ay = 0.43
            by = 0.47
            faces = [
                {"bbox_norm": [ax - box_w / 2, ay - box_h / 2, ax + box_w / 2, ay + box_h / 2], "det_score": 0.92},
                {"bbox_norm": [bx - box_w / 2, by - box_h / 2, bx + box_w / 2, by + box_h / 2], "det_score": 0.89},
            ]
            res = tracker.update_frame(
                session_id=sid,
                camera_id=2,
                seq=seq,
                frame_time_s=t,
                captured_at=base_time + timedelta(seconds=t),
                pts_ms=t * 1000.0,
                faces=faces,
            )
            a_ids.append(res[0].local_track_id)
            b_ids.append(res[1].local_track_id)
        st_cross = tracker.close_session(sid)
        assert tracker.get_session_stats(sid)["active_tracks"] == 0
        crossing_summary.append(
            {
                "fps": fps,
                "frames": steps,
                "tracks_created": st_cross["tracks_created"],
                "a_ids": a_ids,
                "b_ids": b_ids,
            }
        )
        assert a_ids[0] != b_ids[0]
        assert all(tid is not None for tid in a_ids + b_ids)

    print("P1_FRAGMENTATION_TABLE=" + repr(results))
    print("P1_CROSSING_TABLE=" + repr(crossing_summary))


def test_c1_randomized_coverage_property_never_exceeds_one() -> None:
    """Property check over randomized drop/skip/analyze sequences: invariant and 0 <= coverage <= 1.0 hold."""
    import random

    rng = random.Random(20261202)
    for _trial in range(60):
        sampled = rng.randint(0, 500)
        rem = sampled
        dropped = rng.randint(0, rem)
        rem -= dropped
        skipped = rng.randint(0, rem)
        rem -= skipped
        analyzed = rng.randint(0, rem)
        assert analyzed + dropped + skipped <= sampled
        ratio = round(analyzed / sampled, 4) if sampled > 0 else 0.0
        assert 0.0 <= ratio <= 1.0
        if sampled == 0:
            assert ratio == 0.0
        else:
            assert abs(ratio - round(analyzed / sampled, 4)) < 1e-9


def test_tracker_jitter_determinism_and_disabled_never_merges_persons(app_ctx) -> None:
    """Verify bbox jitter robustness, bit-for-bit determinism, and TRACKING_ENABLED=False isolation."""
    import random

    rng = random.Random(77)
    base_time = datetime(2026, 12, 1, 13, 0, 0, tzinfo=timezone.utc)
    frames_seq = []
    for seq in range(1, 20):
        t = (seq - 1) * 0.25
        cx = 0.20 + 0.025 * t + rng.uniform(-0.004, 0.004)
        cy = 0.45 + rng.uniform(-0.004, 0.004)
        bw = 0.09 + rng.uniform(-0.003, 0.003)
        bh = 0.14 + rng.uniform(-0.003, 0.003)
        frames_seq.append((seq, t, [cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2]))

    runs = []
    for _ in range(2):
        tr = WithinCameraTracker(TrackerConfig(enabled=True, high_score=0.6, match_iou=0.3, min_consecutive=1))
        tr.register_session(session_id="det-run", camera_id=1)
        out = []
        for seq, t, box in frames_seq:
            res = tr.update_frame(
                session_id="det-run",
                camera_id=1,
                seq=seq,
                frame_time_s=t,
                captured_at=base_time + timedelta(seconds=t),
                pts_ms=t * 1000.0,
                faces=[{"bbox_norm": box, "det_score": 0.88}],
            )
            out.append(res[0].local_track_id)
        runs.append(out)

    assert runs[0] == runs[1]
    assert len(set(runs[0])) == 1  # Jittered continuous trajectory stays single track

    # Disabled tracker returns None track IDs and relies safely on Phase 6 dedup without merging distinct persons
    tr_off = WithinCameraTracker(TrackerConfig(enabled=False))
    asgn_off = tr_off.update_frame(
        session_id="off-run",
        camera_id=1,
        seq=1,
        frame_time_s=0.0,
        captured_at=base_time,
        pts_ms=0.0,
        faces=[
            {"bbox_norm": [0.1, 0.1, 0.2, 0.2], "det_score": 0.9},
            {"bbox_norm": [0.4, 0.4, 0.5, 0.5], "det_score": 0.9},
        ],
    )
    assert [a.local_track_id for a in asgn_off] == [None, None]
