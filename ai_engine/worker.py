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
    device: str = "auto"  # auto | cpu | cuda
    det_size: int = 640
    min_det_score: float = 0.70
    job_timeout_seconds: float = 30.0
    max_pending_jobs: int = 4
    preload: bool = False
    workers: int = 1
    ort_intra_op_threads: int = 0
    ort_inter_op_threads: int = 0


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
        max_faces: int = 20,
        reid_skip_boxes: list[tuple[float, float, float, float]] | None = None,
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
            def detect(_img: np.ndarray, *, input_size: tuple[int, int] | None = None) -> list[DetectedFace]:
                _ = input_size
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
            max_faces=max_faces,
            reid_skip_boxes=reid_skip_boxes,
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
        return ["DmlExecutionProvider", "CPUExecutionProvider"], "directml", -1
    if has_cuda:
        return ["CUDAExecutionProvider", "CPUExecutionProvider"], "cuda", 0
    if has_dml:
        return ["DmlExecutionProvider", "CPUExecutionProvider"], "directml", -1
    return ["CPUExecutionProvider"], "cpu", -1


def _load_real_models(cfg: FaceEngineConfig) -> tuple[Any, Any, dict[str, Any]]:
    import onnxruntime as ort
    from insightface.app import FaceAnalysis

    from ai_engine.cnn_model.recognizer import (
        ALIGNMENT_SPEC,
        ArcFaceRecognizerWrapper,
        EMBEDDING_NORMALIZATION,
        SIMILARITY_METRIC,
    )
    from ai_engine.face_detection.detector import SCRFDDetectorWrapper

    avail = list(ort.get_available_providers())
    providers, selected_device, ctx_id = _select_providers(cfg.device, avail)

    model_dir = Path(cfg.model_dir).expanduser()
    model_dir.mkdir(parents=True, exist_ok=True)
    direct_dir = model_dir / cfg.model_name
    load_target = str(direct_dir) if direct_dir.is_dir() else cfg.model_name

    intra_threads = max(0, int(getattr(cfg, "ort_intra_op_threads", 0) or 0))
    inter_threads = max(0, int(getattr(cfg, "ort_inter_op_threads", 0) or 0))
    worker_count = max(1, int(getattr(cfg, "workers", 1) or 1))
    if intra_threads == 0 and selected_device == "cpu" and worker_count >= 2:
        intra_threads = max(1, (os.cpu_count() or 4) // max(1, worker_count * 2))
        if inter_threads == 0:
            inter_threads = 1
    face_kwargs: dict[str, Any] = {
        "name": load_target,
        "root": str(model_dir),
        "allowed_modules": ["detection", "recognition"],
        "providers": providers,
    }
    if intra_threads > 0 or inter_threads > 0:
        sess_options = ort.SessionOptions()
        if intra_threads > 0:
            sess_options.intra_op_num_threads = intra_threads
        if inter_threads > 0:
            sess_options.inter_op_num_threads = inter_threads
        face_kwargs["sess_options"] = sess_options

    app = FaceAnalysis(**face_kwargs)
    det_floor = min(0.40, max(0.15, cfg.min_det_score * 0.5))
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

    onnx_dir = next(
        (d for d in (direct_dir, model_dir / "models" / cfg.model_name) if d.is_dir() and list(d.glob("*.onnx"))),
        None,
    )
    onnx_files: list[dict[str, Any]] = []
    if onnx_dir is not None:
        import hashlib as _hl  # noqa: PLC0415

        for p in sorted(onnx_dir.glob("*.onnx")):
            h = _hl.sha256()
            with p.open("rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
            onnx_files.append(
                {
                    "name": p.name,
                    "size_bytes": int(p.stat().st_size),
                    "sha256": h.hexdigest(),
                }
            )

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
        "last_error": None,
    }
    return detector, recognizer, meta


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
        t0 = time.perf_counter()
        detector, recognizer, meta = _load_real_models(cfg)
        meta["load_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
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
                    eff_det_sz = req.get("det_size")
                    # SCRFD ONNX Reshape_223 fails on non-640 shapes under DirectML; lock 640 when on DirectML
                    if status_meta.get("device") == "directml" and eff_det_sz and int(eff_det_sz) != 640:
                        eff_det_sz = 640
                    result = run_frame_analysis(
                        bgr_image=bgr,
                        detector=detector,
                        recognizer=recognizer,
                        model_meta={k: v for k, v in status_meta.items() if k != "last_error" and k != "state"},
                        det_size=eff_det_sz,
                        max_faces=int(req.get("max_faces") or 20),
                        reid_skip_boxes=req.get("reid_skip_boxes"),
                    )
                    conn.send({"ok": True, "status": status_meta, "result": result})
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

        self._worker_count = max(1, int(getattr(self.config, "workers", 1) or 1))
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
                if not target["conn"].poll(self.config.job_timeout_seconds):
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
                    }
                )
            return resp

        raise FaceEngineError("ENGINE_UNAVAILABLE", "Face inference worker failed.", http_status=503)

    def warmup(self) -> dict[str, Any]:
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
                return self.status()

            return self._run_with_limits(_fake_warm, slot=self._slots[0])

        for slot in self._slots:
            self._run_with_limits(lambda sl: self._send_ipc({"cmd": "warmup"}, slot=sl), slot=slot)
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

    def analyze_frame(
        self,
        bgr_image: np.ndarray,
        *,
        det_size: int | None = None,
        max_faces: int = 20,
        reid_skip_boxes: list[tuple[float, float, float, float]] | None = None,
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
                    max_faces=max_faces,
                    reid_skip_boxes=reid_skip_boxes,
                )
                self._state = "ready"
                self._last_error = None
                self._meta.update(result["engine"])
                return result

            return self._run_with_limits(_fake_frame)

        resp = self._run_with_limits(
            lambda sl: self._send_ipc(
                {
                    "cmd": "analyze_frame",
                    "bgr_bytes": frame_u8.tobytes(),
                    "shape": tuple(frame_u8.shape),
                    "det_size": eff_det_size,
                    "max_faces": int(max_faces),
                    "reid_skip_boxes": reid_skip_boxes,
                },
                slot=sl,
            )
        )
        return resp["result"]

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
