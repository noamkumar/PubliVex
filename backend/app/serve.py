from __future__ import annotations

import argparse
import logging
import ssl
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select
import uvicorn

from app.config import Settings, get_settings, validate_security_settings
from app.database.session import build_engine, get_session_factory
from app.logging_config import configure_logging
from app.models.camera import VideoSource

logger = logging.getLogger(__name__)


def _tls12_context_factory(
    _config: uvicorn.Config,
    default_factory: Any,
) -> ssl.SSLContext:
    ctx: ssl.SSLContext = default_factory()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def validate_serve_environment(
    settings: Settings,
    *,
    host: str,
    port: int,
    workers: int,
    cert_file: Path | None,
    key_file: Path | None,
    require_static: bool = True,
) -> tuple[bool, list[str]]:
    """Validate single-machine serving preconditions (TLS, loopback/LAN rules, static dist, workers=1)."""
    errors: list[str] = []
    if int(workers) != 1:
        errors.append(
            f"Refused: workers={workers}. PubliVex holds stream/WebSocket state in one process; use --workers 1."
        )

    eff_settings = settings.model_copy(
        update={
            "HOST": host,
            "PORT": int(port),
            "TLS_CERT_FILE": str(cert_file) if cert_file else "",
            "TLS_KEY_FILE": str(key_file) if key_file else "",
        }
    )
    validate_security_settings(eff_settings)

    has_cert = cert_file is not None
    has_key = key_file is not None
    if has_cert != has_key:
        errors.append("Both TLS_CERT_FILE and TLS_KEY_FILE must be provided together.")
    elif has_cert and has_key:
        assert cert_file is not None and key_file is not None
        if not cert_file.is_file():
            errors.append(f"TLS_CERT_FILE not found: {cert_file}")
        if not key_file.is_file():
            errors.append(f"TLS_KEY_FILE not found: {key_file}")

    if not eff_settings.is_loopback_host and not (has_cert and has_key):
        if eff_settings.is_operational:
            errors.append(
                f"DEPLOYMENT_MODE=operational refuses non-loopback host {host!r} without TLS_CERT_FILE and TLS_KEY_FILE."
            )
        elif not eff_settings.ALLOW_INSECURE_LAN:
            errors.append(
                f"Refusing unencrypted HTTP on non-loopback host {host!r}. Configure TLS_CERT_FILE and TLS_KEY_FILE (recommended), or set ALLOW_INSECURE_LAN=true in demo mode."
            )

    if require_static:
        index_html = eff_settings.static_dir_path / "index.html"
        if not index_html.is_file():
            errors.append(
                f"Frontend build not found at {eff_settings.static_dir_path}. Run: cd frontend && npm run build"
            )

    return (len(errors) == 0), errors


def _warn_unencrypted_rtsp(settings: Settings) -> None:
    engine = build_engine(settings.DATABASE_URL, settings=settings)
    try:
        from sqlalchemy import inspect as sa_inspect

        if not sa_inspect(engine).has_table("video_sources"):
            return
        with build_engine(settings.DATABASE_URL, settings=settings).connect() as conn:
            protocols = list(conn.execute(select(VideoSource.protocol).where(VideoSource.enabled.is_(True))).scalars())
        if any(str(p or "").upper() == "RTSP" for p in protocols):
            logger.warning(
                "One or more enabled RTSP camera sources are configured. Standard RTSP media/credentials may travel unencrypted unless isolated on a trusted LAN or VPN/tunnel."
            )
    except Exception:
        pass
    finally:
        engine.dispose()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.serve", description="Serve PubliVex API and static SPA")
    p.add_argument("--host", default=None, help="Bind host (defaults to HOST setting / 127.0.0.1)")
    p.add_argument("--port", type=int, default=None, help="Bind port (defaults to PORT setting / 8443)")
    p.add_argument("--workers", type=int, default=1, help="Worker count (must be 1)")
    p.add_argument("--ssl-certfile", default=None, help="Override TLS_CERT_FILE")
    p.add_argument("--ssl-keyfile", default=None, help="Override TLS_KEY_FILE")
    p.add_argument("--check-only", action="store_true", help="Validate serve config and exit without listening")
    p.add_argument("--allow-missing-static", action="store_true", help="Allow start without built frontend/dist")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    host = (args.host or settings.HOST or "127.0.0.1").strip()
    port = int(args.port if args.port is not None else settings.PORT)
    cert_file = Path(args.ssl_certfile).resolve() if args.ssl_certfile else settings.tls_cert_path
    key_file = Path(args.ssl_keyfile).resolve() if args.ssl_keyfile else settings.tls_key_path

    eff_settings = settings.model_copy(
        update={
            "HOST": host,
            "PORT": port,
            "TLS_CERT_FILE": str(cert_file) if cert_file else "",
            "TLS_KEY_FILE": str(key_file) if key_file else "",
        }
    )
    configure_logging(eff_settings)

    ok, errors = validate_serve_environment(
        eff_settings,
        host=host,
        port=port,
        workers=args.workers,
        cert_file=cert_file,
        key_file=key_file,
        require_static=not args.allow_missing_static,
    )
    if not ok:
        for err in errors:
            logger.error("%s", err)
            print(err, file=sys.stderr)
        return 1

    if not eff_settings.is_loopback_host and not (cert_file and key_file) and eff_settings.ALLOW_INSECURE_LAN:
        logger.warning(
            "ALLOW_INSECURE_LAN=true: serving unencrypted HTTP on %s:%s in demo mode. Do NOT expose to untrusted networks.",
            host,
            port,
        )

    _warn_unencrypted_rtsp(eff_settings)

    if args.check_only:
        scheme = "https" if (cert_file and key_file) else "http"
        print(f"serve-check ok url={scheme}://{host}:{port} mode={eff_settings.deployment_mode_normalized}")
        return 0

    from app.main import create_app

    fastapi_app = create_app(custom_settings=eff_settings)
    cfg_kwargs: dict[str, Any] = {
        "app": fastapi_app,
        "host": host,
        "port": port,
        "workers": 1,
        "server_header": False,
        "access_log": False,
    }
    if cert_file is not None and key_file is not None:
        cfg_kwargs["ssl_certfile"] = str(cert_file)
        cfg_kwargs["ssl_keyfile"] = str(key_file)
        cfg_kwargs["ssl_version"] = ssl.PROTOCOL_TLS_SERVER
        cfg_kwargs["ssl_context_factory"] = _tls12_context_factory

    from app.logging_config import install_redaction_filters

    cfg = uvicorn.Config(**cfg_kwargs)
    install_redaction_filters()
    server = uvicorn.Server(cfg)
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
