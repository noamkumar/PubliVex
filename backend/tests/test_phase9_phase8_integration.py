from __future__ import annotations

from datetime import timedelta
import io
import json
from pathlib import Path
import sqlite3
import time

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.cli import main as cli_main
from app.config import Settings
from app.database.base import utc_now
from app.models.biometric import Person
from app.models.camera import MediaObject
from app.models.floor_plan import CameraPlacement, FloorPlan, ReportExport
from app.models.processing import ProcessingSession
from app.models.retention import Alert, ErasureRecord
from app.models.user import User
from app.ops.backup import create_backup, restore_backup, verify_backup
from app.services.biometric_crypto import encrypt_biometric_bytes
from app.services.erasure_service import erase_person_sync
from app.services.integrity_service import check_integrity_sync
from app.services.retention_service import evaluate_retention_dry_run_sync, execute_retention_sync, update_retention_policy_sync
from app.storage import LocalMediaStore, build_media_store, build_storage_kind_dirs
from tests.conftest import auth_header, make_client_for_settings
from tests.test_phase6_api_review_and_privacy import _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding
from tests.test_phase7_timeline_and_api import _seed_detection


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (235, 240, 245)).save(buf, format="PNG")
    return buf.getvalue()


def test_phase9_erasure_retention_backup_restore_and_integrity_checks(tmp_path: Path) -> None:
    db_file = tmp_path / "int9.db"
    backup_dir = tmp_path / "backups"
    pass_file = tmp_path / "bak.pass"
    pass_file.write_text("phase9-strong-backup-passphrase", encoding="utf-8")

    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(tmp_path / "storage"),
        BACKUP_DIR=str(backup_dir),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        RETENTION_ALERTS_DAYS=30,
        RETENTION_REPORT_EXPORTS_DAYS=30,
    )
    app, engine, SessionLocal = make_client_for_settings(settings)
    with TestClient(app) as client:
        admin_hdr = auth_header(client, "admin", "admin123")
        fac = client.post("/api/facilities", headers=admin_hdr, json={"name": "P9Hub", "facility_type": "custom"}).json()
        loc = client.post(f"/api/facilities/{fac['id']}/locations", headers=admin_hdr, json={"name": "Zone A", "location_type": "zone"}).json()
        loc2 = client.post(f"/api/facilities/{fac['id']}/locations", headers=admin_hdr, json={"name": "Zone B", "location_type": "zone"}).json()
        cam = client.post("/api/cameras", headers=admin_hdr, json={"camera_code": "P9-I1", "name": "IntCam", "source_type": "CCTV", "source_mode": "RECORDED", "facility_id": fac["id"], "location_id": loc["id"], "is_enabled": True, "protocol": "UPLOAD"}).json()

        fp = client.post("/api/floor-plans", headers=admin_hdr, data={"facility_id": str(fac["id"]), "location_id": str(loc["id"]), "name": "Zone A Map"}, files={"file": ("z.png", _png_bytes(), "image/png")}).json()
        assert client.put(f"/api/cameras/{cam['id']}/placement", headers=admin_hdr, json={"floor_plan_id": fp["id"], "x_norm": 0.4, "y_norm": 0.6}).status_code == 200

        with SessionLocal() as db:
            adm = db.scalar(select(User).where(User.username == "admin"))
            p_erase = _seed_person_with_embedding(db, settings, case_ref="ERASE-P9-SECRET", display_name="SECRET_MARKER_PERSON_99")
            p_keep = _seed_person_with_embedding(db, settings, case_ref="KEEP-P9", display_name="Keep Person")
            db.add(ProcessingSession(id="s-int9", camera_id=cam["id"], source_type="CCTV", source_mode="RECORDED", status="completed", sample_fps=2.0, max_frame_side=960, started_by=adm.id, started_at=utc_now() - timedelta(days=50), ended_at=utc_now() - timedelta(days=49)))

            det_erase = _seed_detection(db, person_id=p_erase.id, case_ref="ERASE-P9-SECRET", cam=cam, session_id="s-int9", event_time=utc_now() - timedelta(hours=1), score=0.80)
            det_keep_old = _seed_detection(db, person_id=p_keep.id, case_ref="KEEP-P9", cam=cam, session_id="s-int9", event_time=utc_now() - timedelta(days=5), score=0.82)
            det_keep_old.created_at = utc_now() - timedelta(days=5)
            det_keep_old.ingested_at = utc_now() - timedelta(days=5)
            db.flush()

            # Alert for p_erase (should be deleted on person erasure!)
            al_erase = Alert(detection_id=det_erase.id, camera_id=cam["id"], person_id=p_erase.id, alert_type="potential_match", priority="normal", severity="medium", status="open", occurrence_count=1, created_at=utc_now())
            # Old resolved alert & report export (for retention execution!)
            al_old_res = Alert(detection_id=det_keep_old.id, camera_id=cam["id"], person_id=p_keep.id, alert_type="potential_match", priority="normal", severity="medium", status="resolved", resolution="reviewed_verified", occurrence_count=1, created_at=utc_now() - timedelta(days=45), resolved_at=utc_now() - timedelta(days=44))
            exp_old = ReportExport(user_id=adm.id, report_type="date", format="csv", filter_keys=[], row_count=5, include_photos=False, include_names=False, reason_category="audit", file_sha256="a" * 64, created_at=utc_now() - timedelta(days=45))
            db.add_all([al_erase, al_old_res, exp_old])

            # Materialize real encrypted bytes for all seeded biometric/evidence MediaObject rows
            store = build_media_store(settings)
            kind_alias = {"person_reference": "reference_face", "detected_face_crop": "detection_evidence"}
            for mo in db.scalars(select(MediaObject).where(MediaObject.media_type != "floor_plan")).all():
                store_kind = kind_alias.get(mo.media_type, mo.media_type)
                mo.media_type = store_kind
                stored_obj = store.put_bytes(
                    store_kind,
                    encrypt_biometric_bytes(b"biometric-payload-" + str(mo.id).encode(), settings),
                    ext="bin",
                )
                mo.storage_key = stored_obj.storage_key
                mo.size_bytes = stored_obj.size_bytes
                mo.checksum = stored_obj.checksum

            db.commit()
            p_erase_id, al_erase_id, al_old_id, exp_old_id, det_keep_old_id, p_keep_id = (
                p_erase.id,
                al_erase.id,
                al_old_res.id,
                exp_old.id,
                det_keep_old.id,
                p_keep.id,
            )

        # Check erasure deletes person's alerts + clean raw SQLite bytes scan
        with SessionLocal() as db:
            adm = db.scalar(select(User).where(User.username == "admin"))
            res_erase = erase_person_sync(
                db,
                person_id=p_erase_id,
                confirm_case_ref="ERASE-P9-SECRET",
                reason_category="request",
                reason="Erasing person data for Phase 9 verification.",
                actor=adm,
                settings=settings,
                store=build_media_store(settings),
            )
            assert res_erase["alerts_deleted"] == 1
            assert db.get(Alert, al_erase_id) is None
            rec = db.scalar(select(ErasureRecord).order_by(ErasureRecord.id.desc()).limit(1))
            assert rec.alerts_deleted == 1

        # Vacuum & scan raw bytes in SQLite DB for erased marker
        engine.dispose()
        conn = sqlite3.connect(db_file)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("VACUUM")
        conn.close()
        raw_db_bytes = db_file.read_bytes()
        assert b"SECRET_MARKER_PERSON_99" not in raw_db_bytes
        assert b"ERASE-P9-SECRET" not in raw_db_bytes

        # Re-open engine/client for backup/restore/retention/integrity tests
        app2, engine2, SL2 = make_client_for_settings(settings)
        with SL2() as db:
            # Verify clean state (including floor plan active and healthy BEFORE injecting faults)
            int_clean = check_integrity_sync(db, settings=settings, deep=True)
            assert int_clean["healthy"] is True

        # Backup + Verify + Restore preserves floor_plans, placements, alerts & floor_plan PNGs cleanly
        bak = create_backup(settings=settings, passphrase="phase9-strong-backup-passphrase")
        ver = verify_backup(Path(bak["backup_path"]), passphrase="phase9-strong-backup-passphrase")
        assert ver["valid"] is True and ver["file_count"] >= 2

        rest_db = tmp_path / "restored.db"
        rest_store_dir = tmp_path / "restored_storage"
        restore_backup(
            Path(bak["backup_path"]),
            target_database_url=f"sqlite:///{rest_db.as_posix()}",
            target_storage_root=rest_store_dir,
            settings=settings,
            passphrase="phase9-strong-backup-passphrase",
        )
        from app.database.session import build_engine as _be
        from sqlalchemy.orm import sessionmaker as _sm

        r_engine = _be(f"sqlite:///{rest_db.as_posix()}", settings=settings)
        try:
            r_sf = _sm(bind=r_engine, autoflush=False, autocommit=False, expire_on_commit=False)
            r_settings = settings.model_copy(update={"DATABASE_URL": f"sqlite:///{rest_db.as_posix()}", "STORAGE_ROOT": str(rest_store_dir)})
            with r_sf() as rdb:
                assert len(list(rdb.scalars(select(FloorPlan)).all())) == 1
                assert len(list(rdb.scalars(select(CameraPlacement)).all())) == 1
                assert len(list(rdb.scalars(select(Alert)).all())) == 1
                assert len(list(rdb.scalars(select(ReportExport)).all())) == 1
                assert check_integrity_sync(rdb, settings=r_settings, deep=True)["healthy"] is True
        finally:
            if r_engine is not None:
                r_engine.dispose()

        # Retention dry-run & execute clean expired resolved alerts + report_exports, NEVER floor plans/placements!
        with SL2() as db:
            adm = db.scalar(select(User).where(User.username == "admin"))
            store = build_media_store(settings)
            update_retention_policy_sync(db, patch={"alerts_days": 30, "report_exports_days": 30}, actor=adm, settings=settings)
            dry = evaluate_retention_dry_run_sync(db, settings=settings, actor=adm)
            assert dry["candidates"]["alerts"] == 1 and dry["candidates"]["report_exports"] == 1
            execute_retention_sync(db, settings=settings, store=store, actor=adm, confirm_phrase="RUN RETENTION")
            assert db.get(Alert, al_old_id) is None
            assert db.get(ReportExport, exp_old_id) is None
            assert db.get(FloorPlan, fp["id"]) is not None
            assert db.scalar(select(CameraPlacement).where(CameraPlacement.camera_id == cam["id"])) is not None

        # Test all 5 Phase 9 Integrity faults explicitly
        with SL2() as db:
            # 1) Potential-match detection >24h without alert (al_old_res was purged by retention above!)
            # Create one recent (<24h) unalerted det -> NOT flagged; existing det_keep_old (5d old) -> FLAGGED!
            det_rec = _seed_detection(
                db,
                person_id=p_keep_id,
                case_ref="KEEP-P9",
                cam={"id": cam["id"], "camera_code": "P9-I1", "name": "IntCam", "location": {"id": loc["id"], "path": "x"}, "facility": {"name": "P9Hub"}, "camera_id": "P9-I1"},
                session_id="s-int9",
                event_time=utc_now(),
                score=0.77,
            )
            mo_rec = db.get(MediaObject, det_rec.media_id)
            s_rec = build_media_store(settings).put_bytes(
                mo_rec.media_type,
                encrypt_biometric_bytes(b"rec-payload", settings),
                ext="bin",
            )
            mo_rec.storage_key = s_rec.storage_key
            mo_rec.size_bytes = s_rec.size_bytes
            mo_rec.checksum = s_rec.checksum
            db.commit()
            rep_missing_al = check_integrity_sync(db, settings=settings)
            assert rep_missing_al["potential_match_missing_alerts_count"] == 1
            assert rep_missing_al["healthy"] is False

            # Restore alert for det_keep_old so stale placement test runs against otherwise clean state
            db.add(Alert(detection_id=det_keep_old_id, camera_id=cam["id"], person_id=p_keep_id, alert_type="potential_match", priority="normal", severity="medium", status="open", occurrence_count=1, created_at=utc_now()))
            db.commit()

            # 2) Stale placement (informational ONLY -> still healthy=True!)
            cam_row = db.get(CameraPlacement, 1).camera
            cam_row.location_id = loc2["id"]
            db.commit()
            rep_stale = check_integrity_sync(db, settings=settings)
            assert rep_stale["stale_placements_count"] == 1
            assert rep_stale["healthy"] is True

            # 3) Missing floor_plan file on disk
            fp_row = db.get(FloorPlan, fp["id"])
            fp_media = fp_row.media
            build_media_store(settings).delete("floor_plan", fp_media.storage_key)
            rep_fp_miss = check_integrity_sync(db, settings=settings)
            assert rep_fp_miss["floor_plans_missing_media_count"] == 1
            assert rep_fp_miss["healthy"] is False

            # 4) Alert broken reference & Placement broken reference via direct FK-off SQL
            conn2 = sqlite3.connect(db_file)
            conn2.execute("PRAGMA foreign_keys=OFF")
            conn2.execute(
                "INSERT INTO alerts (detection_id, camera_id, person_id, alert_type, priority, severity, status, occurrence_count, payload_json, created_at, updated_at) "
                "VALUES (999999, 999999, NULL, 'potential_match', 'normal', 'medium', 'open', 1, '{}', '2026-01-01', '2026-01-01')"
            )
            conn2.execute("UPDATE camera_placements SET floor_plan_id = 999999")
            conn2.commit()
            conn2.close()

            rep_broken = check_integrity_sync(db, settings=settings)
            assert rep_broken["alerts_broken_refs_count"] >= 1
            assert rep_broken["placements_broken_refs_count"] >= 1
            assert rep_broken["healthy"] is False
        engine2.dispose()


def test_cli_sample_floorplans_pdf_font_test_and_demo_prepare_idempotent(tmp_path: Path) -> None:
    sample_dir = tmp_path / "sample_plans"
    pdf_out = tmp_path / "font_test.pdf"
    demo_db = tmp_path / "demo_prep.db"
    demo_store = tmp_path / "demo_storage"

    # Set up migrated DB via temp engine for demo-prepare
    settings = Settings(
        DATABASE_URL=f"sqlite:///{demo_db.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        STORAGE_ROOT=str(demo_store),
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
    )
    app, engine, _ = make_client_for_settings(settings)
    engine.dispose()

    rc1 = cli_main(["sample-floorplans", "create", "--out", str(sample_dir)])
    assert rc1 == 0 and len(list(sample_dir.glob("*.png"))) == 10

    rc2 = cli_main(["pdf-font-test", "--out", str(pdf_out)])
    assert rc2 == 0 and pdf_out.is_file() and pdf_out.stat().st_size > 5000

    # Idempotent demo-prepare twice against temp DB & storage
    rc3 = cli_main(["demo-prepare", "--facility", "station", "--database-url", settings.DATABASE_URL, "--storage-root", str(demo_store)])
    rc4 = cli_main(["demo-prepare", "--facility", "station", "--database-url", settings.DATABASE_URL, "--storage-root", str(demo_store)])
    assert rc3 == 0 and rc4 == 0
