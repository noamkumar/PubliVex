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
    MotionOnsetDetector,
    configure_silent_opencv,
    normalize_bgr_frame,
    scrub_sensitive_text,
    utc_now,
)


_FFMPEG_ENV_LOCK = threading.Lock()


def _open_rtsp_capture(
    auth_url: str,
    *,
    open_timeout_ms: int,
    read_timeout_ms: int,
    rtsp_transport: str,
) -> cv2.VideoCapture:
    params = [
        cv2.CAP_PROP_OPEN_TIMEOUT_MSEC,
        int(open_timeout_ms),
        cv2.CAP_PROP_READ_TIMEOUT_MSEC,
        int(read_timeout_ms),
    ]
    cap = cv2.VideoCapture()
    rtsp_opts = (
        f"rtsp_transport;{rtsp_transport}"
        f"|stimeout;{int(open_timeout_ms) * 1000}"
        f"|fflags;nobuffer"
        f"|flags;low_delay"
        f"|max_delay;200000"
        f"|reorder_queue_size;0"
        f"|probesize;262144"
        f"|analyzeduration;300000"
    )
    with _FFMPEG_ENV_LOCK:
        prev_opts = os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS")
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = rtsp_opts
        os.environ["OPENCV_FFMPEG_LOGLEVEL"] = "-8"
        try:
            cap.open(auth_url, cv2.CAP_FFMPEG, params)
        finally:
            if prev_opts is None:
                os.environ.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)
            else:
                os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = prev_opts
    if cap.isOpened():
        for prop, val in (
            (cv2.CAP_PROP_BUFFERSIZE, 1),
            (cv2.CAP_PROP_ORIENTATION_AUTO, 1),
        ):
            try:
                cap.set(prop, val)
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


def _encode_preview_jpeg(frame_bgr: np.ndarray, *, max_side: int, quality: int) -> tuple[bytes, int, int, int, int]:
    norm_bgr, w, h, orig_w, orig_h = normalize_bgr_frame(frame_bgr, max_side=max_side)
    q = max(35, min(95, int(quality)))
    ok, buf = cv2.imencode(".jpg", norm_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    if not ok or buf is None:
        raise RuntimeError("OpenCV JPEG preview encode failed.")
    return buf.tobytes(), w, h, orig_w, orig_h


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
    preview_enabled: bool = False,
    preview_fps: float = 25.0,
    preview_max_side: int = 1280,
    preview_jpeg_quality: int = 78,
) -> None:
    """Ingest CCTV RTSP/ONVIF live video in a low-latency latest-frame loop with independent high-FPS preview."""
    configure_silent_opencv()

    stop_requested = False
    frames_sampled = 0
    preview_seq = 0
    total_decoded = 0
    last_capture_seq = 0
    last_preview_capture_seq = 0
    reconnect_count = 0
    in_reconnect = False

    prev_enabled = bool(preview_enabled)
    prev_fps = max(1.0, min(30.0, float(preview_fps or 25.0)))
    prev_interval = 1.0 / prev_fps
    prev_max_side = max(320, int(preview_max_side or max_frame_side or 1280))
    prev_quality = max(35, min(95, int(preview_jpeg_quality or 78)))

    def _poll_stop(wait_seconds: float = 0.0) -> bool:
        nonlocal stop_requested, prev_enabled, prev_fps, prev_interval, prev_max_side, prev_quality
        for msg in poll_control(wait_seconds):
            cmd = msg.get("cmd")
            if cmd == "stop":
                stop_requested = True
            elif cmd == "preview":
                if "enabled" in msg:
                    prev_enabled = bool(msg["enabled"])
                if msg.get("fps") is not None:
                    prev_fps = max(1.0, min(30.0, float(msg["fps"])))
                    prev_interval = 1.0 / prev_fps
                if msg.get("max_side") is not None:
                    prev_max_side = max(320, int(msg["max_side"]))
                if msg.get("quality") is not None:
                    prev_quality = max(35, min(95, int(msg["quality"])))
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
        motion_onset = MotionOnsetDetector(sample_fps=sample_fps)
        next_sample_mono = time.monotonic()
        next_preview_mono = next_sample_mono
        disconnected_reason: str | None = None

        while not _poll_stop(0.0):
            min_seen_seq = min(last_capture_seq, last_preview_capture_seq) if prev_enabled else last_capture_seq
            frame, captured_at, cur_seq, cap_decoded, disconnected, err_txt = slot.take_if_newer(min_seen_seq)
            current_total_decoded = total_decoded + cap_decoded
            now_mono = time.monotonic()

            did_work = False
            if frame is not None and captured_at is not None:
                due_ai_timer = cur_seq > last_capture_seq and now_mono >= next_sample_mono
                due_ai_burst = (
                    not due_ai_timer
                    and cur_seq > last_capture_seq
                    and motion_onset.should_burst(frame, now_mono)
                )
                due_ai = due_ai_timer or due_ai_burst
                due_preview = prev_enabled and cur_seq > last_preview_capture_seq and now_mono >= next_preview_mono

                if due_ai or due_preview:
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

                norm_bgr_cached: np.ndarray | None = None
                orig_dims_cached: tuple[int, int] | None = None

                if due_ai:
                    did_work = True
                    last_capture_seq = cur_seq
                    frames_sampled += 1
                    norm_bgr, w, h, orig_w, orig_h = normalize_bgr_frame(frame, max_side=max_frame_side)
                    norm_bgr_cached = norm_bgr
                    orig_dims_cached = (orig_w, orig_h)
                    frame_payload: dict[str, Any] = {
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
                    emit(frame_payload)
                    motion_onset.record_emitted(frame, now_mono)
                    if due_ai_burst:
                        next_sample_mono = now_mono + sample_interval
                    else:
                        while next_sample_mono <= now_mono:
                            next_sample_mono += sample_interval

                if due_preview:
                    did_work = True
                    last_preview_capture_seq = cur_seq
                    preview_seq += 1
                    # Reuse the already-resized AI frame when it covers prev_max_side so 4K/1080p isn't resized twice.
                    preview_src = frame
                    porig_override: tuple[int, int] | None = None
                    if norm_bgr_cached is not None and orig_dims_cached is not None:
                        nh, nw = int(norm_bgr_cached.shape[0]), int(norm_bgr_cached.shape[1])
                        if max(nw, nh) >= prev_max_side or (nw == orig_dims_cached[0] and nh == orig_dims_cached[1]):
                            preview_src = norm_bgr_cached
                            porig_override = orig_dims_cached
                    if max(preview_src.shape[0], preview_src.shape[1]) <= prev_max_side:
                        pw, ph = int(preview_src.shape[1]), int(preview_src.shape[0])
                        porig_w, porig_h = porig_override if porig_override is not None else (pw, ph)
                        ok_j, j_buf = cv2.imencode(".jpg", preview_src, [int(cv2.IMWRITE_JPEG_QUALITY), prev_quality])
                        if ok_j and j_buf is not None:
                            jpeg_bytes = j_buf.tobytes()
                        else:
                            jpeg_bytes = None
                    else:
                        jpeg_bytes, pw, ph, porig_w, porig_h = _encode_preview_jpeg(
                            preview_src,
                            max_side=prev_max_side,
                            quality=prev_quality,
                        )
                        if porig_override is not None:
                            porig_w, porig_h = porig_override
                    if jpeg_bytes is not None:
                        emit(
                            {
                                "event": "preview_jpeg",
                                "camera_id": camera_id,
                                "camera_code": camera_code,
                                "source_type": "CCTV",
                                "source_mode": "LIVE",
                                "session_id": session_id,
                                "seq": max(1, frames_sampled),
                                "preview_seq": preview_seq,
                                "captured_at_iso": captured_at.isoformat(),
                                "width": pw,
                                "height": ph,
                                "original_width": porig_w,
                                "original_height": porig_h,
                                "timestamp_known": True,
                                "timestamp_source": "server_receive",
                                "frames_decoded": current_total_decoded,
                                "jpeg_bytes": jpeg_bytes,
                            }
                        )
                    while next_preview_mono <= now_mono:
                        next_preview_mono += prev_interval

                if did_work:
                    continue

            if disconnected:
                total_decoded += cap_decoded
                disconnected_reason = err_txt or "Live stream disconnected"
                break

            now_sleep = time.monotonic()
            ai_wait = max(0.002, next_sample_mono - now_sleep)
            if prev_enabled:
                prev_wait = max(0.002, next_preview_mono - now_sleep)
                wait_s = min(0.015, ai_wait, prev_wait)
            else:
                wait_s = min(0.035, max(0.005, ai_wait))
            _poll_stop(wait_s)

        stop_evt.set()
        try:
            cap.release()
        except Exception:
            pass
        cap_thread.join(timeout=1.5)
        last_capture_seq = 0
        last_preview_capture_seq = 0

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
