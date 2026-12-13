from __future__ import annotations

from dataclasses import dataclass
import io
from typing import Any

import numpy as np
from PIL import Image

from ai_engine.face_matching.similarity import check_compatible, validate_normalized_vector
from app.services.analysis.gallery_cache import GallerySnapshot


@dataclass(frozen=True, slots=True)
class MatchOutcome:
    kind: str  # "candidate" | "no_match"
    best_person_id: int | None
    best_case_ref: str | None
    similarity_score: float | None
    second_best_score: float | None
    ambiguous: bool
    uncertain: bool
    best_display_name: str | None = None
    best_case_type: str | None = None


def classify_probe_quality(
    det_score: float,
    face_px: float,
    *,
    min_det_score: float,
    min_face_px: int,
) -> bool:
    """Return True if probe face passes quality gate for matching; False means 'low_quality'."""
    return float(det_score) >= float(min_det_score) and float(face_px) >= float(min_face_px)


def classify_live_probe_quality(
    det_score: float,
    face_px: float,
    *,
    min_det_score: float,
    min_face_px: int,
    blur_laplacian: float | None = None,
    border_touch: bool = False,
) -> bool:
    """Allow sharp high-confidence distant/running faces (24-49 px) without weakening uncertain low-quality filtering."""
    if classify_probe_quality(
        det_score,
        face_px,
        min_det_score=min_det_score,
        min_face_px=min_face_px,
    ):
        return True
    sharp_floor = max(24.0, float(min_face_px) * 0.58)
    high_conf_floor = max(float(min_det_score) + 0.14, 0.76)
    blur_ok = blur_laplacian is None or float(blur_laplacian) >= 36.0
    return (
        not border_touch
        and float(face_px) >= sharp_floor
        and float(det_score) >= high_conf_floor
        and blur_ok
    )


def match_probe_against_gallery(
    *,
    probe_vec: np.ndarray | bytes,
    probe_meta: dict[str, Any],
    gallery: GallerySnapshot,
    match_threshold: float,
    ambiguity_margin: float,
    uncertain_margin: float,
    flip_probe_vec: np.ndarray | bytes | None = None,
) -> MatchOutcome:
    """Compare probe against the gallery snapshot using raw + optional mirrored side-angle fusion."""
    """Compare one probe embedding against the in-memory gallery matrix safely."""
    check_compatible(probe_meta, gallery.model_meta)
    probe = validate_normalized_vector(
        probe_vec,
        expected_dim=gallery.dimension,
        name="probe_embedding",
    )

    if gallery.size == 0 or gallery.matrix.shape[0] == 0:
        return MatchOutcome(
            kind="no_match",
            best_person_id=None,
            best_case_ref=None,
            similarity_score=None,
            second_best_score=None,
            ambiguous=False,
            uncertain=False,
        )

    raw_scores = gallery.matrix @ probe
    if flip_probe_vec is not None:
        flip_probe = validate_normalized_vector(
            flip_probe_vec,
            expected_dim=gallery.dimension,
            name="flip_probe_embedding",
        )
        flip_scores = gallery.matrix @ flip_probe
        avg_raw = probe + flip_probe
        avg_norm = float(np.linalg.norm(avg_raw))
        if avg_norm > 1e-6:
            fused_scores = gallery.matrix @ (avg_raw / avg_norm).astype(np.float32)
            raw_scores = np.maximum(raw_scores, np.maximum(flip_scores, fused_scores))
        else:
            raw_scores = np.maximum(raw_scores, flip_scores)
    clipped = np.clip(raw_scores, -1.0, 1.0)

    best_per_person: dict[int, tuple[float, str, str | None, str | None]] = {}
    has_names = bool(getattr(gallery, "display_names", None)) and len(gallery.display_names) == len(gallery.person_ids)
    has_ctypes = bool(getattr(gallery, "case_types", None)) and len(gallery.case_types) == len(gallery.person_ids)
    for idx, score_val in enumerate(clipped.tolist()):
        pid = gallery.person_ids[idx]
        cref = gallery.case_refs[idx]
        dname = gallery.display_names[idx] if has_names else None
        ctype = gallery.case_types[idx] if has_ctypes else None
        prev = best_per_person.get(pid)
        if prev is None or score_val > prev[0]:
            best_per_person[pid] = (float(score_val), cref, dname, ctype)

    ranked = sorted(
        ((pid, val[1], val[0], val[2], val[3]) for pid, val in best_per_person.items()),
        key=lambda item: item[2],
        reverse=True,
    )
    best_pid, best_cref, best_score, best_dname, best_ctype = ranked[0]
    second_best = ranked[1][2] if len(ranked) >= 2 else None

    if best_score < float(match_threshold):
        return MatchOutcome(
            kind="no_match",
            best_person_id=None,
            best_case_ref=None,
            similarity_score=round(best_score, 6),
            second_best_score=round(second_best, 6) if second_best is not None else None,
            ambiguous=False,
            uncertain=False,
            best_display_name=None,
            best_case_type=None,
        )

    is_ambiguous = bool(
        second_best is not None and (best_score - second_best) <= float(ambiguity_margin)
    )
    is_uncertain = bool(
        is_ambiguous or best_score < (float(match_threshold) + float(uncertain_margin))
    )
    return MatchOutcome(
        kind="candidate",
        best_person_id=best_pid,
        best_case_ref=best_cref,
        similarity_score=round(best_score, 6),
        second_best_score=round(second_best, 6) if second_best is not None else None,
        ambiguous=is_ambiguous,
        uncertain=is_uncertain,
        best_display_name=best_dname,
        best_case_type=best_ctype,
    )


def crop_face_context_jpeg(
    frame_bgr: np.ndarray,
    bbox: tuple[float, float, float, float] | list[float],
    *,
    margin: float = 0.4,
    max_side: int = 480,
    jpeg_quality: int = 90,
) -> tuple[bytes, dict[str, Any]]:
    """Crop context box expanded by `margin` on every side, resize <= max_side, and return (JPEG bytes, crop meta)."""
    if frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
        raise ValueError("Expected BGR image of shape (H, W, 3)")
    img_h, img_w = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])
    x1, y1, x2, y2 = (float(v) for v in bbox)
    bw = max(1.0, x2 - x1)
    bh = max(1.0, y2 - y1)
    pad_x = bw * float(margin)
    pad_y = bh * float(margin)

    cx1 = max(0, int(np.floor(x1 - pad_x)))
    cy1 = max(0, int(np.floor(y1 - pad_y)))
    cx2 = min(img_w, int(np.ceil(x2 + pad_x)))
    cy2 = min(img_h, int(np.ceil(y2 + pad_y)))
    # Ensure we never silently store the exact full high-res frame unless image <= crop size
    if cx2 <= cx1 or cy2 <= cy1:
        cx1, cy1, cx2, cy2 = 0, 0, min(img_w, max(1, int(max_side))), min(img_h, max(1, int(max_side)))

    crop_w = max(1, cx2 - cx1)
    crop_h = max(1, cy2 - cy1)
    rx1 = max(0.0, min(1.0, (x1 - cx1) / float(crop_w)))
    ry1 = max(0.0, min(1.0, (y1 - cy1) / float(crop_h)))
    rx2 = max(rx1, min(1.0, (x2 - cx1) / float(crop_w)))
    ry2 = max(ry1, min(1.0, (y2 - cy1) / float(crop_h)))

    import cv2

    crop_bgr = frame_bgr[cy1:cy2, cx1:cx2]
    max_dim = max(crop_w, crop_h)
    if max_dim > int(max_side):
        scale = float(max_side) / float(max_dim)
        new_w = max(1, int(round(crop_w * scale)))
        new_h = max(1, int(round(crop_h * scale)))
        crop_resized = cv2.resize(crop_bgr, (new_w, new_h), interpolation=cv2.INTER_AREA)
    else:
        crop_resized = crop_bgr
        new_w, new_h = crop_w, crop_h

    ok_jpg, enc_buf = cv2.imencode(".jpg", crop_resized, [int(cv2.IMWRITE_JPEG_QUALITY), max(35, min(95, int(jpeg_quality)))])
    if not ok_jpg or enc_buf is None:
        crop_rgb = crop_bgr[:, :, ::-1]
        pil_img = Image.fromarray(np.ascontiguousarray(crop_rgb), mode="RGB")
        if max(pil_img.size) > int(max_side):
            pil_img = pil_img.resize((new_w, new_h), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        pil_img.save(out, format="JPEG", quality=int(jpeg_quality))
        jpeg_data = out.getvalue()
    else:
        jpeg_data = enc_buf.tobytes()

    meta = {
        "crop_bbox_norm": {
            "x1": round(rx1, 6),
            "y1": round(ry1, 6),
            "x2": round(rx2, 6),
            "y2": round(ry2, 6),
        },
        "context_margin": float(margin),
        "crop_size": [int(new_w), int(new_h)],
    }
    return jpeg_data, meta


def crop_face_evidence_jpeg(
    frame_bgr: np.ndarray,
    bbox: tuple[float, float, float, float] | list[float],
    *,
    margin: float = 0.4,
    max_side: int = 480,
    jpeg_quality: int = 90,
) -> bytes:
    """Crop padded face ROI clipped to frame bounds, resize <= max_side, encode EXIF-free JPEG."""
    jpeg_bytes, _ = crop_face_context_jpeg(
        frame_bgr,
        bbox,
        margin=margin,
        max_side=max_side,
        jpeg_quality=jpeg_quality,
    )
    return jpeg_bytes


def zoom_snapshot_to_margin(
    plain_bytes: bytes,
    bbox_json: dict[str, Any] | None,
    *,
    margin: float = 0.4,
    max_side: int = 480,
    quality: int = 90,
) -> tuple[bytes, dict[str, Any] | None]:
    """Tighten a legacy wider-margin snapshot around its crop_bbox_norm if context_margin > margin + 0.05."""
    meta = dict(bbox_json or {}) if bbox_json else None
    if not meta:
        return plain_bytes, meta
    cb = meta.get("crop_bbox_norm")
    old_margin = meta.get("context_margin")
    try:
        old_m = float(old_margin) if old_margin is not None else None
    except (TypeError, ValueError):
        old_m = None
    if not isinstance(cb, dict) or old_m is None or old_m <= float(margin) + 0.05:
        return plain_bytes, meta
    try:
        nx1 = float(cb["x1"])
        ny1 = float(cb["y1"])
        nx2 = float(cb["x2"])
        ny2 = float(cb["y2"])
    except (KeyError, TypeError, ValueError):
        return plain_bytes, meta
    if nx2 <= nx1 or ny2 <= ny1:
        return plain_bytes, meta

    try:
        with Image.open(io.BytesIO(plain_bytes)) as src_im:
            im = src_im.convert("RGB")
    except Exception:
        return plain_bytes, meta

    w, h = im.size
    fx1, fy1, fx2, fy2 = nx1 * w, ny1 * h, nx2 * w, ny2 * h
    fw = max(1.0, fx2 - fx1)
    fh = max(1.0, fy2 - fy1)
    pad_x = fw * float(margin)
    pad_y = fh * float(margin)

    cx1 = max(0, int(np.floor(fx1 - pad_x)))
    cy1 = max(0, int(np.floor(fy1 - pad_y)))
    cx2 = min(w, int(np.ceil(fx2 + pad_x)))
    cy2 = min(h, int(np.ceil(fy2 + pad_y)))
    if cx2 <= cx1 or cy2 <= cy1:
        return plain_bytes, meta

    cropped = im.crop((cx1, cy1, cx2, cy2))
    cw, ch = max(1, cx2 - cx1), max(1, cy2 - cy1)
    rx1 = max(0.0, min(1.0, (fx1 - cx1) / float(cw)))
    ry1 = max(0.0, min(1.0, (fy1 - cy1) / float(ch)))
    rx2 = max(rx1, min(1.0, (fx2 - cx1) / float(cw)))
    ry2 = max(ry1, min(1.0, (fy2 - cy1) / float(ch)))

    max_dim = max(cropped.size)
    if max_dim > int(max_side):
        scale = float(max_side) / float(max_dim)
        cropped = cropped.resize(
            (max(1, int(round(cropped.width * scale))), max(1, int(round(cropped.height * scale)))),
            Image.Resampling.LANCZOS,
        )

    out = io.BytesIO()
    cropped.save(out, format="JPEG", quality=int(quality))
    updated_meta = {
        **meta,
        "crop_bbox_norm": {
            "x1": round(rx1, 6),
            "y1": round(ry1, 6),
            "x2": round(rx2, 6),
            "y2": round(ry2, 6),
        },
        "context_margin": float(margin),
        "crop_size": [int(cropped.width), int(cropped.height)],
    }
    return out.getvalue(), updated_meta
