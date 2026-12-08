from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import tarfile
import tempfile
from typing import Any
import uuid

from cryptography.fernet import Fernet, InvalidToken

from app.config import BACKEND_DIR, REPO_ROOT, Settings, get_settings
from app.database import backend as db_backend
from app.database.base import format_utc_iso_micros
from app.database.session import build_engine
from app.services.biometric_crypto import decrypt_biometric_bytes
from app.services.secrets_service import decrypt_secret_payload
from app.storage import LocalMediaStore, VALID_MEDIA_KINDS, build_media_store, build_storage_kind_dirs

logger = logging.getLogger(__name__)


def _record_backup_audit(
    target_db_path: Path,
    cfg: Settings,
    *,
    action: str,
    entity_id: str,
    details: dict[str, Any],
) -> None:
    """Best-effort audit record written to target_db_path after backup or restore."""
    try:
        from sqlalchemy import inspect as sa_inspect
        from sqlalchemy.orm import sessionmaker
        from app.services.audit_service import record_audit_log

        audit_eng = build_engine(f"sqlite:///{target_db_path.as_posix()}", settings=cfg)
        try:
            if sa_inspect(audit_eng).has_table("audit_logs"):
                SL_aud = sessionmaker(bind=audit_eng, autoflush=False, autocommit=False)
                with SL_aud() as aud_db:
                    record_audit_log(
                        aud_db,
                        user_id=None,
                        action=action,
                        entity_type="backup",
                        entity_id=entity_id,
                        details=details,
                    )
                    aud_db.commit()
        finally:
            audit_eng.dispose()
    except Exception as exc:
        logger.warning("Failed to record %s audit event on %s: %s", action, target_db_path.name, exc)

ARCHIVE_MAGIC = b"PVXBAK01"
CHUNK_SIZE = 1024 * 1024  # 1 MiB plaintext per Fernet chunk
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAXMEM = 64 * 1024 * 1024


class BackupError(RuntimeError):
    """Raised on backup creation, verification, key-fingerprint, or restore failure."""


def key_fingerprint(raw_key: str | None) -> str:
    val = (raw_key or "").strip()
    if not val:
        return "unset"
    return hashlib.sha256(val.encode("utf-8")).hexdigest()[:16]


def _derive_fernet_key(passphrase: str, salt: bytes, *, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> Fernet:
    clean = passphrase or ""
    if len(clean) < 10:
        raise BackupError("Backup passphrase must be at least 10 characters.")
    dk = hashlib.scrypt(clean.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=SCRYPT_MAXMEM, dklen=32)
    return Fernet(base64.urlsafe_b64encode(dk))


def _fsync_write(path: Path) -> None:
    with path.open("r+b") as fh:
        os.fsync(fh.fileno())


def _encrypt_file_stream(src_tar: Path, dst_enc: Path, fernet: Fernet) -> tuple[str, int]:
    tmp_enc = dst_enc.parent / f".tmp-{dst_enc.name}.{uuid.uuid4().hex}"
    sha = hashlib.sha256()
    with src_tar.open("rb") as in_fh, tmp_enc.open("wb") as out_fh:
        out_fh.write(ARCHIVE_MAGIC)
        sha.update(ARCHIVE_MAGIC)
        while True:
            chunk = in_fh.read(CHUNK_SIZE)
            if not chunk:
                break
            token = fernet.encrypt(chunk)
            hdr = struct.pack(">I", len(token))
            out_fh.write(hdr)
            out_fh.write(token)
            sha.update(hdr)
            sha.update(token)
        end_hdr = struct.pack(">I", 0)
        out_fh.write(end_hdr)
        sha.update(end_hdr)
        out_fh.flush()
        os.fsync(out_fh.fileno())

    os.replace(tmp_enc, dst_enc)
    return sha.hexdigest(), int(dst_enc.stat().st_size)


def _decrypt_file_stream(src_enc: Path, dst_tar: Path, fernet: Fernet, expected_cipher_sha: str | None) -> None:
    sha = hashlib.sha256()
    with src_enc.open("rb") as in_fh, dst_tar.open("wb") as out_fh:
        magic = in_fh.read(len(ARCHIVE_MAGIC))
        if magic != ARCHIVE_MAGIC:
            raise BackupError("Corrupt or unrecognized backup archive header.")
        sha.update(magic)
        while True:
            hdr = in_fh.read(4)
            if len(hdr) != 4:
                raise BackupError("Truncated encrypted chunk header in backup archive.")
            sha.update(hdr)
            (token_len,) = struct.unpack(">I", hdr)
            if token_len == 0:
                break
            if token_len > CHUNK_SIZE * 4:
                raise BackupError("Corrupt encrypted chunk size exceeding framing limit.")
            token = in_fh.read(token_len)
            if len(token) != token_len:
                raise BackupError("Truncated encrypted chunk body in backup archive.")
            sha.update(token)
            try:
                plain = fernet.decrypt(token)
            except InvalidToken as exc:
                raise BackupError("Invalid backup passphrase or tampered encrypted chunk.") from exc
            out_fh.write(plain)
        # Confirm no trailing unframed garbage
        trailing = in_fh.read(1)
        if trailing:
            raise BackupError("Unexpected trailing bytes after encrypted archive end marker.")
        out_fh.flush()

    if expected_cipher_sha and sha.hexdigest() != expected_cipher_sha:
        raise BackupError("Backup ciphertext SHA-256 verification failed.")


def _sha256_file(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            sha.update(chunk)
    return sha.hexdigest()


def _get_schema_version(db_path: Path) -> str | None:
    return db_backend.read_snapshot_schema_version(db_path)


def _make_store_for_root(storage_root: Path) -> LocalMediaStore:
    return LocalMediaStore(build_storage_kind_dirs(storage_root))


def create_backup(
    *,
    passphrase: str,
    settings: Settings | None = None,
    database_url: str | None = None,
    storage_root: Path | None = None,
    backup_dir: Path | None = None,
    include_videos: bool = False,
    allow_active: bool = False,
) -> dict[str, Any]:
    cfg = settings or get_settings()
    db_path = db_backend.resolve_sqlite_path(database_url or cfg.DATABASE_URL)
    if not db_path.is_file():
        raise BackupError(f"Database file does not exist: {db_path}")

    active_counts = db_backend.count_active_sessions(
        db_path,
        ("starting", "running", "reconnecting", "waiting_for_source", "stopping"),
        ("connecting", "connected", "reconnecting"),
    ) if hasattr(db_backend, "count_active_sessions") else {"active_processing": 0, "active_streams": 0}
    has_active = (active_counts["active_processing"] + active_counts["active_streams"]) > 0
    if has_active and not allow_active:
        raise BackupError(
            "Active processing or stream sessions detected; stop sessions or pass --allow-active."
        )

    store = _make_store_for_root(storage_root) if storage_root is not None else build_media_store(cfg)
    dest_root = (backup_dir or cfg.backup_dir_path).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(dest_root, 0o700)
    except OSError:
        pass

    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    backup_name = f"backup_{stamp}"
    bundle_dir = dest_root / backup_name
    if bundle_dir.exists():
        backup_name = f"backup_{now.strftime('%Y%m%dT%H%M%S_%fZ')}"
        bundle_dir = dest_root / backup_name

    salt = os.urandom(16)
    fernet = _derive_fernet_key(passphrase, salt)

    with tempfile.TemporaryDirectory(prefix="publivex_bak_") as tmp_str:
        tmp_dir = Path(tmp_str)
        snap_db = tmp_dir / "publivex.db"

        db_backend.online_backup(db_path, snap_db, timeout=5.0)
        _fsync_write(snap_db)

        sqlite_sha = _sha256_file(snap_db)
        schema_ver = _get_schema_version(snap_db)

        files_meta: list[dict[str, Any]] = []
        media_counts: dict[str, int] = {k: 0 for k in VALID_MEDIA_KINDS}
        total_plain_bytes = int(snap_db.stat().st_size)

        raw_tar = tmp_dir / "payload.tar"
        with tarfile.open(raw_tar, "w") as tf:
            tf.add(snap_db, arcname="publivex.db")
            for kind in VALID_MEDIA_KINDS:
                if kind == "video" and not include_videos:
                    continue
                for key in store.list_keys(kind):
                    src_file = store.dir_for(kind) / key
                    if not src_file.is_file():
                        continue
                    f_sha = _sha256_file(src_file)
                    f_size = int(src_file.stat().st_size)
                    arcname = f"media/{kind}/{key}"
                    tf.add(src_file, arcname=arcname)
                    files_meta.append(
                        {"kind": kind, "storage_key": key, "arcname": arcname, "size_bytes": f_size, "sha256": f_sha}
                    )
                    media_counts[kind] += 1
                    total_plain_bytes += f_size

            files_manifest_bytes = json.dumps(
                {"sqlite_sha256": sqlite_sha, "files": files_meta}, sort_keys=True
            ).encode("utf-8")
            ti = tarfile.TarInfo(name="files_manifest.json")
            ti.size = len(files_manifest_bytes)
            tf.addfile(ti, io.BytesIO(files_manifest_bytes))

        staging_bundle = dest_root / f".staging-{backup_name}.{uuid.uuid4().hex}"
        staging_bundle.mkdir(parents=True, exist_ok=True)
        try:
            enc_path = staging_bundle / "archive.enc"
            cipher_sha, cipher_size = _encrypt_file_stream(raw_tar, enc_path, fernet)
            manifest = {
                "backup_id": backup_name,
                "created_at": format_utc_iso_micros(now),
                "schema_version": schema_ver,
                "sqlite_sha256": sqlite_sha,
                "ciphertext_sha256": cipher_sha,
                "ciphertext_bytes": cipher_size,
                "plaintext_bytes": total_plain_bytes,
                "file_count": len(files_meta) + 1,
                "media_counts": media_counts,
                "include_videos": bool(include_videos),
                "created_during_active_session": bool(has_active),
                "biometric_key_fingerprint": key_fingerprint(cfg.BIOMETRIC_ENCRYPTION_KEY),
                "secrets_key_fingerprint": key_fingerprint(cfg.SECRETS_ENCRYPTION_KEY),
                "kdf": "scrypt",
                "scrypt_params": {"n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P},
                "salt_b64": base64.b64encode(salt).decode("ascii"),
            }
            manifest_path = staging_bundle / "manifest.json"
            manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
            _fsync_write(manifest_path)
            os.replace(staging_bundle, bundle_dir)
        except Exception:
            shutil.rmtree(staging_bundle, ignore_errors=True)
            raise

    _record_backup_audit(
        db_path,
        cfg,
        action="backup_created",
        entity_id=backup_name,
        details={"file_count": len(files_meta) + 1, "include_videos": bool(include_videos)},
    )

    return {
        **manifest,
        "backup_path": str(bundle_dir),
    }


def _load_bundle_manifest(bundle_dir: Path) -> tuple[dict[str, Any], Path]:
    b_path = Path(bundle_dir).resolve()
    manifest_file = b_path / "manifest.json"
    enc_file = b_path / "archive.enc"
    if not b_path.is_dir() or not manifest_file.is_file() or not enc_file.is_file():
        raise BackupError(f"Invalid backup bundle directory: {b_path}")
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    return manifest, enc_file


def _extract_and_verify_payload(
    bundle_dir: Path,
    passphrase: str,
    extract_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    manifest, enc_file = _load_bundle_manifest(bundle_dir)
    salt = base64.b64decode(manifest["salt_b64"])
    sc = manifest.get("scrypt_params") or {}
    fernet = _derive_fernet_key(
        passphrase,
        salt,
        n=int(sc.get("n", SCRYPT_N)),
        r=int(sc.get("r", SCRYPT_R)),
        p=int(sc.get("p", SCRYPT_P)),
    )

    dec_tar = extract_dir / "payload.tar"
    _decrypt_file_stream(enc_file, dec_tar, fernet, manifest.get("ciphertext_sha256"))

    payload_dir = extract_dir / "extracted"
    payload_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(dec_tar, "r") as tf:
        for member in tf.getmembers():
            # Reject path escapes and links cleanly
            if member.name.startswith("/") or ".." in Path(member.name).parts or member.issym() or member.islnk():
                raise BackupError(f"Unsafe tar member path in backup: {member.name}")
        tf.extractall(payload_dir, filter="data")

    files_manifest_path = payload_dir / "files_manifest.json"
    snap_db = payload_dir / "publivex.db"
    if not files_manifest_path.is_file() or not snap_db.is_file():
        raise BackupError("Backup archive missing publivex.db or files_manifest.json.")

    files_manifest = json.loads(files_manifest_path.read_text(encoding="utf-8"))
    actual_db_sha = _sha256_file(snap_db)
    if actual_db_sha != manifest.get("sqlite_sha256"):
        raise BackupError("Extracted SQLite SHA-256 mismatch.")

    checks = db_backend.check_snapshot_integrity(snap_db)
    if not checks["integrity_ok"] or not checks["foreign_key_ok"]:
        raise BackupError(f"Backup database integrity/FK check failed: {checks}")

    for f_entry in files_manifest.get("files", []):
        rel = payload_dir / f_entry["arcname"]
        if not rel.is_file():
            raise BackupError(f"Backup missing archived file: {f_entry['arcname']}")
        if _sha256_file(rel) != f_entry["sha256"]:
            raise BackupError(f"Backup media SHA-256 mismatch for {f_entry['arcname']}")

    return manifest, {"payload_dir": payload_dir, "files_manifest": files_manifest, "sqlite_checks": checks}


def verify_backup(bundle_dir: Path, *, passphrase: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="publivex_verify_") as tmp_str:
        manifest, details = _extract_and_verify_payload(Path(bundle_dir), passphrase, Path(tmp_str))
        return {
            "valid": True,
            "backup_id": manifest["backup_id"],
            "created_at": manifest["created_at"],
            "schema_version": manifest.get("schema_version"),
            "file_count": len(details["files_manifest"].get("files", [])) + 1,
            "sqlite_integrity_ok": details["sqlite_checks"]["integrity_ok"],
            "sqlite_foreign_key_ok": details["sqlite_checks"]["foreign_key_ok"],
            "biometric_key_fingerprint": manifest.get("biometric_key_fingerprint"),
            "secrets_key_fingerprint": manifest.get("secrets_key_fingerprint"),
        }


def _canary_verify_key_compatibility(snap_db: Path, payload_dir: Path, settings: Settings) -> None:
    canaries = db_backend.read_snapshot_canaries(snap_db)
    media_canary = canaries.get("media")
    if media_canary is not None:
        kind, key = media_canary
        f_path = payload_dir / "media" / kind / key
        if f_path.is_file():
            try:
                decrypt_biometric_bytes(f_path.read_bytes(), settings)
            except Exception as exc:
                raise BackupError(
                    "BIOMETRIC_ENCRYPTION_KEY failed canary decryption of backed-up biometric media."
                ) from exc

    secret_canary = canaries.get("secret")
    if secret_canary:
        try:
            decrypt_secret_payload(str(secret_canary), settings)
        except Exception as exc:
            raise BackupError(
                "SECRETS_ENCRYPTION_KEY failed canary decryption of backed-up protected configuration."
            ) from exc


def restore_backup(
    bundle_dir: Path,
    *,
    passphrase: str,
    target_database_url: str,
    target_storage_root: Path,
    settings: Settings | None = None,
    force: bool = False,
    allow_dev_overwrite: bool = False,
) -> dict[str, Any]:
    cfg = settings or get_settings()
    target_db_path = db_backend.resolve_sqlite_path(target_database_url)
    target_storage = Path(target_storage_root).resolve()

    default_db_path = db_backend.resolve_sqlite_path(cfg.DATABASE_URL)
    default_storage = cfg.storage_root_path.resolve()
    repo_default_storage = (REPO_ROOT / "storage").resolve()
    if not allow_dev_overwrite and (
        target_db_path == default_db_path or target_storage in {default_storage, repo_default_storage}
    ):
        raise BackupError(
            "Refusing to overwrite configured live database or storage directory without allow_dev_overwrite."
        )

    if target_db_path.exists() and not force:
        raise BackupError(f"Target SQLite file already exists (pass force=True to replace): {target_db_path}")

    with tempfile.TemporaryDirectory(prefix="publivex_restore_") as tmp_str:
        tmp_dir = Path(tmp_str)
        manifest, details = _extract_and_verify_payload(Path(bundle_dir), passphrase, tmp_dir)
        payload_dir: Path = details["payload_dir"]
        snap_db = payload_dir / "publivex.db"

        bak_rev = manifest.get("schema_version")
        if bak_rev:
            from alembic.config import Config as _AlembicConfig
            from alembic.script import ScriptDirectory as _ScriptDirectory

            alembic_cfg = _AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
            alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "app" / "database" / "alembic"))
            known_revs = {rev.revision for rev in _ScriptDirectory.from_config(alembic_cfg).walk_revisions()}
            if bak_rev not in known_revs:
                raise BackupError(
                    f"Backup schema revision {bak_rev!r} is newer or unsupported by this installation."
                )

        expected_bio_fp = key_fingerprint(cfg.BIOMETRIC_ENCRYPTION_KEY)
        expected_sec_fp = key_fingerprint(cfg.SECRETS_ENCRYPTION_KEY)
        if manifest.get("biometric_key_fingerprint") not in (None, "unset") and (
            manifest.get("biometric_key_fingerprint") != expected_bio_fp
        ):
            raise BackupError(
                f"Biometric key fingerprint mismatch: backup={manifest.get('biometric_key_fingerprint')} current={expected_bio_fp}"
            )
        if manifest.get("secrets_key_fingerprint") not in (None, "unset") and (
            manifest.get("secrets_key_fingerprint") != expected_sec_fp
        ):
            raise BackupError(
                f"Secrets key fingerprint mismatch: backup={manifest.get('secrets_key_fingerprint')} current={expected_sec_fp}"
            )

        _canary_verify_key_compatibility(snap_db, payload_dir, cfg)

        # Stage storage root next to target for clean swap (ignore legacy removed floor-plan assets)
        target_storage.parent.mkdir(parents=True, exist_ok=True)
        staged_storage = target_storage.parent / f".restore_store_{uuid.uuid4().hex}"
        staged_store = _make_store_for_root(staged_storage)
        staged_store.ensure_dirs()
        valid_kinds_set = set(VALID_MEDIA_KINDS)
        restored_file_count = 0
        skipped_legacy_files = 0
        for f_entry in details["files_manifest"].get("files", []):
            kind = str(f_entry.get("kind") or "")
            if kind == "floor_plan" or kind not in valid_kinds_set:
                skipped_legacy_files += 1
                continue
            key = f_entry["storage_key"]
            src_f = payload_dir / f_entry["arcname"]
            dst_f = staged_store.dir_for(kind) / key
            shutil.copy2(src_f, dst_f)
            restored_file_count += 1

        # Stage database file, ignore legacy floor-plan tables if restoring an older backup, and remove WAL/SHM sidecars
        target_db_path.parent.mkdir(parents=True, exist_ok=True)
        staged_db = target_db_path.parent / f".restore_db_{uuid.uuid4().hex}.db"
        shutil.copy2(snap_db, staged_db)

        ignored_tables: list[str] = []
        warnings_list: list[str] = []
        con = sqlite3.connect(str(staged_db))
        try:
            present = {
                str(r[0])
                for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('floor_plans', 'camera_placements')"
                ).fetchall()
            }
            if present:
                con.execute("PRAGMA foreign_keys = OFF")
                if "camera_placements" in present:
                    con.execute("DROP TABLE IF EXISTS camera_placements")
                if "floor_plans" in present:
                    con.execute("DROP TABLE IF EXISTS floor_plans")
                con.execute("DELETE FROM media_objects WHERE media_type = 'floor_plan'")
                con.commit()
                ignored_tables = sorted(present)
        finally:
            con.close()

        if ignored_tables or skipped_legacy_files > 0:
            msg = (
                f"Ignored legacy floor-plan data from older backup "
                f"(tables={ignored_tables}, skipped_files={skipped_legacy_files})."
            )
            warnings_list.append(msg)
            logger.info(msg)

        _fsync_write(staged_db)

        db_backend.remove_wal_sidecars(target_db_path)

        old_storage_bak: Path | None = None
        if target_storage.exists():
            old_storage_bak = target_storage.parent / f".pre_restore_{uuid.uuid4().hex}"
            os.replace(target_storage, old_storage_bak)

        try:
            os.replace(staged_storage, target_storage)
            os.replace(staged_db, target_db_path)
            if old_storage_bak is not None:
                shutil.rmtree(old_storage_bak, ignore_errors=True)
        except Exception:
            staged_db.unlink(missing_ok=True)
            shutil.rmtree(staged_storage, ignore_errors=True)
            if old_storage_bak is not None and not target_storage.exists():
                os.replace(old_storage_bak, target_storage)
            raise

    # Record restoration audit entry inside restored DB cleanly
    _record_backup_audit(
        target_db_path,
        cfg,
        action="backup_restored",
        entity_id=str(manifest["backup_id"]),
        details={
            "files_restored": restored_file_count,
            "ignored_tables": ignored_tables,
            "skipped_legacy_files": skipped_legacy_files,
        },
    )

    return {
        "restored": True,
        "backup_id": manifest["backup_id"],
        "target_database_path": str(target_db_path),
        "target_storage_root": str(target_storage),
        "files_restored": restored_file_count,
        "ignored_tables": ignored_tables,
        "ignored_legacy_files": skipped_legacy_files,
        "warnings": warnings_list,
        "message": warnings_list[0] if warnings_list else None,
    }


def list_backups(backup_dir: Path | None = None, *, settings: Settings | None = None) -> list[dict[str, Any]]:
    cfg = settings or get_settings()
    dest = (backup_dir or cfg.backup_dir_path).resolve()
    if not dest.is_dir():
        return []

    items: list[dict[str, Any]] = []
    for entry in dest.iterdir():
        if not entry.is_dir() or not entry.name.startswith("backup_"):
            continue
        mf = entry / "manifest.json"
        if not mf.is_file():
            continue
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
            items.append({**data, "backup_path": str(entry)})
        except Exception:
            continue
    items.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return items


def prune_backups(
    backup_dir: Path | None = None,
    *,
    keep_count: int | None = None,
    settings: Settings | None = None,
    execute: bool = True,
) -> dict[str, Any]:
    cfg = settings or get_settings()
    keep = max(1, int(cfg.BACKUP_RETENTION_COUNT if keep_count is None else keep_count))
    items = list_backups(backup_dir, settings=cfg)
    removed: list[str] = []
    for old in items[keep:]:
        if execute:
            p = Path(old["backup_path"])
            shutil.rmtree(p, ignore_errors=True)
        removed.append(str(old["backup_id"]))
    return {"kept": min(len(items), keep), "pruned": removed, "dry_run": not execute}
