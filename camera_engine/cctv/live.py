from __future__ import annotations

from datetime import datetime
import os
import threading
import time
from typing import Any, Callable

import cv2
import numpy as np

from camera_engine.cctv.probe import build_authenticated_rtsp_url, resolve_onvif_stream_uri
from camera_engine.frame_processor import (
    configure_silent_opencv,
    normalize_bgr_frame,
    scrub_sensitive_text,
    utc_now,
)


def _open_rtsp_capture(
    auth_url: str,
    *,
    open_timeout_ms: int,
    read_timeout_ms: int,
    rtsp_transport: str,
) -> cv2.VideoCapture:
    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = (
        f"rtsp_transport;{rtsp_transport}|stimeout;{int(open_timeout_ms) * 1000}"
    )
    os.environ["OPENCV_FFMPEG_LOGLEVEL"] = "-8"
    params = [
        cv2.CAP_PROP_OPEN_TIMEOUT_MSEC,
        int(open_timeout_ms),
        cv2.CAP_PROP_READ_TIMEOUT_MSEC,
        int(read_timeout_ms),
    ]
    cap = cv2.VideoCapture()
    cap.open(auth_url, cv2.CAP_FFMPEG, params)
    if cap.isOpened():
        try:
            cap.set(cv2.CAP_PROP_ORIENTATION_AUTO, 1)
        except Exception:
            pass
    return cap


def _safe_capture_error(
    raw_msg: str,
    *,
    url: str | None,
    username: str | None,
    password: str | None,
) -> tuple[str, str]:
    cleaned = scrub_sensitive_text(raw_msg, raw_url=url, username=username, password=password)
    lower = cleaned.lower()
    if any(tok in lower for tok in ("401", "403", "unauthorized", "auth")):
        return "AUTH_FAILED", "Camera authentication failed."
    return "RTSP_UNREACHABLE", cleaned or "RTSP live stream connection failed or timed out."


class _LatestDecodedSlot:
    """Single-slot thread-safe holder so live RTSP decode never buffers latency."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.frame: np.ndarray | None = None
        self.captured_at: datetime | None = None
        self.capture_seq: int = 0
        self.frames_decoded: int = 0
        self.disconnected: bool = False
        self.error_text: str | None = None

    def put_frame(self, frame: np.ndarray, captured_at: datetime) -> None:
        with self._lock:
            self.frame = frame
            self.captured_at = captured_at
            self.capture_seq += 1
            self.frames_decoded += 1

    def mark_disconnected(self, error_text: str) -> None:
        with self._lock:
            self.disconnected = True
            self.error_text = error_text

    def reset_connection_state(self) -> None:
        with self._lock:
            self.frame = None
            self.captured_at = None
            self.disconnected = False
            self.error_text = None

    def take_if_newer(self, last_seq: int) -> tuple[np.ndarray | None, datetime | None, int, int, bool, str | None]:
        with self._lock:
            if self.capture_seq > last_seq and self.frame is not None and self.captured_at is not None:
                return (
                    self.frame,
                    self.captured_at,
                    self.capture_seq,
                    self.frames_decoded,
                    self.disconnected,
                    self.error_text,
                )
            return None, None, self.capture_seq, self.frames_decoded, self.disconnected, self.error_text


def run_cctv_live_ingestion(
    *,
    protocol: str,
    url: str | None,
    host: str | None,
    port: int | None,
    username: str | None,
    password: str | None,
    camera_id: int,
    camera_code: str,
    session_id: str,
    sample_fps: float,
    max_frame_side: int,
    open_timeout_ms: int,
    read_timeout_ms: int,
    rtsp_transport: str,
    live_reconnect_max_seconds: float,
    poll_control: Callable[[float], list[dict[str, Any]]],
    emit: Callable[[dict[str, Any]], None],
    capture_factory: Callable[[str], Any] | None = None,
) -> None:
    """Ingest CCTV RTSP/ONVIF live video in a low-latency latest-frame loop with bounded reconnect."""
    configure_silent_opencv()

    stop_requested = False
    frames_sampled = 0
    total_decoded = 0
    last_capture_seq = 0
    reconnect_count = 0
    in_reconnect = False

    def _poll_stop(wait_seconds: float = 0.0) -> bool:
        nonlocal stop_requested
        for msg in poll_control(wait_seconds):
            if msg.get("cmd") == "stop":
                stop_requested = True
        return stop_requested

    def _resolve_target_url() -> tuple[str | None, str | None, str | None]:
        if protocol == "ONVIF":
            resolved, probe_err = resolve_onvif_stream_uri(
                host=host or "",
                port=int(port or 80),
                username=username,
                password=password,
                timeout_seconds=max(1, int(round(open_timeout_ms / 1000.0))),
            )
            if probe_err is not None or not resolved:
                return None, "ONVIF_RESOLVE_FAILED", scrub_sensitive_text(
                    probe_err.message if probe_err else "ONVIF stream resolution failed",
                    username=username,
                    password=password,
                )
            auth = build_authenticated_rtsp_url(resolved, username, password)
            return auth, None, None
        auth = build_authenticated_rtsp_url(url or "", username, password)
        return auth, None, None

    def _capture_worker(cap: Any, slot: _LatestDecodedSlot, stop_evt: threading.Event) -> None:
        try:
            while not stop_evt.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    slot.mark_disconnected("Live RTSP stream disconnected or timed out waiting for frames.")
                    break
                slot.put_frame(frame, utc_now())
        except Exception as exc:
            slot.mark_disconnected(
                scrub_sensitive_text(str(exc), raw_url=url, username=username, password=password)
                or "Stream decode failed."
            )
        finally:
            try:
                cap.release()
            except Exception:
                pass

    sample_interval = 1.0 / float(sample_fps)
    reconnect_deadline: float | None = None
    backoff = 1.0
    last_hb_mono = time.monotonic()

    def _maybe_heartbeat() -> None:
        nonlocal last_hb_mono
        now_m = time.monotonic()
        if (now_m - last_hb_mono) >= 1.0:
            last_hb_mono = now_m
            emit({"event": "heartbeat", "camera_id": camera_id, "session_id": session_id})

    while not _poll_stop(0.0):
        _maybe_heartbeat()
        auth_url, res_code, res_msg = _resolve_target_url()
        if auth_url is None:
            now = time.monotonic()
            if reconnect_deadline is None:
                reconnect_deadline = now + float(live_reconnect_max_seconds)
            in_reconnect = True
            if now >= reconnect_deadline:
                emit(
                    {
                        "event": "error",
                        "camera_id": camera_id,
                        "session_id": session_id,
                        "code": res_code or "RTSP_UNREACHABLE",
                        "camera_status": "offline",
                        "reconnect_count": reconnect_count,
                        "message": res_msg or "Unable to resolve live camera stream.",
                    }
                )
                return
            emit(
                {
                    "event": "status",
                    "camera_id": camera_id,
                    "session_id": session_id,
                    "status": "reconnecting",
                    "camera_status": "offline",
                    "reconnect_count": reconnect_count,
                    "message": "Reconnecting",
                }
            )
            sleep_until = min(reconnect_deadline, time.monotonic() + backoff)
            while not stop_requested and time.monotonic() < sleep_until:
                _poll_stop(min(0.05, sleep_until - time.monotonic()))
                _maybe_heartbeat()
            backoff = min(10.0, backoff * 2.0)
            continue

        cap = (
            capture_factory(auth_url)
            if capture_factory is not None
            else _open_rtsp_capture(
                auth_url,
                open_timeout_ms=open_timeout_ms,
                read_timeout_ms=read_timeout_ms,
                rtsp_transport=rtsp_transport,
            )
        )
        if not cap or not cap.isOpened():
            try:
                if cap:
                    cap.release()
            except Exception:
                pass
            now = time.monotonic()
            if reconnect_deadline is None:
                reconnect_deadline = now + float(live_reconnect_max_seconds)
            in_reconnect = True
            code, msg = _safe_capture_error(
                "Could not open RTSP stream or connection timed out.",
                url=url,
                username=username,
                password=password,
            )
            if now >= reconnect_deadline:
                emit(
                    {
                        "event": "error",
                        "camera_id": camera_id,
                        "session_id": session_id,
                        "code": code,
                        "camera_status": "offline" if code == "RTSP_UNREACHABLE" else "error",
                        "reconnect_count": reconnect_count,
                        "message": msg,
                    }
                )
                return
            emit(
                {
                    "event": "status",
                    "camera_id": camera_id,
                    "session_id": session_id,
                    "status": "reconnecting",
                    "camera_status": "offline",
                    "reconnect_count": reconnect_count,
                    "message": "Reconnecting",
                }
            )
            sleep_until = min(reconnect_deadline, time.monotonic() + backoff)
            while not stop_requested and time.monotonic() < sleep_until:
                _poll_stop(min(0.05, sleep_until - time.monotonic()))
                _maybe_heartbeat()
            backoff = min(10.0, backoff * 2.0)
            continue

        slot = _LatestDecodedSlot()
        stop_evt = threading.Event()
        cap_thread = threading.Thread(
            target=_capture_worker,
            args=(cap, slot, stop_evt),
            name=f"rtsp-cap-{camera_id}",
            daemon=True,
        )
        cap_thread.start()

        announced_running = False
        next_sample_mono = time.monotonic()
        disconnected_reason: str | None = None

        while not _poll_stop(0.0):
            frame, captured_at, cur_seq, cap_decoded, disconnected, err_txt = slot.take_if_newer(last_capture_seq)
            current_total_decoded = total_decoded + cap_decoded

            if frame is not None and captured_at is not None and time.monotonic() >= next_sample_mono:
                reconnect_deadline = None
                backoff = 1.0
                if in_reconnect:
                    reconnect_count += 1
                    in_reconnect = False
                if not announced_running:
                    announced_running = True
                    emit(
                        {
                            "event": "status",
                            "camera_id": camera_id,
                            "session_id": session_id,
                            "status": "running",
                            "camera_status": "online",
                            "reconnect_count": reconnect_count,
                            "message": "Live CCTV stream active",
                        }
                    )

                last_capture_seq = cur_seq
                frames_sampled += 1
                norm_bgr, w, h, orig_w, orig_h = normalize_bgr_frame(frame, max_side=max_frame_side)
                emit(
                    {
                        "event": "frame",
                        "camera_id": camera_id,
                        "camera_code": camera_code,
                        "source_type": "CCTV",
                        "source_mode": "LIVE",
                        "session_id": session_id,
                        "seq": frames_sampled,
                        "captured_at_iso": captured_at.isoformat(),
                        "read_at_iso": captured_at.isoformat(),
                        "timestamp_source": "server_receive",
                        "video_pts_ms": None,
                        "width": w,
                        "height": h,
                        "original_width": orig_w,
                        "original_height": orig_h,
                        "timestamp_known": True,
                        "bgr_bytes": norm_bgr.tobytes(),
                        "shape": norm_bgr.shape,
                        "frames_decoded": current_total_decoded,
                        "frames_sampled": frames_sampled,
                        "timestamp_anomalies": 0,
                    }
                )
                now_mono = time.monotonic()
                while next_sample_mono <= now_mono:
                    next_sample_mono += sample_interval
                continue

            if disconnected:
                total_decoded += cap_decoded
                disconnected_reason = err_txt or "Live stream disconnected"
                break

            wait_s = min(0.05, max(0.005, next_sample_mono - time.monotonic()))
            _poll_stop(wait_s)

        stop_evt.set()
        try:
            cap.release()
        except Exception:
            pass
        cap_thread.join(timeout=1.5)
        last_capture_seq = 0

        if stop_requested:
            break

        # Enter/continue bounded reconnect
        now = time.monotonic()
        if reconnect_deadline is None:
            reconnect_deadline = now + float(live_reconnect_max_seconds)
        in_reconnect = True
        code, safe_msg = _safe_capture_error(
            disconnected_reason or "Stream connection lost",
            url=url,
            username=username,
            password=password,
        )
        if now >= reconnect_deadline:
            emit(
                {
                    "event": "error",
                    "camera_id": camera_id,
                    "session_id": session_id,
                    "code": code,
                    "camera_status": "offline" if code == "RTSP_UNREACHABLE" else "error",
                    "reconnect_count": reconnect_count,
                    "message": safe_msg,
                }
            )
            return

        emit(
            {
                "event": "status",
                "camera_id": camera_id,
                "session_id": session_id,
                "status": "reconnecting",
                "camera_status": "offline",
                "reconnect_count": reconnect_count,
                "message": "Reconnecting",
            }
        )
        sleep_until = min(reconnect_deadline, time.monotonic() + backoff)
        while not stop_requested and time.monotonic() < sleep_until:
            _poll_stop(min(0.05, sleep_until - time.monotonic()))
            _maybe_heartbeat()
        backoff = min(10.0, backoff * 2.0)

    emit(
        {
            "event": "stopped",
            "camera_id": camera_id,
            "session_id": session_id,
            "reason": "user_stopped",
            "reconnect_count": reconnect_count,
            "frames_decoded": total_decoded,
            "frames_sampled": frames_sampled,
            "timestamp_anomalies": 0,
        }
    )
