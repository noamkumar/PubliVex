from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from cryptography import x509
from cryptography.fernet import Fernet
from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.orm import Session, joinedload

from app.auth.security import verify_password
from app.config import BACKEND_DIR, PLACEHOLDER_SECRETS, Settings
from app.database import backend as db_backend
from app.database.base import to_utc_iso, utc_now
from app.models.camera import VideoSource
from app.models.detection import SystemSetting
from app.models.user import User
from app.services.analysis.settings_store import MATCHING_CALIBRATION_KEY
from app.services.secrets_service import decrypt_secret_payload

_BROAD_WIN_PRINCIPALS = (
    "everyone:",
    "builtin\\users:",
    "nt authority\\authenticated users:",
    "authenticated users:",
)


def _check_result(
    check_id: str,
    title: str,
    status: str,
    message: str,
    remediation: str | None = None,
) -> dict[str, Any]:
    return {
        "id": check_id,
        "title": title,
        "status": status,  # PASS | WARN | FAIL
        "message": message,
        "remediation": remediation,
    }


def _check_windows_icacls(path: Path) -> tuple[bool, list[str]]:
    """Return (is_restricted, broad_principals_found)."""
    res = subprocess.run(
        ["icacls", str(path)],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    output = (res.stdout or "") + "\n" + (res.stderr or "")
    bad: list[str] = []
    for raw_line in output.splitlines():
        line = raw_line.strip().lower()
        if not line or line.startswith("successfully processed"):
            continue
        for pat in _BROAD_WIN_PRINCIPALS:
            if pat in line and "(n)" not in line and "(deny)" not in line:
                bad.append(pat.rstrip(":"))
        # Also match "<domain>\\users:(...)" cleanly without matching system usernames
        if re.search(r"(?:^|\s)[a-z0-9_.-]+\\users:(?!.*\(n\))", line):
            if "users" not in bad:
                bad.append("Users")
    return (len(bad) == 0), bad


def _check_w32tm_sync() -> tuple[str, str, str | None]:
    if sys.platform != "win32":
        return (
            "WARN",
            "Windows Time service check skipped on non-Windows host; ensure NTP sync is active.",
            "Configure host NTP daemon.",
        )
    try:
        res = subprocess.run(
            ["w32tm", "/query", "/status"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except Exception as exc:
        return (
            "WARN",
            f"Unable to query Windows Time service ({exc.__class__.__name__}).",
            "Verify W32Time service status with: w32tm /query /status",
        )
    out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    low = out.lower()
    if res.returncode != 0:
        return (
            "WARN",
            "Windows Time service (w32tm) is not running or inaccessible.",
            "Enable and synchronize Windows Time service: net start w32time && w32tm /resync",
        )
    is_sync = ("leap indicator: 0" in low) and ("local cmos clock" not in low) and ("source: unspecified" not in low)
    src_line = next((ln.strip() for ln in out.splitlines() if ln.strip().lower().startswith("source:")), "Source: unknown")
    if is_sync:
        return ("PASS", f"Host clock synchronized ({src_line}).", None)
    return (
        "WARN",
        f"Host clock is not synchronized to an external NTP server ({src_line}).",
        "Synchronize Windows Time so cross-camera timestamps remain accurate: w32tm /resync",
    )


def run_security_check_sync(
    db: Session,
    *,
    settings: Settings,
    check_host_acls: bool = True,
) -> dict[str, Any]:
    """Run configuration, key, TLS, file ACL, time sync, RTSP, and operational checks."""
    checks: list[dict[str, Any]] = []
    bind = db.get_bind()
    ins = sa_inspect(bind) if bind is not None else None

    # 1. Default passwords
    default_pw_hits: list[str] = []
    must_change_count = 0
    if ins is not None and ins.has_table("users"):
        users = list(db.scalars(select(User).where(User.is_active.is_(True))).all())
        default_candidates = {
            settings.SEED_ADMIN_PASSWORD,
            settings.SEED_OPERATOR_PASSWORD,
            "admin123",
            "operator123",
        }
        for u in users:
            if getattr(u, "must_change_password", False):
                must_change_count += 1
            for cand in default_candidates:
                if cand and verify_password(cand, u.password_hash):
                    default_pw_hits.append(u.username)
                    break
        if not users:
            checks.append(
                _check_result(
                    "default_passwords",
                    "Default & Seed Passwords",
                    "WARN",
                    "No active users exist yet; change seeded passwords immediately on first login.",
                    "Change default passwords on initial login or via: python -m app.cli reset-password --username admin",
                )
            )
        elif default_pw_hits:
            checks.append(
                _check_result(
                    "default_passwords",
                    "Default & Seed Passwords",
                    "FAIL",
                    f"{len(default_pw_hits)} active account(s) still use seed/default passwords ({', '.join(default_pw_hits)}).",
                    "Rotate passwords immediately via Settings -> Users, forced login change, or python -m app.cli reset-password.",
                )
            )
        elif must_change_count > 0:
            checks.append(
                _check_result(
                    "default_passwords",
                    "Default & Seed Passwords",
                    "WARN",
                    f"{must_change_count} account(s) are pending mandatory password change.",
                    None,
                )
            )
        else:
            checks.append(
                _check_result(
                    "default_passwords",
                    "Default & Seed Passwords",
                    "PASS",
                    "All active user accounts use non-default passwords.",
                )
            )
    else:
        checks.append(
            _check_result(
                "default_passwords",
                "Default & Seed Passwords",
                "FAIL",
                "Users table not present in database.",
                "Run: python -m app.cli db-upgrade",
            )
        )

    # 2. Secrets & encryption keys
    jwt_sec = (settings.JWT_SECRET or "").strip()
    enc_key = (settings.SECRETS_ENCRYPTION_KEY or "").strip()
    bio_key = (settings.BIOMETRIC_ENCRYPTION_KEY or "").strip()
    key_issues: list[str] = []
    if jwt_sec.lower() in PLACEHOLDER_SECRETS or len(jwt_sec) < 16:
        key_issues.append("JWT_SECRET is weak or placeholder")
    for label, k in (
        ("SECRETS_ENCRYPTION_KEY", enc_key),
        ("BIOMETRIC_ENCRYPTION_KEY", bio_key),
    ):
        if k.lower() in PLACEHOLDER_SECRETS or not k:
            key_issues.append(f"{label} missing/placeholder")
        else:
            try:
                Fernet(k.encode("utf-8"))
            except Exception:
                key_issues.append(f"{label} is not a valid Fernet key")
    if enc_key and bio_key and enc_key == bio_key:
        key_issues.append("SECRETS_ENCRYPTION_KEY == BIOMETRIC_ENCRYPTION_KEY")
    if jwt_sec and jwt_sec in {enc_key, bio_key}:
        key_issues.append("JWT_SECRET matches an encryption key")
    if key_issues:
        checks.append(
            _check_result(
                "secrets_and_keys",
                "Cryptographic Keys & Secrets",
                "FAIL",
                "; ".join(key_issues),
                "Generate three distinct strong keys via deploy/setup.ps1 or Fernet.generate_key().",
            )
        )
    else:
        checks.append(
            _check_result(
                "secrets_and_keys",
                "Cryptographic Keys & Secrets",
                "PASS",
                "JWT_SECRET, SECRETS_ENCRYPTION_KEY, and BIOMETRIC_ENCRYPTION_KEY are valid and distinct.",
            )
        )

    # 3. Network binding & TLS configuration
    cert_path = settings.tls_cert_path
    key_path = settings.tls_key_path
    has_cert = cert_path is not None
    has_key = key_path is not None
    if has_cert != has_key:
        checks.append(
            _check_result(
                "network_and_tls",
                "Network Bind & TLS",
                "FAIL",
                "TLS_CERT_FILE and TLS_KEY_FILE must both be configured together.",
                "Run deploy/make-certs.ps1 and configure both TLS paths.",
            )
        )
    elif not settings.is_loopback_host and not (has_cert and has_key):
        checks.append(
            _check_result(
                "network_and_tls",
                "Network Bind & TLS",
                "FAIL",
                f"HOST={settings.HOST!r} is non-loopback without TLS enabled.",
                "Bind to 127.0.0.1 for local-only use or configure TLS_CERT_FILE and TLS_KEY_FILE.",
            )
        )
    elif settings.is_operational and settings.ALLOW_INSECURE_LAN:
        checks.append(
            _check_result(
                "network_and_tls",
                "Network Bind & TLS",
                "FAIL",
                "ALLOW_INSECURE_LAN=true is forbidden when DEPLOYMENT_MODE=operational.",
                "Set ALLOW_INSECURE_LAN=false in backend/.env.",
            )
        )
    elif settings.ALLOW_INSECURE_LAN:
        checks.append(
            _check_result(
                "network_and_tls",
                "Network Bind & TLS",
                "WARN",
                "ALLOW_INSECURE_LAN=true is enabled in demo mode; disable before operational use.",
                "Set ALLOW_INSECURE_LAN=false and configure TLS certificates.",
            )
        )
    elif not (has_cert and has_key):
        checks.append(
            _check_result(
                "network_and_tls",
                "Network Bind & TLS",
                "WARN",
                f"Bound to loopback ({settings.HOST}) without TLS.",
                "Run deploy/make-certs.ps1 for HTTPS/WSS even on local browser sessions (required for phone WebRTC LAN access).",
            )
        )
    else:
        checks.append(
            _check_result(
                "network_and_tls",
                "Network Bind & TLS",
                "PASS",
                f"TLS configured for host {settings.HOST}.",
            )
        )

    # 4. TLS certificate validity & expiry
    if cert_path is not None:
        if not cert_path.is_file() or (key_path is not None and not key_path.is_file()):
            checks.append(
                _check_result(
                    "tls_certificate",
                    "TLS Certificate Validity",
                    "FAIL",
                    f"Configured TLS certificate/key file missing on disk ({cert_path}).",
                    "Regenerate certificate with deploy/make-certs.ps1.",
                )
            )
        else:
            try:
                cert_obj = x509.load_pem_x509_certificate(cert_path.read_bytes())
                now = utc_now()
                not_before = getattr(cert_obj, "not_valid_before_utc", None) or cert_obj.not_valid_before.replace(tzinfo=timezone.utc)
                not_after = getattr(cert_obj, "not_valid_after_utc", None) or cert_obj.not_valid_after.replace(tzinfo=timezone.utc)
                if now < not_before:
                    checks.append(
                        _check_result(
                            "tls_certificate",
                            "TLS Certificate Validity",
                            "FAIL",
                            f"TLS certificate is not yet valid (valid from {to_utc_iso(not_before)}).",
                        )
                    )
                elif now >= not_after:
                    checks.append(
                        _check_result(
                            "tls_certificate",
                            "TLS Certificate Validity",
                            "FAIL",
                            f"TLS certificate expired on {to_utc_iso(not_after)}.",
                            "Renew TLS certificate immediately.",
                        )
                    )
                elif (not_after - now) <= timedelta(days=30):
                    rem_days = max(0, int((not_after - now).total_seconds() // 86400))
                    checks.append(
                        _check_result(
                            "tls_certificate",
                            "TLS Certificate Validity",
                            "WARN",
                            f"TLS certificate expires in {rem_days} day(s) ({to_utc_iso(not_after)}).",
                            "Schedule certificate renewal before expiration.",
                        )
                    )
                else:
                    checks.append(
                        _check_result(
                            "tls_certificate",
                            "TLS Certificate Validity",
                            "PASS",
                            f"TLS certificate valid until {to_utc_iso(not_after)}.",
                        )
                    )
            except Exception as exc:
                checks.append(
                    _check_result(
                        "tls_certificate",
                        "TLS Certificate Validity",
                        "FAIL",
                        f"Failed to parse TLS_CERT_FILE: {exc}",
                    )
                )
    else:
        checks.append(
            _check_result(
                "tls_certificate",
                "TLS Certificate Validity",
                "PASS",
                "No TLS certificate file configured (loopback local mode).",
            )
        )

    # 5. Debug flags & CORS
    debug_issues: list[str] = []
    if settings.DEBUG_DOCS:
        debug_issues.append("DEBUG_DOCS=true exposes OpenAPI/Swagger endpoints")
    if settings.DEBUG:
        debug_issues.append("DEBUG=true is enabled")
    if any("*" in origin for origin in settings.cors_origins_list):
        debug_issues.append("CORS_ORIGINS contains wildcard '*'")
    if debug_issues:
        checks.append(
            _check_result(
                "debug_and_cors",
                "Debug Endpoints & CORS",
                "FAIL",
                "; ".join(debug_issues),
                "Set DEBUG=false, DEBUG_DOCS=false, and explicit CORS_ORIGINS URLs.",
            )
        )
    else:
        checks.append(
            _check_result(
                "debug_and_cors",
                "Debug Endpoints & CORS",
                "PASS",
                "Swagger/OpenAPI docs disabled and CORS origins explicitly scoped.",
            )
        )

    # 6. File & directory ACL permissions
    if check_host_acls:
        candidate_paths: list[Path] = []
        db_path = (
            db_backend.resolve_sqlite_path(settings.DATABASE_URL)
            if db_backend.is_file_sqlite(settings.DATABASE_URL)
            else None
        )
        if db_path is not None and db_path.exists():
            candidate_paths.append(db_path)
        env_path = BACKEND_DIR / ".env"
        if env_path.exists():
            candidate_paths.append(env_path)
        if settings.storage_root_path.exists():
            candidate_paths.append(settings.storage_root_path)
        if settings.log_dir_path.exists():
            candidate_paths.append(settings.log_dir_path)
        if cert_path and cert_path.exists():
            candidate_paths.append(cert_path)
        if key_path and key_path.exists():
            candidate_paths.append(key_path)

        acl_failures: list[str] = []
        for p in candidate_paths:
            if sys.platform == "win32":
                ok_acl, bad_principals = _check_windows_icacls(p)
                if not ok_acl:
                    acl_failures.append(f"{p.name} ({', '.join(bad_principals)})")
            else:
                mode = p.stat().st_mode & 0o077
                if mode != 0:
                    acl_failures.append(f"{p.name} (mode {oct(p.stat().st_mode & 0o777)})")

        if acl_failures:
            checks.append(
                _check_result(
                    "file_permissions",
                    "Sensitive File & Directory Permissions",
                    "FAIL",
                    f"Overly broad access detected on: {', '.join(acl_failures)}.",
                    "Run deploy/harden-permissions.ps1 -Apply to restrict ACLs to the service account and Administrators.",
                )
            )
        else:
            checks.append(
                _check_result(
                    "file_permissions",
                    "Sensitive File & Directory Permissions",
                    "PASS",
                    f"Verified restricted permissions on {len(candidate_paths)} sensitive path(s).",
                )
            )

    # 7. Time synchronization
    ts_status, ts_msg, ts_rem = _check_w32tm_sync()
    checks.append(_check_result("time_sync", "Host Time Synchronization", ts_status, ts_msg, ts_rem))

    # 8. Unencrypted rtsp:// camera sources
    rtsp_unencrypted_count = 0
    if ins is not None and ins.has_table("video_sources"):
        vs_rows = list(
            db.scalars(
                select(VideoSource)
                .options(joinedload(VideoSource.protected_config))
                .where(VideoSource.enabled.is_(True), VideoSource.protocol == "RTSP")
            ).all()
        )
        for vs in vs_rows:
            if vs.protected_config is not None:
                try:
                    sec = decrypt_secret_payload(vs.protected_config.ciphertext, settings)
                    url_val = str(sec.get("url") or "").strip().lower()
                    if url_val.startswith("rtsp://"):
                        rtsp_unencrypted_count += 1
                except Exception:
                    rtsp_unencrypted_count += 1
            else:
                rtsp_unencrypted_count += 1
    if rtsp_unencrypted_count > 0:
        checks.append(
            _check_result(
                "rtsp_encryption",
                "RTSP Transport Encryption",
                "WARN",
                f"{rtsp_unencrypted_count} enabled RTSP source(s) use plaintext rtsp:// protocol.",
                "Isolate cameras on a private VLAN or tunnel RTSP streams over TLS/VPN.",
            )
        )
    else:
        checks.append(
            _check_result(
                "rtsp_encryption",
                "RTSP Transport Encryption",
                "PASS",
                "No unencrypted enabled rtsp:// camera sources configured.",
            )
        )

    # 9. Operational mode calibration benchmark
    cal_present = False
    if ins is not None and ins.has_table("system_settings"):
        cal_row = db.get(SystemSetting, MATCHING_CALIBRATION_KEY)
        cal_val = dict(cal_row.value_json) if (cal_row is not None and isinstance(cal_row.value_json, dict)) else None
        cal_present = bool(
            cal_val and int(cal_val.get("genuine_comparisons") or len(cal_val.get("genuine_scores") or [])) > 0
        )
    if settings.is_operational and not cal_present:
        checks.append(
            _check_result(
                "calibration_benchmark",
                "Matching Calibration Benchmark",
                "FAIL",
                "Operational mode requires recorded matching calibration benchmark in system_settings.",
                "Run: python -m app.cli face-eval --eval-dir <eval_dir> --record-calibration",
            )
        )
    elif not cal_present:
        checks.append(
            _check_result(
                "calibration_benchmark",
                "Matching Calibration Benchmark",
                "WARN",
                "No calibration benchmark recorded yet (required before switching to operational mode).",
                "Run: python -m app.cli face-eval --eval-dir <eval_dir> --record-calibration",
            )
        )
    else:
        checks.append(
            _check_result(
                "calibration_benchmark",
                "Matching Calibration Benchmark",
                "PASS",
                "Matching calibration benchmark recorded.",
            )
        )

    # 10. Database schema revision
    if bind is not None:
        rev_ok, db_rev, code_head = db_backend.check_database_revision_up_to_date(bind)
        if not rev_ok:
            checks.append(
                _check_result(
                    "database_revision",
                    "Database Schema Revision",
                    "FAIL",
                    f"Database revision ({db_rev}) is behind code head ({code_head}).",
                    "Run: python -m app.cli db-upgrade",
                )
            )
        else:
            checks.append(
                _check_result(
                    "database_revision",
                    "Database Schema Revision",
                    "PASS",
                    f"Database schema matches Alembic head ({db_rev or code_head}).",
                )
            )

    fail_count = sum(1 for c in checks if c["status"] == "FAIL")
    warn_count = sum(1 for c in checks if c["status"] == "WARN")
    pass_count = sum(1 for c in checks if c["status"] == "PASS")
    overall = "FAIL" if fail_count > 0 else ("WARN" if warn_count > 0 else "PASS")

    return {
        "checked_at_utc": to_utc_iso(utc_now()),
        "deployment_mode": settings.deployment_mode_normalized,
        "overall_status": overall,
        "summary": {
            "pass": pass_count,
            "warn": warn_count,
            "fail": fail_count,
        },
        "checks": checks,
    }
