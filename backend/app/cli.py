from __future__ import annotations

import argparse
import getpass
from pathlib import Path
import re
import sys
import time

from sqlalchemy import func, select

from ai_engine.worker import FaceEngineClient, FaceEngineConfig, FaceEngineError
from app.auth.security import hash_password
from app.config import get_settings
from app.database.session import get_session_factory
from app.models.user import User
from app.services import person_service
from app.services.image_intake import normalize_and_reencode_image

USERNAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{2,63}$")
MIN_PASSWORD_LENGTH = 10


def _prompt_password() -> str:
    pwd = getpass.getpass("Password (min 10 characters): ")
    if len(pwd) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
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
        plain_password = _prompt_password()
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    session_factory = get_session_factory()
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
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        print(f"Created user id={user.id} username={user.username} role={user.role} active={user.is_active}")
    return 0


def cmd_list_users(_args: argparse.Namespace) -> int:
    session_factory = get_session_factory()
    with session_factory() as db:
        users = list(db.scalars(select(User).order_by(User.id.asc())).all())
        print(f"{'ID':<4} {'USERNAME':<24} {'ROLE':<10} {'ACTIVE':<8} {'CREATED_AT'}")
        for u in users:
            print(f"{u.id:<4} {u.username:<24} {u.role:<10} {str(u.is_active):<8} {u.created_at.isoformat()}")
    return 0


def cmd_deactivate_user(args: argparse.Namespace) -> int:
    username = args.username.strip()
    session_factory = get_session_factory()
    with session_factory() as db:
        user = db.scalar(select(User).where(func.lower(User.username) == username.lower()))
        if user is None:
            print(f"Error: user '{username}' not found.", file=sys.stderr)
            return 1
        user.is_active = False
        db.commit()
        print(f"Deactivated user '{user.username}'. Active mobile streams will end via SessionGuard.")
    return 0


def cmd_reset_password(args: argparse.Namespace) -> int:
    username = args.username.strip()
    try:
        plain_password = _prompt_password()
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    session_factory = get_session_factory()
    with session_factory() as db:
        user = db.scalar(select(User).where(func.lower(User.username) == username.lower()))
        if user is None:
            print(f"Error: user '{username}' not found.", file=sys.stderr)
            return 1
        user.password_hash = hash_password(plain_password)
        db.commit()
        print(f"Password updated for user '{user.username}'.")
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

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
