from __future__ import annotations

import logging
from multiprocessing.connection import Connection
import os
import sys
from pathlib import Path
from typing import Any

# Ensure repo root is on sys.path under Windows spawn
_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from camera_engine.cctv.live import run_cctv_live_ingestion
from camera_engine.frame_processor import configure_silent_opencv, scrub_sensitive_text
from camera_engine.recorded.reader import run_recorded_ingestion


def _silence_child_stdio_and_logging() -> None:
    """Redirect child stdout/stderr to devnull so FFmpeg/OpenCV cannot leak URLs or secrets."""
    try:
        devnull_fd = os.open(os.devnull, os.O_RDWR)
        try:
            os.dup2(devnull_fd, 1)
            os.dup2(devnull_fd, 2)
        finally:
            if devnull_fd > 2:
                os.close(devnull_fd)
    except Exception:
        pass

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(logging.NullHandler())
    root.setLevel(logging.CRITICAL)
    configure_silent_opencv()


def ingest_worker_main(conn: Connection) -> None:
    """Spawned child worker entrypoint receiving source config via pipe (never argv/env)."""
    _silence_child_stdio_and_logging()

    try:
        req = conn.recv()
    except (EOFError, OSError):
        try:
            conn.close()
        except Exception:
            pass
        return

    if not isinstance(req, dict) or req.get("cmd") != "start":
        try:
            conn.send(
                {
                    "event": "error",
                    "camera_id": req.get("camera_id") if isinstance(req, dict) else 0,
                    "session_id": req.get("session_id") if isinstance(req, dict) else "",
                    "code": "INVALID_WORKER_START",
                    "message": "Invalid start command sent to ingestion worker.",
                }
            )
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass
        return

    camera_id = int(req["camera_id"])
    camera_code = str(req["camera_code"])
    source_type = str(req["source_type"])
    source_mode = str(req["source_mode"])
    session_id = str(req["session_id"])
    parent_pid = os.getppid()
    parent_dead = False

    def _check_parent_alive() -> bool:
        nonlocal parent_dead
        if parent_dead:
            return False
        if parent_pid and parent_pid > 1:
            try:
                import psutil

                if not psutil.pid_exists(parent_pid):
                    parent_dead = True
                    return False
            except Exception:
                pass
        return True

    def poll_control(timeout_seconds: float) -> list[dict[str, Any]]:
        nonlocal parent_dead
        msgs: list[dict[str, Any]] = []
        if parent_dead or not _check_parent_alive():
            msgs.append({"cmd": "stop"})
            return msgs
        try:
            if conn.poll(max(0.0, float(timeout_seconds))):
                msgs.append(conn.recv())
                while conn.poll(0.0):
                    msgs.append(conn.recv())
        except (EOFError, OSError, BrokenPipeError):
            parent_dead = True
            msgs.append({"cmd": "stop"})
        return msgs

    def emit(payload: dict[str, Any]) -> None:
        nonlocal parent_dead
        if parent_dead:
            return
        try:
            conn.send(payload)
        except (EOFError, OSError, BrokenPipeError):
            parent_dead = True

    try:
        if source_type == "CCTV" and source_mode == "LIVE":
            run_cctv_live_ingestion(
                protocol=str(req.get("protocol") or "RTSP"),
                url=req.get("url"),
                host=req.get("host"),
                port=req.get("port"),
                username=req.get("username"),
                password=req.get("password"),
                camera_id=camera_id,
                camera_code=camera_code,
                session_id=session_id,
                sample_fps=float(req["sample_fps"]),
                max_frame_side=int(req["max_frame_side"]),
                open_timeout_ms=int(req["open_timeout_ms"]),
                read_timeout_ms=int(req["read_timeout_ms"]),
                rtsp_transport=str(req.get("rtsp_transport") or "tcp"),
                live_reconnect_max_seconds=float(req["live_reconnect_max_seconds"]),
                poll_control=poll_control,
                emit=emit,
            )
        elif source_mode == "RECORDED":
            run_recorded_ingestion(
                file_path=str(req["file_path"]),
                camera_id=camera_id,
                camera_code=camera_code,
                source_type=source_type,
                source_mode=source_mode,
                session_id=session_id,
                sample_fps=float(req["sample_fps"]),
                max_frame_side=int(req["max_frame_side"]),
                playback_speed=float(req.get("playback_speed", 1.0)),
                recording_started_at=req.get("recording_started_at"),
                recording_time_unknown=bool(req.get("recording_time_unknown", False)),
                session_started_at=req.get("session_started_at"),
                initial_credits=int(req.get("initial_credits", 8)),
                poll_control=poll_control,
                emit=emit,
            )
        else:
            emit(
                {
                    "event": "error",
                    "camera_id": camera_id,
                    "session_id": session_id,
                    "code": "UNSUPPORTED_WORKER_SOURCE",
                    "message": f"Unsupported worker source {source_type}/{source_mode}.",
                }
            )
    except Exception as exc:
        emit(
            {
                "event": "error",
                "camera_id": camera_id,
                "session_id": session_id,
                "code": "WORKER_FAILED",
                "message": scrub_sensitive_text(
                    str(exc),
                    raw_url=req.get("url"),
                    username=req.get("username"),
                    password=req.get("password"),
                )
                or "Ingestion worker failed.",
            }
        )
    finally:
        try:
            conn.close()
        except Exception:
            pass
