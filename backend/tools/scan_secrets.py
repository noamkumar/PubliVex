from __future__ import annotations

import argparse
from pathlib import Path
import re
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]

# NOTE: Scans ONLY git-tracked working-tree files (`git ls-files`); does not inspect git commit history.
SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("PRIVATE_KEY_PEM", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----")),
    ("AWS_ACCESS_KEY", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("RTSP_EMBEDDED_CREDS", re.compile(r"\brtsps?://[^/\s:@\"']+:[^/\s@\"']+@")),
    (
        "FERNET_KEY_LITERAL",
        re.compile(r"""(?:SECRETS_ENCRYPTION_KEY|BIOMETRIC_ENCRYPTION_KEY|fernet_key)\s*[:=]\s*["']?[A-Za-z0-9_-]{43}=["']?"""),
    ),
    (
        "JWT_SECRET_LITERAL",
        re.compile(r"""JWT_SECRET\s*[:=]\s*["']?(?!change-me\b|changeme\b|replace-me\b|your-secret-here\b)[A-Za-z0-9_+=/.-]{16,}["']?"""),
    ),
    (
        "CONFIG_PASSWORD_LITERAL",
        re.compile(r"""(?:SEED_ADMIN_PASSWORD|SEED_OPERATOR_PASSWORD|DB_PASSWORD|RTSP_PASSWORD)\s*=\s*(?!admin123\b|operator123\b|change-me\b|changeme\b)[^\s#]{8,}"""),
    ),
]

FORBIDDEN_TRACKED_PATH_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(?:^|/)backend/\.env$"),
    re.compile(r"(?:^|/)\.env$"),
    re.compile(r"(?:^|/)certs/.*\.(?:pem|key|crt|pfx)$", re.IGNORECASE),
    re.compile(r"(?:^|/).*\.(?:db|db-wal|db-shm|sqlite3)$", re.IGNORECASE),
    re.compile(r"(?:^|/)backend/logs/"),
]

# Paths in tests/tools intentionally using synthetic fixture strings to prove secret scrubbing
ALLOWED_SYNTHETIC_PATHS = (
    "backend/tests/",
    "backend/app/services/secrets_service.py",
    "backend/app/services/audit_service.py",
    "backend/tools/scan_secrets.py",
    "docs/",
)


def scan_repo(repo_root: Path = REPO_ROOT) -> tuple[int, list[str]]:
    """Scan tracked files in `repo_root` (`git ls-files`) for leaked keys, config secrets, and forbidden files."""
    res = subprocess.run(
        ["git", "ls-files"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    )
    tracked_files = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]

    findings: list[str] = []
    for rel in tracked_files:
        norm = rel.replace("\\", "/")
        for pat in FORBIDDEN_TRACKED_PATH_PATTERNS:
            if pat.search(norm):
                findings.append(f"FORBIDDEN_TRACKED_FILE: {norm}")

        if any(norm.startswith(prefix) for prefix in ALLOWED_SYNTHETIC_PATHS):
            continue

        full = repo_root / rel
        if not full.is_file() or full.stat().st_size > 2_000_000:
            continue
        try:
            text = full.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        for name, rx in SECRET_PATTERNS:
            for idx, line in enumerate(text.splitlines(), start=1):
                if rx.search(line):
                    findings.append(f"{name}: {norm}:{idx}")

    return len(tracked_files), findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan tracked working-tree files for secret patterns and forbidden paths.")
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="Target git working tree root")
    args = parser.parse_args(argv)
    target = Path(args.repo_root).resolve()
    count, findings = scan_repo(target)

    if findings:
        for item in findings:
            print(item, file=sys.stderr)
        print(f"scan_secrets FAILED: {len(findings)} finding(s).", file=sys.stderr)
        return 1

    print(f"scan_secrets OK: scanned {count} tracked files, 0 real secrets or forbidden files committed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
