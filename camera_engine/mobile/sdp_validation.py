from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


class SdpValidationError(Exception):
    """Raised when a WebRTC SDP offer fails security or video-only validation."""

    def __init__(self, code: str, message: str, *, http_status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


@dataclass(frozen=True, slots=True)
class ValidatedSdpInfo:
    role: Literal["publisher", "viewer"]
    direction: str
    ice_candidate_counts: dict[str, int]
    byte_length: int


def count_ice_candidates(sdp: str) -> dict[str, int]:
    """Count ICE candidates by type without retaining SDP content or addresses."""
    counts: dict[str, int] = {}
    for raw_line in sdp.splitlines():
        line = raw_line.strip()
        if not line.startswith("a=candidate:"):
            continue
        parts = line.split()
        cand_type = "unknown"
        for idx, token in enumerate(parts[:-1]):
            if token == "typ":
                cand_type = parts[idx + 1]
                break
        counts[cand_type] = counts.get(cand_type, 0) + 1
    return counts


def count_ice_candidate_families(sdp: str) -> dict[str, int]:
    """Count ICE candidates by IP family (ipv4/ipv6) and type without retaining IP addresses."""
    counts: dict[str, int] = {"ipv4": 0, "ipv6": 0}
    for raw_line in sdp.splitlines():
        line = raw_line.strip()
        if not line.startswith("a=candidate:"):
            continue
        parts = line.split()
        if len(parts) >= 5:
            addr = parts[4]
            if ":" in addr:
                counts["ipv6"] += 1
            elif "." in addr:
                counts["ipv4"] += 1
    return counts


def validate_sdp_offer(
    sdp: str,
    sdp_type: str,
    *,
    role: Literal["publisher", "viewer"],
    max_sdp_bytes: int = 65536,
) -> ValidatedSdpInfo:
    """Validate an incoming WebRTC offer.

    Enforces video-only (no audio m-sections, no data channels), bounded size,
    required SDP header fields, and role-appropriate media direction without
    ever copying SDP bodies into exception messages.
    """
    if not isinstance(sdp, str) or not sdp.strip() or sdp_type != "offer":
        raise SdpValidationError("INVALID_SDP", "Invalid WebRTC SDP offer payload.")

    byte_length = len(sdp.encode("utf-8"))
    if byte_length > max_sdp_bytes:
        raise SdpValidationError(
            "INVALID_SDP",
            f"SDP offer exceeds maximum allowed size ({max_sdp_bytes} bytes).",
        )

    lines = [line.strip() for line in sdp.replace("\r\n", "\n").split("\n") if line.strip()]
    has_version = any(line.startswith("v=0") for line in lines)
    has_origin = any(line.startswith("o=") for line in lines)
    if not has_version or not has_origin:
        raise SdpValidationError("INVALID_SDP", "Malformed SDP offer header.")

    media_sections: list[tuple[str, list[str]]] = []
    session_lines: list[str] = []
    current_kind: str | None = None
    current_lines: list[str] = []

    for line in lines:
        if line.startswith("m="):
            if current_kind is not None:
                media_sections.append((current_kind, current_lines))
            media_decl = line[2:].strip().split()
            current_kind = media_decl[0].lower() if media_decl else ""
            current_lines = [line]
        elif current_kind is None:
            session_lines.append(line)
        else:
            current_lines.append(line)

    if current_kind is not None:
        media_sections.append((current_kind, current_lines))

    for kind, _ in media_sections:
        if kind == "audio":
            raise SdpValidationError(
                "AUDIO_NOT_ALLOWED",
                "Audio media is not permitted; mobile camera streams must be video-only.",
            )
        if kind != "video":
            raise SdpValidationError(
                "INVALID_SDP",
                "Only a single video media section is supported; data channels and extra media are rejected.",
            )

    if len(media_sections) != 1:
        raise SdpValidationError(
            "INVALID_SDP",
            "SDP offer must contain exactly one video media section.",
        )

    _, video_lines = media_sections[0]
    combined = session_lines + video_lines
    has_ufrag = any(line.startswith("a=ice-ufrag:") for line in combined)
    has_pwd = any(line.startswith("a=ice-pwd:") for line in combined)
    if not has_ufrag or not has_pwd:
        raise SdpValidationError("INVALID_SDP", "SDP offer is missing ICE credentials.")

    direction = "sendrecv"
    for attr in ("a=sendonly", "a=sendrecv", "a=recvonly", "a=inactive"):
        if attr in video_lines:
            direction = attr[2:]
            break

    if role == "publisher" and direction not in {"sendonly", "sendrecv"}:
        raise SdpValidationError(
            "INVALID_SDP",
            "Publisher SDP offer must declare sendonly or sendrecv video direction.",
        )

    if role == "viewer" and direction != "recvonly":
        raise SdpValidationError(
            "INVALID_SDP",
            "Viewer SDP offer must declare recvonly video direction.",
        )

    return ValidatedSdpInfo(
        role=role,
        direction=direction,
        ice_candidate_counts=count_ice_candidates(sdp),
        byte_length=byte_length,
    )
