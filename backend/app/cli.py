from __future__ import annotations

import argparse
import getpass
from pathlib import Path
import re
import sys
import time

from sqlalchemy import func, select

from ai_engine.worker import FaceEngineClient, FaceEngineConfig, FaceEngineError
from app.auth.security import hash_password, revoke_user_sessions, validate_password_policy
from app.config import get_settings
from app.database.session import build_engine, get_session_factory

_DEFAULT_GET_SESSION_FACTORY = get_session_factory
from app.errors import AppError
from app.models.camera import Camera, MediaObject, VideoSource
from app.models.facility import Facility, Location
from app.models.floor_plan import FloorPlan
from app.models.user import ALL_USER_PERMISSIONS, User, UserPermission
from app.services.audit_service import record_audit_log
from app.ops.backup import (
    BackupError,
    create_backup,
    list_backups,
    prune_backups,
    restore_backup,
    verify_backup,
)
from app.services import floorplan_service, person_service, report_service
from app.services.analysis.evaluator import run_face_evaluation
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.image_intake import normalize_and_reencode_floorplan_bytes, normalize_and_reencode_image
from app.services.integrity_service import check_integrity_sync
from app.services.maintenance_service import MaintenanceBlockedError, db_upgrade, run_sqlite_maintenance
from app.storage import LocalMediaStore, build_media_store
from sqlalchemy.orm import sessionmaker

USERNAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{2,63}$")
MIN_PASSWORD_LENGTH = 10


def _prompt_password(*, username: str) -> str:
    settings = get_settings()
    pwd = getpass.getpass(f"Password (min {settings.PASSWORD_MIN_LENGTH} characters, max 72 UTF-8 bytes): ")
    try:
        validate_password_policy(pwd, username=username, settings=settings)
    except AppError as exc:
        raise ValueError(exc.message) from exc
    confirm = getpass.getpass("Confirm password: ")
    if pwd != confirm:
        raise ValueError("Passwords did not match.")
    return pwd


def cmd_create_user(args: argparse.Namespace) -> int:
    username = args.username.strip()
    if not USERNAME_RE.match(username):
        print("Error: username must be 3-64 alphanumeric/._- characters.", file=sys.stderr)
        return 2

    try:
        plain_password = _prompt_password(username=username)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    engine, session_factory = _open_cli_session_factory(getattr(args, "database_url", None))
    try:
        with session_factory() as db:
            existing = db.scalar(select(User).where(func.lower(User.username) == username.lower()))
            if existing is not None:
                print(f"Error: user '{username}' already exists.", file=sys.stderr)
                return 1
            user = User(
                username=username,
                password_hash=hash_password(plain_password),
                role=args.role,
                is_active=True,
                must_change_password=True,
                camera_scope="all",
            )
            db.add(user)
            db.flush()
            if args.role == "operator":
                for perm in ALL_USER_PERMISSIONS:
                    db.add(UserPermission(user_id=user.id, permission=perm))
            record_audit_log(
                db,
                user_id=None,
                action="USER_CREATED",
                entity_type="user",
                entity_id=str(user.id),
                details={"source": "cli", "role": user.role, "must_change_password": True},
            )
            db.commit()
            db.refresh(user)
            print(
                f"Created user id={user.id} username={user.username} role={user.role} "
                f"active={user.is_active} must_change_password={user.must_change_password}"
            )
    finally:
        if engine is not None:
            engine.dispose()
    return 0


def cmd_list_users(_args: argparse.Namespace) -> int:
    engine, session_factory = _open_cli_session_factory(getattr(_args, "database_url", None))
    try:
        with session_factory() as db:
            users = list(db.scalars(select(User).order_by(User.id.asc())).all())
            print(f"{'ID':<4} {'USERNAME':<24} {'ROLE':<10} {'ACTIVE':<8} {'CREATED_AT'}")
            for u in users:
                print(f"{u.id:<4} {u.username:<24} {u.role:<10} {str(u.is_active):<8} {u.created_at.isoformat()}")
    finally:
        if engine is not None:
            engine.dispose()
    return 0


def cmd_deactivate_user(args: argparse.Namespace) -> int:
    username = args.username.strip()
    engine, session_factory = _open_cli_session_factory(getattr(args, "database_url", None))
    try:
        with session_factory() as db:
            user = db.scalar(select(User).where(func.lower(User.username) == username.lower()))
            if user is None:
                print(f"Error: user '{username}' not found.", file=sys.stderr)
                return 1
            user.is_active = False
            revoked = revoke_user_sessions(db, user_id=user.id, reason="deactivated")
            record_audit_log(
                db,
                user_id=None,
                action="USER_DEACTIVATED",
                entity_type="user",
                entity_id=str(user.id),
                details={"source": "cli", "revoked_sessions": len(revoked)},
            )
            db.commit()
            print(
                f"Deactivated user '{user.username}' (revoked_sessions={len(revoked)}). "
                "Active mobile streams will end via SessionGuard."
            )
    finally:
        if engine is not None:
            engine.dispose()
    return 0


def cmd_reset_password(args: argparse.Namespace) -> int:
    username = args.username.strip()
    try:
        plain_password = _prompt_password(username=username)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    engine, session_factory = _open_cli_session_factory(getattr(args, "database_url", None))
    try:
        with session_factory() as db:
            user = db.scalar(select(User).where(func.lower(User.username) == username.lower()))
            if user is None:
                print(f"Error: user '{username}' not found.", file=sys.stderr)
                return 1
            user.password_hash = hash_password(plain_password)
            user.must_change_password = True
            revoked = revoke_user_sessions(db, user_id=user.id, reason="password_change")
            record_audit_log(
                db,
                user_id=None,
                action="USER_PASSWORD_RESET",
                entity_type="user",
                entity_id=str(user.id),
                details={"source": "cli", "must_change_password": True, "revoked_sessions": len(revoked)},
            )
            db.commit()
            print(f"Password updated for user '{user.username}' (must_change_password=True).")
    finally:
        if engine is not None:
            engine.dispose()
    return 0


def cmd_face_engine_check(args: argparse.Namespace) -> int:
    settings = get_settings()
    cfg = FaceEngineConfig(
        model_name=settings.FACE_MODEL_NAME,
        model_dir=str(settings.face_model_dir_path),
        device=settings.FACE_DEVICE,
        det_size=settings.FACE_DET_SIZE,
        min_det_score=settings.FACE_MIN_DET_SCORE,
        job_timeout_seconds=settings.FACE_JOB_TIMEOUT_SECONDS,
        max_pending_jobs=settings.FACE_MAX_PENDING_JOBS,
        preload=False,
    )
    client = FaceEngineClient(cfg)
    try:
        t0 = time.perf_counter()
        status_info = client.warmup()
        cold_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        print(f"state={status_info['state']}")
        print(f"model_name={status_info['model_name']}")
        print(f"model_version={status_info['model_version']}")
        print(f"dimension={status_info['dimension']}")
        print(f"detector={status_info['detector']} detector_version={status_info['detector_version']}")
        print(f"device={status_info['device']} providers={status_info['providers_in_use']}")
        print(f"cold_load_ms={cold_ms}")

        if args.image:
            img_path = Path(args.image)
            if not img_path.is_file():
                print(f"Error: image not found: {img_path}", file=sys.stderr)
                return 2
            processed = normalize_and_reencode_image(img_path.read_bytes(), settings)
            t1 = time.perf_counter()
            res = client.analyze_rgb(processed.rgb_array, person_service.build_quality_thresholds(settings))
            res.pop("embedding_bytes", None)
            warm_ms = round((time.perf_counter() - t1) * 1000.0, 2)
            print(f"warm_infer_ms={warm_ms} image={res['image']} faces_found={res['faces_found']} can_enroll={res['can_enroll']}")
            if res["primary_face"]:
                pf = res["primary_face"]
                print(f"det_score={pf['det_score']} face_px={pf['face_px']} bbox_norm={pf['bbox_norm']}")
            for chk in res["checks"]:
                print(f"check status={chk['status']} id={chk['id']} measured={chk['measured']} threshold={chk['threshold']}")
        return 0
    except FaceEngineError as exc:
        print(f"Error ({exc.code}): {exc.message}", file=sys.stderr)
        return 1
    finally:
        client.close()


def cmd_check_biometric_storage(_args: argparse.Namespace) -> int:
    settings = get_settings()
    session_factory = get_session_factory()
    with session_factory() as db:
        report = person_service.check_biometric_storage_integrity(db, settings)
    print(f"db_reference_media_count={report['db_reference_media_count']}")
    print(f"disk_file_count={report['disk_file_count']}")
    print(f"missing_files={len(report['missing_files'])}")
    for item in report["missing_files"]:
        print(f"  MISSING media_id={item['media_id']} storage_key={item['storage_key']}")
    print(f"orphan_files={len(report['orphan_files'])}")
    for name in report["orphan_files"]:
        print(f"  ORPHAN file={name}")
    return 0


def cmd_face_eval(args: argparse.Namespace) -> int:
    settings = get_settings()
    eval_dir = Path(args.eval_dir)
    if not eval_dir.is_dir():
        print(f"Error: evaluation directory not found: {eval_dir}", file=sys.stderr)
        return 2

    cfg = FaceEngineConfig(
        model_name=settings.FACE_MODEL_NAME,
        model_dir=str(settings.face_model_dir_path),
        device=settings.FACE_DEVICE,
        det_size=settings.FACE_DET_SIZE,
        min_det_score=settings.FACE_MIN_DET_SCORE,
        job_timeout_seconds=settings.FACE_JOB_TIMEOUT_SECONDS,
        max_pending_jobs=settings.FACE_MAX_PENDING_JOBS,
        preload=False,
    )
    client = FaceEngineClient(cfg)
    try:
        csv_out = Path(args.csv) if args.csv else None
        result = run_face_evaluation(
            eval_dir=eval_dir,
            face_engine=client,
            settings=settings,
            csv_path=csv_out,
        )
    except FaceEngineError as exc:
        print(f"Error ({exc.code}): {exc.message}", file=sys.stderr)
        return 1
    finally:
        client.close()

    c = result["counts"]
    print(f"WARNING: {result['note']}")
    print(
        f"Counts: persons={c['persons']} enroll={c['enroll_accepted']}/{c['enroll_images']} "
        f"probe={c['probe_accepted']}/{c['probe_images']} unknown={c['unknown_accepted']}/{c['unknown_images']} "
        f"rejected={c['rejected_count']} genuine_pairs={c['genuine_comparisons']} impostor_comparisons={c['impostor_comparisons']}"
    )
    if result["rejected"]:
        print("Rejected images by production probe quality gate:")
        for item in result["rejected"]:
            print(f"  [{item['category']}] {item['path']} -> {item['reason']}")
    print(f"Genuine distribution : {result['genuine_dist']}")
    print(f"Impostor distribution: {result['impostor_dist']}")
    print("Threshold Sweep (PROVISIONAL):")
    print(f"  {'Thresh':>6} {'FAR':>10} {'FRR':>10} {'FA':>6} {'FR':>6}")
    for row in result["sweep"]:
        print(
            f"  {row['threshold']:>6.2f} {row['far']:>10.4f} {row['frr']:>10.4f} "
            f"{row['false_accepts']:>6d} {row['false_rejects']:>6d}"
        )
    print(
        f"Zero-FA sweep threshold={result['zero_fa_threshold']} | Approx EER threshold={result['eer_threshold']}"
    )
    if result["far_95_upper_bound"] is not None:
        print(
            f"95% confidence upper bound on FAR when 0 false accepts observed (~3/N): "
            f"{result['far_95_upper_bound']:.4f} (N={c['impostor_comparisons']})"
        )
    if args.record_calibration:
        session_factory = get_session_factory()
        summary_payload = {
            "genuine_comparisons": c["genuine_comparisons"],
            "impostor_comparisons": c["impostor_comparisons"],
            "zero_fa_threshold": result["zero_fa_threshold"],
            "eer_threshold": result["eer_threshold"],
            "far_95_upper_bound": result["far_95_upper_bound"],
            "note": result["note"],
        }
        with session_factory() as db:
            MatchingSettingsManager.save_calibration(
                db,
                summary=summary_payload,
                genuine_scores=result["genuine_scores"],
                impostor_scores=result["impostor_scores"],
            )
        print("Recorded calibration scores in system_settings.matching_calibration (match_threshold unchanged).")
    return 0


def cmd_db_upgrade(args: argparse.Namespace) -> int:
    settings = get_settings()
    vacuum_opt = False if args.no_vacuum else None
    backup_dir = Path(args.backup_dir) if args.backup_dir else None
    try:
        res = db_upgrade(
            settings=settings,
            database_url=args.database_url,
            backup_dir=backup_dir,
            revision=args.revision,
            vacuum=vacuum_opt,
            allow_active=args.allow_active,
        )
    except MaintenanceBlockedError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Error: db-upgrade failed: {exc}", file=sys.stderr)
        return 1

    print(
        f"db_upgrade ok revision={res['revision']} backup={res['premigration_backup']} "
        f"integrity_ok={res['integrity_ok']} foreign_key_ok={res['foreign_key_ok']} "
        f"vacuumed={res['vacuumed']} size={res['size_before_bytes']}->{res['size_after_bytes']}"
    )
    if res.get("premigration_backup"):
        print(
            f"NOTE: Pre-migration backup at {res['premigration_backup']} holds pre-migration data; "
            "verify upgrade health and delete it if no longer needed."
        )
    return 0


def cmd_db_maintenance(args: argparse.Namespace) -> int:
    settings = get_settings()
    try:
        res = run_sqlite_maintenance(
            database_url=args.database_url,
            settings=settings,
            vacuum=not args.checkpoint_only,
            analyze=True,
            allow_active=args.allow_active,
        )
    except MaintenanceBlockedError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Error: db-maintenance failed: {exc}", file=sys.stderr)
        return 1

    ckpt = res["wal_checkpoint_result"]
    print(
        f"db_maintenance ok checkpoint=({ckpt['busy']},{ckpt['log_frames']},{ckpt['checkpointed_frames']}) "
        f"vacuumed={res['vacuumed']} size={res['size_before_bytes']}->{res['size_after_bytes']} "
        f"wal={res['wal_before_bytes']}->{res['wal_after_bytes']} "
        f"reclaimed={res['reclaimed_bytes']} pages={res['page_count']} free={res['freelist_count']}"
    )
    return 0


def _read_passphrase(passphrase_file: str | None, *, confirm: bool = False) -> str:
    if passphrase_file:
        p = Path(passphrase_file)
        if not p.is_file():
            raise ValueError(f"Passphrase file not found: {p}")
        return p.read_text(encoding="utf-8").rstrip("\r\n")
    pw = getpass.getpass("Backup passphrase (min 10 chars): ")
    if confirm:
        pw2 = getpass.getpass("Confirm backup passphrase: ")
        if pw != pw2:
            raise ValueError("Passphrases did not match.")
    return pw


def cmd_backup_create(args: argparse.Namespace) -> int:
    settings = get_settings()
    try:
        pw = _read_passphrase(args.passphrase_file, confirm=not args.passphrase_file)
        res = create_backup(
            passphrase=pw,
            settings=settings,
            database_url=args.database_url,
            storage_root=Path(args.storage_root) if args.storage_root else None,
            backup_dir=Path(args.backup_dir) if args.backup_dir else None,
            include_videos=bool(args.include_videos),
            allow_active=bool(args.allow_active),
        )
    except (BackupError, ValueError, Exception) as exc:
        print(f"Error: backup create failed: {exc}", file=sys.stderr)
        return 1
    if res.get("include_videos"):
        print("WARNING: raw uploaded videos are unencrypted inside the encrypted backup archive.", file=sys.stderr)
    print(
        f"backup created id={res['backup_id']} files={res['file_count']} "
        f"cipher_bytes={res['ciphertext_bytes']} sha256={res['ciphertext_sha256'][:16]}... "
        f"schema={res['schema_version']} path={res['backup_path']}"
    )
    return 0


def cmd_backup_verify(args: argparse.Namespace) -> int:
    try:
        pw = _read_passphrase(args.passphrase_file, confirm=False)
        res = verify_backup(Path(args.backup), passphrase=pw)
    except (BackupError, ValueError, Exception) as exc:
        print(f"Error: backup verify failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"backup verify ok id={res['backup_id']} files={res['file_count']} "
        f"integrity={res['sqlite_integrity_ok']} fk={res['sqlite_foreign_key_ok']}"
    )
    return 0


def cmd_backup_list(args: argparse.Namespace) -> int:
    settings = get_settings()
    items = list_backups(Path(args.backup_dir) if args.backup_dir else None, settings=settings)
    if not items:
        print("No backups found.")
        return 0
    for item in items:
        print(
            f"{item['backup_id']}  created={item['created_at']}  files={item['file_count']}  "
            f"cipher_bytes={item['ciphertext_bytes']}  schema={item.get('schema_version')}"
        )
    return 0


def cmd_backup_prune(args: argparse.Namespace) -> int:
    settings = get_settings()
    res = prune_backups(
        Path(args.backup_dir) if args.backup_dir else None,
        keep_count=args.keep,
        settings=settings,
        execute=bool(args.execute),
    )
    print(f"backup prune dry_run={res['dry_run']} kept={res['kept']} candidates={len(res['pruned'])} {res['pruned']}")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    settings = get_settings()
    try:
        pw = _read_passphrase(args.passphrase_file, confirm=False)
        res = restore_backup(
            Path(args.backup),
            passphrase=pw,
            target_database_url=args.database_url,
            target_storage_root=Path(args.storage_root),
            settings=settings,
            force=args.force,
            allow_dev_overwrite=args.allow_dev_overwrite,
        )
    except (BackupError, ValueError, Exception) as exc:
        print(f"Error: restore failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"restore ok backup_id={res['backup_id']} files={res['files_restored']} "
        f"db={res['target_database_path']} storage={res['target_storage_root']}"
    )
    return 0


def cmd_check_integrity(args: argparse.Namespace) -> int:
    settings = get_settings()
    custom_store = None
    if args.storage_root:
        from app.storage import build_storage_kind_dirs

        custom_store = LocalMediaStore(build_storage_kind_dirs(Path(args.storage_root)))

    engine = None
    try:
        if args.database_url:
            engine = build_engine(args.database_url, settings=settings)
            sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        else:
            sf = get_session_factory()

        with sf() as db:
            report = check_integrity_sync(
                db,
                settings=settings,
                store=custom_store,
                deep=args.deep,
                mark_missing=args.mark_missing,
                record_result=bool(args.record or args.mark_missing),
            )
    finally:
        if engine is not None:
            engine.dispose()

    print(
        f"integrity healthy={report['healthy']} deep={report['deep']} "
        f"sqlite_ok={report['sqlite']['integrity_ok']} fk_ok={report['sqlite']['foreign_key_ok']} "
        f"missing={report['missing_files_count']} orphan={report['orphan_files_count']} "
        f"temp={report['temp_files_count']} size_mismatch={report['size_mismatches_count']} "
        f"sha_mismatch={report['checksum_mismatches_count']} decrypt_fail={report['decrypt_failures_count']} "
        f"marked_missing={report['marked_missing_detections']}"
    )
    return 0 if report["healthy"] else 1


def _open_cli_session_factory(database_url: str | None) -> tuple[Any, sessionmaker]:
    if database_url is None and get_session_factory is not _DEFAULT_GET_SESSION_FACTORY:
        return None, get_session_factory()
    settings = get_settings()
    target_url = database_url or settings.DATABASE_URL
    engine = build_engine(target_url, settings=settings)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def cmd_sample_floorplans_create(args: argparse.Namespace) -> int:
    settings = get_settings()
    engine, sf = _open_cli_session_factory(getattr(args, "database_url", None))
    try:
        if args.create_locations:
            if settings.is_operational:
                with sf() as db:
                    from app.services.audit_service import record_audit_log
                    from app.database.backend import write_with_retry

                    write_with_retry(
                        db,
                        lambda s: record_audit_log(
                            s,
                            user_id=None,
                            action="OPERATIONAL_MODE_GATE_REFUSED",
                            entity_type="cli",
                            entity_id="sample-floorplans",
                            details={"gate": "sample_floorplans_create_locations"},
                        ),
                        immediate=True,
                    )
                print(
                    "Refused: sample-floorplans --create-locations cannot run when DEPLOYMENT_MODE=operational.",
                    file=sys.stderr,
                )
                return 1
            with sf() as db:
                res = floorplan_service.create_sample_floorplans(
                    out_dir=Path(args.out),
                    db=db,
                    create_locations=True,
                )
        else:
            res = floorplan_service.create_sample_floorplans(
                out_dir=Path(args.out),
                db=None,
                create_locations=False,
            )
    finally:
        if engine is not None:
            engine.dispose()

    print(
        f"sample-floorplans ok files={len(res['files_written'])} "
        f"out={res['output_dir']} locations_created={len(res['locations_created'])}"
    )
    return 0


def cmd_pdf_font_test(args: argparse.Namespace) -> int:
    settings = get_settings()
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_bytes = report_service.generate_pdf_font_test_bytes(settings, generated_by="cli")
    out_path.write_bytes(pdf_bytes)
    print(f"pdf-font-test ok file={out_path} bytes={len(pdf_bytes)}")
    return 0


def cmd_demo_prepare(args: argparse.Namespace) -> int:
    from app.database.base import utc_now
    from app.services.seed_service import seed_initial_data
    from tools.make_synthetic_multicam import _blank_background, _load_face_patch, _paste_patch, _write_clip

    settings = get_settings()
    if settings.is_operational:
        engine, sf = _open_cli_session_factory(getattr(args, "database_url", None))
        try:
            with sf() as db:
                from app.services.audit_service import record_audit_log
                from app.database.backend import write_with_retry

                write_with_retry(
                    db,
                    lambda s: record_audit_log(
                        s,
                        user_id=None,
                        action="OPERATIONAL_MODE_GATE_REFUSED",
                        entity_type="cli",
                        entity_id="demo-prepare",
                        details={"gate": "demo_prepare"},
                    ),
                    immediate=True,
                )
        finally:
            if engine is not None:
                engine.dispose()
        print("Refused: demo-prepare cannot run when DEPLOYMENT_MODE=operational.", file=sys.stderr)
        return 1
    if args.storage_root:
        settings = settings.model_copy(update={"STORAGE_ROOT": str(Path(args.storage_root).resolve())})

    spec = (
        floorplan_service.SAMPLE_STATION_SPEC
        if args.facility == "station"
        else floorplan_service.SAMPLE_MALL_SPEC
    )
    out_plans_dir = (
        Path(__file__).resolve().parents[1] / "assets" / "sample_floorplans"
    )
    demo_media_dir = Path(__file__).resolve().parents[1] / "demo_media"
    store = build_media_store(settings)
    store.ensure_dirs()

    engine, sf = _open_cli_session_factory(getattr(args, "database_url", None))
    try:
        with sf() as db:
            admin = db.scalar(
                select(User).where(User.role == "admin", User.is_active.is_(True)).order_by(User.id.asc())
            )
            if admin is None:
                seed_initial_data(db, settings)
                admin = db.scalar(
                    select(User).where(User.role == "admin", User.is_active.is_(True)).order_by(User.id.asc())
                )
            if admin is None:
                print(
                    "Error: no active admin user exists. Create one first with python -m app.cli create-user --role admin.",
                    file=sys.stderr,
                )
                return 2

            sample_res = floorplan_service.create_sample_floorplans(
                out_dir=out_plans_dir,
                db=db,
                create_locations=True,
                actor_user_id=admin.id,
            )

            fac = db.scalar(select(Facility).where(Facility.name == spec["facility_name"]))
            assert fac is not None
            locs_by_name = {
                loc.name: loc
                for loc in db.scalars(
                    select(Location).where(Location.facility_id == fac.id)
                ).all()
            }

            plans_by_loc_id: dict[int, FloorPlan] = {}
            plans_ready = 0
            for idx, floor in enumerate(spec["floors"]):
                loc = locs_by_name[floor["location_name"]]
                existing_plan = db.scalar(
                    select(FloorPlan).where(
                        FloorPlan.facility_id == fac.id,
                        FloorPlan.location_id == loc.id,
                        FloorPlan.name == floor["plan_name"],
                        FloorPlan.is_active.is_(True),
                    )
                )
                if existing_plan is None:
                    png_bytes = Path(out_plans_dir / floor["filename"]).read_bytes()
                    processed = normalize_and_reencode_floorplan_bytes(png_bytes, settings=settings)
                    created_plan = floorplan_service.upload_floor_plan_sync(
                        db,
                        facility_id=fac.id,
                        location_id=loc.id,
                        name=floor["plan_name"],
                        image=processed,
                        sort_order=idx,
                        replace_active=True,
                        actor=admin,
                        settings=settings,
                        store=store,
                    )
                    existing_plan = db.get(FloorPlan, created_plan["id"])
                assert existing_plan is not None
                plans_by_loc_id[loc.id] = existing_plan
                plans_ready += 1

            if args.facility == "station":
                cam_specs = [
                    ("DEMO-CAM-1", "DEMO Station Entrance", "Entrance", 0.30, 0.55),
                    ("DEMO-CAM-2", "DEMO Ticket Counter", "Ticket Counter", 0.35, 0.52),
                    ("DEMO-CAM-3", "DEMO Platform 1 (Gap)", "Platform 1", 0.52, 0.50),
                    ("DEMO-CAM-4", "DEMO Platform 2", "Platform 2", 0.68, 0.50),
                ]
            else:
                cam_specs = [
                    ("DEMO-CAM-1", "DEMO Mall Ground Atrium", "Ground Floor", 0.30, 0.55),
                    ("DEMO-CAM-2", "DEMO Mall First Floor", "First Floor", 0.36, 0.52),
                    ("DEMO-CAM-3", "DEMO Mall Second Floor (Gap)", "Second Floor", 0.55, 0.50),
                    ("DEMO-CAM-4", "DEMO Mall Parking Bay", "Parking Area", 0.68, 0.50),
                ]

            patch_face = None
            if args.clips_from:
                src_photo = Path(args.clips_from).resolve()
                if not src_photo.is_file():
                    print(f"Error: --clips-from photo not found: {src_photo}", file=sys.stderr)
                    return 2
                patch_face = _load_face_patch(src_photo, size=(160, 190))

            cams_ready = 0
            clips_attached = 0
            for idx, (cam_code, cam_name, loc_name, x_n, y_n) in enumerate(cam_specs, start=1):
                loc = locs_by_name[loc_name]
                cam = db.scalar(select(Camera).where(Camera.camera_code == cam_code))
                now = utc_now()
                if cam is None:
                    cam = Camera(
                        camera_code=cam_code,
                        name=cam_name,
                        source_type="CCTV",
                        source_mode="RECORDED",
                        location_id=loc.id,
                        is_enabled=True,
                        status="configured",
                        created_at=now,
                        updated_at=now,
                    )
                    db.add(cam)
                    db.flush()
                    vs = VideoSource(
                        camera_id=cam.id,
                        protocol="UPLOAD",
                        has_credentials=False,
                        enabled=True,
                    )
                    db.add(vs)
                    db.commit()
                else:
                    cam.name = cam_name
                    cam.location_id = loc.id
                    cam.source_type = "CCTV"
                    cam.source_mode = "RECORDED"
                    cam.is_enabled = True
                    cam.updated_at = now
                    db.commit()

                plan = plans_by_loc_id[loc.id]
                floorplan_service.place_camera_sync(
                    db,
                    camera_id=cam.id,
                    floor_plan_id=plan.id,
                    x_norm=x_n,
                    y_norm=y_n,
                    note="DEMO camera placement",
                    actor=admin,
                )
                cams_ready += 1

                if patch_face is not None:
                    clip_path = demo_media_dir / f"demo_cam_{idx}.mp4"
                    frames = []
                    total_frames = 16
                    for f_i in range(total_frames):
                        bg = _blank_background(640, 480, cam_code, seed=idx * 100 + f_i)
                        if idx != 3 and 3 <= f_i <= 13:
                            frames.append(_paste_patch(bg, patch_face, 220 + (f_i - 3) * 8, 135))
                        else:
                            frames.append(bg)
                    clip_meta = _write_clip(clip_path, frames, fps=4.0)
                    stored_vid = store.put_file("video", clip_path, ext="mp4")
                    vid_media = MediaObject(
                        storage_key=stored_vid.storage_key,
                        media_type="video",
                        mime_type="video/mp4",
                        size_bytes=stored_vid.size_bytes,
                        checksum=stored_vid.checksum,
                        original_filename=clip_path.name,
                        duration_seconds=clip_meta["duration_seconds"],
                        is_active=True,
                    )
                    db.add(vid_media)
                    db.flush()
                    vs_row = db.scalar(select(VideoSource).where(VideoSource.camera_id == cam.id))
                    if vs_row is None:
                        vs_row = VideoSource(camera_id=cam.id, protocol="UPLOAD", enabled=True)
                        db.add(vs_row)
                    vs_row.protocol = "UPLOAD"
                    vs_row.upload_media_id = vid_media.id
                    vs_row.enabled = True
                    cam.status = "configured"
                    cam.last_test_message = "DEMO synthetic clip attached"
                    db.commit()
                    clips_attached += 1
    finally:
        if engine is not None:
            engine.dispose()

    print(
        f"demo-prepare ok facility={args.facility} plans={plans_ready} "
        f"cameras={cams_ready} clips_attached={clips_attached} "
        f"locations_created={len(sample_res['locations_created'])}"
    )
    return 0


def cmd_authz_matrix(args: argparse.Namespace) -> int:
    from pathlib import Path

    from app.auth.matrix import (
        render_authorization_matrix_markdown,
        verify_route_policies,
        write_authorization_matrix_doc,
    )
    from app.main import create_app

    app = create_app()
    mismatches = verify_route_policies(app)
    if mismatches:
        for err in mismatches:
            print(f"authz-matrix error: {err}")
        return 1
    if args.write:
        from app.services.audit_service import write_audit_actions_doc

        target = Path(args.out).resolve() if args.out else None
        written = write_authorization_matrix_doc(app, target)
        print(f"Wrote authorization matrix: {written}")
        if not args.out:
            aud_written = write_audit_actions_doc()
            print(f"Wrote audit actions doc: {aud_written}")
    else:
        print(render_authorization_matrix_markdown(app))
    return 0


def cmd_security_check(args: argparse.Namespace) -> int:
    import json

    from app.services.security_check_service import run_security_check_sync

    settings = get_settings()
    engine, sf = _open_cli_session_factory(getattr(args, "database_url", None))
    try:
        with sf() as db:
            report = run_security_check_sync(db, settings=settings, check_host_acls=True)
    finally:
        if engine is not None:
            engine.dispose()

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"security-check overall={report['overall_status']} mode={report['deployment_mode']} "
            f"pass={report['summary']['pass']} warn={report['summary']['warn']} fail={report['summary']['fail']}"
        )
        for chk in report["checks"]:
            print(f"[{chk['status']}] {chk['id']}: {chk['message']}")
            if chk.get("remediation"):
                print(f"       remediation: {chk['remediation']}")

    return 1 if report["summary"]["fail"] > 0 else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="PubliVex user management CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create-user", help="Create a new user (prompts for password via getpass)")
    p_create.add_argument("--username", required=True, help="Unique username")
    p_create.add_argument("--role", choices=("admin", "operator"), default="operator", help="User role")
    p_create.set_defaults(func=cmd_create_user)

    p_list = sub.add_parser("list-users", help="List registered users")
    p_list.set_defaults(func=cmd_list_users)

    p_deact = sub.add_parser("deactivate-user", help="Deactivate an existing user account")
    p_deact.add_argument("--username", required=True, help="Username to deactivate")
    p_deact.set_defaults(func=cmd_deactivate_user)

    p_reset = sub.add_parser("reset-password", help="Reset a user's password via getpass prompt")
    p_reset.add_argument("--username", required=True, help="Username whose password to reset")
    p_reset.set_defaults(func=cmd_reset_password)

    p_engine = sub.add_parser("face-engine-check", help="Load the face engine and inspect diagnostics")
    p_engine.add_argument("--image", required=False, help="Optional JPEG/PNG image path to run detection & quality checks")
    p_engine.set_defaults(func=cmd_face_engine_check)

    p_storage = sub.add_parser("check-biometric-storage", help="Read-only check of encrypted biometric media consistency")
    p_storage.set_defaults(func=cmd_check_biometric_storage)

    p_eval = sub.add_parser("face-eval", help="Evaluate genuine/impostor similarity scores on an eval folder")
    p_eval.add_argument("--eval-dir", required=True, help="Directory containing <person_id>/{enroll,probe} and unknown/")
    p_eval.add_argument("--csv", required=False, help="Optional CSV output path (scores only, never vectors)")
    p_eval.add_argument("--record-calibration", action="store_true", help="Record score lists to system_settings")
    p_eval.set_defaults(func=cmd_face_eval)

    p_upgrade = sub.add_parser("db-upgrade", help="Backup database, run Alembic migrations, verify integrity, and compact")
    p_upgrade.add_argument("--database-url", required=False, help="Override DATABASE_URL")
    p_upgrade.add_argument("--backup-dir", required=False, help="Override BACKUP_DIR")
    p_upgrade.add_argument("--revision", default="head", help="Target Alembic revision (default head)")
    p_upgrade.add_argument("--no-vacuum", action="store_true", help="Skip post-upgrade compaction")
    p_upgrade.add_argument("--allow-active", action="store_true", help="Bypass active session check")
    p_upgrade.set_defaults(func=cmd_db_upgrade)

    p_maint = sub.add_parser("db-maintenance", help="Run database checkpoint, compaction, and statistics refresh")
    p_maint.add_argument("--database-url", required=False, help="Override DATABASE_URL")
    p_maint.add_argument("--checkpoint-only", action="store_true", help="Run checkpoint + ANALYZE without compaction")
    p_maint.add_argument("--allow-active", action="store_true", help="Bypass active session check")
    p_maint.set_defaults(func=cmd_db_maintenance)

    p_bak = sub.add_parser("backup", help="Encrypted offline-capable backup management")
    bak_sub = p_bak.add_subparsers(dest="backup_cmd", required=True)

    pb_create = bak_sub.add_parser("create", help="Create encrypted backup bundle")
    pb_create.add_argument("--passphrase-file", required=False, help="Read backup passphrase from file")
    pb_create.add_argument("--database-url", required=False, help="Override SQLite DATABASE_URL")
    pb_create.add_argument("--storage-root", required=False, help="Override STORAGE_ROOT")
    pb_create.add_argument("--backup-dir", required=False, help="Override BACKUP_DIR")
    pb_create.add_argument("--include-videos", action="store_true", help="Include raw uploaded videos (excluded by default)")
    pb_create.add_argument("--allow-active", action="store_true", help="Allow backup while processing/stream sessions are active")
    pb_create.set_defaults(func=cmd_backup_create)

    pb_verify = bak_sub.add_parser("verify", help="Verify backup archive signatures, hashes, and SQLite integrity")
    pb_verify.add_argument("--backup", required=True, help="Path to backup_<timestamp> directory")
    pb_verify.add_argument("--passphrase-file", required=False, help="Read backup passphrase from file")
    pb_verify.set_defaults(func=cmd_backup_verify)

    pb_list = bak_sub.add_parser("list", help="List available backups")
    pb_list.add_argument("--backup-dir", required=False, help="Override BACKUP_DIR")
    pb_list.set_defaults(func=cmd_backup_list)

    pb_prune = bak_sub.add_parser("prune", help="Remove backups beyond retention count (dry-run by default)")
    pb_prune.add_argument("--keep", type=int, required=False, help="Number of newest backups to retain")
    pb_prune.add_argument("--backup-dir", required=False, help="Override BACKUP_DIR")
    pb_prune.add_argument("--execute", action="store_true", help="Actually delete pruned backup directories")
    pb_prune.set_defaults(func=cmd_backup_prune)

    p_restore = sub.add_parser("restore", help="Verify and restore encrypted backup to target database & storage")
    p_restore.add_argument("--backup", required=True, help="Path to backup_<timestamp> directory")
    p_restore.add_argument("--passphrase-file", required=False, help="Read backup passphrase from file")
    p_restore.add_argument("--database-url", required=True, help="Target SQLite DATABASE_URL")
    p_restore.add_argument("--storage-root", required=True, help="Target STORAGE_ROOT path")
    p_restore.add_argument("--force", action="store_true", help="Replace existing target database/storage")
    p_restore.add_argument("--allow-dev-overwrite", action="store_true", help="Explicitly allow overwriting configured live target")
    p_restore.set_defaults(func=cmd_restore)

    p_int = sub.add_parser("check-integrity", help="Verify SQLite + MediaStore integrity")
    p_int.add_argument("--deep", action="store_true", help="Decrypt encrypted media & verify SHA-256 checksums")
    p_int.add_argument("--mark-missing", action="store_true", help="Mark detections with missing media files as evidence_state='missing'")
    p_int.add_argument("--record", action="store_true", help="Persist last_integrity_run in system_settings")
    p_int.add_argument("--database-url", required=False, help="Override SQLite DATABASE_URL")
    p_int.add_argument("--storage-root", required=False, help="Override STORAGE_ROOT")
    p_int.set_defaults(func=cmd_check_integrity)

    p_sfp = sub.add_parser("sample-floorplans", help="Generate clean sample floor-plan PNG assets and optional DB locations")
    sfp_sub = p_sfp.add_subparsers(dest="sample_floorplans_cmd", required=True)
    p_sfp_create = sfp_sub.add_parser("create", help="Create sample floor-plan PNG files in --out directory")
    p_sfp_create.add_argument("--out", required=True, help="Destination directory for sample PNG assets")
    p_sfp_create.add_argument("--create-locations", action="store_true", help="Create sample facilities and floor locations in DB")
    p_sfp_create.add_argument("--database-url", required=False, help="Override SQLite DATABASE_URL")
    p_sfp_create.set_defaults(func=cmd_sample_floorplans_create)

    p_font = sub.add_parser("pdf-font-test", help="Generate a 1-page PDF testing Latin, Devanagari, Telugu & replacement fallback")
    p_font.add_argument("--out", required=True, help="Output PDF path")
    p_font.set_defaults(func=cmd_pdf_font_test)

    p_demo = sub.add_parser("demo-prepare", help="Idempotently prepare sample floor plans, DEMO cameras, placements, and optional synthetic clips")
    p_demo.add_argument("--facility", choices=("station", "mall"), default="station", help="Sample facility preset")
    p_demo.add_argument("--clips-from", required=False, help="Optional volunteer face photo path to render 4 local synthetic MP4s")
    p_demo.add_argument("--database-url", required=False, help="Override SQLite DATABASE_URL")
    p_demo.add_argument("--storage-root", required=False, help="Override STORAGE_ROOT")
    p_demo.set_defaults(func=cmd_demo_prepare)

    p_authz = sub.add_parser("authz-matrix", help="Verify and print/write the live FastAPI authorization matrix")
    p_authz.add_argument("--write", action="store_true", help="Write docs/authorization-matrix.md and docs/audit-actions.md")
    p_authz.add_argument("--out", required=False, help="Optional custom Markdown output path")
    p_authz.set_defaults(func=cmd_authz_matrix)

    p_sec = sub.add_parser("security-check", help="Run host, TLS, key, password, permission, time-sync, and operational security checks")
    p_sec.add_argument("--json", action="store_true", help="Print JSON output")
    p_sec.add_argument("--database-url", required=False, help="Override SQLite DATABASE_URL")
    p_sec.set_defaults(func=cmd_security_check)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
