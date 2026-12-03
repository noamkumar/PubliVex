from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from multiprocessing import Pipe
from pathlib import Path
import time
from typing import Any

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest
from sqlalchemy import select

from ai_engine.worker import FakeFaceEngine, FaceEngineClient, FaceEngineConfig, FaceEngineError
from app.cli import main as cli_main
from app.models.audit import AuditLog
from app.models.detection import Detection
from app.models.processing import ProcessingSession
from app.services.analysis.evaluator import run_face_evaluation
from app.services.analysis.event_writer import CandidateWriteTask, EventWriter
from app.services.analysis.gallery_cache import GalleryCache
from app.services.analysis.scheduler import AnalysisScheduler
from app.services.analysis.settings_store import MatchingSettingsManager
from camera_engine.frame_packet import FramePacket
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _assert_no_forbidden_fields, _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding, _unit_vec
from tests.test_processing_api_and_security import _make_sample_mp4


def _inspect_ort_worker(conn: Any, cfg_dict: dict[str, Any]) -> None:
    """Top-level spawnable worker echoing ORT thread settings from cfg_dict."""
    while True:
        try:
            req = conn.recv()
        except EOFError:
            break
        if req.get("cmd") == "shutdown":
            break
        conn.send(
            {
                "ok": True,
                "status": {
                    "state": "ready",
                    "model_name": "buffalo_l/w600k_r50",
                    "model_version": "ort-cfg-v1",
                    "dimension": 512,
                    "detector_name": "buffalo_l/det_10g",
                    "detector_version": "ort-det-v1",
                    "device": "cpu",
                    "providers_in_use": ["CPUExecutionProvider"],
                    "ort_intra_op_threads": cfg_dict.get("ort_intra_op_threads", 0),
                    "ort_inter_op_threads": cfg_dict.get("ort_inter_op_threads", 0),
                },
            }
        )


def _crash_once_worker(conn: Any, cfg_dict: dict[str, Any]) -> None:
    """Top-level spawnable worker crashing on its very first analyze_frame call, then succeeding cleanly."""
    _ = cfg_dict
    import numpy as _np

    calls = 0
    while True:
        try:
            req = conn.recv()
        except EOFError:
            break
        cmd = req.get("cmd")
        if cmd == "shutdown":
            conn.send({"ok": True})
            break
        if cmd == "warmup":
            conn.send(
                {
                    "ok": True,
                    "result": {
                        "state": "ready",
                        "model_name": "buffalo_l/w600k_r50",
                        "model_version": "spawn-retry-v1",
                        "dimension": 512,
                        "detector_name": "buffalo_l/det_10g",
                        "detector_version": "spawn-det-v1",
                        "device": "cpu",
                        "providers_in_use": ["CPUExecutionProvider"],
                        "last_error": None,
                    },
                }
            )
            continue
        if cmd == "analyze_frame":
            calls += 1
            if calls == 1:
                # Write a crash marker file or check pid; since respawn creates a new process, exit only when marker absent
                marker = Path(cfg_dict["model_dir"]) / "crashed_once.flag"
                if not marker.exists():
                    marker.write_text("1", encoding="utf-8")
                    import os as _os

                    _os._exit(9)
            vec = _np.zeros(512, dtype=_np.float32)
            vec[0] = 1.0
            conn.send(
                {
                    "ok": True,
                    "result": {
                        "image": {"width": 320, "height": 180},
                        "engine": {
                            "model_name": "buffalo_l/w600k_r50",
                            "model_version": "spawn-retry-v1",
                            "dimension": 512,
                            "detector_name": "buffalo_l/det_10g",
                            "detector_version": "spawn-det-v1",
                            "alignment_spec": "arcface_112_5pt_similarity",
                            "embedding_normalization": "l2",
                            "device": "cpu",
                            "providers_in_use": ["CPUExecutionProvider"],
                        },
                        "faces_detected": 1,
                        "faces_skipped_cap": 0,
                        "faces": [
                            {
                                "bbox": [50.0, 20.0, 150.0, 120.0],
                                "bbox_norm": [50 / 320, 20 / 180, 150 / 320, 120 / 180],
                                "landmarks_norm": [[0.2, 0.2], [0.4, 0.2], [0.3, 0.4], [0.2, 0.6], [0.4, 0.6]],
                                "det_score": 0.91,
                                "face_px": 100.0,
                                "border_touch": False,
                                "embedding_bytes": vec.tobytes(),
                                "embedding_error": None,
                            }
                        ],
                        "timings_ms": {"detect": 1.0, "align_embed": 1.0, "total": 2.0},
                    },
                }
            )


def test_fake_analyze_frame_cap_border_sorting_and_pipe_transport_benchmark(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TESTING", "1")
    v_a = _unit_vec(0)
    faces_spec = []
    # Create 22 faces with varying areas + one touching right border
    for i in range(22):
        side = 30.0 + i * 2.0
        x1 = 640.0 - side if i == 21 else 10.0 + i * 5.0
        faces_spec.append(
            {
                "bbox": (x1, 10.0, x1 + side, 10.0 + side),
                "det_score": 0.88,
                "landmarks": [
                    (x1 + 5, 15.0),
                    (x1 + side - 5, 15.0),
                    (x1 + side / 2, 20.0),
                    (x1 + 5, 25.0),
                    (x1 + side - 5, 25.0),
                ],
                "embedding": v_a,
            }
        )

    fake = FakeFaceEngine(handler=lambda _bgr: {"faces": faces_spec})
    client = FaceEngineClient(FaceEngineConfig(), testing_fake=fake)
    bgr = np.zeros((360, 640, 3), dtype=np.uint8)
    out = client.analyze_frame(bgr, det_size=640, max_faces=20)
    assert out["faces_detected"] == 22
    assert out["faces_skipped_cap"] == 2
    assert len(out["faces"]) == 20
    # Sorted largest area first, biggest face (i=21) touches x=640 border -> border_touch=True
    assert out["faces"][0]["border_touch"] is True
    assert out["faces"][0]["face_px"] >= out["faces"][-1]["face_px"]
    assert len(out["faces"][0]["landmarks_norm"]) == 5

    # Benchmark Pipe round-trip on 960x540 uint8 frame across threads (avoids single-thread Windows pipe buffer fill)
    import threading

    p_conn, c_conn = Pipe(duplex=True)
    big_bytes = np.zeros((540, 960, 3), dtype=np.uint8).tobytes()
    recv_errors: list[Exception] = []

    def _echo_worker() -> None:
        try:
            while True:
                msg = c_conn.recv()
                if msg is None:
                    break
                arr = np.frombuffer(msg["bytes"], dtype=np.uint8).reshape(msg["shape"])
                c_conn.send({"ok": True, "sum": int(arr[0, 0, 0])})
        except Exception as exc:  # pragma: no cover
            recv_errors.append(exc)

    th = threading.Thread(target=_echo_worker, daemon=True)
    th.start()
    times_ms = []
    for _ in range(10):
        t0 = time.perf_counter()
        p_conn.send({"bytes": big_bytes, "shape": (540, 960, 3)})
        ack = p_conn.recv()
        assert ack["ok"] is True
        times_ms.append((time.perf_counter() - t0) * 1000.0)
    p_conn.send(None)
    th.join(timeout=2.0)
    p_conn.close()
    c_conn.close()
    assert not recv_errors
    avg_ms = sum(times_ms) / len(times_ms)
    assert avg_ms < 60.0


def test_face_engine_worker_crash_triggers_single_retry_and_recovery(tmp_path: Path) -> None:
    cfg = FaceEngineConfig(model_dir=str(tmp_path), workers=1, job_timeout_seconds=5.0)
    client = FaceEngineClient(cfg, worker_target=_crash_once_worker)
    try:
        frame = np.zeros((180, 320, 3), dtype=np.uint8)
        # First call triggers crash in worker #1, client automatically retries once on freshly spawned worker #2
        res = client.analyze_frame(frame, det_size=640, max_faces=20)
        assert res["faces_detected"] == 1
        assert res["engine"]["model_version"] == "spawn-retry-v1"
        assert (tmp_path / "crashed_once.flag").is_file()
    finally:
        client.close()


def test_start_503_unavailable_mid_session_error_keeps_ingestion_alive_and_ws_analysis_result(
    app_ctx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESTING", "1")
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    # Health reports current phase + analysis metadata
    h = client.get("/api/system/health").json()
    assert h["phase"] == "10B"
    assert "engine_state" in h["analysis"]
    assert "gallery_size" in h["analysis"]
    assert "scheduler_queue_depths" in h["analysis"]

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-PIPE-6", source_mode="RECORDED")
    clip = _make_sample_mp4(tmp_path / "p6_clip.mp4", duration=2.5, fps=10, width=640, height=360)
    with clip.open("rb") as fh:
        assert client.post(
            f"/api/cameras/{cam['id']}/source-upload",
            headers=admin_hdr,
            files={"file": ("p6.mp4", fh, "video/mp4")},
        ).status_code == 200

    # 1) Failing warmup at start -> 503 ANALYSIS_UNAVAILABLE and leaves 0 active sessions
    failing_fake = FakeFaceEngine(fail_load_message="Broken ONNX weights")
    orig_engine = rt.face_engine
    rt.face_engine = FaceEngineClient(FaceEngineConfig(), testing_fake=failing_fake)
    try:
        r_503 = client.post(
            f"/api/cameras/{cam['id']}/processing/start",
            headers=admin_hdr,
            json={"recording_time_unknown": True, "analysis_enabled": True},
        )
        assert r_503.status_code == 503
        assert r_503.json()["error"]["code"] == "ANALYSIS_UNAVAILABLE"
    finally:
        rt.face_engine.close()

    # 2) Swap to fake engine that injects error on call 3 while keeping ingestion running, + emits candidate on calls 1-2
    v_a = _unit_vec(0)
    with SessionLocal() as db:
        _seed_person_with_embedding(db, settings, case_ref="CASE-WS-1", display_name="Real Hidden Name", vector=v_a)

    rt.gallery_cache.invalidate()
    call_num = {"n": 0}

    def _handler(_bgr: np.ndarray) -> dict[str, Any]:
        call_num["n"] += 1
        if call_num["n"] == 3:
            return {"raise_error": FaceEngineError("ENGINE_FRAME_FAIL", "Injected single frame fail")}
        return {
            "faces": [
                {
                    "bbox": (120.0, 60.0, 260.0, 200.0),
                    "det_score": 0.94,
                    "landmarks": [(150, 95), (210, 95), (180, 130), (155, 165), (205, 165)],
                    "embedding": v_a,
                }
            ]
        }

    rt.face_engine = FaceEngineClient(FaceEngineConfig(), testing_fake=FakeFaceEngine(handler=_handler))
    rt.analysis_scheduler._face_engine = rt.face_engine  # noqa: SLF001

    # Verify privacy-redacted + landmarks WS mode when show_names=False & show_landmarks=True
    assert (
        client.patch(
            "/api/settings/live-overlay",
            headers=admin_hdr,
            json={"show_names": False, "show_landmarks": True},
        ).status_code
        == 200
    )

    tk = client.post("/api/auth/ws-ticket", headers=op_hdr, json={"purpose": "frames", "camera_id": cam["id"]}).json()["ticket"]
    frame_seqs: list[int] = []
    analysis_msgs: list[dict[str, Any]] = []

    with client.websocket_connect(f"/ws/frames/{cam['id']}?ticket={tk}") as fws:
        _ = fws.receive_json()  # initial processing_status
        st_resp = client.post(
            f"/api/cameras/{cam['id']}/processing/start",
            headers=op_hdr,
            json={"recording_started_at": "2026-11-30T10:00:00Z", "sample_fps": 2.0},
        )
        assert st_resp.status_code == 200, st_resp.text
        sess_id = st_resp.json()["id"]

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            msg = fws.receive_json()
            if msg.get("type") == "frame_meta":
                _ = fws.receive_bytes()
                frame_seqs.append(int(msg["seq"]))
            elif msg.get("type") == "analysis_result":
                analysis_msgs.append(msg)
                _assert_no_forbidden_fields(msg)
                # Privacy check: never expose person display names on WS frames
                assert "Real Hidden Name" not in json.dumps(msg)
            elif msg.get("type") == "processing_status":
                if msg.get("processing", {}).get("state") == "completed":
                    break

    assert len(frame_seqs) >= 4
    assert len(analysis_msgs) >= 3
    for am in analysis_msgs:
        assert am["seq"] in frame_seqs
        assert am["faces"][0]["kind"] == "candidate"
        assert am["faces"][0]["case_ref"] == "CASE-WS-1"
        assert len(am["faces"][0]["landmarks_norm"]) == 5

    sess_row = client.get(f"/api/processing/sessions/{sess_id}", headers=op_hdr).json()
    assert sess_row["status"] == "completed"
    assert sess_row["analysis"]["counters"]["engine_errors"] >= 1
    assert sess_row["analysis"]["counters"]["frames_analyzed"] >= 3
    # Verify recorded video timestamp arithmetic: event_time = recording_started_at + pts_ms
    dets = client.get("/api/detections", headers=op_hdr).json()
    assert dets["total"] == 1
    d0 = dets["items"][0]
    assert d0["timestamp_source"] == "recording_start"
    assert d0["event_time"] is not None

    with SessionLocal() as db:
        actions = [a.action for a in db.scalars(select(AuditLog)).all()]
        assert "analysis_started" in actions
        assert "analysis_stopped" in actions

    rt.face_engine.close()
    rt.face_engine = orig_engine
    rt.analysis_scheduler._face_engine = orig_engine  # noqa: SLF001


def test_slow_engine_live_drops_vs_recorded_backpressure_writer_queue_scheduler_fairness_and_empty_gallery(
    app_ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESTING", "1")
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"].model_copy(update={"EVENT_WRITE_QUEUE_MAX": 2, "ANALYSIS_MAILBOX_RECORDED": 2})

    v_a = _unit_vec(0)

    def _slow_handler(_bgr: np.ndarray) -> dict[str, Any]:
        time.sleep(0.06)
        return {
            "faces": [
                {
                    "bbox": (80.0, 40.0, 200.0, 160.0),
                    "det_score": 0.91,
                    "landmarks": [(110, 70), (170, 70), (140, 100), (115, 135), (165, 135)],
                    "embedding": v_a,
                }
            ]
        }

    engine = FaceEngineClient(FaceEngineConfig(), testing_fake=FakeFaceEngine(handler=_slow_handler))
    gallery = GalleryCache(settings)
    mgr = MatchingSettingsManager(settings)
    writer = EventWriter(settings=settings, session_factory=SessionLocal)

    async def scenario() -> None:
        scheduler = AnalysisScheduler(
            settings=settings,
            session_factory=SessionLocal,
            face_engine=engine,
            gallery_cache=gallery,
            settings_manager=mgr,
            event_writer=writer,
        )
        scheduler.start()
        try:
            # 1) Empty gallery -> idle_no_enrolled_faces & zero detections saved
            with SessionLocal() as db:
                from app.models.facility import Facility, Location
                from app.models.camera import Camera

                fac = Facility(name="Sch Site", facility_type="custom")
                db.add(fac)
                db.flush()
                loc = Location(facility_id=fac.id, name="Zone S", location_type="zone")
                db.add(loc)
                db.flush()
                c_live = Camera(camera_code="SCH-L", name="Live", source_type="CCTV", source_mode="LIVE", location_id=loc.id, is_enabled=True, status="online")
                c_rec1 = Camera(camera_code="SCH-R1", name="Rec1", source_type="CCTV", source_mode="RECORDED", location_id=loc.id, is_enabled=True, status="online")
                c_rec2 = Camera(camera_code="SCH-R2", name="Rec2", source_type="CCTV", source_mode="RECORDED", location_id=loc.id, is_enabled=True, status="online")
                db.add_all([c_live, c_rec1, c_rec2])
                db.flush()
                for sid, cid, mode in [("sl", c_live.id, "LIVE"), ("sr1", c_rec1.id, "RECORDED"), ("sr2", c_rec2.id, "RECORDED")]:
                    db.add(ProcessingSession(id=sid, camera_id=cid, source_type="CCTV", source_mode=mode, status="running", sample_fps=4.0, max_frame_side=640, started_by=1))
                db.commit()
                live_cid, rec1_cid, rec2_cid = c_live.id, c_rec1.id, c_rec2.id

            bgr = np.zeros((240, 320, 3), dtype=np.uint8)
            now = datetime.now(timezone.utc)
            scheduler.register_session(session_id="sl", camera_id=live_cid, camera_code="SCH-L", source_mode="LIVE")
            await scheduler.enqueue_packet(
                FramePacket(
                    camera_id=live_cid,
                    camera_code="SCH-L",
                    source_type="CCTV",
                    source_mode="LIVE",
                    session_id="sl",
                    seq=1,
                    captured_at=now,
                    read_at=now,
                    timestamp_source="server_receive",
                    video_pts_ms=None,
                    width=320,
                    height=240,
                    original_width=320,
                    original_height=240,
                    timestamp_known=True,
                    frame_bgr=bgr,
                )
            )
            await scheduler.drain_session("sl")
            assert scheduler.get_session_analysis_summary("sl")["state"] == "idle_no_enrolled_faces"

            # Enroll person & invalidate -> seamlessly recovers to running & produces detections!
            with SessionLocal() as db:
                _seed_person_with_embedding(db, settings, case_ref="CASE-SCH-1", vector=v_a)
            gallery.invalidate()

            # 2) LIVE bursts 8 frames into mailbox(cap=1) while engine takes 60ms -> drops old stale frames!
            for seq in range(2, 10):
                t_p = datetime.now(timezone.utc)
                await scheduler.enqueue_packet(
                    FramePacket(
                        camera_id=live_cid,
                        camera_code="SCH-L",
                        source_type="CCTV",
                        source_mode="LIVE",
                        session_id="sl",
                        seq=seq,
                        captured_at=t_p,
                        read_at=t_p,
                        timestamp_source="server_receive",
                        video_pts_ms=None,
                        width=320,
                        height=240,
                        original_width=320,
                        original_height=240,
                        timestamp_known=True,
                        frame_bgr=bgr,
                    )
                )
                await asyncio.sleep(0.005)
            await scheduler.drain_session("sl")
            sum_live = scheduler.get_session_analysis_summary("sl")
            assert sum_live["state"] == "running"
            assert sum_live["counters"]["frames_skipped_busy"] > 0

            # 3) RECORDED R1 floods while R2 also submits: 0 dropped/skipped_busy AND round-robin fairness executes both!
            scheduler.register_session(session_id="sr1", camera_id=rec1_cid, camera_code="SCH-R1", source_mode="RECORDED")
            scheduler.register_session(session_id="sr2", camera_id=rec2_cid, camera_code="SCH-R2", source_mode="RECORDED")
            tasks = []
            for s in range(1, 7):
                tasks.append(
                    asyncio.create_task(
                        scheduler.enqueue_packet(
                            FramePacket(
                                camera_id=rec1_cid,
                                camera_code="SCH-R1",
                                source_type="CCTV",
                                source_mode="RECORDED",
                                session_id="sr1",
                                seq=s,
                                captured_at=datetime.now(timezone.utc),
                                read_at=datetime.now(timezone.utc),
                                timestamp_source="recording_clock_unknown",
                                video_pts_ms=s * 500.0,
                                width=320,
                                height=240,
                                original_width=320,
                                original_height=240,
                                timestamp_known=False,
                                frame_bgr=bgr,
                            )
                        )
                    )
                )
            for s in range(1, 3):
                tasks.append(
                    asyncio.create_task(
                        scheduler.enqueue_packet(
                            FramePacket(
                                camera_id=rec2_cid,
                                camera_code="SCH-R2",
                                source_type="CCTV",
                                source_mode="RECORDED",
                                session_id="sr2",
                                seq=s,
                                captured_at=now + timedelta(seconds=s),
                                read_at=datetime.now(timezone.utc),
                                timestamp_source="recording_start",
                                video_pts_ms=s * 500.0,
                                width=320,
                                height=240,
                                original_width=320,
                                original_height=240,
                                timestamp_known=True,
                                frame_bgr=bgr,
                            )
                        )
                    )
                )
            await asyncio.gather(*tasks)
            await scheduler.drain_session("sr1")
            await scheduler.drain_session("sr2")
            s1 = scheduler.get_session_analysis_summary("sr1")
            s2 = scheduler.get_session_analysis_summary("sr2")
            assert s1["counters"]["frames_analyzed"] == 6
            assert s1["counters"]["frames_skipped_busy"] == 0
            assert s2["counters"]["frames_analyzed"] == 2
            assert s2["counters"]["frames_skipped_busy"] == 0

            # Unknown recorded clock timestamp verified cleanly
            with SessionLocal() as db:
                r1_det = db.scalar(select(Detection).where(Detection.camera_id == rec1_cid))
                assert r1_det is not None
                assert r1_det.event_time is None
                assert r1_det.timestamp_source == "recording_clock_unknown"
                assert r1_det.video_pts_ms_first == 500.0
        finally:
            await scheduler.stop()
            engine.close()

    asyncio.run(scenario())


def test_event_writer_full_queue_applies_backpressure_without_losing_events(app_ctx) -> None:
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"].model_copy(update={"EVENT_WRITE_QUEUE_MAX": 2})

    with SessionLocal() as db:
        from app.models.camera import Camera
        from app.models.facility import Facility, Location

        fac = Facility(name="Queue Site", facility_type="custom")
        db.add(fac)
        db.flush()
        loc = Location(facility_id=fac.id, name="Zone Q", location_type="zone")
        db.add(loc)
        db.flush()
        cams = []
        persons = []
        for idx in range(6):
            c = Camera(
                camera_code=f"QCAM-{idx}",
                name=f"QCam {idx}",
                source_type="CCTV",
                source_mode="LIVE",
                location_id=loc.id,
                is_enabled=True,
                status="online",
            )
            db.add(c)
            db.flush()
            cams.append(c.id)
            persons.append(_seed_person_with_embedding(db, settings, case_ref=f"QCASE-{idx}", vector=_unit_vec(idx)).id)
            db.add(
                ProcessingSession(
                    id=f"qsess-{idx}",
                    camera_id=c.id,
                    source_type="CCTV",
                    source_mode="LIVE",
                    status="running",
                    sample_fps=2.0,
                    max_frame_side=640,
                    started_by=1,
                )
            )
        db.commit()

    def _slow_commit(_db, _det, _path: Path) -> None:
        time.sleep(0.05)

    writer = EventWriter(settings=settings, session_factory=SessionLocal, before_commit_hook=_slow_commit)

    async def scenario() -> None:
        writer.start()
        t0 = datetime.now(timezone.utc)
        tasks = [
            asyncio.create_task(
                writer.enqueue(
                    CandidateWriteTask(
                        session_id=f"qsess-{i}",
                        camera_id=cams[i],
                        person_id=persons[i],
                        case_ref=f"QCASE-{i}",
                        event_time=t0 + timedelta(seconds=i),
                        first_seen_at=t0 + timedelta(seconds=i),
                        last_seen_at=t0 + timedelta(seconds=i),
                        video_pts_ms=None,
                        timestamp_source="server_receive",
                        ingested_at=t0,
                        similarity_score=0.82,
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
                        face_px=95.0,
                        det_score=0.9,
                        bbox_json={"bbox_px": [0, 0, 95, 95]},
                        evidence_jpeg=b"\xff\xd8\xff\xd9",
                        seen_mono=time.monotonic(),
                    )
                )
            )
            for i in range(6)
        ]
        await asyncio.gather(*tasks)
        await writer.stop()

    asyncio.run(scenario())
    assert writer.writes_completed == 6
    assert writer.write_errors == 0
    with SessionLocal() as db:
        assert len(list(db.scalars(select(Detection)).all())) == 6


def test_face_eval_runner_and_cli_on_synthetic_eval_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("TESTING", "1")
    eval_dir = tmp_path / "eval_tree"
    (eval_dir / "alice" / "enroll").mkdir(parents=True)
    (eval_dir / "alice" / "probe").mkdir(parents=True)
    (eval_dir / "bob" / "enroll").mkdir(parents=True)
    (eval_dir / "bob" / "probe").mkdir(parents=True)
    (eval_dir / "unknown").mkdir(parents=True)

    def _save_img(p: Path, tag_val: int) -> None:
        arr = np.full((240, 240, 3), tag_val, dtype=np.uint8)
        Image.fromarray(arr, mode="RGB").save(p, format="JPEG")

    _save_img(eval_dir / "alice" / "enroll" / "a1.jpg", 10)
    _save_img(eval_dir / "alice" / "probe" / "ap1.jpg", 11)
    _save_img(eval_dir / "bob" / "enroll" / "b1.jpg", 100)
    _save_img(eval_dir / "bob" / "probe" / "bp1.jpg", 101)
    _save_img(eval_dir / "unknown" / "bad.jpg", 200)

    v_a = _unit_vec(0)
    v_b = _unit_vec(1)

    def _eval_handler(bgr: np.ndarray) -> dict[str, Any]:
        mean_val = float(bgr.mean())
        if mean_val > 180.0:
            return {"faces": []}  # unknown/bad rejected cleanly
        vec = v_a if mean_val < 50.0 else v_b
        return {
            "faces": [
                {
                    "bbox": (40.0, 40.0, 200.0, 200.0),
                    "det_score": 0.95,
                    "landmarks": [(80, 90), (160, 90), (120, 120), (85, 160), (155, 160)],
                    "embedding": vec,
                }
            ]
        }

    fake_engine = FakeFaceEngine(handler=_eval_handler)
    client = FaceEngineClient(FaceEngineConfig(), testing_fake=fake_engine)
    from app.config import Settings

    cfg = Settings(BIOMETRIC_ENCRYPTION_KEY="k" * 44, SECRETS_ENCRYPTION_KEY="k" * 44, STORAGE_DIR=str(tmp_path / "st"))
    csv_out = tmp_path / "scores.csv"
    report = run_face_evaluation(eval_dir=eval_dir, face_engine=client, settings=cfg, csv_path=csv_out)
    assert report["counts"]["persons"] == 2
    assert report["counts"]["genuine_comparisons"] == 2
    assert report["counts"]["impostor_comparisons"] == 2
    assert report["counts"]["rejected_count"] == 1
    assert report["genuine_dist"]["min"] == pytest.approx(1.0, abs=1e-4)
    assert report["impostor_dist"]["max"] == pytest.approx(0.0, abs=1e-4)
    assert csv_out.is_file()
    lines = csv_out.read_text(encoding="utf-8").strip().splitlines()
    assert lines[0] == "category,person_id,probe_file,compared_person_id,score"
    assert len(lines) == 5

    # Missing directory returns exit code 2 on CLI
    rc_missing = cli_main(["face-eval", "--eval-dir", str(tmp_path / "does_not_exist")])
    assert rc_missing == 2
    captured = capsys.readouterr()
    assert "not found" in captured.err.lower()


def test_guarded_webrtc_degraded_mode_does_not_block_cctv_recorded_or_face_matching(
    app_ctx,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When av/aiortc cannot import, mobile signaling/LIVE start return 503 while CCTV/recorded + Phase 6 matching work."""
    import io
    import sys

    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    runtime = client.app.state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    fac, loc, cctv_cam = _setup_site_and_camera(client, admin_hdr)
    site_id = fac["id"]
    loc_id = loc["id"]
    cctv_cam_id = cctv_cam["id"]
    mob_resp = client.post(
        "/api/cameras",
        headers=admin_hdr,
        json={
            "camera_code": "CAM-MOB-DEG",
            "name": "Mobile Degraded Mode",
            "source_type": "MOBILE",
            "source_mode": "LIVE",
            "facility_id": site_id,
            "location_id": loc_id,
            "sample_fps": 2.0,
        },
    )
    assert mob_resp.status_code == 201, mob_resp.text
    mob_cam_id = mob_resp.json()["id"]
    users = client.get("/api/users", headers=admin_hdr).json()
    op_id = next(u["id"] for u in users if u["username"] == "operator")
    client.put(f"/api/cameras/{mob_cam_id}/operators", headers=admin_hdr, json={"user_ids": [op_id]})

    v_a = _unit_vec(2)
    monkeypatch.setenv("TESTING", "1")
    runtime.face_engine = FaceEngineClient(
        FaceEngineConfig(),
        testing_fake=FakeFaceEngine(
            handler=lambda _bgr: {
                "embedding": v_a,
                "faces": [
                    {
                        "bbox": (40.0, 20.0, 140.0, 120.0),
                        "det_score": 0.94,
                        "landmarks": [(60, 40), (110, 40), (85, 65), (65, 95), (105, 95)],
                        "embedding": v_a,
                    }
                ],
            }
        ),
    )
    runtime.analysis_scheduler._face_engine = runtime.face_engine  # noqa: SLF001
    runtime.face_engine.warmup()

    buf = io.BytesIO()
    Image.new("RGB", (320, 240), (20, 40, 60)).save(buf, format="JPEG")
    reg = client.post(
        "/api/persons/register",
        headers=op_hdr,
        files={"photo": ("person.jpg", buf.getvalue(), "image/jpeg")},
        data={
            "case_ref": "DEG-CASE-01",
            "display_name": "Degraded Mode Subject",
            "case_type": "other",
            "authorization_confirmed": "true",
            "acknowledge_warnings": "true",
        },
    )
    assert reg.status_code == 201, reg.text
    person_id = reg.json()["person"]["id"]

    clip_path = tmp_path / "cctv_degraded.mp4"
    _make_sample_mp4(clip_path, duration=2.0, fps=6)
    with clip_path.open("rb") as fh:
        up = client.post(
            f"/api/cameras/{cctv_cam_id}/source-upload",
            headers=admin_hdr,
            files={"file": ("cctv_degraded.mp4", fh, "video/mp4")},
        )
    assert up.status_code in {200, 201}, up.text

    # Simulate av/aiortc blocked at runtime (e.g., Windows Application Control / missing DLL)
    monkeypatch.setitem(sys.modules, "av", None)

    health = client.get("/api/system/health")
    assert health.status_code == 200
    gw_health = health.json()["mobile_gateway"]
    assert gw_health["aiortc_importable"] is False
    assert isinstance(gw_health["error"], str) and gw_health["error"]
    assert "\n" not in gw_health["error"]

    dummy_sdp = "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\nc=IN IP4 0.0.0.0\r\na=mid:0\r\na=sendonly\r\na=rtpmap:96 VP8/90000\r\n"
    pub_res = client.post(
        f"/api/cameras/{mob_cam_id}/mobile/offer",
        headers=op_hdr,
        json={"sdp": dummy_sdp, "type": "offer", "facing_mode": "environment"},
    )
    assert pub_res.status_code == 503
    assert pub_res.json()["error"]["code"] == "WEBRTC_UNAVAILABLE"

    view_res = client.post(
        f"/api/cameras/{mob_cam_id}/viewer/offer",
        headers=admin_hdr,
        json={"sdp": dummy_sdp.replace("a=sendonly", "a=recvonly"), "type": "offer"},
    )
    assert view_res.status_code == 503
    assert view_res.json()["error"]["code"] == "WEBRTC_UNAVAILABLE"

    mob_proc_res = client.post(f"/api/cameras/{mob_cam_id}/processing/start", headers=op_hdr, json={})
    assert mob_proc_res.status_code == 503
    assert mob_proc_res.json()["error"]["code"] == "WEBRTC_UNAVAILABLE"

    # CCTV/RECORDED processing + Phase 6 matching still runs end-to-end while WebRTC is unavailable
    cctv_proc = client.post(
        f"/api/cameras/{cctv_cam_id}/processing/start",
        headers=admin_hdr,
        json={
            "recording_started_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "analysis_enabled": True,
        },
    )
    assert cctv_proc.status_code == 200, cctv_proc.text
    cctv_sess_id = cctv_proc.json()["id"]

    completed_row = None
    for _ in range(80):
        s_row = client.get(f"/api/processing/sessions/{cctv_sess_id}", headers=admin_hdr).json()
        if s_row["status"] == "completed":
            completed_row = s_row
            break
        time.sleep(0.1)
    assert completed_row is not None

    found_detections: list[dict[str, Any]] = []
    for _ in range(30):
        lst = client.get("/api/detections", headers=admin_hdr)
        assert lst.status_code == 200
        if lst.json()["items"]:
            found_detections = lst.json()["items"]
            break
        time.sleep(0.1)

    assert len(found_detections) >= 1
    assert found_detections[0]["person_id"] == person_id
    assert found_detections[0]["camera_id"] == cctv_cam_id
    with SessionLocal() as db:
        sess = db.scalar(
            select(ProcessingSession).where(ProcessingSession.camera_id == cctv_cam_id).order_by(ProcessingSession.id.desc())
        )
        assert sess is not None
        assert sess.candidates_created >= 1


def test_c1_c3_c4_coverage_invariant_rolling_warning_and_ort_threads(
    app_ctx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify C1 coverage invariant <=1.0 across FrameBus drops, C3 rolling 60s warning, and C4 ORT thread config."""
    monkeypatch.setenv("TESTING", "1")
    SessionLocal = app_ctx["SessionLocal"]
    base_settings = app_ctx["settings"]
    settings = base_settings.model_copy(
        update={
            "COVERAGE_WARN": 0.5,
            "FACE_ORT_INTRA_OP_THREADS": 4,
            "FACE_ORT_INTER_OP_THREADS": 1,
        }
    )

    from app.config import Settings, validate_security_settings
    from app.services.analysis.scheduler import FaceMatchConsumer
    from camera_engine.frame_bus import FrameBus

    with pytest.raises(RuntimeError, match="COVERAGE_WARN"):
        validate_security_settings(base_settings.model_copy(update={"COVERAGE_WARN": 0.01}))
    with pytest.raises(RuntimeError, match="FACE_ORT_INTRA_OP_THREADS"):
        validate_security_settings(base_settings.model_copy(update={"FACE_ORT_INTRA_OP_THREADS": -1}))

    # C4: spawned worker receives ort thread caps inside cfg_dict and reports in status()
    ort_client = FaceEngineClient(
        FaceEngineConfig(ort_intra_op_threads=4, ort_inter_op_threads=1),
        worker_target=_inspect_ort_worker,
    )
    try:
        ort_meta = ort_client.warmup()
        assert ort_meta["ort_intra_op_threads"] == 4
        assert ort_meta["ort_inter_op_threads"] == 1
    finally:
        ort_client.close()

    # C1 + C3: simulate heavy LIVE overload through FrameBus (drop_oldest) -> AnalysisScheduler
    fake_clock = {"t": 100.0}
    v_a = _unit_vec(0)

    def _slow_live(_bgr: np.ndarray) -> dict[str, Any]:
        time.sleep(0.06)
        fake_clock["t"] += 0.5
        return {
            "faces": [
                {
                    "bbox": (40.0, 40.0, 140.0, 140.0),
                    "det_score": 0.92,
                    "landmarks": [(60, 60), (110, 60), (85, 85), (65, 115), (105, 115)],
                    "embedding": v_a,
                }
            ]
        }

    with SessionLocal() as db:
        from app.models.camera import Camera
        from app.models.facility import Facility, Location

        fac = Facility(name="C1 Site", facility_type="custom")
        db.add(fac)
        db.flush()
        loc = Location(facility_id=fac.id, name="Zone C1", location_type="zone")
        db.add(loc)
        db.flush()
        cam = Camera(
            camera_code="CAM-C1-LIVE",
            name="C1 Live",
            source_type="CCTV",
            source_mode="LIVE",
            location_id=loc.id,
            is_enabled=True,
            status="online",
        )
        db.add(cam)
        db.flush()
        _seed_person_with_embedding(db, settings, case_ref="CASE-C1", vector=v_a)
        db.add(
            ProcessingSession(
                id="sess-c1",
                camera_id=cam.id,
                source_type="CCTV",
                source_mode="LIVE",
                status="running",
                sample_fps=4.0,
                max_frame_side=640,
                started_by=1,
            )
        )
        db.commit()
        cam_id = cam.id

    engine = FaceEngineClient(FaceEngineConfig(), testing_fake=FakeFaceEngine(handler=_slow_live))
    gallery = GalleryCache(settings)
    mgr = MatchingSettingsManager(settings)
    writer = EventWriter(settings=settings, session_factory=SessionLocal)

    async def scenario() -> None:
        bus = FrameBus(clock=lambda: fake_clock["t"])
        scheduler = AnalysisScheduler(
            settings=settings,
            session_factory=SessionLocal,
            face_engine=engine,
            gallery_cache=gallery,
            settings_manager=mgr,
            event_writer=writer,
            frame_bus=bus,
            clock=lambda: fake_clock["t"],
        )
        consumer = FaceMatchConsumer(scheduler)
        consumer.queue_maxsize = 2
        bus.register_consumer(consumer)
        await bus.start()
        scheduler.start()
        try:
            scheduler.register_session(session_id="sess-c1", camera_id=cam_id, camera_code="CAM-C1-LIVE", source_mode="LIVE")
            bgr = np.zeros((240, 320, 3), dtype=np.uint8)
            now = datetime.now(timezone.utc)
            for seq in range(1, 16):
                fake_clock["t"] += 0.25
                await bus.publish(
                    FramePacket(
                        camera_id=cam_id,
                        camera_code="CAM-C1-LIVE",
                        source_type="CCTV",
                        source_mode="LIVE",
                        session_id="sess-c1",
                        seq=seq,
                        captured_at=now,
                        read_at=now,
                        timestamp_source="server_receive",
                        video_pts_ms=None,
                        width=320,
                        height=240,
                        original_width=320,
                        original_height=240,
                        timestamp_known=True,
                        frame_bgr=bgr,
                        sampled_mono=fake_clock["t"],
                    )
                )
                await asyncio.sleep(0.01)
                mid = scheduler.get_session_analysis_summary("sess-c1")
                mc = mid["counters"]
                assert 0.0 <= mid["coverage"]["ratio"] <= 1.0
                assert 0.0 <= mid["coverage"]["rolling_60s_ratio"] <= 1.0
                assert mc["frames_analyzed"] + mc["frames_dropped_before_analysis"] + mc["frames_skipped_busy"] <= mc["frames_sampled"]

            await scheduler.drain_session("sess-c1")
            await bus.drain_session("sess-c1")
            await bus.notify_session_ended("sess-c1", cam_id, "user_stopped", clear_queued=True)
            final = scheduler.finalize_session_summary("sess-c1", cam_id)
            assert final is not None
            fc = final["counters"]
            assert fc["frames_sampled"] == 15
            assert fc["frames_analyzed"] >= 1
            assert (fc["frames_dropped_before_analysis"] + fc["frames_skipped_busy"]) > 0
            assert fc["frames_analyzed"] < 15
            assert fc["frames_analyzed"] + fc["frames_dropped_before_analysis"] + fc["frames_skipped_busy"] <= fc["frames_sampled"]
            assert 0.0 <= final["coverage"]["ratio"] <= 1.0
            assert 0.0 <= final["coverage"]["rolling_60s_ratio"] <= 1.0
            assert final["coverage"]["low_coverage_warning"] is True
        finally:
            await bus.stop()
            await scheduler.stop()
            engine.close()

    asyncio.run(scenario())


def test_c2_analysis_disabled_toggle_503_leaves_zero_sessions_and_mobile_live_analysis(
    app_ctx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Close C2 gaps: analysis_enabled=false produces 0 detections, 503 leaves 0 sessions, MOBILE+LIVE analyzes frames."""
    monkeypatch.setenv("TESTING", "1")
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    # Health exposes C3/C4 fields
    h = client.get("/api/system/health").json()
    assert h["analysis"]["coverage_warn"] == pytest.approx(settings.COVERAGE_WARN)
    assert "ort_intra_op_threads" in h["analysis"]

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-C2-OFF", source_mode="RECORDED")
    clip = _make_sample_mp4(tmp_path / "c2_off.mp4", duration=1.5, fps=6, width=320, height=240)
    with clip.open("rb") as fh:
        assert (
            client.post(
                f"/api/cameras/{cam['id']}/source-upload",
                headers=admin_hdr,
                files={"file": ("c2.mp4", fh, "video/mp4")},
            ).status_code
            == 200
        )

    v_a = _unit_vec(3)
    with SessionLocal() as db:
        _seed_person_with_embedding(db, settings, case_ref="CASE-C2-OFF", vector=v_a)
    rt.gallery_cache.invalidate()

    orig_engine = rt.face_engine
    # 503 failure leaves 0 active sessions
    bad_engine = FaceEngineClient(FaceEngineConfig(), testing_fake=FakeFaceEngine(fail_load_message="Load fail"))
    rt.face_engine = bad_engine
    try:
        r503 = client.post(
            f"/api/cameras/{cam['id']}/processing/start",
            headers=admin_hdr,
            json={"recording_time_unknown": True, "analysis_enabled": True},
        )
        assert r503.status_code == 503
        assert client.get("/api/processing/sessions?active_only=true", headers=admin_hdr).json() == []
    finally:
        bad_engine.close()

    # Valid engine, but analysis_enabled=false -> completes with analysis.enabled=False and 0 detections
    good_engine = FaceEngineClient(
        FaceEngineConfig(),
        testing_fake=FakeFaceEngine(
            handler=lambda _b: {
                "faces": [
                    {
                        "bbox": (40.0, 40.0, 160.0, 160.0),
                        "det_score": 0.95,
                        "landmarks": [(65, 70), (130, 70), (98, 100), (70, 130), (125, 130)],
                        "embedding": v_a,
                    }
                ]
            }
        ),
    )
    rt.face_engine = good_engine
    rt.analysis_scheduler._face_engine = good_engine  # noqa: SLF001
    try:
        st_off = client.post(
            f"/api/cameras/{cam['id']}/processing/start",
            headers=op_hdr,
            json={"recording_time_unknown": True, "analysis_enabled": False},
        )
        assert st_off.status_code == 200, st_off.text
        sid_off = st_off.json()["id"]
        for _ in range(50):
            row = client.get(f"/api/processing/sessions/{sid_off}", headers=op_hdr).json()
            if row["status"] == "completed":
                break
            time.sleep(0.1)
        assert row["analysis_enabled"] is False
        assert row["analysis"]["enabled"] is False
        assert row["analysis"]["state"] == "off"
        assert client.get("/api/detections", headers=op_hdr).json()["total"] == 0

        # MOBILE + LIVE stream analysis via gateway LatestFrameSlot -> MobileSlotSampler -> AnalysisScheduler
        fac, loc, mob_cam = _setup_site_and_camera(client, admin_hdr, code="CAM-C2-MOB", source_type="MOBILE", source_mode="LIVE")
        _ = fac, loc
        users = client.get("/api/users", headers=admin_hdr).json()
        op_id = next(u["id"] for u in users if u["username"] == "operator")
        client.put(f"/api/cameras/{mob_cam['id']}/operators", headers=admin_hdr, json={"user_ids": [op_id]})

        from camera_engine.mobile.frame_slot import LatestFrameSlot

        class _FakeMobFrame:
            def __init__(self, arr: np.ndarray) -> None:
                self._arr = arr
                self.height, self.width = arr.shape[:2]

            def to_ndarray(self, format: str = "bgr24") -> np.ndarray:
                _ = format
                return self._arr

        mob_slot = LatestFrameSlot()
        mob_slot.put(
            _FakeMobFrame(np.zeros((240, 320, 3), dtype=np.uint8)),
            captured_at_utc=datetime.now(timezone.utc),
            captured_monotonic=time.monotonic(),
        )
        mob_info = {
            "session_id": "mob-gw-1",
            "camera_id": mob_cam["id"],
            "operator_id": op_id,
            "operator_username": "operator",
            "state": "connected",
            "frames_received": 3,
            "dropped_frames": 0,
            "fps": 2.0,
            "width": 320,
            "height": 240,
            "viewer_count": 0,
        }
        orig_get_info = rt.gateway.get_session_info
        orig_get_slot = rt.gateway.get_frame_slot
        orig_get_sum = rt.gateway.get_camera_summary
        monkeypatch.setattr(
            rt.gateway,
            "get_session_info",
            lambda cid: mob_info if cid == mob_cam["id"] else orig_get_info(cid),
        )
        monkeypatch.setattr(
            rt.gateway,
            "get_frame_slot",
            lambda cid: mob_slot if cid == mob_cam["id"] else orig_get_slot(cid),
        )
        monkeypatch.setattr(
            rt.gateway,
            "get_camera_summary",
            lambda cid: mob_info if cid == mob_cam["id"] else orig_get_sum(cid),
        )

        mob_start = client.post(
            f"/api/cameras/{mob_cam['id']}/processing/start",
            headers=op_hdr,
            json={"sample_fps": 4.0, "analysis_enabled": True},
        )
        assert mob_start.status_code == 200, mob_start.text
        for _ in range(40):
            if client.get("/api/detections", headers=op_hdr).json()["total"] >= 1:
                break
            time.sleep(0.1)
        assert client.get("/api/detections", headers=op_hdr).json()["total"] >= 1
        client.post(f"/api/cameras/{mob_cam['id']}/processing/stop", headers=op_hdr)
    finally:
        good_engine.close()
        rt.face_engine = orig_engine
        rt.analysis_scheduler._face_engine = orig_engine  # noqa: SLF001
