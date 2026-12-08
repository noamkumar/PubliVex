from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any

import numpy as np

from ai_engine.cnn_model.recognizer import (
    ALIGNMENT_SPEC,
    EMBEDDING_NORMALIZATION,
    SIMILARITY_METRIC,
)
from ai_engine.face_detection.detector import DetectedFace
from ai_engine.face_matching.similarity import NORM_TOLERANCE
from ai_engine.feature_extraction.color import encode_png_data_url


@dataclass(frozen=True, slots=True)
class QualityThresholds:
    min_det_score: float = 0.70
    min_face_px: int = 80
    multi_face_ratio: float = 0.25
    blur_warn_laplacian: float = 40.0
    brightness_min: float = 50.0
    brightness_max: float = 205.0
    max_yaw_ratio: float = 0.35


def compute_crop_metrics(aligned_bgr: np.ndarray) -> tuple[float, float]:
    """Compute variance of Laplacian (blur heuristic) and mean intensity on 112x112 grayscale crop."""
    import cv2

    gray = cv2.cvtColor(aligned_bgr, cv2.COLOR_BGR2GRAY)
    laplacian_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    mean_brightness = float(gray.mean())
    return laplacian_var, mean_brightness


def compute_yaw_ratio(landmarks: list[tuple[float, float]]) -> float:
    """Rough yaw ratio heuristic from 5-point landmarks (eyes + nose tip)."""
    left_eye_x = landmarks[0][0]
    right_eye_x = landmarks[1][0]
    nose_x = landmarks[2][0]
    eye_mid_x = (left_eye_x + right_eye_x) / 2.0
    eye_dist = max(abs(right_eye_x - left_eye_x), 1.0)
    return float(abs(nose_x - eye_mid_x) / eye_dist)


def run_face_pipeline(
    *,
    bgr_image: np.ndarray,
    detector: Any,
    recognizer: Any,
    thresholds: QualityThresholds,
    model_meta: dict[str, Any],
) -> dict[str, Any]:
    """Run detect -> quality rules -> align -> CNN extract on an oriented uint8 BGR image."""
    height, width = int(bgr_image.shape[0]), int(bgr_image.shape[1])

    t0 = time.perf_counter()
    faces: list[DetectedFace] = detector.detect(bgr_image)
    t_detect_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    checks: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    hard_failures: list[dict[str, Any]] = []

    if not faces:
        fail_item = {
            "id": "face_detection",
            "code": "NO_FACE_DETECTED",
            "status": "fail",
            "message": "No face detected in the uploaded photograph.",
            "measured": 0,
            "threshold": 1,
        }
        checks.append(fail_item)
        hard_failures.append(fail_item)
        return {
            "engine": model_meta,
            "image": {"width": width, "height": height},
            "faces_found": 0,
            "primary_face": None,
            "checks": checks,
            "warnings": warnings,
            "hard_failures": hard_failures,
            "can_enroll": False,
            "aligned_preview": None,
            "embedding": {"extracted": False, "dimension": int(model_meta["dimension"])},
            "embedding_bytes": None,
            "timings_ms": {"detect": t_detect_ms, "embed": 0.0},
        }

    primary = faces[0]
    secondary = faces[1:]
    blocking_secondary: list[DetectedFace] = []
    ignored_secondary: list[DetectedFace] = []

    for face in secondary:
        area_ratio = face.area / max(primary.area, 1.0)
        if area_ratio >= thresholds.multi_face_ratio or (
            face.det_score >= thresholds.min_det_score and area_ratio >= thresholds.multi_face_ratio
        ):
            blocking_secondary.append(face)
        else:
            ignored_secondary.append(face)

    if blocking_secondary:
        multi_fail = {
            "id": "multiple_faces",
            "code": "MULTIPLE_FACES",
            "status": "fail",
            "message": "Multiple prominent faces detected; upload a photo with one primary subject.",
            "measured": 1 + len(blocking_secondary),
            "threshold": 1,
        }
        checks.append(multi_fail)
        hard_failures.append(multi_fail)
    elif ignored_secondary:
        bg_warn = {
            "id": "background_faces_ignored",
            "code": "BACKGROUND_FACES_IGNORED",
            "status": "warn",
            "message": f"Ignored {len(ignored_secondary)} small background face(s) below area cutoff.",
            "measured": len(ignored_secondary),
            "threshold": thresholds.multi_face_ratio,
        }
        checks.append(bg_warn)
        warnings.append(bg_warn)
    else:
        checks.append(
            {
                "id": "face_count",
                "code": "SINGLE_FACE",
                "status": "pass",
                "message": "Single primary face detected.",
                "measured": 1,
                "threshold": 1,
            }
        )

    # Confidence check
    if primary.det_score < thresholds.min_det_score:
        conf_item = {
            "id": "detection_confidence",
            "code": "LOW_DETECTION_CONFIDENCE",
            "status": "fail",
            "message": f"Detection confidence {primary.det_score:.2f} is below required {thresholds.min_det_score:.2f}.",
            "measured": round(primary.det_score, 4),
            "threshold": thresholds.min_det_score,
        }
        checks.append(conf_item)
        hard_failures.append(conf_item)
    else:
        checks.append(
            {
                "id": "detection_confidence",
                "code": "DETECTION_CONFIDENCE_OK",
                "status": "pass",
                "message": f"Detection confidence {primary.det_score:.2f} meets minimum threshold.",
                "measured": round(primary.det_score, 4),
                "threshold": thresholds.min_det_score,
            }
        )

    # Face size check
    face_px_rounded = round(primary.face_px, 1)
    if primary.face_px < thresholds.min_face_px:
        size_item = {
            "id": "face_size",
            "code": "FACE_TOO_SMALL",
            "status": "fail",
            "message": f"Detected face minimum side ({face_px_rounded} px) is below {thresholds.min_face_px} px.",
            "measured": face_px_rounded,
            "threshold": thresholds.min_face_px,
        }
        checks.append(size_item)
        hard_failures.append(size_item)
    elif primary.face_px < 112.0:
        size_warn = {
            "id": "face_size",
            "code": "FACE_BELOW_112PX",
            "status": "warn",
            "message": f"Detected face ({face_px_rounded} px) is smaller than ideal 112 px model template.",
            "measured": face_px_rounded,
            "threshold": 112,
        }
        checks.append(size_warn)
        warnings.append(size_warn)
    else:
        checks.append(
            {
                "id": "face_size",
                "code": "FACE_SIZE_OK",
                "status": "pass",
                "message": f"Detected face size ({face_px_rounded} px) meets recommended resolution.",
                "measured": face_px_rounded,
                "threshold": thresholds.min_face_px,
            }
        )

    # Border margin check
    x1, y1, x2, y2 = primary.bbox
    touches_border = x1 <= 1.0 or y1 <= 1.0 or x2 >= (width - 2.0) or y2 >= (height - 2.0)
    if touches_border:
        border_warn = {
            "id": "border_margin",
            "code": "FACE_NEAR_BORDER",
            "status": "warn",
            "message": "Face bounding box touches or crosses image edge; edge cropping may affect alignment.",
            "measured": True,
            "threshold": False,
        }
        checks.append(border_warn)
        warnings.append(border_warn)
    else:
        checks.append(
            {
                "id": "border_margin",
                "code": "BORDER_OK",
                "status": "pass",
                "message": "Face bounding box lies cleanly inside image bounds.",
                "measured": False,
                "threshold": False,
            }
        )

    # Pose yaw heuristic check
    yaw_ratio = compute_yaw_ratio(primary.landmarks)
    yaw_rounded = round(yaw_ratio, 3)
    if yaw_ratio > thresholds.max_yaw_ratio:
        yaw_warn = {
            "id": "pose_yaw_heuristic",
            "code": "HIGH_YAW_HEURISTIC",
            "status": "warn",
            "message": f"Rough 5-keypoint pose heuristic ({yaw_rounded}) exceeds {thresholds.max_yaw_ratio}; frontal pose recommended.",
            "measured": yaw_rounded,
            "threshold": thresholds.max_yaw_ratio,
        }
        checks.append(yaw_warn)
        warnings.append(yaw_warn)
    else:
        checks.append(
            {
                "id": "pose_yaw_heuristic",
                "code": "POSE_HEURISTIC_OK",
                "status": "pass",
                "message": f"Rough 5-keypoint pose heuristic ({yaw_rounded}) within frontal cutoff.",
                "measured": yaw_rounded,
                "threshold": thresholds.max_yaw_ratio,
            }
        )

    # Align and extract embedding
    t1 = time.perf_counter()
    aligned_bgr, vector, embed_error = _align_and_extract_safe(
        bgr_image=bgr_image,
        primary=primary,
        recognizer=recognizer,
        expected_dim=int(model_meta["dimension"]),
        skip_embedding=bool(hard_failures),
    )
    t_embed_ms = round((time.perf_counter() - t1) * 1000.0, 2)

    aligned_preview = encode_png_data_url(aligned_bgr) if aligned_bgr is not None else None
    if aligned_bgr is not None:
        laplacian_var, mean_brightness = compute_crop_metrics(aligned_bgr)
        lap_rounded = round(laplacian_var, 2)
        bright_rounded = round(mean_brightness, 2)

        if laplacian_var < thresholds.blur_warn_laplacian:
            blur_warn = {
                "id": "blur_laplacian",
                "code": "LOW_SHARPNESS",
                "status": "warn",
                "message": f"Aligned 112x112 crop Laplacian variance ({lap_rounded}) is below {thresholds.blur_warn_laplacian}.",
                "measured": lap_rounded,
                "threshold": thresholds.blur_warn_laplacian,
            }
            checks.append(blur_warn)
            warnings.append(blur_warn)
        else:
            checks.append(
                {
                    "id": "blur_laplacian",
                    "code": "SHARPNESS_OK",
                    "status": "pass",
                    "message": f"Aligned 112x112 sharpness (Laplacian {lap_rounded}) is acceptable.",
                    "measured": lap_rounded,
                    "threshold": thresholds.blur_warn_laplacian,
                }
            )

        if mean_brightness < thresholds.brightness_min or mean_brightness > thresholds.brightness_max:
            bright_warn = {
                "id": "brightness",
                "code": "BRIGHTNESS_OUT_OF_RANGE",
                "status": "warn",
                "message": (
                    f"Aligned face mean brightness ({bright_rounded}) is outside "
                    f"[{thresholds.brightness_min}, {thresholds.brightness_max}]."
                ),
                "measured": bright_rounded,
                "threshold": [thresholds.brightness_min, thresholds.brightness_max],
            }
            checks.append(bright_warn)
            warnings.append(bright_warn)
        else:
            checks.append(
                {
                    "id": "brightness",
                    "code": "BRIGHTNESS_OK",
                    "status": "pass",
                    "message": f"Aligned face mean brightness ({bright_rounded}) within range.",
                    "measured": bright_rounded,
                    "threshold": [thresholds.brightness_min, thresholds.brightness_max],
                }
            )

    embedding_bytes: bytes | None = None
    if not hard_failures:
        if embed_error is not None or vector is None:
            emb_fail = {
                "id": "embedding_validity",
                "code": "INVALID_EMBEDDING",
                "status": "fail",
                "message": embed_error or "Extracted feature vector failed validation.",
                "measured": False,
                "threshold": True,
            }
            checks.append(emb_fail)
            hard_failures.append(emb_fail)
        else:
            embedding_bytes = vector.astype("<f4", copy=False).tobytes()
            checks.append(
                {
                    "id": "embedding_validity",
                    "code": "EMBEDDING_VALID",
                    "status": "pass",
                    "message": f"L2-normalized {vector.size}-D float32 embedding verified.",
                    "measured": {"dimension": int(vector.size), "norm": round(float(np.linalg.norm(vector)), 6)},
                    "threshold": {"dimension": int(model_meta["dimension"]), "norm": 1.0},
                }
            )

    bbox_norm = {
        "x": round(max(0.0, min(1.0, x1 / max(width, 1))), 6),
        "y": round(max(0.0, min(1.0, y1 / max(height, 1))), 6),
        "w": round(max(0.0, min(1.0, (x2 - x1) / max(width, 1))), 6),
        "h": round(max(0.0, min(1.0, (y2 - y1) / max(height, 1))), 6),
    }
    landmarks_norm = [
        {
            "x": round(max(0.0, min(1.0, pt[0] / max(width, 1))), 6),
            "y": round(max(0.0, min(1.0, pt[1] / max(height, 1))), 6),
        }
        for pt in primary.landmarks
    ]

    return {
        "engine": {
            **model_meta,
            "alignment_spec": ALIGNMENT_SPEC,
            "embedding_normalization": EMBEDDING_NORMALIZATION,
            "similarity_metric": SIMILARITY_METRIC,
        },
        "image": {"width": width, "height": height},
        "faces_found": len(faces),
        "primary_face": {
            "bbox_norm": bbox_norm,
            "landmarks_norm": landmarks_norm,
            "det_score": round(primary.det_score, 4),
            "face_px": face_px_rounded,
        },
        "checks": checks,
        "warnings": warnings,
        "hard_failures": hard_failures,
        "can_enroll": len(hard_failures) == 0 and embedding_bytes is not None,
        "aligned_preview": aligned_preview,
        "embedding": {
            "extracted": embedding_bytes is not None,
            "dimension": int(model_meta["dimension"]),
        },
        "embedding_bytes": embedding_bytes,
        "timings_ms": {"detect": t_detect_ms, "embed": t_embed_ms},
    }


def _align_and_extract_safe(
    *,
    bgr_image: np.ndarray,
    primary: DetectedFace,
    recognizer: Any,
    expected_dim: int,
    skip_embedding: bool,
) -> tuple[np.ndarray | None, np.ndarray | None, str | None]:
    try:
        if skip_embedding:
            if hasattr(recognizer, "align_only"):
                return recognizer.align_only(bgr_image, primary.landmarks), None, None
            aligned, _ = recognizer.align_and_extract(bgr_image, primary.landmarks)
            return aligned, None, None

        aligned, raw_vec = recognizer.align_and_extract(bgr_image, primary.landmarks)
        vec = np.asarray(raw_vec, dtype=np.float32).reshape(-1)
        if vec.size != expected_dim:
            return aligned, None, f"Embedding dimension mismatch: expected {expected_dim}, got {vec.size}."
        if not np.all(np.isfinite(vec)):
            return aligned, None, "Extracted embedding contains non-finite values."
        norm = float(np.linalg.norm(vec))
        if abs(norm - 1.0) > NORM_TOLERANCE:
            return aligned, None, f"Embedding norm {norm:.6f} deviates too far from 1.0."
        return aligned, vec, None
    except Exception as exc:
        return None, None, str(exc) or "Failed extracting facial feature vector."


def _norm_box_iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(1e-9, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1e-9, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / max(1e-9, area_a + area_b - inter)


def run_frame_analysis(
    *,
    bgr_image: np.ndarray,
    detector: Any,
    recognizer: Any,
    model_meta: dict[str, Any],
    det_size: int | None = None,
    max_faces: int = 20,
    reid_skip_boxes: list[tuple[float, float, float, float]] | None = None,
) -> dict[str, Any]:
    """Run multi-face detection + alignment + selective embedding extraction on a frame."""
    import inspect
    import math

    height, width = int(bgr_image.shape[0]), int(bgr_image.shape[1])
    t0 = time.perf_counter()
    if det_size is not None and "input_size" in inspect.signature(detector.detect).parameters:
        faces: list[DetectedFace] = detector.detect(bgr_image, input_size=(int(det_size), int(det_size)))
    else:
        faces = detector.detect(bgr_image)
    t_detect_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    sorted_faces = sorted(faces, key=lambda item: item.area, reverse=True)
    cap = max(1, int(max_faces))
    kept_faces = sorted_faces[:cap]
    faces_skipped_cap = max(0, len(sorted_faces) - len(kept_faces))
    expected_dim = int(model_meta["dimension"])

    # Determine which faces are well-separated from all other faces and match a Re-ID skip hint
    norm_boxes_list: list[tuple[float, float, float, float]] = [
        (
            max(0.0, min(1.0, float(f.bbox[0]) / max(width, 1))),
            max(0.0, min(1.0, float(f.bbox[1]) / max(height, 1))),
            max(0.0, min(1.0, float(f.bbox[2]) / max(width, 1))),
            max(0.0, min(1.0, float(f.bbox[3]) / max(height, 1))),
        )
        for f in kept_faces
    ]
    unsafe_reid: set[int] = set()
    if reid_skip_boxes and len(norm_boxes_list) >= 2:
        for i in range(len(norm_boxes_list)):
            bi = norm_boxes_list[i]
            cxi = (bi[0] + bi[2]) * 0.5
            cyi = (bi[1] + bi[3]) * 0.5
            for j in range(i + 1, len(norm_boxes_list)):
                bj = norm_boxes_list[j]
                cxj = (bj[0] + bj[2]) * 0.5
                cyj = (bj[1] + bj[3]) * 0.5
                if _norm_box_iou(bi, bj) > 0.10 or math.hypot(cxi - cxj, cyi - cyj) < 0.22:
                    unsafe_reid.add(i)
                    unsafe_reid.add(j)

    t_embed_start = time.perf_counter()
    face_results: list[dict[str, Any]] = []
    for f_idx, face in enumerate(kept_faces):
        x1, y1, x2, y2 = face.bbox
        border_touch = bool(x1 <= 1.0 or y1 <= 1.0 or x2 >= (width - 2.0) or y2 >= (height - 2.0))
        nb = norm_boxes_list[f_idx]
        bbox_norm = {
            "x": round(nb[0], 6),
            "y": round(nb[1], 6),
            "w": round(max(0.0, min(1.0, (x2 - x1) / max(width, 1))), 6),
            "h": round(max(0.0, min(1.0, (y2 - y1) / max(height, 1))), 6),
        }
        landmarks_px = [[round(float(pt[0]), 2), round(float(pt[1]), 2)] for pt in face.landmarks]
        landmarks_norm = [
            {
                "x": round(max(0.0, min(1.0, pt[0] / max(width, 1))), 6),
                "y": round(max(0.0, min(1.0, pt[1] / max(height, 1))), 6),
            }
            for pt in face.landmarks
        ]
        should_skip = False
        if reid_skip_boxes and f_idx not in unsafe_reid and len(reid_skip_boxes) > 0:
            for sbox in reid_skip_boxes:
                if _norm_box_iou(nb, sbox) >= 0.45:
                    should_skip = True
                    break

        _aligned_bgr, vector, embed_error = _align_and_extract_safe(
            bgr_image=bgr_image,
            primary=face,
            recognizer=recognizer,
            expected_dim=expected_dim,
            skip_embedding=should_skip,
        )
        emb_bytes: bytes | None = (
            vector.astype("<f4", copy=False).tobytes()
            if (not should_skip) and vector is not None and embed_error is None
            else None
        )
        face_results.append(
            {
                "bbox": [round(float(x1), 2), round(float(y1), 2), round(float(x2), 2), round(float(y2), 2)],
                "bbox_norm": bbox_norm,
                "landmarks": landmarks_px,
                "landmarks_norm": landmarks_norm,
                "det_score": round(float(face.det_score), 4),
                "face_px": round(float(face.face_px), 2),
                "border_touch": border_touch,
                "embedding_bytes": emb_bytes,
                "embedding_error": None if should_skip else embed_error,
                "embedding_skipped_reid": bool(should_skip),
            }
        )
    t_embed_ms = round((time.perf_counter() - t_embed_start) * 1000.0, 2)
    t_total_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return {
        "engine": {
            **model_meta,
            "alignment_spec": ALIGNMENT_SPEC,
            "embedding_normalization": EMBEDDING_NORMALIZATION,
            "similarity_metric": SIMILARITY_METRIC,
        },
        "image": {"width": width, "height": height},
        "faces_detected": len(sorted_faces),
        "faces_skipped_cap": faces_skipped_cap,
        "faces": face_results,
        "timings_ms": {"detect": t_detect_ms, "embed": t_embed_ms, "total": t_total_ms},
    }
