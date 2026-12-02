from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any

import numpy as np
import psutil

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]
for p in (str(BACKEND_ROOT), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from camera_engine.common import find_executable
from camera_engine.consumers import PreviewConsumer, StatsConsumer
from camera_engine.frame_bus import BackpressurePolicy, FrameBus, FrameConsumer
from camera_engine.frame_packet import FramePacket
from camera_engine.frame_processor import utc_now
from camera_engine.mobile.frame_slot import LatestFrameSlot
from camera_engine.stream_manager import IngestConfig, StreamManager


def _find_mediamtx() -> str | None:
    env_p = os.environ.get("MEDIAMTX_PATH", "").strip()
    if env_p and Path(env_p).is_file():
        return env_p
    if sys.platform == "win32":
        try:
            import winreg

            for root, sub in (
                (winreg.HKEY_CURRENT_USER, r"Environment"),
                (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            ):
                try:
                    with winreg.OpenKey(root, sub) as key:
                        val, _ = winreg.QueryValueEx(key, "MEDIAMTX_PATH")
                        if val and Path(str(val).strip()).is_file():
                            return str(val).strip()
                except OSError:
                    continue
        except Exception:
            pass
    return find_executable("mediamtx")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_tcp(host: str, port: int, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.4):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {host}:{port}")


class _BenchmarkObserverConsumer(FrameConsumer):
    name = "bench_observer"
    policy: BackpressurePolicy = "drop_oldest"
    queue_maxsize = 32

    def __init__(self) -> None:
        self.counts: dict[int, int] = {}
        self.first_ts: dict[int, float] = {}
        self.last_ts: dict[int, float] = {}
        self.latencies_ms: dict[int, list[float]] = {}

    async def on_frame(self, packet: FramePacket) -> None:
        cid = packet.camera_id
        now = time.monotonic()
        self.counts[cid] = self.counts.get(cid, 0) + 1
        if cid not in self.first_ts:
            self.first_ts[cid] = now
        self.last_ts[cid] = now
        if packet.read_at is not None and packet.received_at is not None:
            lat = max(0.0, (packet.received_at - packet.read_at).total_seconds() * 1000.0)
            self.latencies_ms.setdefault(cid, []).append(lat)


class _FakeMobAvFrame:
    def __init__(self, fill: int) -> None:
        self.width = 640
        self.height = 480
        self._arr = np.full((480, 640, 3), fill, dtype=np.uint8)

    def to_ndarray(self, format: str = "bgr24") -> np.ndarray:
        return self._arr


class _SyntheticMobileGateway:
    def __init__(self) -> None:
        self._slots: dict[int, LatestFrameSlot] = {}
        self._states: dict[int, dict[str, Any]] = {}

    def register(self, cam_id: int) -> None:
        self._slots[cam_id] = LatestFrameSlot()
        self._states[cam_id] = {"state": "connected", "frames_received": 0}

    def get_frame_slot(self, cam_id: int) -> LatestFrameSlot | None:
        return self._slots.get(cam_id)

    def get_session_info(self, cam_id: int) -> dict[str, Any] | None:
        return self._states.get(cam_id)

    def push_frame(self, cam_id: int, seq: int) -> None:
        slot = self._slots[cam_id]
        slot.put(_FakeMobAvFrame(seq % 250), captured_at_utc=utc_now(), captured_monotonic=time.monotonic())
        self._states[cam_id]["frames_received"] = seq


async def _measure_event_loop_lag(stop_evt: asyncio.Event, samples_ms: list[float]) -> None:
    while not stop_evt.is_set():
        t0 = time.perf_counter()
        await asyncio.sleep(0.05)
        lag = (time.perf_counter() - t0 - 0.05) * 1000.0
        samples_ms.append(max(0.0, lag))


async def _drive_mobile_publisher(
    gw: _SyntheticMobileGateway,
    cam_id: int,
    stop_evt: asyncio.Event,
    fps: float = 15.0,
) -> None:
    seq = 0
    interval = 1.0 / fps
    while not stop_evt.is_set():
        seq += 1
        gw.push_frame(cam_id, seq)
        await asyncio.sleep(interval)


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    return sorted_vals[int(q * (len(sorted_vals) - 1))]


async def run_scenario(
    *,
    streams: int,
    duration_seconds: float,
    sample_fps: float,
    ff_bin: str,
    mtx_bin: str | None,
    tmp_dir: Path,
    worst_case_rtsp: bool = False,
) -> dict[str, Any]:
    fixture_1080 = BACKEND_ROOT / "tests" / "fixtures" / "video" / "cctv_like_1080p.mp4"
    tag = f"wc_{streams}" if worst_case_rtsp else str(streams)
    rec_clip_60s = tmp_dir / f"rec_1080p_{tag}.mp4"
    rtsp_src_1080p15 = tmp_dir / f"rtsp_1080p15_{tag}.mp4"

    # Build 1080p@15fps H.264 clip for zero-encode-overhead RTSP relay (-c:v copy)
    if fixture_1080.is_file():
        subprocess.run(
            [
                ff_bin,
                "-y",
                "-i",
                str(fixture_1080),
                "-t",
                "10",
                "-r",
                "15",
                "-vf",
                "scale=1920:1080",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-tune",
                "zerolatency",
                "-pix_fmt",
                "yuv420p",
                "-g",
                "15",
                "-keyint_min",
                "15",
                str(rtsp_src_1080p15),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        subprocess.run(
            [
                ff_bin,
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=1920x1080:rate=15",
                "-t",
                "10",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-tune",
                "zerolatency",
                "-pix_fmt",
                "yuv420p",
                "-g",
                "15",
                "-keyint_min",
                "15",
                str(rtsp_src_1080p15),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    if not worst_case_rtsp:
        # Build extended 1080p recorded clip cleanly via stream-copy loop so 60s run never stops early
        loop_count = max(1, int((duration_seconds + 15.0) // 10.0))
        if fixture_1080.is_file():
            subprocess.run(
                [
                    ff_bin,
                    "-y",
                    "-stream_loop",
                    str(loop_count),
                    "-i",
                    str(fixture_1080),
                    "-c",
                    "copy",
                    "-t",
                    str(duration_seconds + 8.0),
                    str(rec_clip_60s),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            subprocess.run(
                [
                    ff_bin,
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=size=1920x1080:rate=15",
                    "-t",
                    str(duration_seconds + 8.0),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-pix_fmt",
                    "yuv420p",
                    str(rec_clip_60s),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    mtx_proc = None
    ff_pub_procs: list[subprocess.Popen[Any]] = []
    excluded_pids: set[int] = set()
    rtsp_urls: dict[int, str] = {}
    rtsp_count = streams if worst_case_rtsp else (1 if mtx_bin else 0)
    if rtsp_count > 0:
        import json as _json
        import urllib.request as _urllib_req

        if not mtx_bin:
            raise RuntimeError("MediaMTX binary is required for --worst-case-rtsp")
        port = _free_port()
        api_port = _free_port()
        cfg_file = tmp_dir / f"mediamtx_{tag}.yml"
        cfg_file.write_text(
            f"rtspAddress: 127.0.0.1:{port}\n"
            "rtspTransports: [tcp]\n"
            "rtmp: no\nhls: no\nwebrtc: no\nsrt: no\nmoq: no\n"
            f"api: yes\napiAddress: 127.0.0.1:{api_port}\n"
            "paths:\n  all_others:\n",
            encoding="utf-8",
        )
        mtx_proc = subprocess.Popen([mtx_bin, str(cfg_file)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        excluded_pids.add(mtx_proc.pid)
        _wait_tcp("127.0.0.1", port, timeout=10.0)
        for idx in range(1, rtsp_count + 1):
            stream_url = f"rtsp://127.0.0.1:{port}/bench1080_{idx}"
            rtsp_urls[idx] = stream_url
            pub = subprocess.Popen(
                [
                    ff_bin,
                    "-re",
                    "-stream_loop",
                    "-1",
                    "-i",
                    str(rtsp_src_1080p15),
                    "-c:v",
                    "copy",
                    "-f",
                    "rtsp",
                    "-rtsp_transport",
                    "tcp",
                    stream_url,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            ff_pub_procs.append(pub)
            excluded_pids.add(pub.pid)

        expected_names = {f"bench1080_{idx}" for idx in range(1, rtsp_count + 1)}
        ready_deadline = time.monotonic() + 12.0
        while time.monotonic() < ready_deadline:
            try:
                with _urllib_req.urlopen(f"http://127.0.0.1:{api_port}/v3/paths/list", timeout=1.0) as resp:
                    payload = _json.loads(resp.read().decode("utf-8"))
                ready_names = {
                    str(item.get("name") or "")
                    for item in (payload.get("items") or [])
                    if item.get("ready")
                }
                if expected_names.issubset(ready_names):
                    break
            except Exception:
                pass
            await asyncio.sleep(0.25)
        await asyncio.sleep(0.5)

    bus = FrameBus()
    stats = StatsConsumer()
    observer = _BenchmarkObserverConsumer()
    preview = PreviewConsumer(
        has_subscribers=lambda _cid: True,
        on_preview_frame=lambda _cid, _m, _b: asyncio.sleep(0),  # type: ignore[arg-type,return-value]
        jpeg_quality=80,
    )
    bus.register_consumer(stats)
    bus.register_consumer(observer)
    bus.register_consumer(preview)
    await bus.start()

    mob_gw = _SyntheticMobileGateway()
    sm = StreamManager(
        config=IngestConfig(
            max_concurrent=max(4, streams),
            default_sample_fps=sample_fps,
            recorded_credits=8,
            child_stop_timeout_seconds=3.0,
        ),
        frame_bus=bus,
        stats_consumer=stats,
        mobile_gateway=mob_gw,  # type: ignore[arg-type]
    )

    stop_evt = asyncio.Event()
    mobile_tasks: list[asyncio.Task[Any]] = []
    specs: list[tuple[int, str, str, str]] = []

    try:
        if worst_case_rtsp:
            for idx in range(1, streams + 1):
                specs.append((idx, f"BENCH-RTSP-{idx}", "CCTV", "LIVE"))
        else:
            # Compose requested stream mix:
            # streams=1 -> RTSP 1080p 15fps (or recorded fallback if no mediamtx)
            # streams=2 -> RTSP 1080p 15fps + 1080p Recorded
            # streams=4 -> RTSP 1080p 15fps + 1080p Recorded + Synthetic Mobile LIVE (15fps) + Mobile Recorded 1080p
            if 1 in rtsp_urls:
                specs.append((1, "BENCH-RTSP-1", "CCTV", "LIVE"))
            else:
                specs.append((1, "BENCH-REC-1", "CCTV", "RECORDED"))

            if streams >= 2:
                specs.append((2, "BENCH-REC-2", "CCTV", "RECORDED"))
            if streams >= 3:
                specs.append((3, "BENCH-MOB-LIVE", "MOBILE", "LIVE"))
            if streams >= 4:
                specs.append((4, "BENCH-MOB-REC", "MOBILE", "RECORDED"))

        for cid, code, stype, smode in specs:
            if stype == "MOBILE" and smode == "LIVE":
                mob_gw.register(cid)
                mob_gw.push_frame(cid, 1)
                mobile_tasks.append(asyncio.create_task(_drive_mobile_publisher(mob_gw, cid, stop_evt, fps=15.0)))
                await sm.start_session(
                    camera_id=cid,
                    camera_code=code,
                    source_type=stype,
                    source_mode=smode,
                    session_id=f"bench-{tag}-{cid}",
                    started_by=1,
                    started_at_utc=datetime.now(timezone.utc),
                    sample_fps=sample_fps,
                    max_frame_side=960,
                )
            elif stype == "CCTV" and smode == "LIVE":
                await sm.start_session(
                    camera_id=cid,
                    camera_code=code,
                    source_type=stype,
                    source_mode=smode,
                    session_id=f"bench-{tag}-{cid}",
                    started_by=1,
                    started_at_utc=datetime.now(timezone.utc),
                    sample_fps=sample_fps,
                    max_frame_side=960,
                    protocol="RTSP",
                    url=rtsp_urls[cid],
                )
            else:
                await sm.start_session(
                    camera_id=cid,
                    camera_code=code,
                    source_type=stype,
                    source_mode=smode,
                    session_id=f"bench-{tag}-{cid}",
                    started_by=1,
                    started_at_utc=datetime.now(timezone.utc),
                    sample_fps=sample_fps,
                    max_frame_side=960,
                    playback_speed=1.0,
                    recording_time_unknown=True,
                    file_path=str(rec_clip_60s),
                )

        parent_proc = psutil.Process()
        proc_cpu_trackers: dict[int, psutil.Process] = {parent_proc.pid: parent_proc}
        parent_proc.cpu_percent(None)

        lag_samples: list[float] = []
        lag_task = asyncio.create_task(_measure_event_loop_lag(stop_evt, lag_samples))

        rss_samples_mb: list[float] = []
        cpu_samples_pct: list[float] = []

        t_start = time.monotonic()
        deadline = t_start + duration_seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(1.0)
            active_procs: list[psutil.Process] = [parent_proc]
            for child in parent_proc.children(recursive=True):
                if child.pid in excluded_pids:
                    continue
                if child.pid not in proc_cpu_trackers:
                    proc_cpu_trackers[child.pid] = child
                    try:
                        child.cpu_percent(None)
                    except psutil.Error:
                        pass
                active_procs.append(proc_cpu_trackers[child.pid])

            total_rss = 0.0
            total_cpu = 0.0
            for pr in active_procs:
                try:
                    total_rss += pr.memory_info().rss / (1024 * 1024)
                    total_cpu += pr.cpu_percent(None)
                except psutil.Error:
                    pass
            rss_samples_mb.append(total_rss)
            cpu_samples_pct.append(total_cpu)

        elapsed = time.monotonic() - t_start
        drops_before_stop = {
            cid: sm.get_camera_processing_summary(cid)["frames_dropped"] for cid, _, _, _ in specs
        }

        stop_evt.set()
        await lag_task
        if mobile_tasks:
            await asyncio.gather(*mobile_tasks, return_exceptions=True)

        await sm.stop_all(reason="benchmark_complete")
        await asyncio.sleep(0.25)

        leftover = [
            c.pid
            for c in parent_proc.children(recursive=True)
            if c.pid not in excluded_pids and c.is_running()
        ]

        per_source = []
        for cid, code, stype, smode in specs:
            cnt = observer.counts.get(cid, 0)
            span = (observer.last_ts[cid] - observer.first_ts[cid]) if cnt >= 2 else elapsed
            emitted_fps = round((cnt - 1) / max(0.5, span), 2) if cnt >= 2 else round(cnt / max(0.5, elapsed), 2)
            lats = sorted(observer.latencies_ms.get(cid, []))
            per_source.append(
                {
                    "camera_id": cid,
                    "code": code,
                    "type": f"{stype}/{smode}",
                    "target_fps": sample_fps,
                    "emitted_frames": cnt,
                    "emitted_fps": emitted_fps,
                    "frames_dropped": drops_before_stop.get(cid, 0),
                    "latency_p50_ms": round(_quantile(lats, 0.50), 2),
                    "latency_p95_ms": round(_quantile(lats, 0.95), 2),
                }
            )

        sorted_lag = sorted(lag_samples)
        return {
            "streams": streams,
            "duration_s": round(elapsed, 2),
            "per_source": per_source,
            "cpu_avg_pct": round(sum(cpu_samples_pct) / max(1, len(cpu_samples_pct)), 1),
            "cpu_peak_pct": round(max(cpu_samples_pct) if cpu_samples_pct else 0.0, 1),
            "rss_avg_mb": round(sum(rss_samples_mb) / max(1, len(rss_samples_mb)), 1),
            "rss_peak_mb": round(max(rss_samples_mb) if rss_samples_mb else 0.0, 1),
            "loop_lag_p50_ms": round(_quantile(sorted_lag, 0.50), 2),
            "loop_lag_p95_ms": round(_quantile(sorted_lag, 0.95), 2),
            "loop_lag_max_ms": round(max(sorted_lag) if sorted_lag else 0.0, 2),
            "preview_jpegs_encoded": preview.encoded_count,
            "leftover_worker_pids": leftover,
        }
    finally:
        stop_evt.set()
        for pub in ff_pub_procs:
            try:
                pub.terminate()
                pub.wait(timeout=4)
            except Exception:
                pass
        if mtx_proc is not None:
            try:
                mtx_proc.terminate()
                mtx_proc.wait(timeout=4)
            except Exception:
                pass


def _print_result(label: str, res: dict[str, Any]) -> None:
    print(f"\n=== Scenario: {label} x {res['duration_s']}s ===")
    print(
        f"Parent+Children CPU: avg={res['cpu_avg_pct']}% peak={res['cpu_peak_pct']}% | "
        f"RSS RAM: avg={res['rss_avg_mb']} MB peak={res['rss_peak_mb']} MB"
    )
    print(
        f"Event-loop lag (ms): p50={res['loop_lag_p50_ms']} p95={res['loop_lag_p95_ms']} max={res['loop_lag_max_ms']} | "
        f"Preview JPEGs={res['preview_jpegs_encoded']} | Leftover child PIDs={res['leftover_worker_pids']}"
    )
    print(
        f"{'Source':<16} {'Type':<16} {'Target':>7} {'Emitted':>8} {'Frames':>7} {'Drops':>6} {'Lat p50(ms)':>12} {'Lat p95(ms)':>12}"
    )
    for row in res["per_source"]:
        print(
            f"{row['code']:<16} {row['type']:<16} {row['target_fps']:>7.2f} {row['emitted_fps']:>8.2f} "
            f"{row['emitted_frames']:>7d} {row['frames_dropped']:>6d} {row['latency_p50_ms']:>12.2f} {row['latency_p95_ms']:>12.2f}"
        )


async def run_suite(
    scenarios: list[int],
    duration_seconds: float,
    sample_fps: float,
    *,
    worst_case_rtsp: bool = False,
) -> int:
    ff_bin = find_executable("ffmpeg")
    if not ff_bin:
        print("ERROR: ffmpeg not found")
        return 1
    mtx_bin = _find_mediamtx()
    print(
        "Note: Streams used in this benchmark are synthetic/local files and MediaMTX RTSP relays, NOT real physical CCTV cameras. "
        "Mobile LIVE path uses _SyntheticMobileGateway pushing 640x480 _FakeMobAvFrame at 15fps into LatestFrameSlot (bypassing WebRTC DTLS/VP8 decode)."
    )
    print("Latency metric definition: (packet.received_at - packet.read_at) in ms (child decode completion / mobile slot grab -> parent FrameBus publish).")
    print(f"ffmpeg: {ff_bin}")
    print(f"mediamtx: {mtx_bin or 'NOT FOUND (fallback to local recorded only)'}")

    tmp_dir = Path(tempfile.mkdtemp(prefix="publivex_load_"))
    try:
        if worst_case_rtsp:
            res = await run_scenario(
                streams=4,
                duration_seconds=duration_seconds,
                sample_fps=sample_fps,
                ff_bin=ff_bin,
                mtx_bin=mtx_bin,
                tmp_dir=tmp_dir,
                worst_case_rtsp=True,
            )
            _print_result("4 x 1080p@15fps RTSP via MediaMTX (worst-case)", res)
            assert len(res["leftover_worker_pids"]) == 0
            assert all(r["emitted_frames"] > 0 for r in res["per_source"])
        else:
            for count in scenarios:
                res = await run_scenario(
                    streams=count,
                    duration_seconds=duration_seconds,
                    sample_fps=sample_fps,
                    ff_bin=ff_bin,
                    mtx_bin=mtx_bin,
                    tmp_dir=tmp_dir,
                    worst_case_rtsp=False,
                )
                _print_result(f"{count} simultaneous source(s)", res)
                assert len(res["leftover_worker_pids"]) == 0
                assert all(r["emitted_frames"] > 0 for r in res["per_source"])
        return 0
    finally:
        for p in tmp_dir.glob("*"):
            p.unlink(missing_ok=True)
        tmp_dir.rmdir()


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 5 ingestion load benchmark")
    parser.add_argument("--scenarios", nargs="+", type=int, default=[1, 2, 4])
    parser.add_argument("--duration", type=float, default=60.0)
    parser.add_argument("--fps", type=float, default=2.0)
    parser.add_argument("--worst-case-rtsp", action="store_true", help="Run 4 x 1080p@15fps RTSP streams via MediaMTX")
    args = parser.parse_args()
    return asyncio.run(
        run_suite(args.scenarios, args.duration, args.fps, worst_case_rtsp=bool(args.worst_case_rtsp))
    )


if __name__ == "__main__":
    raise SystemExit(main())
