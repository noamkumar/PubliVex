from __future__ import annotations

import ipaddress
import json
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit

from cryptography.fernet import Fernet

from app.config import Settings
from app.errors import AppError

LINK_LOCAL_V4 = ipaddress.ip_network("169.254.0.0/16")


def encrypt_secret_payload(payload: dict[str, Any], settings: Settings) -> str:
    fernet = Fernet(settings.SECRETS_ENCRYPTION_KEY.encode("utf-8"))
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return fernet.encrypt(raw).decode("utf-8")


def decrypt_secret_payload(ciphertext: str, settings: Settings) -> dict[str, Any]:
    fernet = Fernet(settings.SECRETS_ENCRYPTION_KEY.encode("utf-8"))
    raw = fernet.decrypt(ciphertext.encode("utf-8"))
    return json.loads(raw.decode("utf-8"))


def _validate_host_literal(host: str, field_name: str) -> None:
    if not host:
        raise AppError(422, "VALIDATION_ERROR", "Hostname is required.", {field_name: "Hostname is required."})

    lower_host = host.lower().strip("[]")
    if lower_host == "0.0.0.0":
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Host 0.0.0.0 is not allowed.",
            {field_name: "Host 0.0.0.0 is not allowed."},
        )

    try:
        ip_obj = ipaddress.ip_address(lower_host)
    except ValueError:
        return

    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in LINK_LOCAL_V4:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Link-local metadata addresses (169.254.0.0/16) are not allowed.",
            {field_name: "Link-local addresses (169.254.0.0/16) are rejected."},
        )


def validate_and_split_rtsp_url(
    raw_url: str | None,
    explicit_username: str | None = None,
    explicit_password: str | None = None,
) -> tuple[str, str | None, str | None]:
    if raw_url is None or raw_url == "":
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Stream URL is required for RTSP cameras.",
            {"stream_url": "Stream URL is required for RTSP cameras."},
        )

    if len(raw_url) > 2048:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Stream URL exceeds maximum length of 2048 characters.",
            {"stream_url": "Stream URL must be at most 2048 characters."},
        )

    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw_url):
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Stream URL must not contain whitespace or control characters.",
            {"stream_url": "Stream URL must not contain whitespace or control characters."},
        )

    try:
        parts = urlsplit(raw_url)
    except ValueError as exc:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Malformed stream URL.",
            {"stream_url": "Enter a valid rtsp:// or rtsps:// URL."},
        ) from exc

    scheme = (parts.scheme or "").lower()
    if scheme not in {"rtsp", "rtsps"}:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Only rtsp:// and rtsps:// schemes are supported.",
            {"stream_url": "URL scheme must be rtsp:// or rtsps://."},
        )

    hostname = parts.hostname or ""
    _validate_host_literal(hostname, "stream_url")

    try:
        port = parts.port
    except ValueError as exc:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Stream URL port must be between 1 and 65535.",
            {"stream_url": "Port must be an integer between 1 and 65535."},
        ) from exc

    if port is not None and (port < 1 or port > 65535):
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Stream URL port must be between 1 and 65535.",
            {"stream_url": "Port must be between 1 and 65535."},
        )

    embedded_user = unquote(parts.username) if parts.username is not None else None
    embedded_pass = unquote(parts.password) if parts.password is not None else None

    host_netloc = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
    if port is not None:
        host_netloc = f"{host_netloc}:{port}"

    masked_url = urlunsplit((scheme, host_netloc, parts.path, parts.query, ""))

    final_username = explicit_username if (explicit_username is not None and explicit_username != "") else embedded_user
    final_password = explicit_password if (explicit_password is not None and explicit_password != "") else embedded_pass
    return masked_url, final_username, final_password


def validate_onvif_endpoint(host: str | None, port: int | None) -> tuple[str, int]:
    if not host or not host.strip():
        raise AppError(422, "VALIDATION_ERROR", "ONVIF host is required.", {"host": "Host is required."})
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in host):
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "ONVIF host must not contain whitespace or control characters.",
            {"host": "Host contains invalid characters."},
        )
    cleaned_host = host.strip()
    _validate_host_literal(cleaned_host, "host")
    resolved_port = 80 if port is None else port
    if resolved_port < 1 or resolved_port > 65535:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "ONVIF port must be between 1 and 65535.",
            {"port": "Port must be between 1 and 65535."},
        )
    return cleaned_host, resolved_port
