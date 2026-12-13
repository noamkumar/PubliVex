from __future__ import annotations

from dataclasses import dataclass
import logging
import multiprocessing
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable

import numpy as np

from ai_engine.feature_extraction.color import rgb_to_bgr
from ai_engine.feature_extraction.pipeline import QualityThresholds, run_face_pipeline, run_frame_analysis

logger = logging.getLogger(__name__)


class FaceEngineError(Exception):
    """Raised when the isolated face inference worker cannot serve a request."""

    def __init__(self, code: str, message: str, *, http_status: int = 503) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


@dataclass(frozen=True, slots=True)
class FaceEngineConfig:
    model_name: str = "buffalo_l"
    model_dir: str = "./models"
    device: str = "auto"  # auto | cpu | cuda | directml
    det_size: int = 640
    min_det_score: float = 0.70
    job_timeout_seconds: float = 30.0
    max_pending_jobs: int = 4
    preload: bool = False
    workers: int = 0  # 0 = hardware-aware auto (1 on GPU / <=4 cores, 2 on multi-core CPU)
    ort_intra_op_threads: int = 0
    ort_inter_op_threads: int = 0
    allow_cpu_fallback: bool = True


class FakeFaceEngine:
    """Deterministic test-only face engine. Refuses to initialize unless TESTING=1."""

    def __init__(
        self,
        *,
        handler: Callable[[np.ndarray], dict[str, Any]] | None = None,
        ocr_handler: Callable[[np.ndarray, Any, str, str], dict[str, Any]] | None = None,
        dimension: int = 512,
        model_name: str = "buffalo_l/w600k_r50",
        model_version: str = "buffalo_l-fake00000001",
        detector_name: str = "buffalo_l/det_10g",
        detector_version: str = "buffalo_l-fakedet0001",
        fail_load_message: str | None = None,
    ) -> None:
        if os.environ.get("TESTING") != "1":
            raise RuntimeError("FakeFaceEngine refuses to load unless TESTING=1.")
        self._handler = handler
        self._ocr_handler = ocr_handler
        self.dimension = int(dimension)
        self.model_name = model_name
        self.model_version = model_version
        self.detector_name = detector_name
        self.detector_version = detector_version
        self.fail_load_message = fail_load_message
        self.loaded = False

    def load(self) -> dict[str, Any]:
        if os.environ.get("TESTING") != "1":
            raise RuntimeError("FakeFaceEngine refuses to load unless TESTING=1.")
        if self.fail_load_message:
            raise FaceEngineError("ENGINE_UNAVAILABLE", self.fail_load_message, http_status=503)
        self.loaded = True
        return {
            "state": "ready",
            "model_name": self.model_name,
            "model_version": self.model_version,
            "dimension": self.dimension,
            "detector_name": self.detector_name,
            "detector_version": self.detector_version,
            "device": "cpu",
            "providers_in_use": ["CPUExecutionProvider"],
            "last_error": None,
        }

    def analyze(self, bgr_image: np.ndarray, thresholds: QualityThresholds) -> dict[str, Any]:
        if not self.loaded:
            self.load()

        from ai_engine.face_detection.detector import DetectedFace

        spec = self._handler(bgr_image) if self._handler is not None else {}
        if "raise_error" in spec:
            err = spec["raise_error"]
            raise err

        raw_faces = spec.get("faces")
        if raw_faces is None:
            # Default: centered clear face
            h, w = bgr_image.shape[:2]
            cx, cy = w / 2.0, h / 2.0
            raw_faces = [
                {
                    "bbox": (cx - 70, cy - 70, cx + 70, cy + 70),
                    "det_score": 0.92,
                    "landmarks": [
                        (cx - 24, cy - 20),
                        (cx + 24, cy - 20),
                        (cx, cy + 4),
                        (cx - 20, cy + 32),
                        (cx + 20, cy + 32),
                    ],
                }
            ]

        detected: list[DetectedFace] = []
        for f in raw_faces:
            x1, y1, x2, y2 = f["bbox"]
            bw, bh = max(0.0, x2 - x1), max(0.0, y2 - y1)
            detected.append(
                DetectedFace(
                    bbox=(float(x1), float(y1), float(x2), float(y2)),
                    det_score=float(f["det_score"]),
                    landmarks=[(float(px), float(py)) for px, py in f["landmarks"]],
                    face_px=min(bw, bh),
                    area=bw * bh,
                )
            )
        detected.sort(key=lambda item: item.area, reverse=True)

        class _FakeDet:
            @staticmethod
            def detect(_img: np.ndarray) -> list[DetectedFace]:
                return detected

        forced_vec = spec.get("embedding")
        forced_crop = spec.get("aligned_bgr")
        default_dim = self.dimension

        class _FakeRec:
            @staticmethod
            def align_only(img: np.ndarray, _landmarks: list[tuple[float, float]]) -> np.ndarray:
                if forced_crop is not None:
                    return forced_crop
                # Preserve pixel sharpness/brightness from center crop
                import cv2

                return cv2.resize(img, (112, 112), interpolation=cv2.INTER_AREA)

            @staticmethod
            def align_and_extract(img: np.ndarray, landmarks: list[tuple[float, float]]) -> tuple[np.ndarray, np.ndarray]:
                crop = _FakeRec.align_only(img, landmarks)
                if forced_vec is not None:
                    return crop, np.asarray(forced_vec, dtype=np.float32)
                vec = np.zeros(default_dim, dtype=np.float32)
                vec[0] = 0.8
                vec[1] = 0.6
                return crop, vec

        meta = {
            "model_name": spec.get("model_name", self.model_name),
            "model_version": spec.get("model_version", self.model_version),
            "dimension": int(spec.get("dimension", self.dimension)),
            "detector_name": spec.get("detector_name", self.detector_name),
            "detector_version": spec.get("detector_version", self.detector_version),
            "device": "cpu",
            "providers_in_use": ["CPUExecutionProvider"],
        }
        return run_face_pipeline(
            bgr_image=bgr_image,
            detector=_FakeDet(),
            recognizer=_FakeRec(),
            thresholds=thresholds,
            model_meta=meta,
        )

    def analyze_frame(
        self,
        bgr_image: np.ndarray,
        *,
        det_size: int = 640,
        det_thresh: float | None = None,
        max_faces: int = 20,
        reid_skip_boxes: list[tuple[float, float, float, float]] | None = None,
        multi_scale: bool = False,
        multi_scale_mode: str = "empty_or_small",
        embed_min_det_score: float | None = None,
        embed_min_face_px: int | None = None,
    ) -> dict[str, Any]:
        if not self.loaded:
            self.load()

        from ai_engine.face_detection.detector import DetectedFace

        spec = self._handler(bgr_image) if self._handler is not None else {}
        if "raise_error" in spec:
            raise spec["raise_error"]

        raw_faces = spec.get("faces")
        if raw_faces is None:
            h, w = bgr_image.shape[:2]
            cx, cy = w / 2.0, h / 2.0
            raw_faces = [
                {
                    "bbox": (cx - 70, cy - 70, cx + 70, cy + 70),
                    "det_score": 0.92,
                    "landmarks": [
                        (cx - 24, cy - 20),
                        (cx + 24, cy - 20),
                        (cx, cy + 4),
                        (cx - 20, cy + 32),
                        (cx + 20, cy + 32),
                    ],
                }
            ]

        detected: list[DetectedFace] = []
        vecs_by_key: dict[tuple[float, float, float, float], np.ndarray] = {}
        default_dim = int(spec.get("dimension", self.dimension))
        default_vec = spec.get("embedding")
        for f in raw_faces:
            x1, y1, x2, y2 = f["bbox"]
            bw, bh = max(0.0, x2 - x1), max(0.0, y2 - y1)
            bbox_t = (float(x1), float(y1), float(x2), float(y2))
            detected.append(
                DetectedFace(
                    bbox=bbox_t,
                    det_score=float(f["det_score"]),
                    landmarks=[(float(px), float(py)) for px, py in f["landmarks"]],
                    face_px=min(bw, bh),
                    area=bw * bh,
                )
            )
            f_vec = f.get("embedding", default_vec)
            if f_vec is not None:
                vecs_by_key[bbox_t] = np.asarray(f_vec, dtype=np.float32)

        detected.sort(key=lambda item: item.area, reverse=True)

        class _FakeDet:
            @staticmethod
            def detect(
                _img: np.ndarray,
                *,
                input_size: tuple[int, int] | None = None,
                det_thresh: float | None = None,
            ) -> list[DetectedFace]:
                _ = (input_size, det_thresh)
                return detected

        class _FakeRec:
            @staticmethod
            def align_and_extract(img: np.ndarray, landmarks: list[tuple[float, float]]) -> tuple[np.ndarray, np.ndarray]:
                import cv2

                crop = cv2.resize(img, (112, 112), interpolation=cv2.INTER_AREA)
                if vecs_by_key:
                    # Match closest landmark centroid to bbox
                    lx = sum(p[0] for p in landmarks) / max(len(landmarks), 1)
                    ly = sum(p[1] for p in landmarks) / max(len(landmarks), 1)
                    best_b = min(
                        vecs_by_key.keys(),
                        key=lambda b: ((b[0] + b[2]) / 2.0 - lx) ** 2 + ((b[1] + b[3]) / 2.0 - ly) ** 2,
                    )
                    return crop, vecs_by_key[best_b]
                vec = np.zeros(default_dim, dtype=np.float32)
                vec[0] = 0.8
                vec[1] = 0.6
                return crop, vec

        meta = {
            "model_name": spec.get("model_name", self.model_name),
            "model_version": spec.get("model_version", self.model_version),
            "dimension": default_dim,
            "detector_name": spec.get("detector_name", self.detector_name),
            "detector_version": spec.get("detector_version", self.detector_version),
            "device": "cpu",
            "providers_in_use": ["CPUExecutionProvider"],
        }
        out = run_frame_analysis(
            bgr_image=bgr_image,
            detector=_FakeDet(),
            recognizer=_FakeRec(),
            model_meta=meta,
            det_size=det_size,
            det_thresh=det_thresh,
            max_faces=max_faces,
            reid_skip_boxes=reid_skip_boxes,
            multi_scale=multi_scale,
            multi_scale_mode=multi_scale_mode,
            embed_min_det_score=embed_min_det_score,
            embed_min_face_px=embed_min_face_px,
        )
        if spec.get("alignment_spec") is not None:
            out["engine"]["alignment_spec"] = spec["alignment_spec"]
        if spec.get("embedding_normalization") is not None:
            out["engine"]["embedding_normalization"] = spec["embedding_normalization"]
        return out


def _select_providers(device: str, available: list[str]) -> tuple[list[str], str, int]:
    mode = (device or "auto").lower()
    has_cuda = "CUDAExecutionProvider" in available
    has_dml = "DmlExecutionProvider" in available
    if mode == "cpu":
        return ["CPUExecutionProvider"], "cpu", -1
    if mode == "cuda":
        if not has_cuda:
            raise RuntimeError("FACE_DEVICE=cuda requested, but CUDAExecutionProvider is unavailable in onnxruntime.")
        return ["CUDAExecutionProvider", "CPUExecutionProvider"], "cuda", 0
    if mode in {"directml", "dml"}:
        if not has_dml:
            raise RuntimeError("FACE_DEVICE=directml requested, but DmlExecutionProvider is unavailable in onnxruntime.")
        return ["DmlExecutionProvider", "CPUExecutionProvider"], "directml", 0
    if has_cuda:
        return ["CUDAExecutionProvider", "CPUExecutionProvider"], "cuda", 0
    if has_dml:
        return ["DmlExecutionProvider", "CPUExecutionProvider"], "directml", 0
    return ["CPUExecutionProvider"], "cpu", -1


def _collect_onnx_file_hashes(onnx_dir: Path) -> list[dict[str, Any]]:
    """Return [{name, size_bytes, sha256}] using a file-stat-keyed temp cache to skip repeat 340MB hashing."""
    import hashlib as _hl  # noqa: PLC0415
    import json as _json  # noqa: PLC0415
    import tempfile as _tmp  # noqa: PLC0415

    paths = sorted(onnx_dir.glob("*.onnx"))
    stats_key = [[p.name, int(p.stat().st_size), int(p.stat().st_mtime_ns)] for p in paths]
    cache_id = _hl.sha256(str(onnx_dir.resolve()).encode("utf-8")).hexdigest()[:12]
    cache_path = Path(_tmp.gettempdir()) / f"publivex_onnx_sha_{cache_id}.json"
    try:
        if cache_path.is_file():
            cached = _json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("key") == stats_key and isinstance(cached.get("files"), list):
                return list(cached["files"])
    except Exception:
        pass

    files: list[dict[str, Any]] = []
    for p in paths:
        h = _hl.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1048576), b""):
                h.update(chunk)
        files.append(
            {
                "name": p.name,
                "size_bytes": int(p.stat().st_size),
                "sha256": h.hexdigest(),
            }
        )
    try:
        tmp_cache = cache_path.with_suffix(f".{os.getpid()}.tmp")
        tmp_cache.write_text(_json.dumps({"key": stats_key, "files": files}), encoding="utf-8")
        os.replace(tmp_cache, cache_path)
    except Exception:
        pass
    return files


def _init_models_for_provider(
    cfg: FaceEngineConfig,
    *,
    providers: list[str],
    selected_device: str,
    ctx_id: int,
    worker_count: int,
    hw_cpu_logical: int,
    hw_cpu_physical: int,
) -> tuple[Any, Any, dict[str, Any]]:
    import onnxruntime as ort
    from insightface.app import FaceAnalysis

    from ai_engine.cnn_model.recognizer import (
        ALIGNMENT_SPEC,
        ArcFaceRecognizerWrapper,
        EMBEDDING_NORMALIZATION,
        SIMILARITY_METRIC,
    )
    from ai_engine.face_detection.detector import SCRFDDetectorWrapper
    from ai_engine.hardware import compute_ort_thread_budget

    model_dir = Path(cfg.model_dir).expanduser()
    model_dir.mkdir(parents=True, exist_ok=True)
    direct_dir = model_dir / cfg.model_name
    load_target = str(direct_dir) if direct_dir.is_dir() else cfg.model_name

    intra_threads, inter_threads = compute_ort_thread_budget(
        device=selected_device,
        worker_count=worker_count,
        cpu_logical=hw_cpu_logical,
        cpu_physical=hw_cpu_physical,
        configured_intra=int(getattr(cfg, "ort_intra_op_threads", 0) or 0),
        configured_inter=int(getattr(cfg, "ort_inter_op_threads", 0) or 0),
    )
    face_kwargs: dict[str, Any] = {
        "name": load_target,
        "root": str(model_dir),
        "allowed_modules": ["detection", "recognition"],
        "providers": providers,
    }
    sess_options = ort.SessionOptions()
    # CPU suffers significant latency penalty on ORT_ENABLE_ALL layout reorders for ResNet50 (EXTENDED wins on load + embed).
    sess_options.graph_optimization_level = (
        ort.GraphOptimizationLevel.ORT_ENABLE_EXTENDED
        if selected_device == "cpu"
        else ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    )
    sess_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    if selected_device == "directml":
        # DirectML requires disabling memory pattern & parallel seq execution for stable multi-call GPU graphs.
        sess_options.enable_mem_pattern = False
    else:
        sess_options.enable_mem_pattern = True
    if intra_threads > 0:
        sess_options.intra_op_num_threads = intra_threads
    if inter_threads > 0:
        sess_options.inter_op_num_threads = inter_threads
    face_kwargs["sess_options"] = sess_options

    t_load0 = time.perf_counter()
    app = FaceAnalysis(**face_kwargs)
    # Decouple SCRFD initialization floor from enrollment quality rules so off-angle and distant faces reach tracking
    det_floor = min(0.22, max(0.15, float(cfg.min_det_score)))
    app.prepare(ctx_id=ctx_id, det_thresh=det_floor, det_size=(cfg.det_size, cfg.det_size))

    det_model = app.models.get("detection")
    rec_model = app.models.get("recognition")
    if det_model is None or rec_model is None:
        raise RuntimeError(
            f"Loaded pack '{cfg.model_name}' does not provide both detection and recognition ONNX modules."
        )

    detector = SCRFDDetectorWrapper(det_model, pack_name=cfg.model_name)
    recognizer = ArcFaceRecognizerWrapper(rec_model, pack_name=cfg.model_name)

    providers_in_use = recognizer.providers_in_use or detector.providers_in_use or providers
    actual_device = (
        "cuda"
        if "CUDAExecutionProvider" in providers_in_use
        else "directml"
        if "DmlExecutionProvider" in providers_in_use
        else "cpu"
    )

    # Execute lightweight kernel warmup inside provider init so GPU drivers & workspaces compile upfront.
    t_warm0 = time.perf_counter()
    dummy_det_side = 640 if actual_device in {"directml", "cuda"} else max(320, min(640, int(cfg.det_size or 640)))
    detector.detect(np.zeros((256, 256, 3), dtype=np.uint8), input_size=(dummy_det_side, dummy_det_side))
    if actual_device in {"directml", "cuda"}:
        # Pre-warm rectangular live & tile shapes once so first wide live/RTSP frames avoid shader compile stalls.
        detector.detect(np.zeros((256, 256, 3), dtype=np.uint8), input_size=(640, 384))
        detector.detect(np.zeros((256, 256, 3), dtype=np.uint8), input_size=(640, 480))
    try:
        from insightface.utils.face_align import norm_crop  # noqa: PLC0415

        _ = norm_crop(
            np.zeros((128, 128, 3), dtype=np.uint8),
            np.array([[38.0, 51.0], [73.0, 51.0], [56.0, 71.0], [41.0, 92.0], [70.0, 92.0]], dtype=np.float32),
            image_size=112,
        )
    except Exception:
        pass
    if hasattr(recognizer, "extract_aligned_batch"):
        batch_probe = recognizer.extract_aligned_batch([np.zeros((112, 112, 3), dtype=np.uint8)])
        if batch_probe and batch_probe[0][1] is not None:
            raise RuntimeError(f"Recognizer kernel check failed: {batch_probe[0][1]}")
    warmup_ms = round((time.perf_counter() - t_warm0) * 1000.0, 2)
    load_ms = round((time.perf_counter() - t_load0) * 1000.0, 2)

    onnx_dir = next(
        (d for d in (direct_dir, model_dir / "models" / cfg.model_name) if d.is_dir() and list(d.glob("*.onnx"))),
        None,
    )
    onnx_files = _collect_onnx_file_hashes(onnx_dir) if onnx_dir is not None else []

    meta = {
        "state": "ready",
        "model_name": recognizer.model_name,
        "model_version": recognizer.model_version,
        "dimension": recognizer.dimension,
        "detector_name": detector.detector_name,
        "detector_version": detector.detector_version,
        "alignment_spec": ALIGNMENT_SPEC,
        "embedding_normalization": EMBEDDING_NORMALIZATION,
        "similarity_metric": SIMILARITY_METRIC,
        "onnx_files": onnx_files,
        "device": actual_device,
        "providers_in_use": providers_in_use,
        "ort_intra_op_threads": intra_threads,
        "ort_inter_op_threads": inter_threads,
        "load_ms": load_ms,
        "warmup_ms": warmup_ms,
        "fallback_used": False,
        "fallback_reason": None,
        "last_error": None,
    }
    return detector, recognizer, meta


def _load_real_models(cfg: FaceEngineConfig) -> tuple[Any, Any, dict[str, Any]]:
    import onnxruntime as ort
    from ai_engine.hardware import get_hardware_snapshot

    hw = get_hardware_snapshot()
    avail = list(ort.get_available_providers())
    providers, selected_device, ctx_id = _select_providers(cfg.device, avail)
    worker_count = max(1, int(getattr(cfg, "workers", 1) or 1))
    allow_fallback = bool(getattr(cfg, "allow_cpu_fallback", True)) or (cfg.device or "auto").lower() == "auto"

    try:
        return _init_models_for_provider(
            cfg,
            providers=providers,
            selected_device=selected_device,
            ctx_id=ctx_id,
            worker_count=worker_count,
            hw_cpu_logical=hw.cpu_logical,
            hw_cpu_physical=hw.cpu_physical,
        )
    except Exception as exc:
        if selected_device != "cpu" and allow_fallback and "CPUExecutionProvider" in avail:
            reason = f"{selected_device} init/warmup failed ({type(exc).__name__}: {str(exc)[:140]})"
            logger.warning("Falling back to CPUExecutionProvider: %s", reason)
            detector, recognizer, meta = _init_models_for_provider(
                cfg,
                providers=["CPUExecutionProvider"],
                selected_device="cpu",
                ctx_id=-1,
                worker_count=worker_count,
                hw_cpu_logical=hw.cpu_logical,
                hw_cpu_physical=hw.cpu_physical,
            )
            meta["fallback_used"] = True
            meta["fallback_reason"] = reason
            return detector, recognizer, meta
        raise


def _worker_main(conn: Any, cfg_dict: dict[str, Any]) -> None:
    """Subprocess entrypoint for spawned InsightFace/ONNX Runtime inference worker."""
    cfg = FaceEngineConfig(**cfg_dict)
    detector = None
    recognizer = None
    meta: dict[str, Any] | None = None

    def _ensure_loaded() -> dict[str, Any]:
        nonlocal detector, recognizer, meta
        if detector is not None and recognizer is not None and meta is not None:
            return meta
        detector, recognizer, meta = _load_real_models(cfg)
        return meta

    try:
        while True:
            try:
                req = conn.recv()
            except EOFError:
                break
            cmd = req.get("cmd")
            if cmd == "shutdown":
                break
            try:
                if cmd == "warmup":
                    status_meta = _ensure_loaded()
                    conn.send({"ok": True, "status": status_meta})
                elif cmd == "analyze":
                    status_meta = _ensure_loaded()
                    bgr = np.frombuffer(req["bgr_bytes"], dtype=np.uint8).reshape(req["shape"])
                    thresholds = QualityThresholds(**req["thresholds"])
                    result = run_face_pipeline(
                        bgr_image=bgr,
                        detector=detector,
                        recognizer=recognizer,
                        thresholds=thresholds,
                        model_meta={k: v for k, v in status_meta.items() if k != "last_error" and k != "state"},
                    )
                    conn.send({"ok": True, "status": status_meta, "result": result})
                elif cmd == "analyze_frame":
                    status_meta = _ensure_loaded()
                    bgr = np.frombuffer(req["bgr_bytes"], dtype=np.uint8).reshape(req["shape"])
                    result = run_frame_analysis(
                        bgr_image=bgr,
                        detector=detector,
                        recognizer=recognizer,
                        model_meta={k: v for k, v in status_meta.items() if k != "last_error" and k != "state"},
                        det_size=req.get("det_size"),
                        det_thresh=req.get("det_thresh"),
                        max_faces=int(req.get("max_faces") or 20),
                        reid_skip_boxes=req.get("reid_skip_boxes"),
                        split_threshold=req.get("split_threshold"),
                        multi_scale=bool(req.get("multi_scale", False)),
                        multi_scale_mode=str(req.get("multi_scale_mode") or "empty_or_small"),
                        embed_min_det_score=req.get("embed_min_det_score"),
                        embed_min_face_px=req.get("embed_min_face_px"),
                    )
                    conn.send({"ok": True, "status": status_meta, "result": result})
                elif cmd == "embed_aligned_batch":
                    status_meta = _ensure_loaded()
                    t_emb0 = time.perf_counter()
                    crops = [
                        np.frombuffer(item["bgr_bytes"], dtype=np.uint8).reshape(item["shape"])
                        for item in req.get("crops", [])
                    ]
                    batch_out = recognizer.extract_aligned_batch(crops)
                    dim = int(status_meta["dimension"])
                    items_out = [
                        {
                            "embedding_bytes": vec.astype("<f4", copy=False).tobytes()
                            if vec is not None and err is None and vec.size == dim
                            else None,
                            "error": err,
                        }
                        for vec, err in batch_out
                    ]
                    conn.send(
                        {
                            "ok": True,
                            "status": status_meta,
                            "result": {
                                "items": items_out,
                                "embed_ms": round((time.perf_counter() - t_emb0) * 1000.0, 2),
                            },
                        }
                    )
                elif cmd == "embed_face_landmarks":
                    status_meta = _ensure_loaded()
                    t_emb0 = time.perf_counter()
                    bgr = np.frombuffer(req["bgr_bytes"], dtype=np.uint8).reshape(req["shape"])
                    landmarks_list = req.get("landmarks_list", [])
                    yaw_ratios = req.get("yaw_ratios", [])
                    dim = int(status_meta["dimension"])
                    align_jobs: list[tuple[int, bool, np.ndarray]] = []
                    per_face_err: dict[int, str] = {}
                    for fi, lm in enumerate(landmarks_list):
                        try:
                            aligned = recognizer.align_face(bgr, lm)
                            align_jobs.append((fi, False, aligned))
                            yaw_val = float(yaw_ratios[fi]) if fi < len(yaw_ratios) else 0.0
                            if yaw_val >= 0.22:
                                align_jobs.append((fi, True, np.ascontiguousarray(aligned[:, ::-1, :])))
                        except Exception as exc:
                            per_face_err[fi] = str(exc) or "Face alignment failed."
                    out_items = [
                        {
                            "embedding_bytes": None,
                            "flip_embedding_bytes": None,
                            "embedding_error": per_face_err.get(fi),
                        }
                        for fi in range(len(landmarks_list))
                    ]
                    if align_jobs:
                        batch_out = recognizer.extract_aligned_batch([c for _, _, c in align_jobs])
                        for (fi, is_flip, _c), (vec, err) in zip(align_jobs, batch_out):
                            if vec is not None and err is None and vec.size == dim:
                                b = vec.astype("<f4", copy=False).tobytes()
                                if is_flip:
                                    out_items[fi]["flip_embedding_bytes"] = b
                                else:
                                    out_items[fi]["embedding_bytes"] = b
                            elif not is_flip and err is not None:
                                out_items[fi]["embedding_error"] = err
                    conn.send(
                        {
                            "ok": True,
                            "status": status_meta,
                            "result": {
                                "items": out_items,
                                "embed_ms": round((time.perf_counter() - t_emb0) * 1000.0, 2),
                            },
                        }
                    )
                elif cmd == "ocr_region":
                    from ai_engine.ocr.clock_reader import get_ocr_info, read_timestamp_from_bgr

                    bgr = np.frombuffer(req["bgr_bytes"], dtype=np.uint8).reshape(req["shape"])
                    result = read_timestamp_from_bgr(
                        bgr,
                        roi_norm=req.get("roi_norm"),
                        date_format=str(req.get("date_format") or "auto"),
                        timezone_name=str(req.get("timezone_name") or "UTC"),
                    )
                    ocr_meta = get_ocr_info()
                    cur_meta = dict(meta) if meta is not None else {"state": "not_loaded"}
                    conn.send({"ok": True, "status": {**cur_meta, **ocr_meta}, "result": result})
                else:
                    conn.send({"ok": False, "code": "ENGINE_ERROR", "message": f"Unknown worker command: {cmd}"})
            except Exception as exc:
                err_msg = str(exc)[:300] or "Face engine error"
                if "not available" in err_msg.lower() or "no such file" in err_msg.lower() or detector is None:
                    code = "ENGINE_UNAVAILABLE"
                else:
                    code = "ENGINE_UNAVAILABLE"
                conn.send({"ok": False, "code": code, "message": err_msg})
    finally:
        try:
            conn.close()
        except Exception:
            pass


class FaceEngineClient:
    """Manages a single spawned face inference worker process cleanly from the web server."""

    def __init__(
        self,
        config: FaceEngineConfig | None = None,
        *,
        testing_fake: FakeFaceEngine | None = None,
        worker_target: Callable[[Any, dict[str, Any]], None] | None = None,
    ) -> None:
        if testing_fake is not None and os.environ.get("TESTING") != "1":
            raise RuntimeError("FakeFaceEngine cannot be attached unless TESTING=1.")

        self.config = config or FaceEngineConfig()
        self._testing_fake = testing_fake
        self._worker_target = worker_target or _worker_main
        self._ctx = multiprocessing.get_context("spawn")

        raw_workers = int(getattr(self.config, "workers", 0) or 0)
        if testing_fake is not None or worker_target is not None:
            self._worker_count = max(1, raw_workers)
        elif raw_workers > 0:
            self._worker_count = min(4, raw_workers)
        else:
            from ai_engine.hardware import get_hardware_snapshot, resolve_auto_worker_count  # noqa: PLC0415

            hw = get_hardware_snapshot()
            cfg_dev = (self.config.device or "auto").lower()
            planned_dev = hw.preferred_device if cfg_dev == "auto" else cfg_dev
            self._worker_count = resolve_auto_worker_count(
                0,
                device=planned_dev,
                cpu_logical=hw.cpu_logical,
                total_ram_gb=hw.ram_total_gb,
            )
        self._slots: list[dict[str, Any]] = [
            {"proc": None, "conn": None, "lock": threading.Lock()}
            for _ in range(self._worker_count)
        ]
        self._ocr_slot: dict[str, Any] = {"proc": None, "conn": None, "lock": threading.Lock()}
        self._rr_lock = threading.Lock()
        self._rr_index = 0
        self._counter_lock = threading.Lock()
        self._pending_jobs = 0

        self._state = "not_loaded"
        self._last_error: str | None = None
        self._meta: dict[str, Any] = {
            "model_name": self.config.model_name,
            "model_version": None,
            "dimension": None,
            "detector_name": None,
            "detector_version": None,
            "device": self.config.device,
            "providers_in_use": [],
            "ort_intra_op_threads": int(self.config.ort_intra_op_threads),
            "ort_inter_op_threads": int(self.config.ort_inter_op_threads),
            "load_ms": None,
            "warmup_ms": None,
            "init_ms": None,
            "fallback_used": False,
            "fallback_reason": None,
        }

    @property
    def _proc(self) -> Any:
        return self._slots[0]["proc"]

    @_proc.setter
    def _proc(self, value: Any) -> None:
        self._slots[0]["proc"] = value

    @property
    def _conn(self) -> Any:
        return self._slots[0]["conn"]

    @_conn.setter
    def _conn(self, value: Any) -> None:
        self._slots[0]["conn"] = value

    def status(self) -> dict[str, Any]:
        from ai_engine.ocr.clock_reader import get_ocr_info

        ocr_info = get_ocr_info()
        return {
            "state": self._state,
            "model_name": self._meta.get("model_name"),
            "model_version": self._meta.get("model_version"),
            "dimension": self._meta.get("dimension"),
            "detector": self._meta.get("detector_name"),
            "detector_version": self._meta.get("detector_version"),
            "alignment_spec": self._meta.get("alignment_spec"),
            "embedding_normalization": self._meta.get("embedding_normalization"),
            "similarity_metric": self._meta.get("similarity_metric"),
            "onnx_files": list(self._meta.get("onnx_files") or []),
            "device": self._meta.get("device"),
            "providers_in_use": list(self._meta.get("providers_in_use") or []),
            "preload": self.config.preload,
            "workers": self._worker_count,
            "ort_intra_op_threads": int(self._meta.get("ort_intra_op_threads", self.config.ort_intra_op_threads)),
            "ort_inter_op_threads": int(self._meta.get("ort_inter_op_threads", self.config.ort_inter_op_threads)),
            "load_ms": self._meta.get("load_ms"),
            "warmup_ms": self._meta.get("warmup_ms"),
            "init_ms": self._meta.get("init_ms"),
            "fallback_used": bool(self._meta.get("fallback_used", False)),
            "fallback_reason": self._meta.get("fallback_reason"),
            "ocr_available": bool(ocr_info.get("ocr_available", False)),
            "ocr_engine": ocr_info.get("ocr_engine"),
            "last_error": self._last_error,
        }

    def start(self, *, preload: bool | None = None) -> None:
        do_preload = self.config.preload if preload is None else preload
        if do_preload:
            self.warmup()

    def close(self) -> None:
        for slot in self._slots:
            with slot["lock"]:
                self._terminate_slot(slot)
        with self._ocr_slot["lock"]:
            self._terminate_slot(self._ocr_slot)

    def _next_slot(self) -> dict[str, Any]:
        if len(self._slots) == 1:
            return self._slots[0]
        with self._rr_lock:
            slot = self._slots[self._rr_index % len(self._slots)]
            self._rr_index += 1
            return slot

    def _spawn_slot(self, slot: dict[str, Any], *, ocr_only: bool = False) -> None:
        parent_conn, child_conn = self._ctx.Pipe(duplex=True)
        cfg_dict = {
            "model_name": self.config.model_name,
            "model_dir": str(Path(self.config.model_dir)),
            "device": self.config.device,
            "det_size": self.config.det_size,
            "min_det_score": self.config.min_det_score,
            "job_timeout_seconds": self.config.job_timeout_seconds,
            "max_pending_jobs": self.config.max_pending_jobs,
            "preload": False if ocr_only else self.config.preload,
            "workers": 1 if ocr_only else self._worker_count,
            "ort_intra_op_threads": 1 if ocr_only else int(self.config.ort_intra_op_threads),
            "ort_inter_op_threads": 1 if ocr_only else int(self.config.ort_inter_op_threads),
            "allow_cpu_fallback": bool(getattr(self.config, "allow_cpu_fallback", True)),
        }
        proc = self._ctx.Process(target=self._worker_target, args=(child_conn, cfg_dict), daemon=True)
        proc.start()
        child_conn.close()
        slot["proc"] = proc
        slot["conn"] = parent_conn

    def _terminate_slot(self, slot: dict[str, Any], *, force: bool = False) -> None:
        conn, proc = slot["conn"], slot["proc"]
        slot["conn"] = None
        slot["proc"] = None

        if conn is not None:
            if not force and proc is not None and proc.is_alive():
                try:
                    conn.send({"cmd": "shutdown"})
                except Exception:
                    pass
            try:
                conn.close()
            except Exception:
                pass

        if proc is not None:
            try:
                if force:
                    proc.kill()
                else:
                    proc.join(timeout=2.0)
                    if proc.is_alive():
                        proc.kill()
                proc.join(timeout=2.0)
            except Exception:
                pass

    def _terminate_worker(self, *, force: bool = False) -> None:
        self._terminate_slot(self._slots[0], force=force)

    def _run_with_limits(self, runner: Callable[[dict[str, Any]], dict[str, Any]], *, slot: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._counter_lock:
            if self._pending_jobs >= self.config.max_pending_jobs:
                raise FaceEngineError(
                    "ENGINE_BUSY",
                    f"Face engine busy ({self.config.max_pending_jobs} pending jobs limit reached). Try again shortly.",
                    http_status=503,
                )
            self._pending_jobs += 1

        chosen = slot or self._next_slot()
        try:
            with chosen["lock"]:
                return runner(chosen)
        finally:
            with self._counter_lock:
                self._pending_jobs -= 1

    def _send_ipc(self, payload: dict[str, Any], slot: dict[str, Any] | None = None) -> dict[str, Any]:
        target = slot or self._slots[0]
        is_face_job = payload.get("cmd") != "ocr_region"
        for attempt in range(2):
            if target["proc"] is None or not target["proc"].is_alive() or target["conn"] is None:
                self._terminate_slot(target, force=True)
                self._spawn_slot(target, ocr_only=not is_face_job)

            if is_face_job and self._state in {"not_loaded", "error"}:
                self._state = "loading"

            try:
                target["conn"].send(payload)
                poll_timeout = (
                    max(float(self.config.job_timeout_seconds), 60.0)
                    if payload.get("cmd") == "warmup"
                    else float(self.config.job_timeout_seconds)
                )
                if not target["conn"].poll(poll_timeout):
                    self._terminate_slot(target, force=True)
                    if is_face_job:
                        self._state = "error"
                        self._last_error = f"Face engine job timed out after {self.config.job_timeout_seconds:.0f}s."
                        raise FaceEngineError("ENGINE_TIMEOUT", self._last_error, http_status=504)
                    raise FaceEngineError("OCR_TIMEOUT", "OCR worker job timed out.", http_status=504)
                resp = target["conn"].recv()
            except FaceEngineError:
                raise
            except (EOFError, BrokenPipeError, OSError) as exc:
                self._terminate_slot(target, force=True)
                if attempt == 0:
                    logger.warning("Face engine worker crashed (%s); recreating once and retrying.", type(exc).__name__)
                    continue
                if is_face_job:
                    self._state = "error"
                    self._last_error = "Face inference worker process crashed repeatedly."
                raise FaceEngineError("ENGINE_UNAVAILABLE", "Face inference worker process crashed repeatedly.", http_status=503) from exc

            if not resp.get("ok"):
                msg = resp.get("message") or "Face recognition engine unavailable."
                if is_face_job:
                    self._state = "error"
                    self._last_error = msg
                raise FaceEngineError(
                    resp.get("code") or "ENGINE_UNAVAILABLE",
                    f"Face engine unavailable: {msg}. Verify model pack '{self.config.model_name}' in FACE_MODEL_DIR.",
                    http_status=503,
                )

            status_meta = resp.get("status") or {}
            if is_face_job or status_meta.get("state") == "ready":
                self._state = "ready"
                self._last_error = None
                self._meta.update(
                    {
                        "model_name": status_meta.get("model_name"),
                        "model_version": status_meta.get("model_version"),
                        "dimension": status_meta.get("dimension"),
                        "detector_name": status_meta.get("detector_name"),
                        "detector_version": status_meta.get("detector_version"),
                        "alignment_spec": status_meta.get("alignment_spec"),
                        "embedding_normalization": status_meta.get("embedding_normalization"),
                        "similarity_metric": status_meta.get("similarity_metric"),
                        "onnx_files": list(status_meta.get("onnx_files") or []),
                        "device": status_meta.get("device"),
                        "providers_in_use": status_meta.get("providers_in_use") or [],
                        "ort_intra_op_threads": int(status_meta.get("ort_intra_op_threads", self.config.ort_intra_op_threads)),
                        "ort_inter_op_threads": int(status_meta.get("ort_inter_op_threads", self.config.ort_inter_op_threads)),
                        "load_ms": status_meta.get("load_ms"),
                        "warmup_ms": status_meta.get("warmup_ms"),
                        "fallback_used": bool(status_meta.get("fallback_used", False)),
                        "fallback_reason": status_meta.get("fallback_reason"),
                    }
                )
            return resp

        raise FaceEngineError("ENGINE_UNAVAILABLE", "Face inference worker failed.", http_status=503)

    def warmup(self) -> dict[str, Any]:
        t_warm0 = time.perf_counter()
        if self._testing_fake is not None:
            def _fake_warm(_slot: dict[str, Any]) -> dict[str, Any]:
                if os.environ.get("TESTING") != "1":
                    raise RuntimeError("FakeFaceEngine disabled outside TESTING=1.")
                self._state = "loading"
                try:
                    meta = self._testing_fake.load()
                except FaceEngineError as exc:
                    self._state = "error"
                    self._last_error = exc.message
                    raise
                except Exception as exc:
                    self._state = "error"
                    self._last_error = str(exc)
                    raise FaceEngineError("ENGINE_UNAVAILABLE", str(exc), http_status=503) from exc
                self._state = "ready"
                self._last_error = None
                self._meta.update(meta)
                self._meta["init_ms"] = round((time.perf_counter() - t_warm0) * 1000.0, 2)
                return self.status()

            return self._run_with_limits(_fake_warm, slot=self._slots[0])

        if len(self._slots) == 1:
            self._run_with_limits(lambda sl: self._send_ipc({"cmd": "warmup"}, slot=sl), slot=self._slots[0])
        else:
            from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

            with ThreadPoolExecutor(max_workers=len(self._slots)) as pool:
                futs = [
                    pool.submit(
                        self._run_with_limits,
                        lambda sl, target_slot=slot: self._send_ipc({"cmd": "warmup"}, slot=target_slot),
                        slot=slot,
                    )
                    for slot in self._slots
                ]
                for fut in futs:
                    fut.result()
        self._meta["init_ms"] = round((time.perf_counter() - t_warm0) * 1000.0, 2)
        return self.status()

    def analyze_rgb(self, rgb_image: np.ndarray, thresholds: QualityThresholds) -> dict[str, Any]:
        bgr_image = rgb_to_bgr(rgb_image)

        if self._testing_fake is not None:
            def _fake_run(_slot: dict[str, Any]) -> dict[str, Any]:
                if os.environ.get("TESTING") != "1":
                    raise RuntimeError("FakeFaceEngine disabled outside TESTING=1.")
                if not self._testing_fake.loaded:
                    self._state = "loading"
                    try:
                        meta = self._testing_fake.load()
                    except FaceEngineError as exc:
                        self._state = "error"
                        self._last_error = exc.message
                        raise
                    self._meta.update(meta)
                result = self._testing_fake.analyze(bgr_image, thresholds)
                self._state = "ready"
                self._last_error = None
                self._meta.update(result["engine"])
                return result

            return self._run_with_limits(_fake_run)

        resp = self._run_with_limits(
            lambda sl: self._send_ipc(
                {
                    "cmd": "analyze",
                    "bgr_bytes": bgr_image.tobytes(),
                    "shape": tuple(bgr_image.shape),
                    "thresholds": {
                        "min_det_score": thresholds.min_det_score,
                        "min_face_px": thresholds.min_face_px,
                        "multi_face_ratio": thresholds.multi_face_ratio,
                        "blur_warn_laplacian": thresholds.blur_warn_laplacian,
                        "brightness_min": thresholds.brightness_min,
                        "brightness_max": thresholds.brightness_max,
                        "max_yaw_ratio": thresholds.max_yaw_ratio,
                    },
                },
                slot=sl,
            )
        )
        return resp["result"]

    def _finish_pending_embeds_parallel(
        self,
        res: dict[str, Any],
        pending: list[dict[str, Any]],
        *,
        held_primary_slot: dict[str, Any],
    ) -> None:
        """Distribute large multi-face crop batches across available idle workers without deadlock."""
        from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

        extra_slots: list[dict[str, Any]] = []
        for sl in self._slots:
            if sl is held_primary_slot:
                continue
            if sl["lock"].acquire(blocking=False):
                extra_slots.append(sl)

        try:
            active_slots = [held_primary_slot, *extra_slots] if extra_slots else [held_primary_slot]
            n_workers = len(active_slots)
            if n_workers == 1:
                batch_resp = self._send_ipc(
                    {
                        "cmd": "embed_aligned_batch",
                        "crops": [{"bgr_bytes": j["bgr_bytes"], "shape": j["shape"]} for j in pending],
                    },
                    slot=held_primary_slot,
                )
                chunks = [(pending, batch_resp["result"]["items"])]
            else:
                chunks_jobs: list[list[dict[str, Any]]] = [[] for _ in range(n_workers)]
                for idx, job in enumerate(pending):
                    chunks_jobs[idx % n_workers].append(job)

                with ThreadPoolExecutor(max_workers=n_workers) as pool:
                    futs = []
                    for wi, jobs_sub in enumerate(chunks_jobs):
                        if not jobs_sub:
                            continue
                        sl = active_slots[wi]
                        payload = {
                            "cmd": "embed_aligned_batch",
                            "crops": [{"bgr_bytes": j["bgr_bytes"], "shape": j["shape"]} for j in jobs_sub],
                        }
                        futs.append((jobs_sub, pool.submit(self._send_ipc, payload, sl)))
                    chunks = [(jobs_sub, fut.result()["result"]["items"]) for jobs_sub, fut in futs]

            faces = res.get("faces", [])
            for jobs_sub, out_items in chunks:
                for job, item in zip(jobs_sub, out_items):
                    fi = int(job["face_index"])
                    if 0 <= fi < len(faces):
                        if job.get("is_flip"):
                            if item.get("embedding_bytes"):
                                faces[fi]["flip_embedding_bytes"] = item["embedding_bytes"]
                        else:
                            if item.get("embedding_bytes"):
                                faces[fi]["embedding_bytes"] = item["embedding_bytes"]
                            if item.get("error"):
                                faces[fi]["embedding_error"] = item["error"]
        finally:
            for sl in extra_slots:
                sl["lock"].release()

    def analyze_frame(
        self,
        bgr_image: np.ndarray,
        *,
        det_size: int | None = None,
        det_thresh: float | None = None,
        max_faces: int = 20,
        reid_skip_boxes: list[tuple[float, float, float, float]] | None = None,
        multi_scale: bool = False,
        multi_scale_mode: str = "empty_or_small",
        embed_min_det_score: float | None = None,
        embed_min_face_px: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(bgr_image, np.ndarray) or bgr_image.ndim != 3 or bgr_image.shape[2] != 3:
            raise ValueError("analyze_frame requires an (H, W, 3) uint8 BGR numpy array.")
        frame_u8 = np.ascontiguousarray(bgr_image, dtype=np.uint8)
        eff_det_size = int(det_size or self.config.det_size)

        if self._testing_fake is not None:
            def _fake_frame(_slot: dict[str, Any]) -> dict[str, Any]:
                if os.environ.get("TESTING") != "1":
                    raise RuntimeError("FakeFaceEngine disabled outside TESTING=1.")
                if not self._testing_fake.loaded:
                    self._state = "loading"
                    try:
                        meta = self._testing_fake.load()
                    except FaceEngineError as exc:
                        self._state = "error"
                        self._last_error = exc.message
                        raise
                    self._meta.update(meta)
                result = self._testing_fake.analyze_frame(
                    frame_u8,
                    det_size=eff_det_size,
                    det_thresh=det_thresh,
                    max_faces=max_faces,
                    reid_skip_boxes=reid_skip_boxes,
                    multi_scale=multi_scale,
                    multi_scale_mode=multi_scale_mode,
                    embed_min_det_score=embed_min_det_score,
                    embed_min_face_px=embed_min_face_px,
                )
                self._state = "ready"
                self._last_error = None
                self._meta.update(result["engine"])
                return result

            return self._run_with_limits(_fake_frame)

        can_split = self._worker_target is _worker_main and len(self._slots) >= 2
        payload: dict[str, Any] = {
            "cmd": "analyze_frame",
            "bgr_bytes": frame_u8.tobytes(),
            "shape": tuple(frame_u8.shape),
            "det_size": eff_det_size,
            "det_thresh": float(det_thresh) if det_thresh is not None else None,
            "max_faces": int(max_faces),
            "reid_skip_boxes": reid_skip_boxes,
            "multi_scale": bool(multi_scale),
            "multi_scale_mode": str(multi_scale_mode or "empty_or_small"),
            "embed_min_det_score": float(embed_min_det_score) if embed_min_det_score is not None else None,
            "embed_min_face_px": int(embed_min_face_px) if embed_min_face_px is not None else None,
        }
        if can_split:
            payload["split_threshold"] = 4

        def _ipc_analyze_frame(sl: dict[str, Any]) -> dict[str, Any]:
            resp = self._send_ipc(payload, slot=sl)
            res = resp["result"]
            pending = res.pop("pending_embed_jobs", None)
            if pending:
                t_p0 = time.perf_counter()
                self._finish_pending_embeds_parallel(res, pending, held_primary_slot=sl)
                emb_ms = round((time.perf_counter() - t_p0) * 1000.0, 2)
                det_ms = float(res.get("timings_ms", {}).get("detect", 0.0))
                res["timings_ms"] = {
                    "detect": det_ms,
                    "embed": emb_ms,
                    "total": round(det_ms + emb_ms, 2),
                }
            return resp

        resp = self._run_with_limits(_ipc_analyze_frame)
        return resp["result"]

    def embed_face_landmarks(
        self,
        bgr_image: np.ndarray,
        landmarks_list: list[list[tuple[float, float] | list[float]]],
        *,
        yaw_ratios: list[float] | None = None,
    ) -> list[dict[str, Any]]:
        """Align and extract embeddings for already-detected landmarks without rerunning detection."""
        if not landmarks_list:
            return []
        if self._testing_fake is not None or self._worker_target is not _worker_main:
            res = self.analyze_frame(bgr_image)
            return list(res.get("faces", []))
        frame_u8 = np.ascontiguousarray(bgr_image, dtype=np.uint8)
        payload = {
            "cmd": "embed_face_landmarks",
            "bgr_bytes": frame_u8.tobytes(),
            "shape": tuple(frame_u8.shape),
            "landmarks_list": landmarks_list,
            "yaw_ratios": list(yaw_ratios or []),
        }
        resp = self._run_with_limits(lambda sl: self._send_ipc(payload, slot=sl))
        return list(resp["result"].get("items", []))

    def ocr_region(
        self,
        bgr_image: np.ndarray,
        *,
        roi_norm: dict[str, Any] | tuple[float, float, float, float] | None = None,
        date_format: str = "auto",
        timezone_name: str = "UTC",
    ) -> dict[str, Any]:
        if not isinstance(bgr_image, np.ndarray) or bgr_image.ndim != 3 or bgr_image.shape[2] != 3:
            raise ValueError("ocr_region requires an (H, W, 3) uint8 BGR numpy array.")
        frame_u8 = np.ascontiguousarray(bgr_image, dtype=np.uint8)

        if self._testing_fake is not None:
            def _fake_ocr() -> dict[str, Any]:
                if os.environ.get("TESTING") != "1":
                    raise RuntimeError("FakeFaceEngine disabled outside TESTING=1.")
                if getattr(self._testing_fake, "_ocr_handler", None) is not None:
                    return self._testing_fake._ocr_handler(frame_u8, roi_norm, date_format, timezone_name)  # type: ignore[misc]
                from ai_engine.ocr.clock_reader import read_timestamp_from_bgr

                return read_timestamp_from_bgr(
                    frame_u8,
                    roi_norm=roi_norm,
                    date_format=date_format,
                    timezone_name=timezone_name,
                )

            with self._ocr_slot["lock"]:
                return _fake_ocr()

        with self._ocr_slot["lock"]:
            resp = self._send_ipc(
                {
                    "cmd": "ocr_region",
                    "bgr_bytes": frame_u8.tobytes(),
                    "shape": tuple(frame_u8.shape),
                    "roi_norm": roi_norm,
                    "date_format": str(date_format or "auto"),
                    "timezone_name": str(timezone_name or "UTC"),
                },
                slot=self._ocr_slot,
            )
            return resp["result"]
