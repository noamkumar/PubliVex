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


def classify_probe_quality(
    det_score: float,
    face_px: float,
    *,
    min_det_score: float,
    min_face_px: int,
) -> bool:
    """Return True if probe face passes quality gate for matching; False means 'low_quality'."""
    return float(det_score) >= float(min_det_score) and float(face_px) >= float(min_face_px)


def match_probe_against_gallery(
    *,
    probe_vec: np.ndarray | bytes,
    probe_meta: dict[str, Any],
    gallery: GallerySnapshot,
    match_threshold: float,
    ambiguity_margin: float,
    uncertain_margin: float,
) -> MatchOutcome:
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
    clipped = np.clip(raw_scores, -1.0, 1.0)

    best_per_person: dict[int, tuple[float, str, str | None]] = {}
    has_names = bool(getattr(gallery, "display_names", None)) and len(gallery.display_names) == len(gallery.person_ids)
    for idx, score_val in enumerate(clipped.tolist()):
        pid = gallery.person_ids[idx]
        cref = gallery.case_refs[idx]
        dname = gallery.display_names[idx] if has_names else None
        prev = best_per_person.get(pid)
        if prev is None or score_val > prev[0]:
            best_per_person[pid] = (float(score_val), cref, dname)

    ranked = sorted(
        ((pid, val[1], val[0], val[2]) for pid, val in best_per_person.items()),
        key=lambda item: item[2],
        reverse=True,
    )
    best_pid, best_cref, best_score, best_dname = ranked[0]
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
    )


def crop_face_evidence_jpeg(
    frame_bgr: np.ndarray,
    bbox: tuple[float, float, float, float] | list[float],
    *,
    margin: float = 0.4,
    max_side: int = 512,
    jpeg_quality: int = 90,
) -> bytes:
    """Crop padded face ROI clipped to frame bounds, resize <= max_side, encode EXIF-free JPEG."""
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
    if cx2 <= cx1 or cy2 <= cy1:
        cx1, cy1, cx2, cy2 = 0, 0, min(img_w, max(1, int(max_side))), min(img_h, max(1, int(max_side)))

    crop_bgr = frame_bgr[cy1:cy2, cx1:cx2]
    crop_rgb = crop_bgr[:, :, ::-1]
    pil_img = Image.fromarray(np.ascontiguousarray(crop_rgb), mode="RGB")

    max_dim = max(pil_img.size)
    if max_dim > int(max_side):
        scale = float(max_side) / float(max_dim)
        new_w = max(1, int(round(pil_img.width * scale)))
        new_h = max(1, int(round(pil_img.height * scale)))
        pil_img = pil_img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    out = io.BytesIO()
    pil_img.save(out, format="JPEG", quality=int(jpeg_quality))
    return out.getvalue()
