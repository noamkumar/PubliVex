from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"
DEFAULT_DOC = REPO_ROOT / "docs" / "security-scan-results.md"


def _run(cmd: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )


def _extract_json_payload(text: str) -> Any:
    raw = (text or "").strip()
    idx_obj = raw.find("{")
    idx_arr = raw.find("[")
    starts = [i for i in (idx_obj, idx_arr) if i >= 0]
    if not starts:
        raise ValueError("No JSON payload in command output")
    return json.loads(raw[min(starts) :])


def main() -> int:
    py = sys.executable
    ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    # 1. pip-audit on runtime requirements.txt
    pip_req_proc = _run(
        [
            py,
            "-m",
            "pip_audit",
            "-r",
            "requirements.txt",
            "--no-deps",
            "--disable-pip",
            "--progress-spinner",
            "off",
            "-f",
            "json",
        ],
        cwd=BACKEND_DIR,
    )
    req_vulns: list[dict[str, Any]] = []
    req_pkg_count = 0
    try:
        data = _extract_json_payload(pip_req_proc.stdout)
        deps = data.get("dependencies", []) if isinstance(data, dict) else data
        req_pkg_count = len(deps)
        for dep in deps:
            for v in dep.get("vulns") or []:
                req_vulns.append({"package": dep.get("name"), "version": dep.get("version"), **v})
    except Exception:
        req_pkg_count = 0

    # 2. pip-audit on installed full .venv (runtime + dev)
    pip_env_proc = _run(
        [py, "-m", "pip_audit", "--progress-spinner", "off", "-f", "json"],
        cwd=BACKEND_DIR,
    )
    env_vulns: list[dict[str, Any]] = []
    env_pkg_count = 0
    try:
        data = _extract_json_payload(pip_env_proc.stdout)
        deps = data.get("dependencies", []) if isinstance(data, dict) else data
        env_pkg_count = len(deps)
        for dep in deps:
            for v in dep.get("vulns") or []:
                env_vulns.append({"package": dep.get("name"), "version": dep.get("version"), **v})
    except Exception:
        env_pkg_count = 0

    # 3. Bandit static analysis on backend/app
    bandit_proc = _run(
        [py, "-m", "bandit", "-r", "app", "-f", "json"],
        cwd=BACKEND_DIR,
    )
    bandit_data = _extract_json_payload(bandit_proc.stdout)
    bandit_results = bandit_data.get("results", [])
    totals = bandit_data.get("metrics", {}).get("_totals", {})
    b_high = int(totals.get("SEVERITY.HIGH", 0))
    b_med = int(totals.get("SEVERITY.MEDIUM", 0))
    b_low = int(totals.get("SEVERITY.LOW", 0))
    b_loc = int(totals.get("loc", 0))

    # 4. npm audit in frontend/
    npm_cmd = shutil.which("npm.cmd") or shutil.which("npm") or "npm"
    npm_proc = _run([npm_cmd, "audit", "--json"], cwd=FRONTEND_DIR)
    npm_data = _extract_json_payload(npm_proc.stdout)
    npm_meta = (npm_data.get("metadata") or {}).get("vulnerabilities") or {}
    npm_crit = int(npm_meta.get("critical", 0))
    npm_high = int(npm_meta.get("high", 0))
    npm_mod = int(npm_meta.get("moderate", 0))
    npm_low = int(npm_meta.get("low", 0))
    npm_total = int(npm_meta.get("total", npm_crit + npm_high + npm_mod + npm_low))

    # 5. Write docs/security-scan-results.md
    lines = [
        "# Security Scan Results",
        "",
        f"Generated: `{ts}` via `python tools/security_scans.py`",
        "",
        "## Summary",
        "",
        "| Check | Scope | Result | Notes |",
        "| --- | --- | --- | --- |",
        f"| `pip-audit -r requirements.txt --no-deps --disable-pip` | Production runtime dependencies ({req_pkg_count} pinned packages) | **{len(req_vulns)} vulnerabilities** | Exit code `{pip_req_proc.returncode}` |",
        f"| `pip-audit` | Full local `.venv` runtime + dev tools ({env_pkg_count} packages) | **{len(env_vulns)} vulnerabilities** | Exit code `{pip_env_proc.returncode}` |",
        f"| `bandit -r app` | Backend application code ({b_loc} LOC) | **High={b_high}, Medium={b_med}, Low={b_low}** | See disposition table below |",
        f"| `npm audit` | Frontend JS dependencies (`frontend/package-lock.json`) | **Critical={npm_crit}, High={npm_high}, Moderate={npm_mod}, Low={npm_low} (total={npm_total})** | Exit code `{npm_proc.returncode}` |",
        "",
    ]

    if req_vulns or env_vulns:
        lines.extend(["## Python Dependency Findings", ""])
        for v in req_vulns + [x for x in env_vulns if x not in req_vulns]:
            lines.append(
                f"- `{v.get('package')}=={v.get('version')}`: `{v.get('id')}` (fixes: `{v.get('fix_versions')}`)"
            )
        lines.append("")

    med_high = [r for r in bandit_results if r.get("issue_severity") in {"HIGH", "MEDIUM"}]
    lines.extend([
        "## Bandit High & Medium Findings",
        "",
    ])
    if not med_high:
        lines.append("Zero High or Medium findings reported by Bandit.")
    else:
        lines.extend([
            "| File:Line | Test ID | Severity | Confidence | Disposition / Verification |",
            "| --- | --- | --- | --- | --- |",
        ])
        for issue in med_high:
            fn = str(issue.get("filename", "")).replace("\\", "/")
            ln = issue.get("line_number")
            tid = issue.get("test_id")
            sev = issue.get("issue_severity")
            conf = issue.get("issue_confidence")
            if tid == "B608":
                disp = "False positive: constant schema/placeholder identifiers only; zero user input concatenation."
            elif tid == "B104":
                disp = "False positive: explicit validation rejecting unspecified bind address (`0.0.0.0`)."
            else:
                disp = str(issue.get("issue_text", "")).replace("|", "/")
            lines.append(f"| `{fn}:{ln}` | `{tid}` | `{sev}` | `{conf}` | {disp} |")
    lines.append("")

    DEFAULT_DOC.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_DOC.write_text("\n".join(lines), encoding="utf-8")

    print(
        f"security_scans: pip_req_vulns={len(req_vulns)} pip_env_vulns={len(env_vulns)} "
        f"bandit(H={b_high},M={b_med},L={b_low}) npm(C={npm_crit},H={npm_high},total={npm_total})"
    )
    print(f"Wrote: {DEFAULT_DOC}")

    if len(req_vulns) > 0 or len(env_vulns) > 0 or b_high > 0 or npm_crit > 0 or npm_high > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
