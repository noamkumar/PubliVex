from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time

import cv2
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytest
from sqlalchemy import select

from ai_engine.ocr import clock_reader
from ai_engine.worker import FakeFaceEngine, FaceEngineClient, FaceEngineConfig
from app.database.base import utc_now
from app.models.audit import AuditLog
from app.models.detection import Detection
from app.services.analysis.event_writer import EventWriter
from app.services.analysis.gallery_cache import GalleryCache
from app.services.analysis.scheduler import AnalysisScheduler
from app.services.analysis.settings_store import MatchingSettingsManager
from camera_engine.frame_bus import FramePacket
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding


def _uvec(seed: int, dim: int = 512) -> np.ndarray:
    v = np.random.default_rng(seed).normal(0.0, 1.0, size=dim).astype(np.float32)
    v /= np.linalg.norm(v)
    return v


def _load_crisp_font(size: int = 24) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        Path(r"C:\Windows\Fonts\arialbd.ttf"),
        Path(r"C:\Windows\Fonts\arial.ttf"),
        Path(r"C:\Windows\Fonts\consolab.ttf"),
    ]
    for cand in candidates:
        if cand.is_file():
            try:
                return ImageFont.truetype(str(cand), size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _make_clock_clip(
    out_path: Path,
    timestamps: list[str],
    *,
    fps: float = 1.0,
    size: tuple[int, int] = (640, 360),
    corner: str = "top_left",
) -> Path:
    font = _load_crisp_font(size=24)
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(out_path), fourcc, float(fps), size)
    assert writer.isOpened()
    try:
        for text in timestamps:
            img = Image.new("RGB", size, (36, 48, 66))
            draw = ImageDraw.Draw(img)
            if text:
                if corner == "top_left":
                    box = (12, 10, 330, 72)
                    xy = (20, 16)
                else:
                    box = (size[0] - 340, size[1] - 74, size[0] - 12, size[1] - 10)
                    xy = (size[0] - 332, size[1] - 68)
                draw.rectangle(box, fill=(10, 10, 12))
                draw.multiline_text(xy, text, fill=(255, 255, 255), font=font, spacing=4)
            bgr = cv2.cvtColor(np.asarray(img, dtype=np.uint8), cv2.COLOR_RGB2BGR)
            writer.write(bgr)
    finally:
        writer.release()
    return out_path


@pytest.fixture(autouse=True)
def _testing_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TESTING", "1")


def test_u2_ocr_timestamp_parser_formats_ambiguity_and_repair() -> None:
    """Verify 2-line AM/PM, ISO, DMY slash/dot, OCR digit repair, ambiguity detection, and timezone localization."""
    # Two-line MDY with 00:19:24 AM
    p1 = clock_reader.parse_overlay_timestamp("02/21/2021\n00:19:24 AM", date_format="auto", timezone_name="UTC")
    assert p1 is not None
    assert p1.inferred_format == "MDY" and p1.ambiguous_date is False
    assert p1.naive_dt == datetime(2021, 2, 21, 0, 19, 24)
    assert p1.utc_dt == datetime(2021, 2, 21, 0, 19, 24, tzinfo=timezone.utc)

    # ISO YYYY-MM-DD HH:MM:SS
    p2 = clock_reader.parse_overlay_timestamp("2026-06-15 14:30:05", date_format="auto", timezone_name="UTC")
    assert p2 is not None and p2.inferred_format == "YMD" and not p2.ambiguous_date
    assert p2.naive_dt == datetime(2026, 6, 15, 14, 30, 5)

    # Unambiguous DMY slash and dot separators
    p3 = clock_reader.parse_overlay_timestamp("21/02/2021 15:04:05")
    assert p3 is not None and p3.inferred_format == "DMY" and p3.naive_dt == datetime(2021, 2, 21, 15, 4, 5)
    p4 = clock_reader.parse_overlay_timestamp("21.02.2021 15:04:05")
    assert p4 is not None and p4.inferred_format == "DMY" and p4.naive_dt == datetime(2021, 2, 21, 15, 4, 5)

    # OCR digit confusion repair (O->0, I->1, S->5) + concatenated PM
    p5 = clock_reader.parse_overlay_timestamp("2O26-O6-IS I2:0S:0IPM")
    assert p5 is not None and p5.naive_dt == datetime(2026, 6, 15, 12, 5, 1)

    # Ambiguous date detection + manual DMY/MDY override + Asia/Kolkata localization (-05:30 UTC)
    p_amb = clock_reader.parse_overlay_timestamp("05/06/2026 10:15:00", date_format="auto", timezone_name="Asia/Kolkata")
    assert p_amb is not None and p_amb.ambiguous_date is True
    assert p_amb.mdy_naive == datetime(2026, 5, 6, 10, 15, 0)
    assert p_amb.dmy_naive == datetime(2026, 6, 5, 10, 15, 0)

    p_dmy = clock_reader.parse_overlay_timestamp("05/06/2026 10:15:00", date_format="DMY", timezone_name="Asia/Kolkata")
    assert p_dmy is not None and p_dmy.ambiguous_date is False
    assert p_dmy.naive_dt == datetime(2026, 6, 5, 10, 15, 0)
    assert p_dmy.utc_dt == datetime(2026, 6, 5, 4, 45, 0, tzinfo=timezone.utc)


def test_u2_ocr_video_verdicts_api_detection_and_audit(app_ctx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify verified/not_advancing/inconsistent/ambiguous_date_format/not_found/unavailable verdicts and API endpoint."""
    # 1. Unit tests of detect_video_time_overlay verdicts with scripted ocr_fn over real blank MP4
    blank_clip = _make_clock_clip(tmp_path / "blank_4s.mp4", ["", "", "", ""], fps=1.0)

    def _make_seq_ocr(lines_by_sec: list[str]):
        idx = {"n": 0}

        def _fn(bgr: np.ndarray, roi_norm=None, date_format="auto", timezone_name="UTC"):
            i = min(idx["n"], len(lines_by_sec) - 1)
            idx["n"] += 1
            raw = lines_by_sec[i]
            parsed = clock_reader.parse_overlay_timestamp(raw, date_format=date_format, timezone_name=timezone_name)
            return {
                "ocr_available": True,
                "found": parsed is not None,
                "raw_text": raw,
                "confidence": 0.96 if parsed else 0.0,
                "parsed_utc": parsed.utc_dt.isoformat().replace("+00:00", "Z") if (parsed and parsed.utc_dt) else None,
                "parsed_naive": parsed.naive_dt.isoformat() if (parsed and parsed.naive_dt) else None,
                "inferred_format": parsed.inferred_format if parsed else None,
                "ambiguous_date": parsed.ambiguous_date if parsed else False,
                "roi_norm": roi_norm or {"x": 0.0, "y": 0.0, "w": 0.5, "h": 0.25},
                "mdy_naive": parsed.mdy_naive.isoformat() if (parsed and parsed.mdy_naive) else None,
                "dmy_naive": parsed.dmy_naive.isoformat() if (parsed and parsed.dmy_naive) else None,
            }

        return _fn

    roi_box = {"x": 0.0, "y": 0.0, "w": 0.5, "h": 0.25}
    res_frozen = clock_reader.detect_video_time_overlay(
        blank_clip,
        roi_norm=roi_box,
        sample_frames=4,
        ocr_fn=_make_seq_ocr(["2026-06-15 10:00:00"] * 4),
    )
    assert res_frozen["verdict"] == "not_advancing"

    res_jump = clock_reader.detect_video_time_overlay(
        blank_clip,
        roi_norm=roi_box,
        sample_frames=4,
        ocr_fn=_make_seq_ocr(
            [
                "2026-06-15 10:00:00",
                "2026-06-15 10:00:01",
                "2026-06-15 10:15:00",
                "2026-06-15 10:15:01",
            ]
        ),
    )
    assert res_jump["verdict"] == "inconsistent"

    amb_fn = _make_seq_ocr(
        ["05/06/2026 10:00:00", "05/06/2026 10:00:01", "05/06/2026 10:00:02", "05/06/2026 10:00:03"]
    )
    res_amb = clock_reader.detect_video_time_overlay(
        blank_clip,
        roi_norm=roi_box,
        date_format="auto",
        sample_frames=4,
        ocr_fn=amb_fn,
    )
    assert res_amb["verdict"] == "ambiguous_date_format" and len(res_amb["suggested_options"]) == 2

    res_resolved = clock_reader.detect_video_time_overlay(
        blank_clip,
        roi_norm=roi_box,
        date_format="DMY",
        timezone_name="Asia/Kolkata",
        sample_frames=4,
        ocr_fn=_make_seq_ocr(
            ["05/06/2026 10:00:00", "05/06/2026 10:00:01", "05/06/2026 10:00:02", "05/06/2026 10:00:03"]
        ),
    )
    assert res_resolved["verdict"] == "verified"
    assert res_resolved["base_utc"].startswith("2026-06-05T04:30:0")

    # Real RapidOCR test on a synthetic advancing clock clip + blank no-clock clip via API
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    admin_hdr = auth_header(client, "admin", "admin123")

    if not clock_reader.is_ocr_available():
        pytest.fail("rapidocr-onnxruntime is expected to be installed in backend .venv")

    real_clock_clip = _make_clock_clip(
        tmp_path / "real_clock_5s.mp4",
        [f"2026-06-15\n08:00:0{i}" for i in range(5)],
        fps=1.0,
        corner="top_left",
    )
    with real_clock_clip.open("rb") as fh:
        up = client.post(
            "/api/videos/upload",
            headers=admin_hdr,
            files={"file": ("clock_5s.mp4", fh, "video/mp4")},
            data={"title": "Clock Overlay Clip"},
        )
    assert up.status_code == 201, up.text
    media_id = int(up.json()["id"])

    det_res = client.post(
        f"/api/videos/{media_id}/time-overlay/detect",
        headers=admin_hdr,
        json={"date_format": "auto", "timezone": "UTC"},
    )
    assert det_res.status_code == 200, det_res.text
    body = det_res.json()
    assert body["ocr_available"] is True
    assert body["verdict"] == "verified", body
    assert body["detected_roi_norm"] is not None
    assert body["base_utc"] is not None and body["base_utc"].startswith("2026-06-15T08:00:")
    assert body["roi_preview_data_url"] and body["roi_preview_data_url"].startswith("data:image/")

    with SessionLocal() as db:
        aud = db.scalar(
            select(AuditLog).where(
                AuditLog.action == "video_time_overlay_detected",
                AuditLog.entity_id == str(media_id),
            )
        )
        assert aud is not None

    # No-clock blank clip -> not_found rapidly
    with blank_clip.open("rb") as fh_b:
        up_b = client.post(
            "/api/videos/upload",
            headers=admin_hdr,
            files={"file": ("blank.mp4", fh_b, "video/mp4")},
            data={"title": "No Clock Clip"},
        )
    blank_id = int(up_b.json()["id"])
    det_blank = client.post(
        f"/api/videos/{blank_id}/time-overlay/detect",
        headers=admin_hdr,
        json={"date_format": "auto", "timezone": "UTC"},
    )
    assert det_blank.status_code == 200
    assert det_blank.json()["verdict"] == "not_found"

    # Graceful unavailable fallback
    monkeypatch.setattr(clock_reader, "is_ocr_available", lambda: False)
    det_unavail = client.post(
        f"/api/videos/{media_id}/time-overlay/detect",
        headers=admin_hdr,
        json={"date_format": "auto", "timezone": "UTC"},
    )
    assert det_unavail.status_code == 200
    assert det_unavail.json()["ocr_available"] is False


def test_u2_ocr_enabled_session_writes_detection_timestamp_and_offset(app_ctx, tmp_path: Path) -> None:
    """Verify per-event video_overlay_ocr timestamps + clock_offset_seconds + unverified fallback in DB."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    rt = app_ctx["app"].state.mobile_runtime
    admin_hdr = auth_header(client, "admin", "admin123")

    clip = _make_clock_clip(tmp_path / "ocr_sess.mp4", [f"2026-07-01 09:00:0{i}" for i in range(4)], fps=2.0)
    with clip.open("rb") as fh:
        up = client.post(
            "/api/videos/upload",
            headers=admin_hdr,
            files={"file": ("ocr_sess.mp4", fh, "video/mp4")},
            data={"title": "OCR Session Test"},
        )
    media_id = int(up.json()["id"])

    probe_vec = _uvec(321)
    with SessionLocal() as db:
        person = _seed_person_with_embedding(
            db, settings, case_ref="CASE-U2-OCR-SESS", display_name="Clock Matched", vector=probe_vec
        )
        db.commit()
        p_id = int(person.id)

    _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAM-U2-OCROFF", source_mode="RECORDED")
    assert client.patch(f"/api/cameras/{cam['id']}/clock", headers=admin_hdr, json={"clock_offset_seconds": 120}).status_code == 200

    def _face_fn(bgr: np.ndarray) -> dict:
        h, w = bgr.shape[:2]
        return {
            "embedding": probe_vec,
            "faces": [
                {
                    "bbox": (w * 0.25, h * 0.2, w * 0.55, h * 0.7),
                    "det_score": 0.95,
                    "landmarks": [(w * 0.35, h * 0.38), (w * 0.45, h * 0.38), (w * 0.4, h * 0.45), (w * 0.36, h * 0.55), (w * 0.44, h * 0.55)],
                }
            ],
        }

    def _ocr_fn(_frame, _roi, _df, _tz):
        return {
            "ocr_available": True,
            "found": True,
            "raw_text": "2026-07-01 09:00:00",
            "confidence": 0.94,
            "parsed_utc": "2026-07-01T09:00:00Z",
        }

    fake_client = FaceEngineClient(
        FaceEngineConfig(),
        testing_fake=FakeFaceEngine(handler=_face_fn, ocr_handler=_ocr_fn),
    )
    fake_client.warmup()
    orig_eng = rt.face_engine
    orig_sched = rt.analysis_scheduler._face_engine
    rt.face_engine = fake_client
    rt.analysis_scheduler._face_engine = fake_client
    try:
        # Run with verified OCR + camera clock_offset_seconds=120 -> expect 09:02:00Z + video_overlay_ocr
        p1 = client.post(
            f"/api/videos/{media_id}/process",
            headers=admin_hdr,
            json={
                "camera_id": cam["id"],
                "session_mode": "batch",
                "sample_fps": 2.0,
                "playback_speed": "as_fast_as_possible",
                "ocr_enabled": True,
                "ocr_verdict": "verified",
                "ocr_timezone": "UTC",
                "ocr_fit_json": {"base_utc": "2026-07-01T09:00:00Z", "slope": 1.0},
            },
        )
        assert p1.status_code == 200, p1.text
        sid1 = p1.json()["id"]

        for _ in range(80):
            st = {s["id"]: s for s in client.get("/api/processing/sessions?limit=10", headers=admin_hdr).json()}.get(sid1)
            if st and st["status"] in {"completed", "completed_with_errors", "failed"}:
                if rt.event_writer.queue_depth() == 0:
                    time.sleep(0.25)
                    break
            time.sleep(0.1)

        with SessionLocal() as db:
            det = db.scalar(select(Detection).where(Detection.processing_session_id == sid1, Detection.person_id == p_id))
            assert det is not None
            assert det.timestamp_source == "video_overlay_ocr"
            assert det.event_time == datetime(2026, 7, 1, 9, 2, 0, tzinfo=timezone.utc)
            assert isinstance(det.time_meta_json, dict) and det.time_meta_json.get("clock_offset_seconds") == 120

        # Run second clip with ocr_verdict='not_advancing' -> falls back cleanly to unknown_clock (event_time=None)
        p2 = client.post(
            f"/api/videos/{media_id}/process",
            headers=admin_hdr,
            json={
                "camera_id": cam["id"],
                "session_mode": "batch",
                "sample_fps": 2.0,
                "playback_speed": "as_fast_as_possible",
                "confirm_reprocess": True,
                "ocr_enabled": True,
                "ocr_verdict": "not_advancing",
                "ocr_timezone": "UTC",
            },
        )
        assert p2.status_code == 200, p2.text
        sid2 = p2.json()["id"]
        for _ in range(80):
            st2 = {s["id"]: s for s in client.get("/api/processing/sessions?limit=10", headers=admin_hdr).json()}.get(sid2)
            if st2 and st2["status"] in {"completed", "completed_with_errors", "failed"}:
                if rt.event_writer.queue_depth() == 0:
                    time.sleep(0.25)
                    break
            time.sleep(0.1)

        with SessionLocal() as db:
            det2 = db.scalar(select(Detection).where(Detection.processing_session_id == sid2, Detection.person_id == p_id))
            assert det2 is not None
            assert det2.timestamp_source == "unknown_clock"
            assert det2.event_time is None
            assert det2.time_meta_json.get("source") == "ocr_unverified_fallback"
    finally:
        rt.face_engine = orig_eng
        rt.analysis_scheduler._face_engine = orig_sched
        fake_client.close()


def test_u2_dual_concurrency_caps_4_panels_4_batch_and_weighted_round_robin(
    app_ctx, tmp_path: Path, sample_mp4_bytes: bytes
) -> None:
    """Verify 4 live_paced + 4 batch simultaneous limits, 5th rejections, cleanup, and 3:1 Smooth Weighted RR."""
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    rt = app_ctx["app"].state.mobile_runtime
    # Use a 10s synthetic clip so 4 live_paced (1x real-time) sessions remain active through the 5th request under full-suite load
    sample_mp4_bytes = _make_clock_clip(
        tmp_path / "cap_10s.mp4",
        [""] * 10,
        fps=1.0,
        size=(160, 120),
    ).read_bytes()
    admin_hdr = auth_header(client, "admin", "admin123")

    fake_eng = FaceEngineClient(FaceEngineConfig(), testing_fake=FakeFaceEngine())
    fake_eng.warmup()
    orig_eng = rt.face_engine
    orig_sched = rt.analysis_scheduler._face_engine
    rt.face_engine = fake_eng
    rt.analysis_scheduler._face_engine = fake_eng
    active_sids: list[str] = []
    try:
        # Upload 9 tiny slow-played videos on offline virtual slots + recorded camera
        mids: list[int] = []
        for idx in range(9):
            up = client.post(
                "/api/videos/upload",
                headers=admin_hdr,
                files={"file": (f"conc_{idx}.mp4", sample_mp4_bytes, "video/mp4")},
                data={"title": f"Concurrency {idx}"},
            )
            assert up.status_code == 201
            mids.append(int(up.json()["id"]))

        # Use distinct RECORDED cameras for 5 panel attempts and 5 batch attempts so pair uniqueness doesn't trigger
        panel_cams = [_setup_site_and_camera(client, admin_hdr, code=f"CAM-PAN-{i}", source_mode="RECORDED")[2] for i in range(5)]
        batch_cams = [_setup_site_and_camera(client, admin_hdr, code=f"CAM-BAT-{i}", source_mode="RECORDED")[2] for i in range(5)]

        for i in range(4):
            r_p = client.post(
                f"/api/videos/{mids[i]}/process",
                headers=admin_hdr,
                json={"camera_id": panel_cams[i]["id"], "session_mode": "live_paced", "sample_fps": 1.0, "recording_time_unknown": True},
            )
            assert r_p.status_code == 200, r_p.text
            active_sids.append(r_p.json()["id"])

        r_p5 = client.post(
            f"/api/videos/{mids[4]}/process",
            headers=admin_hdr,
            json={"camera_id": panel_cams[4]["id"], "session_mode": "live_paced", "sample_fps": 1.0, "recording_time_unknown": True},
        )
        assert r_p5.status_code == 409 and r_p5.json()["error"]["code"] == "PANEL_LIMIT_REACHED"

        for i in range(4):
            r_b = client.post(
                f"/api/videos/{mids[4 + i]}/process",
                headers=admin_hdr,
                json={
                    "camera_id": batch_cams[i]["id"],
                    "session_mode": "batch",
                    "sample_fps": 1.0,
                    "playback_speed": 0.25,
                    "recording_time_unknown": True,
                },
            )
            assert r_b.status_code == 200, r_b.text
            active_sids.append(r_b.json()["id"])

        r_b5 = client.post(
            f"/api/videos/{mids[8]}/process",
            headers=admin_hdr,
            json={
                "camera_id": batch_cams[4]["id"],
                "session_mode": "batch",
                "sample_fps": 1.0,
                "playback_speed": 0.25,
                "recording_time_unknown": True,
            },
        )
        assert r_b5.status_code == 409 and r_b5.json()["error"]["code"] == "BATCH_LIMIT_REACHED"
    finally:
        for sid in active_sids:
            client.post(f"/api/processing/sessions/{sid}/stop", headers=admin_hdr)
        rt.face_engine = orig_eng
        rt.analysis_scheduler._face_engine = orig_sched
        fake_eng.close()

    # Smooth Weighted Round-Robin (weight 3 live_paced vs weight 1 batch) + live mailbox=1 drops unit check
    async def _verify_rr() -> None:
        with SessionLocal() as db:
            p = _seed_person_with_embedding(db, settings, case_ref="CASE-U2-RR", display_name="RR Dummy", vector=_uvec(91))
            db.commit()
            assert p.id > 0

        rr_settings = settings.model_copy(update={"ANALYSIS_MAILBOX_RECORDED": 32, "FACE_WORKERS": 1})
        mgr = MatchingSettingsManager(rr_settings)
        cache = GalleryCache(rr_settings)
        ew = EventWriter(session_factory=SessionLocal, settings=rr_settings)
        ew.start()
        slow_eng = FaceEngineClient(
            FaceEngineConfig(),
            testing_fake=FakeFaceEngine(handler=lambda _bgr: (time.sleep(0.015) or {"faces": []})),
        )
        slow_eng.warmup()
        sched = AnalysisScheduler(
            settings=rr_settings,
            session_factory=SessionLocal,
            face_engine=slow_eng,
            gallery_cache=cache,
            settings_manager=mgr,
            event_writer=ew,
        )
        sched.start()
        try:
            sched.register_session(camera_id=1, camera_code="CAM-L", session_id="rr-live", source_mode="RECORDED", session_mode="live_paced")
            sched.register_session(camera_id=2, camera_code="CAM-B", session_id="rr-batch", source_mode="RECORDED", session_mode="batch")
            frame = np.zeros((120, 160, 3), dtype=np.uint8)
            now_dt = utc_now()
            # Pre-fill batch queue with 8 frames, and feed live_paced continuously so both queues stay ready
            for seq in range(1, 9):
                await sched.enqueue_packet(
                    FramePacket(
                        camera_id=2,
                        camera_code="CAM-B",
                        source_type="CCTV",
                        source_mode="RECORDED",
                        session_id="rr-batch",
                        seq=seq,
                        frame_bgr=frame,
                        width=160,
                        height=120,
                        original_width=160,
                        original_height=120,
                        captured_at=now_dt,
                        video_pts_ms=seq * 100.0,
                        timestamp_known=False,
                        timestamp_source="unknown_clock",
                        session_mode="batch",
                    )
                )
            for seq in range(1, 32):
                await sched.enqueue_packet(
                    FramePacket(
                        camera_id=1,
                        camera_code="CAM-L",
                        source_type="CCTV",
                        source_mode="RECORDED",
                        session_id="rr-live",
                        seq=seq,
                        frame_bgr=frame,
                        width=160,
                        height=120,
                        original_width=160,
                        original_height=120,
                        captured_at=now_dt,
                        video_pts_ms=seq * 40.0,
                        timestamp_known=False,
                        timestamp_source="unknown_clock",
                        session_mode="live_paced",
                    )
                )
                await asyncio.sleep(0.008)

            sum_live = sched.get_session_analysis_summary("rr-live")
            sum_batch = sched.get_session_analysis_summary("rr-batch")
            assert sum_live["counters"]["frames_analyzed"] > sum_batch["counters"]["frames_analyzed"]
            assert sum_live["counters"]["frames_skipped_busy"] >= 1  # maxsize=1 live mailbox drops older stale frame
            sched.finalize_session_summary("rr-live", 1)
            sched.finalize_session_summary("rr-batch", 2)
        finally:
            await sched.stop()
            await ew.stop()
            slow_eng.close()

    asyncio.run(_verify_rr())
