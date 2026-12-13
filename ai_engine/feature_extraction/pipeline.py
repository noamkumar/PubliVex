from __future__ import annotations

from dataclasses import dataclass
import inspect
import math
import time
from typing import Any

import numpy as np

from ai_engine.cnn_model.recognizer import (
    ALIGNMENT_SPEC,
    EMBEDDING_NORMALIZATION,
    SIMILARITY_METRIC,
)
from ai_engine.face_detection.detector import DetectedFace, compute_rectangular_det_size
from ai_engine.face_matching.similarity import NORM_TOLERANCE
from ai_engine.feature_extraction.color import encode_png_data_url


@dataclass(frozen=True, slots=True)
class QualityThresholds:
    min_det_score: float = 0.70
    min_face_px: int = 80
    min_provisional_face_px: int = 52
    min_provisional_sharpness: float = 50.0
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


def compute_pose_metrics(landmarks: list[tuple[float, float]]) -> dict[str, Any]:
    """Estimate roll-invariant yaw asymmetry, vertical pitch ratio, roll angle, and pose category from 5 keypoints."""
    if not landmarks or len(landmarks) < 3:
        return {
            "yaw_ratio": 0.0,
            "yaw_signed": 0.0,
            "pitch_ratio": 0.45,
            "roll_deg": 0.0,
            "pose_category": "frontal",
            "pose_label": "Frontal",
        }
    lx, ly = float(landmarks[0][0]), float(landmarks[0][1])
    rx, ry = float(landmarks[1][0]), float(landmarks[1][1])
    nx, ny = float(landmarks[2][0]), float(landmarks[2][1])

    dx = rx - lx
    dy = ry - ly
    eye_dist = math.hypot(dx, dy)
    if eye_dist < 1.0:
        return {
            "yaw_ratio": 0.0,
            "yaw_signed": 0.0,
            "pitch_ratio": 0.45,
            "roll_deg": 0.0,
            "pose_category": "frontal",
            "pose_label": "Frontal",
        }

    ux, uy = dx / eye_dist, dy / eye_dist
    # Perpendicular downward facial axis in image coords (rotation by +90 deg)
    px, py = -uy, ux
    mx, my = 0.5 * (lx + rx), 0.5 * (ly + ry)
    vx, vy = nx - mx, ny - my

    yaw_signed = float((vx * ux + vy * uy) / eye_dist)
    yaw_ratio = abs(yaw_signed)
    roll_deg = float(math.degrees(math.atan2(dy, dx)))

    pitch_ratio = 0.45
    if len(landmarks) >= 5:
        mouth_mx = 0.5 * (float(landmarks[3][0]) + float(landmarks[4][0]))
        mouth_my = 0.5 * (float(landmarks[3][1]) + float(landmarks[4][1]))
        eye_to_mouth = (mouth_mx - mx) * px + (mouth_my - my) * py
        eye_to_nose = vx * px + vy * py
        if abs(eye_to_mouth) >= 1.0:
            pitch_ratio = float(eye_to_nose / eye_to_mouth)

    if yaw_ratio >= 0.45:
        pose_category = "right_profile" if yaw_signed < 0 else "left_profile"
        pose_label = "Right profile" if yaw_signed < 0 else "Left profile"
    elif yaw_ratio >= 0.22:
        pose_category = "right_three_quarter" if yaw_signed < 0 else "left_three_quarter"
        pose_label = "Right 3/4 view" if yaw_signed < 0 else "Left 3/4 view"
    elif pitch_ratio < 0.22:
        pose_category = "looking_up"
        pose_label = "Looking upward"
    elif pitch_ratio > 0.72:
        pose_category = "looking_down"
        pose_label = "Looking downward"
    else:
        pose_category = "frontal"
        pose_label = "Frontal"

    return {
        "yaw_ratio": round(yaw_ratio, 4),
        "yaw_signed": round(yaw_signed, 4),
        "pitch_ratio": round(pitch_ratio, 4),
        "roll_deg": round(roll_deg, 1),
        "pose_category": pose_category,
        "pose_label": pose_label,
    }


def compute_yaw_ratio(landmarks: list[tuple[float, float]]) -> float:
    """Roll-invariant yaw asymmetry ratio from 5-point landmarks (eyes + nose tip)."""
    return float(compute_pose_metrics(landmarks)["yaw_ratio"])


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
    det_params = set()
    try:
        det_params = set(inspect.signature(detector.detect).parameters.keys())
    except (TypeError, ValueError):
        det_params = set()
    if "det_thresh" in det_params:
        enroll_det_floor = round(max(0.25, min(0.50, float(thresholds.min_det_score) * 0.42)), 4)
        faces: list[DetectedFace] = detector.detect(bgr_image, det_thresh=enroll_det_floor)
    else:
        faces = detector.detect(bgr_image)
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

    # Face size check (differentiate HIGH >= min_face_px vs provisional MEDIUM >= min_provisional_face_px)
    face_px_rounded = round(primary.face_px, 1)
    provisional_size_band = False
    if primary.face_px < thresholds.min_provisional_face_px:
        size_item = {
            "id": "face_size",
            "code": "FACE_TOO_SMALL",
            "status": "fail",
            "message": f"Detected face minimum side ({face_px_rounded} px) is below minimum {thresholds.min_provisional_face_px} px.",
            "measured": face_px_rounded,
            "threshold": thresholds.min_face_px,
        }
        checks.append(size_item)
        hard_failures.append(size_item)
    elif primary.face_px < thresholds.min_face_px:
        provisional_size_band = True
        size_warn = {
            "id": "face_size",
            "code": "MEDIUM_RESOLUTION_PROVISIONAL",
            "status": "warn",
            "message": (
                f"Detected face ({face_px_rounded} px) is below {thresholds.min_face_px} px; "
                "allowed as provisional or supplementary evidence only when image sharpness is high."
            ),
            "measured": face_px_rounded,
            "threshold": thresholds.min_face_px,
        }
        checks.append(size_warn)
        warnings.append(size_warn)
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
                "message": f"Detected face size ({face_px_rounded} px) meets recommended primary resolution.",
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

    # Roll-invariant pose evaluation (supports multi-angle side/3-4 enrollment)
    pose_info = compute_pose_metrics(primary.landmarks)
    yaw_ratio = float(pose_info["yaw_ratio"])
    yaw_rounded = round(yaw_ratio, 3)
    if yaw_ratio > thresholds.max_yaw_ratio:
        yaw_warn = {
            "id": "pose_yaw_heuristic",
            "code": "HIGH_YAW_HEURISTIC",
            "status": "warn",
            "message": (
                f"{pose_info['pose_label']} detected (yaw {yaw_rounded}). "
                "Usable for multi-angle recognition; will not overwrite a sharper frontal primary photo."
            ),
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
                "message": f"{pose_info['pose_label']} detected (yaw {yaw_rounded}) within frontal cutoff.",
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
    lap_rounded: float | None = None
    bright_rounded: float | None = None
    if aligned_bgr is not None:
        laplacian_var, mean_brightness = compute_crop_metrics(aligned_bgr)
        lap_rounded = round(laplacian_var, 2)
        bright_rounded = round(mean_brightness, 2)

        if provisional_size_band and laplacian_var < thresholds.min_provisional_sharpness:
            low_res_blur_fail = {
                "id": "blur_laplacian",
                "code": "LOW_RESOLUTION_BLURRY",
                "status": "fail",
                "message": (
                    f"Face ({face_px_rounded} px) is below {thresholds.min_face_px} px and aligned sharpness "
                    f"({lap_rounded}) is below provisional requirement {thresholds.min_provisional_sharpness}."
                ),
                "measured": lap_rounded,
                "threshold": thresholds.min_provisional_sharpness,
            }
            checks.append(low_res_blur_fail)
            hard_failures.append(low_res_blur_fail)
            vector = None
        elif laplacian_var < thresholds.blur_warn_laplacian:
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

    if hard_failures or embedding_bytes is None:
        quality_tier = "low"
        recommended_role = "rejected"
        primary_eligible = False
        tier_explanation = (
            hard_failures[0]["message"]
            if hard_failures
            else "Low quality image: unable to extract trusted biometric features."
        )
    elif (
        primary.face_px >= thresholds.min_face_px
        and not touches_border
        and yaw_ratio <= thresholds.max_yaw_ratio
        and (lap_rounded is None or lap_rounded >= thresholds.blur_warn_laplacian)
    ):
        quality_tier = "high"
        recommended_role = "primary"
        primary_eligible = True
        tier_explanation = "High quality frontal image suitable as a primary reference."
    else:
        quality_tier = "medium"
        recommended_role = "provisional" if provisional_size_band else "supplementary"
        primary_eligible = bool(primary.face_px >= thresholds.min_face_px and (lap_rounded is None or lap_rounded >= thresholds.blur_warn_laplacian))
        if provisional_size_band:
            tier_explanation = (
                f"Medium quality ({face_px_rounded} px, sharpness {lap_rounded}): accepted as provisional or supplementary reference; does not replace a higher-quality primary reference."
            )
        else:
            tier_explanation = (
                f"Medium quality ({pose_info['pose_label']}): suitable as supplementary angle reference (or single available photo)."
            )

    quality_summary = {
        "quality_tier": quality_tier,
        "recommended_role": recommended_role,
        "primary_eligible": primary_eligible,
        "explanation": tier_explanation,
        "face_px": face_px_rounded,
        "det_score": round(primary.det_score, 4),
        "sharpness_laplacian": lap_rounded,
        "brightness": bright_rounded,
        "pose": pose_info,
    }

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
            "pose": pose_info,
            "sharpness_laplacian": lap_rounded,
            "brightness": bright_rounded,
            "quality_tier": quality_tier,
            "recommended_role": recommended_role,
        },
        "quality_summary": quality_summary,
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


_LOW_LIGHT_LUT_CACHE: dict[int, np.ndarray] = {}


def _maybe_enhance_low_light_bgr(bgr_image: np.ndarray) -> np.ndarray:
    """Apply fast LUT gamma lift only on severely under-exposed frames without altering normal frames."""
    import cv2

    if bgr_image.ndim != 3 or bgr_image.shape[2] != 3:
        return bgr_image
    h, w = int(bgr_image.shape[0]), int(bgr_image.shape[1])
    sample = bgr_image[:: max(1, h // 48), :: max(1, w // 48), 1]
    mean_g = float(sample.mean())
    if mean_g >= 55.0:
        return bgr_image
    # Gentle gamma lift bounded so noise isn't amplified wildly (key quantized to 5 intensity steps)
    bucket = max(12, min(52, (int(mean_g) // 4) * 4))
    lut = _LOW_LIGHT_LUT_CACHE.get(bucket)
    if lut is None:
        gamma = max(0.52, min(0.85, math.log(0.45) / math.log(max(0.05, bucket / 255.0))))
        x = np.arange(256, dtype=np.float32) / 255.0
        lut = np.clip(np.round((x ** gamma) * 255.0), 0, 255).astype(np.uint8)
        _LOW_LIGHT_LUT_CACHE[bucket] = lut
    return cv2.LUT(bgr_image, lut)


def run_frame_analysis(
    *,
    bgr_image: np.ndarray,
    detector: Any,
    recognizer: Any,
    model_meta: dict[str, Any],
    det_size: int | tuple[int, int] | None = None,
    det_thresh: float | None = None,
    max_faces: int = 20,
    reid_skip_boxes: list[tuple[float, float, float, float]] | None = None,
    split_threshold: int | None = None,
    enhance_low_light: bool = True,
    multi_scale: bool = False,
    multi_scale_mode: str = "empty_or_small",
    embed_min_det_score: float | None = None,
    embed_min_face_px: int | None = None,
) -> dict[str, Any]:
    """Run multi-face detection + alignment + batched selective embedding extraction on a frame."""
    height, width = int(bgr_image.shape[0]), int(bgr_image.shape[1])
    proc_bgr = _maybe_enhance_low_light_bgr(bgr_image) if enhance_low_light else bgr_image
    t0 = time.perf_counter()
    if isinstance(det_size, (tuple, list)) and len(det_size) == 2:
        eff_input_size: tuple[int, int] | None = (int(det_size[0]), int(det_size[1]))
    elif det_size is not None:
        eff_input_size = compute_rectangular_det_size(width, height, int(det_size))
    else:
        eff_input_size = None

    if multi_scale and hasattr(detector, "detect_multiscale"):
        faces: list[DetectedFace] = detector.detect_multiscale(
            proc_bgr,
            input_size=eff_input_size,
            det_thresh=det_thresh,
            tile_mode=multi_scale_mode,
            max_faces=max_faces,
        )
    else:
        det_params = set(inspect.signature(detector.detect).parameters.keys())
        det_kwargs: dict[str, Any] = {}
        if eff_input_size is not None and "input_size" in det_params:
            det_kwargs["input_size"] = eff_input_size
        if det_thresh is not None and "det_thresh" in det_params:
            det_kwargs["det_thresh"] = float(det_thresh)
        faces = detector.detect(proc_bgr, **det_kwargs)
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
    supports_batch = hasattr(recognizer, "align_face") and hasattr(recognizer, "extract_aligned_batch")
    align_jobs: list[tuple[int, bool, np.ndarray]] = []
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
        pose_info = compute_pose_metrics(face.landmarks)
        yaw_ratio = round(float(pose_info["yaw_ratio"]), 4)
        should_skip = False
        if reid_skip_boxes and f_idx not in unsafe_reid and len(reid_skip_boxes) > 0:
            for sbox in reid_skip_boxes:
                if _norm_box_iou(nb, sbox) >= 0.45:
                    should_skip = True
                    break

        skip_quality = False
        if embed_min_det_score is not None and embed_min_face_px is not None:
            min_sharp_px = max(24.0, float(embed_min_face_px) * 0.58)
            if float(face.det_score) < float(embed_min_det_score) or float(face.face_px) < min_sharp_px:
                skip_quality = True

        emb_bytes: bytes | None = None
        flip_emb_bytes: bytes | None = None
        embed_error: str | None = None
        blur_laplacian: float | None = None

        if not should_skip and not skip_quality:
            if supports_batch:
                try:
                    aligned_bgr = recognizer.align_face(proc_bgr, face.landmarks)
                    try:
                        lap_val, _ = compute_crop_metrics(aligned_bgr)
                        blur_laplacian = round(float(lap_val), 2)
                    except Exception:
                        blur_laplacian = None
                    align_jobs.append((f_idx, False, aligned_bgr))
                    blur_ok_for_flip = (
                        embed_min_det_score is None
                        or blur_laplacian is None
                        or float(blur_laplacian) >= 28.0
                    )
                    if yaw_ratio >= 0.22 and blur_ok_for_flip:
                        align_jobs.append((f_idx, True, np.ascontiguousarray(aligned_bgr[:, ::-1, :])))
                except Exception as exc:
                    embed_error = str(exc) or "Face alignment failed."
            else:
                aligned_single, vector, embed_error = _align_and_extract_safe(
                    bgr_image=proc_bgr,
                    primary=face,
                    recognizer=recognizer,
                    expected_dim=expected_dim,
                    skip_embedding=False,
                )
                if aligned_single is not None:
                    try:
                        lap_val, _ = compute_crop_metrics(aligned_single)
                        blur_laplacian = round(float(lap_val), 2)
                    except Exception:
                        blur_laplacian = None
                emb_bytes = (
                    vector.astype("<f4", copy=False).tobytes()
                    if vector is not None and embed_error is None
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
                "yaw_ratio": yaw_ratio,
                "pose_category": pose_info["pose_category"],
                "blur_laplacian": blur_laplacian,
                "border_touch": border_touch,
                "embedding_bytes": emb_bytes,
                "flip_embedding_bytes": flip_emb_bytes,
                "embedding_error": None if (should_skip or skip_quality) else embed_error,
                "embedding_skipped_reid": bool(should_skip),
                "embedding_skipped_quality": bool(skip_quality),
            }
        )

    pending_embed_jobs: list[dict[str, Any]] | None = None
    if supports_batch and align_jobs:
        if split_threshold is not None and len(align_jobs) >= int(split_threshold):
            pending_embed_jobs = [
                {
                    "face_index": fi,
                    "is_flip": is_flip,
                    "bgr_bytes": np.ascontiguousarray(crop, dtype=np.uint8).tobytes(),
                    "shape": tuple(crop.shape),
                }
                for fi, is_flip, crop in align_jobs
            ]
        else:
            batch_out = recognizer.extract_aligned_batch([crop for _, _, crop in align_jobs])
            for (fi, is_flip, _crop), (vec, err) in zip(align_jobs, batch_out):
                if vec is not None and err is None and vec.size == expected_dim:
                    b = vec.astype("<f4", copy=False).tobytes()
                    if is_flip:
                        face_results[fi]["flip_embedding_bytes"] = b
                    else:
                        face_results[fi]["embedding_bytes"] = b
                elif not is_flip and err is not None:
                    face_results[fi]["embedding_error"] = err

    t_embed_ms = round((time.perf_counter() - t_embed_start) * 1000.0, 2)
    t_total_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    out_payload: dict[str, Any] = {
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
    if pending_embed_jobs is not None:
        out_payload["pending_embed_jobs"] = pending_embed_jobs
    return out_payload
