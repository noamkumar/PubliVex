from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class ProbeResult:
    status: str  # online | offline | error | configured
    message: str
    latency_ms: int
    details: dict[str, Any] | None = None
    duration_seconds: float | None = None


def find_executable(name: str) -> str | None:
    """Locate ffmpeg/ffprobe binary from env, PATH, or Windows WinGet package dir."""
    env_key = f"{name.upper()}_BIN"
    explicit = os.environ.get(env_key)
    if explicit and Path(explicit).is_file():
        return explicit

    found = shutil.which(name)
    if found:
        return found

    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            winget_root = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
            if winget_root.exists():
                for candidate in winget_root.glob(f"Gyan.FFmpeg*/**/bin/{name}.exe"):
                    if candidate.is_file():
                        return str(candidate)
    return None


def parse_fps(raw_rate: str | None) -> float | None:
    if not raw_rate or raw_rate in {"0/0", "N/A"}:
        return None
    if "/" in raw_rate:
        num_str, den_str = raw_rate.split("/", 1)
        try:
            num = float(num_str)
            den = float(den_str)
            if den <= 0:
                return None
            return round(num / den, 2)
        except ValueError:
            return None
    try:
        return round(float(raw_rate), 2)
    except ValueError:
        return None


def sanitize_error_text(text: str, *secrets_to_strip: str | None) -> str:
    """Remove any embedded credentials or sensitive tokens from subprocess stderr."""
    cleaned = text or ""
    for secret in secrets_to_strip:
        if secret:
            cleaned = cleaned.replace(secret, "***")
    # Strip user:pass@ in URLs if present
    import re

    cleaned = re.sub(r"(rtsps?://)([^/@\s:]+):([^/@\s]+)@", r"\1***:***@", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(rtsps?://)([^/@\s]+)@", r"\1***@", cleaned, flags=re.IGNORECASE)
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if not lines:
        return ""
    summary = lines[-1]
    return summary[:180]
