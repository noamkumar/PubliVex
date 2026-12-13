"""Hardware capability probing and adaptive execution profiles for PubliVex AI inference."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import logging
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any, Literal

logger = logging.getLogger(__name__)

RuntimeProfileName = Literal["performance", "balanced", "low_resource"]
VALID_RUNTIME_PROFILES = {"auto", "performance", "balanced", "low_resource"}


@dataclass(frozen=True, slots=True)
class HardwareSnapshot:
    cpu_logical: int
    cpu_physical: int
    cpu_percent: float
    ram_total_gb: float
    ram_available_gb: float
    ram_percent: float
    ort_version: str | None
    available_providers: tuple[str, ...]
    preferred_device: str
    gpu_name: str | None
    gpu_util_pct: float | None
    gpu_vram_used_mb: float | None
    gpu_vram_total_mb: float | None
    sampled_at_mono: float

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["available_providers"] = list(self.available_providers)
        return d


@dataclass(frozen=True, slots=True)
class AdaptiveProfileSpec:
    profile: RuntimeProfileName
    det_size_cap: int
    max_frame_side_cap: int
    recommended_sample_fps: float
    max_faces_per_frame: int
    multi_scale_enabled: bool
    gate_idle_seconds: float
    reid_interval_seconds: float
    motion_burst_scale: float
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class HardwareMonitor:
    """Thread-safe TTL-cached reader for CPU, RAM, ORT providers, and optional GPU telemetry."""

    def __init__(self, *, ttl_seconds: float = 3.0) -> None:
        self._ttl_seconds = max(0.5, float(ttl_seconds))
        self._lock = threading.Lock()
        self._static_init = False
        self._cpu_logical = max(1, int(os.cpu_count() or 4))
        self._cpu_physical = self._cpu_logical
        self._ram_total_gb = 8.0
        self._ort_version: str | None = None
        self._providers: tuple[str, ...] = ()
        self._has_nvidia_smi = False
        self._last_snap: HardwareSnapshot | None = None

    def _init_static(self) -> None:
        if self._static_init:
            return
        self._cpu_logical = max(1, int(os.cpu_count() or 4))
        try:
            import psutil  # noqa: PLC0415

            phys = psutil.cpu_count(logical=False)
            self._cpu_physical = max(1, int(phys or self._cpu_logical))
            vm = psutil.virtual_memory()
            self._ram_total_gb = round(float(vm.total) / (1024.0 ** 3), 2)
            # Prime cpu_percent baseline so subsequent interval=None calls are meaningful
            psutil.cpu_percent(interval=None)
        except Exception:
            self._cpu_physical = max(1, self._cpu_logical // 2 or 1)
            self._ram_total_gb = 8.0

        try:
            import onnxruntime as ort  # noqa: PLC0415

            self._ort_version = str(getattr(ort, "__version__", "") or "") or None
            self._providers = tuple(str(p) for p in ort.get_available_providers())
        except Exception:
            self._ort_version = None
            self._providers = ()

        self._has_nvidia_smi = bool(shutil.which("nvidia-smi"))
        self._static_init = True

    def _read_nvidia_metrics(self) -> tuple[str | None, float | None, float | None, float | None]:
        if not self._has_nvidia_smi or os.environ.get("TESTING") == "1":
            return None, None, None, None
        try:
            proc = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=0.75,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return None, None, None, None
            line = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 4:
                return None, None, None, None

            def _to_float(raw: str) -> float | None:
                try:
                    return round(float(raw), 1)
                except ValueError:
                    return None

            return parts[0] or None, _to_float(parts[1]), _to_float(parts[2]), _to_float(parts[3])
        except Exception:
            return None, None, None, None

    def snapshot(self, *, force_refresh: bool = False) -> HardwareSnapshot:
        now = time.monotonic()
        with self._lock:
            self._init_static()
            if (
                not force_refresh
                and self._last_snap is not None
                and (now - self._last_snap.sampled_at_mono) < self._ttl_seconds
            ):
                return self._last_snap

            cpu_pct = 0.0
            ram_avail_gb = self._ram_total_gb * 0.5
            ram_pct = 50.0
            try:
                import psutil  # noqa: PLC0415

                cpu_pct = round(float(psutil.cpu_percent(interval=None)), 1)
                vm = psutil.virtual_memory()
                ram_avail_gb = round(float(vm.available) / (1024.0 ** 3), 2)
                ram_pct = round(float(vm.percent), 1)
            except Exception:
                pass

            if "CUDAExecutionProvider" in self._providers:
                pref_dev = "cuda"
            elif "DmlExecutionProvider" in self._providers:
                pref_dev = "directml"
            else:
                pref_dev = "cpu"

            gpu_name, gpu_util, vram_used, vram_total = self._read_nvidia_metrics()
            if gpu_name is None and pref_dev == "directml":
                gpu_name = "DirectML Adapter"

            snap = HardwareSnapshot(
                cpu_logical=self._cpu_logical,
                cpu_physical=self._cpu_physical,
                cpu_percent=cpu_pct,
                ram_total_gb=self._ram_total_gb,
                ram_available_gb=ram_avail_gb,
                ram_percent=ram_pct,
                ort_version=self._ort_version,
                available_providers=self._providers,
                preferred_device=pref_dev,
                gpu_name=gpu_name,
                gpu_util_pct=gpu_util,
                gpu_vram_used_mb=vram_used,
                gpu_vram_total_mb=vram_total,
                sampled_at_mono=now,
            )
            self._last_snap = snap
            return snap


_DEFAULT_MONITOR = HardwareMonitor()


def get_hardware_snapshot(*, force_refresh: bool = False) -> HardwareSnapshot:
    return _DEFAULT_MONITOR.snapshot(force_refresh=force_refresh)


def resolve_auto_worker_count(
    configured_workers: int,
    *,
    device: str,
    cpu_logical: int | None = None,
    total_ram_gb: float | None = None,
) -> int:
    """Resolve inference worker process count without loading duplicate GPU/low-RAM model copies."""
    if int(configured_workers) > 0:
        return max(1, min(4, int(configured_workers)))

    dev = (device or "cpu").strip().lower()
    if dev in {"cuda", "directml", "dml"}:
        # Single GPU worker avoids duplicate VRAM model copies and serializes device kernels cleanly.
        return 1

    cpus = int(cpu_logical or os.cpu_count() or 4)
    ram_gb = float(total_ram_gb if total_ram_gb is not None else 8.0)
    if cpus <= 4 or ram_gb < 6.0:
        return 1
    if cpus >= 8 and ram_gb >= 8.0:
        return 2
    return 1


def compute_ort_thread_budget(
    *,
    device: str,
    worker_count: int,
    cpu_logical: int | None = None,
    cpu_physical: int | None = None,
    configured_intra: int = 0,
    configured_inter: int = 0,
) -> tuple[int, int]:
    """Allocate ONNX Runtime intra/inter threads balanced for physical cores and worker count."""
    intra = max(0, int(configured_intra))
    inter = max(0, int(configured_inter))
    dev = (device or "cpu").strip().lower()
    if dev != "cpu":
        return intra, inter

    phys = max(1, int(cpu_physical or ((cpu_logical or os.cpu_count() or 4) // 2) or 1))
    workers = max(1, int(worker_count))
    if intra == 0:
        # Keep total ORT threads within fast performance-core budget (~4) so concurrent workers avoid cache/E-core thrashing.
        intra = max(1, min(4, phys) // workers) if workers > 1 else max(1, min(4, phys))
    if inter == 0:
        inter = 1
    return intra, inter


def resolve_runtime_profile(
    *,
    requested_profile: str = "auto",
    device: str,
    cpu_logical: int,
    total_ram_gb: float,
    available_ram_gb: float,
    cpu_percent: float,
    ram_percent: float,
    active_cameras: int = 0,
    engine_p50_ms: float = 0.0,
) -> AdaptiveProfileSpec:
    """Select Performance / Balanced / Low Resource execution profile from real hardware and load."""
    req = (requested_profile or "auto").strip().lower()
    dev = (device or "cpu").strip().lower()
    cams = max(0, int(active_cameras))
    is_gpu = dev in {"cuda", "directml"}

    chosen: RuntimeProfileName
    reason: str
    if req in {"performance", "balanced", "low_resource"}:
        chosen = req  # type: ignore[assignment]
        reason = f"configured={req}"
    else:
        overloaded = (
            total_ram_gb < 6.0
            or available_ram_gb < 1.2
            or ram_percent >= 88.0
            or cpu_percent >= 88.0
            or (not is_gpu and cpu_logical <= 4)
            or (not is_gpu and cams >= 3)
            or (engine_p50_ms > 320.0 and cams >= 2)
        )
        high_perf = (
            is_gpu
            and total_ram_gb >= 8.0
            and available_ram_gb >= 1.5
            and cams <= 2
            and cpu_percent < 82.0
            and ram_percent < 85.0
            and (engine_p50_ms <= 0.0 or engine_p50_ms < 140.0)
        ) or (
            not is_gpu
            and cpu_logical >= 12
            and total_ram_gb >= 12.0
            and available_ram_gb >= 2.5
            and cams <= 1
            and cpu_percent < 72.0
            and (engine_p50_ms <= 0.0 or engine_p50_ms < 220.0)
        )
        if overloaded:
            chosen = "low_resource"
            reason = (
                f"constrained(device={dev},ram={total_ram_gb:.1f}GB,avail={available_ram_gb:.1f}GB,"
                f"cpu%={cpu_percent:.0f},cams={cams},p50={engine_p50_ms:.0f}ms)"
            )
        elif high_perf:
            chosen = "performance"
            reason = f"capable(device={dev},cores={cpu_logical},ram={total_ram_gb:.1f}GB,cams={cams})"
        else:
            chosen = "balanced"
            reason = f"standard(device={dev},cores={cpu_logical},ram={total_ram_gb:.1f}GB,cams={cams})"

    if chosen == "performance":
        rec_fps = 5.0 if (is_gpu and cams <= 2) else (4.0 if is_gpu else 3.0)
        return AdaptiveProfileSpec(
            profile="performance",
            det_size_cap=960 if is_gpu else 800,
            max_frame_side_cap=1920 if is_gpu else 1280,
            recommended_sample_fps=rec_fps,
            max_faces_per_frame=20,
            multi_scale_enabled=True,
            gate_idle_seconds=1.2,
            reid_interval_seconds=2.0,
            motion_burst_scale=1.5 if is_gpu else 1.0,
            reason=reason,
        )

    if chosen == "balanced":
        rec_fps = 3.0 if cams <= 2 else 2.0
        return AdaptiveProfileSpec(
            profile="balanced",
            det_size_cap=640,
            max_frame_side_cap=1280,
            recommended_sample_fps=rec_fps,
            max_faces_per_frame=16,
            multi_scale_enabled=(cams <= 2),
            gate_idle_seconds=1.0,
            reid_interval_seconds=2.5,
            motion_burst_scale=1.0,
            reason=reason,
        )

    rec_fps = 1.5 if cams <= 2 else 1.0
    return AdaptiveProfileSpec(
        profile="low_resource",
        det_size_cap=480,
        max_frame_side_cap=960,
        recommended_sample_fps=rec_fps,
        max_faces_per_frame=10,
        multi_scale_enabled=False,
        gate_idle_seconds=0.8,
        reid_interval_seconds=3.0,
        motion_burst_scale=0.5,
        reason=reason,
    )
