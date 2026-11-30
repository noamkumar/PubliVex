from __future__ import annotations

import json
import subprocess
import time
from urllib.parse import quote, urlsplit, urlunsplit

from camera_engine.common import ProbeResult, find_executable, parse_fps, sanitize_error_text


def _build_probe_url(url: str, username: str | None = None, password: str | None = None) -> str:
    if not username and not password:
        return url
    parts = urlsplit(url)
    host_part = parts.hostname or ""
    if ":" in host_part and not host_part.startswith("["):
        host_part = f"[{host_part}]"
    port_part = f":{parts.port}" if parts.port else ""
    user_enc = quote(username or "", safe="")
    pass_enc = quote(password or "", safe="")
    auth = f"{user_enc}:{pass_enc}@" if password else f"{user_enc}@"
    netloc = f"{auth}{host_part}{port_part}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def classify_ffprobe_failure(
    stderr_text: str,
    url: str,
    username: str | None = None,
    password: str | None = None,
) -> tuple[str, str]:
    lower = (stderr_text or "").lower()
    if any(
        token in lower
        for token in (
            "401",
            "403",
            "unauthorized",
            "forbidden",
            "authentication failed",
            "auth failed",
        )
    ):
        return "error", "Authentication failed"

    if any(
        token in lower
        for token in (
            "timed out",
            "timeout",
            "connection refused",
            "actively refused",
            "no route to host",
            "network is unreachable",
            "failed to resolve",
            "could not resolve",
            "i/o error",
            "error number -138",
            "-10061",
            "-10060",
            "connection reset",
        )
    ):
        if "timed out" in lower or "timeout" in lower or "-138" in lower or "-10060" in lower:
            return "offline", "Connection timed out"
        return "offline", "Host unreachable or connection refused"

    sanitized = sanitize_error_text(stderr_text, username, password, _build_probe_url(url, username, password))
    return "error", sanitized or "Unable to decode RTSP video stream"


def probe_rtsp_stream(
    url: str,
    username: str | None = None,
    password: str | None = None,
    timeout_seconds: int = 10,
) -> ProbeResult:
    """Probe an RTSP/RTSPS stream using ffprobe subprocess (TCP transport + hard timeout)."""
    start = time.monotonic()
    ffprobe_bin = find_executable("ffprobe")
    if not ffprobe_bin:
        return ProbeResult(
            status="error",
            message="ffprobe not found - install FFmpeg",
            latency_ms=int((time.monotonic() - start) * 1000),
            details=None,
        )

    probe_url = _build_probe_url(url, username, password)
    timeout_us = max(1, int(timeout_seconds)) * 1_000_000
    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-rtsp_transport",
        "tcp",
        "-timeout",
        str(timeout_us),
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=codec_name,width,height,r_frame_rate,avg_frame_rate",
        "-of",
        "json",
        probe_url,
    ]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=int(timeout_seconds) + 3,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return ProbeResult(
            status="offline",
            message=f"Connection timed out after {timeout_seconds}s",
            latency_ms=int((time.monotonic() - start) * 1000),
            details=None,
        )
    except OSError as exc:
        return ProbeResult(
            status="error",
            message=sanitize_error_text(str(exc), username, password) or "Failed to launch ffprobe",
            latency_ms=int((time.monotonic() - start) * 1000),
            details=None,
        )

    elapsed_ms = int((time.monotonic() - start) * 1000)

    if proc.returncode != 0:
        status, message = classify_ffprobe_failure(proc.stderr, url, username, password)
        return ProbeResult(status=status, message=message, latency_ms=elapsed_ms, details=None)

    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return ProbeResult(
            status="error",
            message="Invalid probe output from stream",
            latency_ms=elapsed_ms,
            details=None,
        )

    streams = payload.get("streams") or []
    if not streams:
        return ProbeResult(
            status="error",
            message="No video stream found in RTSP source",
            latency_ms=elapsed_ms,
            details=None,
        )

    stream = streams[0]
    codec = stream.get("codec_name")
    width = stream.get("width")
    height = stream.get("height")
    fps = parse_fps(stream.get("avg_frame_rate")) or parse_fps(stream.get("r_frame_rate"))

    if not codec or not width or not height:
        return ProbeResult(
            status="error",
            message="Unsupported or incomplete video stream metadata",
            latency_ms=elapsed_ms,
            details=None,
        )

    return ProbeResult(
        status="online",
        message="RTSP stream reachable",
        latency_ms=elapsed_ms,
        details={
            "codec": str(codec),
            "width": int(width),
            "height": int(height),
            "fps": fps,
        },
    )


def build_authenticated_rtsp_url(
    url: str, username: str | None = None, password: str | None = None
) -> str:
    return _build_probe_url(url, username, password)


def resolve_onvif_stream_uri(
    host: str,
    port: int,
    username: str | None = None,
    password: str | None = None,
    timeout_seconds: int = 10,
) -> tuple[str | None, ProbeResult | None]:
    """Resolve RTSP stream URI from an ONVIF endpoint; returns (uri, None) or (None, error ProbeResult)."""
    start = time.monotonic()
    try:
        from onvif import ONVIFCamera
        from zeep.transports import Transport
    except Exception as exc:
        return None, ProbeResult(
            status="error",
            message=sanitize_error_text(str(exc), username, password) or "ONVIF client unavailable",
            latency_ms=int((time.monotonic() - start) * 1000),
            details=None,
        )

    try:
        transport = Transport(timeout=timeout_seconds, operation_timeout=timeout_seconds)
        cam = ONVIFCamera(
            host,
            int(port),
            username or "",
            password or "",
            transport=transport,
            no_cache=True,
        )
        media = cam.create_media_service()
        profiles = media.GetProfiles()
        if not profiles:
            return None, ProbeResult(
                status="error",
                message="ONVIF device returned no media profiles",
                latency_ms=int((time.monotonic() - start) * 1000),
                details=None,
            )
        stream_uri_resp = media.GetStreamUri(
            {
                "StreamSetup": {"Stream": "RTP-Unicast", "Transport": {"Protocol": "RTSP"}},
                "ProfileToken": profiles[0].token,
            }
        )
        rtsp_uri = getattr(stream_uri_resp, "Uri", None)
        if not rtsp_uri:
            return None, ProbeResult(
                status="error",
                message="ONVIF device did not provide an RTSP stream URI",
                latency_ms=int((time.monotonic() - start) * 1000),
                details=None,
            )
    except Exception as exc:
        raw = str(exc)
        lower = raw.lower()
        elapsed_ms = int((time.monotonic() - start) * 1000)
        if any(tok in lower for tok in ("401", "403", "unauthorized", "notauthorized", "authentication")):
            return None, ProbeResult(
                status="error", message="Authentication failed", latency_ms=elapsed_ms, details=None
            )
        if any(
            tok in lower
            for tok in ("timed out", "timeout", "connection refused", "10061", "10060", "failed to establish")
        ):
            return None, ProbeResult(
                status="offline",
                message="ONVIF device unreachable or connection timed out",
                latency_ms=elapsed_ms,
                details=None,
            )
        return None, ProbeResult(
            status="error",
            message=sanitize_error_text(raw, username, password) or "ONVIF probe failed",
            latency_ms=elapsed_ms,
            details=None,
        )

    return str(rtsp_uri), None


def probe_onvif_camera(
    host: str,
    port: int,
    username: str | None = None,
    password: str | None = None,
    timeout_seconds: int = 10,
) -> ProbeResult:
    """Resolve stream URI via ONVIF (onvif-zeep) and probe the resulting RTSP stream."""
    rtsp_uri, err = resolve_onvif_stream_uri(
        host=host,
        port=port,
        username=username,
        password=password,
        timeout_seconds=timeout_seconds,
    )
    if err is not None or not rtsp_uri:
        return err or ProbeResult(status="error", message="ONVIF probe failed", latency_ms=0, details=None)
    return probe_rtsp_stream(rtsp_uri, username=username, password=password, timeout_seconds=timeout_seconds)
