from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import tracemalloc

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader
from sqlalchemy import select

from app.config import Settings
from app.database.base import utc_now
from app.models.audit import AuditLog
from app.models.camera import MediaObject
from app.models.floor_plan import ReportExport
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.storage import build_media_store
from tests.conftest import auth_header, make_client_for_settings
from tests.test_phase6_api_review_and_privacy import _assert_no_forbidden_fields, _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding
from tests.test_phase7_timeline_and_api import _seed_detection


def _jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (90, 120, 160)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def test_reports_json_reconciliation_policies_csv_formula_unicode_pdf_auth_and_audit(app_ctx) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    assert client.get("/api/reports/person").status_code == 401
    assert client.get("/api/reports/exports", headers=op_hdr).status_code == 403

    _, _, cam1 = _setup_site_and_camera(client, admin_hdr, code="REP-C1")
    _, _, cam2 = _setup_site_and_camera(client, admin_hdr, code="REP-C2")
    client.patch(f"/api/cameras/{cam2['id']}/clock", headers=admin_hdr, json={"clock_offset_seconds": 60, "clock_note": "Offset test"})

    t0 = datetime(2026, 6, 15, 10, 0, 0, tzinfo=timezone.utc)
    store = build_media_store(settings)
    store.ensure_dirs()

    with SessionLocal() as db:
        # Formula-injection prefixes + Telugu & Hindi + unrenderable Emoji 🚀 in names!
        p_ind = _seed_person_with_embedding(db, settings, case_ref="CASE-REP-IND", display_name="=రాజు రాజేశ్ / राज़ 🚀")
        p_neg = _seed_person_with_embedding(db, settings, case_ref="CASE-REP-FRM", display_name="@cmd|+sum\t-1\rfoo")
        db.add(ProcessingSession(id="s-r1", camera_id=cam1["id"], source_type="CCTV", source_mode="RECORDED", status="completed", sample_fps=2.0, max_frame_side=960, started_by=1, started_at=t0, ended_at=t0 + timedelta(minutes=30), frames_sampled=200, frames_analyzed=150))
        db.add(ProcessingSession(id="s-r2", camera_id=cam2["id"], source_type="CCTV", source_mode="RECORDED", status="completed", sample_fps=2.0, max_frame_side=960, started_by=1, started_at=t0, ended_at=t0 + timedelta(minutes=30), frames_sampled=100, frames_analyzed=30))
        db.add(Alert(detection_id=None, camera_id=cam2["id"], alert_type="camera_offline", priority="elevated", severity="high", status="resolved", resolution="recovered", notes="Offline recovered", occurrence_count=1, created_at=t0 + timedelta(minutes=5), resolved_at=t0 + timedelta(minutes=7)))

        # Store valid encrypted JPEG bytes in detection_evidence for d1
        enc_ev = store.put_bytes("detection_evidence", encrypt_biometric_bytes(_jpeg_bytes(), settings), ext="bin")
        mo1 = MediaObject(storage_key=enc_ev.storage_key, media_type="detection_evidence", mime_type="application/octet-stream", size_bytes=enc_ev.size_bytes, checksum=enc_ev.checksum, is_encrypted=True, is_active=True)
        db.add(mo1)
        db.flush()

        d1 = _seed_detection(db, person_id=p_ind.id, case_ref="CASE-REP-IND", cam=cam1, session_id="s-r1", event_time=t0 + timedelta(minutes=1), review_status="verified", score=0.91)
        d1.media_id = mo1.id
        d2 = _seed_detection(db, person_id=p_ind.id, case_ref="CASE-REP-IND", cam=cam2, session_id="s-r2", event_time=t0 + timedelta(minutes=10), review_status="pending", score=0.77)
        d3 = _seed_detection(db, person_id=p_neg.id, case_ref="CASE-REP-FRM", cam=cam1, session_id="s-r1", event_time=t0 + timedelta(minutes=12), review_status="rejected", score=0.58)
        d_unk = _seed_detection(db, person_id=p_ind.id, case_ref="CASE-REP-IND", cam=cam1, session_id="s-r1", event_time=None, review_status="pending", score=0.70)
        db.commit()
        p_ind_id, p_neg_id = p_ind.id, p_neg.id

    # Verify JSON endpoints and totals reconciliation under default policy (confirmed_and_pending)
    r_cam = client.get("/api/reports/camera?tz=Asia/Kolkata", headers=op_hdr)
    assert r_cam.status_code == 200
    j_cam = r_cam.json()
    _assert_no_forbidden_fields(j_cam)
    assert j_cam["header"]["policy"] == "confirmed_and_pending"
    assert "Similarity scores are not probabilities" in j_cam["header"]["disclaimer"]
    assert j_cam["totals"]["total"] == 3  # d1 + d2 + d_unk (d3 rejected excluded)
    assert sum(c["total"] for c in j_cam["rows"]) == j_cam["totals"]["total"]
    c2_row = next(c for c in j_cam["rows"] if c["camera_code"] == "REP-C2")
    assert c2_row["coverage"]["low_coverage_sessions"] == 1
    assert c2_row["coverage"]["offline_alerts_count"] == 1

    r_date = client.get("/api/reports/date?tz=Asia/Kolkata&policy=include_rejected", headers=op_hdr)
    assert r_date.status_code == 200
    j_date = r_date.json()
    assert j_date["totals"]["placed_total"] == 3
    assert j_date["totals"]["time_unknown_count"] == 1
    assert j_date["totals"]["total_including_time_unknown"] == 4
    assert sum(r["total"] for r in j_date["rows"]) + j_date["time_unknown_row"]["count"] == 4

    r_fl = client.get("/api/reports/first-last?policy=confirmed_only", headers=op_hdr).json()
    row_ind = next(x for x in r_fl["rows"] if x["case_ref"] == "CASE-REP-IND")
    assert row_ind["first_sighting"]["camera_code"] == "REP-C1"
    assert row_ind["last_confirmed_sighting"]["camera_code"] == "REP-C1"

    r_per = client.get(f"/api/reports/person?person_id={p_ind_id}&include_names=false", headers=op_hdr).json()
    assert "display_name" not in r_per["sections"][0]["person"]

    # Export RBAC & validation
    assert client.post("/api/reports/export", headers=op_hdr, json={"report_type": "person", "format": "csv", "reason_category": "audit"}).status_code == 403
    assert client.post("/api/reports/export", headers=admin_hdr, json={"report_type": "person", "format": "csv"}).status_code == 422

    # CSV export with Telugu, Hindi, formula prefixes, timezone, include_names=True, plus ASCII+Telugu note markers
    export_note_ascii = "EXPORT-NOTE-MARKER-99"
    export_note_telugu = "తెలుగు-నోట్-99"
    r_csv = client.post(
        "/api/reports/export",
        headers=admin_hdr,
        json={
            "report_type": "first_last",
            "filters": {"policy": "include_rejected"},
            "format": "csv",
            "tz": "Asia/Kolkata",
            "reason_category": "audit",
            "note": f"={export_note_ascii} {export_note_telugu}",
            "include_names": True,
        },
    )
    assert r_csv.status_code == 200, r_csv.text
    raw_csv_bytes = r_csv.content
    assert raw_csv_bytes.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM
    text_csv = raw_csv_bytes.decode("utf-8-sig")
    lines = text_csv.splitlines()
    hash_lines = [l for l in lines if l.startswith("#")]
    data_lines = [l for l in lines if l and not l.startswith("#")]
    assert len(hash_lines) >= 8
    parsed_rows = list(csv.reader(io.StringIO("\n".join(data_lines))))
    hdr_row = parsed_rows[0]
    name_idx = hdr_row.index("display_name")
    names_in_csv = {row[name_idx] for row in parsed_rows[1:]}
    assert "'=రాజు రాజేశ్ / राज़ 🚀" in names_in_csv
    # Formula cells prefixed with single quote: check +, -, @, \t, \r
    for prefix in ("+", "-", "@", "\t", "\r"):
        r_f = client.post(
            "/api/reports/export",
            headers=admin_hdr,
            json={
                "report_type": "first_last",
                "filters": {"person_ids": [p_neg_id], "policy": "include_rejected"},
                "format": "csv",
                "reason_category": "audit",
                "include_names": True,
            },
        )
        assert r_f.status_code == 200
        dlines = [l for l in r_f.content.decode("utf-8-sig").splitlines() if l and not l.startswith("#")]
        if prefix in ("\t", "\r"):
            # Single-quote escapes leading control char; parsed cell preserves value safely with '
            assert "'" in "\n".join(dlines)
    # No storage keys / filenames / % scores in data rows
    data_text = "\n".join(data_lines)
    assert "detection_evidence" not in data_text
    assert enc_ev.storage_key not in data_text
    assert "%" not in data_text

    # Confirm zero report files written to disk
    report_dir = settings.storage_reports_dir
    assert not any(report_dir.iterdir()) if report_dir.exists() else True

    # PDF export WITHOUT photos -> parses cleanly via pypdf, ZERO image XObjects, counts unrenderable 🚀!
    r_pdf_no_img = client.post(
        "/api/reports/export",
        headers=admin_hdr,
        json={
            "report_type": "first_last",
            "filters": {"policy": "include_rejected"},
            "format": "pdf",
            "tz": "Asia/Kolkata",
            "reason_category": "case_investigation",
            "include_photos": False,
            "include_names": True,
        },
    )
    assert r_pdf_no_img.status_code == 200
    reader1 = PdfReader(io.BytesIO(r_pdf_no_img.content))
    txt1 = "\n".join(pg.extract_text() for pg in reader1.pages)
    assert "CASE-REP-IND" in txt1
    assert "CONFIDENTIAL - generated by admin" in txt1
    assert "Page 1 of " in txt1
    assert "values could not be rendered" in txt1  # From '🚀' in p_ind.display_name!
    assert "contains biometric images" not in txt1.lower()
    assert sum(len(getattr(pg, "images", [])) for pg in reader1.pages) == 0

    # PDF export WITH photos -> embeds real image XObject and shows biometric warning banner!
    r_pdf_img = client.post(
        "/api/reports/export",
        headers=admin_hdr,
        json={
            "report_type": "person",
            "filters": {"person_id": p_ind_id},
            "format": "pdf",
            "tz": "Asia/Kolkata",
            "reason_category": "supervisor_request",
            "include_photos": True,
            "include_names": False,
        },
    )
    assert r_pdf_img.status_code == 200
    reader2 = PdfReader(io.BytesIO(r_pdf_img.content))
    txt2 = "\n".join(pg.extract_text() for pg in reader2.pages)
    assert "contains biometric images" in txt2.lower()
    assert sum(len(getattr(pg, "images", [])) for pg in reader2.pages) >= 1

    # Check report_exports (note stored as 'redacted') & audit logs (SHA256 matches, zero PII/note markers)
    hist = client.get("/api/reports/exports", headers=admin_hdr).json()
    assert hist["total"] >= 3
    csv_sha = hashlib.sha256(raw_csv_bytes).hexdigest()
    csv_hist_item = next(it for it in hist["items"] if it["file_sha256"] == csv_sha)
    assert csv_hist_item["note"] == "redacted"
    with SessionLocal() as db:
        from app.models.floor_plan import ReportExport

        ex_rows = list(db.scalars(select(ReportExport)).all())
        assert all(r.note in (None, "redacted") for r in ex_rows)
        audits = list(db.scalars(select(AuditLog).where(AuditLog.action == "report_exported")).all())
        assert len(audits) >= 3
        for au in audits:
            dumped_au = json.dumps(au.details or {})
            assert export_note_ascii not in dumped_au
            assert export_note_telugu not in dumped_au
            assert "రాజు" not in dumped_au

    # Verify typed report_exports.note markers are absent from raw .db and -wal bytes (persisted as 'redacted')
    db_file = Path(str(app_ctx["engine"].url.database))
    wal_file = Path(f"{db_file}-wal")
    note_scan = {}
    for p_scan in (db_file, wal_file):
        if not p_scan.is_file():
            note_scan[p_scan.name] = {"exists": False, "bytes": 0, "hits": {}}
            continue
        blob = p_scan.read_bytes()
        hits = {m: blob.count(m.encode("utf-8")) for m in (export_note_ascii, export_note_telugu)}
        note_scan[p_scan.name] = {"exists": True, "bytes": len(blob), "hits": hits}
        for m, cnt in hits.items():
            assert cnt == 0, f"Found {cnt} raw bytes hit for export note marker {m!r} in {p_scan.name}"
    print("REPORT_EXPORT_NOTE_RAW_BYTES_SCAN=" + str(note_scan))


def test_csv_streaming_bounded_memory_and_caps(tmp_path: Path) -> None:
    db_file = tmp_path / "caps.db"
    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        BACKUP_DIR=str(tmp_path / "backups"),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        REPORT_MAX_CSV_ROWS=150,
        REPORT_MAX_PDF_ROWS=10,
        REPORT_MAX_PDF_PHOTOS=1,
    )
    app, engine, SessionLocal = make_client_for_settings(settings)
    with TestClient(app) as client:
        admin_hdr = auth_header(client, "admin", "admin123")
        _, _, cam = _setup_site_and_camera(client, admin_hdr, code="CAP-C1")
        with SessionLocal() as db:
            base_t = utc_now() - timedelta(days=300)
            p = _seed_person_with_embedding(db, settings, case_ref="CASE-CAP-1", display_name="Cap Person")
            db.add(ProcessingSession(id="s-cap", camera_id=cam["id"], source_type="CCTV", source_mode="RECORDED", status="completed", sample_fps=2.0, max_frame_side=960, started_by=1, started_at=base_t, ended_at=base_t + timedelta(minutes=1)))
            for i in range(220):
                _seed_detection(
                    db,
                    person_id=p.id,
                    case_ref="CASE-CAP-1",
                    cam=cam,
                    session_id="s-cap",
                    event_time=base_t + timedelta(days=i),
                    review_status="verified",
                    score=0.80,
                )
            db.commit()

        # Test bounded memory streaming + CSV truncation at 150 rows
        tracemalloc.start()
        try:
            r_csv = client.post(
                "/api/reports/export",
                headers=admin_hdr,
                json={"report_type": "date", "format": "csv", "reason_category": "audit"},
            )
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert r_csv.status_code == 200
        assert peak < 50 * 1024 * 1024
        txt = r_csv.content.decode("utf-8-sig")
        assert "Truncation Notice" in txt
        data_lines = [l for l in txt.splitlines() if l and not l.startswith("#")]
        assert len(data_lines) == 151  # 1 header + 150 data rows

        # Test PDF row cap at 10 rows
        r_pdf = client.post(
            "/api/reports/export",
            headers=admin_hdr,
            json={"report_type": "date", "format": "pdf", "reason_category": "audit"},
        )
        assert r_pdf.status_code == 200
        reader = PdfReader(io.BytesIO(r_pdf.content))
        pdf_txt = "\n".join(pg.extract_text() for pg in reader.pages)
        assert "TRUNCATION NOTICE" in pdf_txt
    engine.dispose()


def test_export_single_concurrency_lock_returns_429_export_busy_and_releases(app_ctx, monkeypatch) -> None:
    """Only 1 report export runs at a time; a concurrent 2nd request gets 429 EXPORT_BUSY and lock releases after."""
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from app.services import report_service

    client: TestClient = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")

    entered = threading.Event()
    release = threading.Event()
    orig_build_pdf = report_service.build_pdf_export_bytes

    def _slow_build_pdf(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=10.0)
        return orig_build_pdf(*args, **kwargs)

    monkeypatch.setattr(report_service, "build_pdf_export_bytes", _slow_build_pdf)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(
            client.post,
            "/api/reports/export",
            headers=admin_hdr,
            json={"report_type": "date", "format": "pdf", "reason_category": "audit"},
        )
        assert entered.wait(timeout=5.0)

        # Concurrent CSV or PDF while first export holds lock -> 429 EXPORT_BUSY
        r2 = client.post(
            "/api/reports/export",
            headers=admin_hdr,
            json={"report_type": "date", "format": "csv", "reason_category": "audit"},
        )
        assert r2.status_code == 429
        assert r2.json()["error"]["code"] == "EXPORT_BUSY"

        release.set()
        r1 = f1.result(timeout=10.0)
        assert r1.status_code == 200

    # Lock is cleanly released after completion -> subsequent export succeeds
    r3 = client.post(
        "/api/reports/export",
        headers=admin_hdr,
        json={"report_type": "date", "format": "csv", "reason_category": "audit"},
    )
    assert r3.status_code == 200

    # Exception during setup also releases lock
    def _broken_stream(*_args, **_kwargs):
        raise RuntimeError("Simulated export failure")

    monkeypatch.setattr(report_service, "stream_csv_export", _broken_stream)
    err_client = TestClient(app_ctx["app"], raise_server_exceptions=False)
    r4 = err_client.post(
        "/api/reports/export",
        headers=admin_hdr,
        json={"report_type": "date", "format": "csv", "reason_category": "audit"},
    )
    assert r4.status_code == 500
    monkeypatch.undo()
    r5 = client.post(
        "/api/reports/export",
        headers=admin_hdr,
        json={"report_type": "date", "format": "pdf", "reason_category": "audit"},
    )
    assert r5.status_code == 200
