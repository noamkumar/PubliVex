# Security Scan Results

Generated: `2026-12-03T08:44:55Z` via `python tools/security_scans.py`

## Summary

| Check | Scope | Result | Notes |
| --- | --- | --- | --- |
| `pip-audit -r requirements.txt --no-deps --disable-pip` | Production runtime dependencies (72 pinned packages) | **0 vulnerabilities** | Exit code `0` |
| `pip-audit` | Full local `.venv` runtime + dev tools (105 packages) | **0 vulnerabilities** | Exit code `0` |
| `bandit -r app` | Backend application code (31321 LOC) | **High=0, Medium=5, Low=58** | See disposition table below |
| `npm audit` | Frontend JS dependencies (`frontend/package-lock.json`) | **Critical=0, High=0, Moderate=0, Low=0 (total=0)** | Exit code `0` |

## Bandit High & Medium Findings

| File:Line | Test ID | Severity | Confidence | Disposition / Verification |
| --- | --- | --- | --- | --- |
| `app/database/alembic/versions/0007_phase8_storage_retention.py:65` | `B608` | `MEDIUM` | `LOW` | False positive: constant schema/placeholder identifiers only; zero user input concatenation. |
| `app/database/alembic/versions/0007_phase8_storage_retention.py:77` | `B608` | `MEDIUM` | `LOW` | False positive: constant schema/placeholder identifiers only; zero user input concatenation. |
| `app/database/sqlite_support.py:295` | `B608` | `MEDIUM` | `MEDIUM` | False positive: constant schema/placeholder identifiers only; zero user input concatenation. |
| `app/database/sqlite_support.py:304` | `B608` | `MEDIUM` | `MEDIUM` | False positive: constant schema/placeholder identifiers only; zero user input concatenation. |
| `app/services/integrity_service.py:204` | `B608` | `MEDIUM` | `LOW` | False positive: constant schema/placeholder identifiers only; zero user input concatenation. |
