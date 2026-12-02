from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from ai_engine.face_matching.similarity import cosine_similarity, validate_normalized_vector
from ai_engine.worker import FaceEngineClient
from app.config import Settings
from app.services.analysis.matcher import classify_probe_quality
from app.services.image_intake import normalize_and_reencode_image

ALLOWED_EXTS = {".jpg", ".jpeg", ".png"}


@dataclass(slots=True)
class EvalRejectedImage:
    path: str
    category: str
    reason: str


@dataclass(slots=True)
class EvalComparisonRow:
    category: str  # "genuine" | "impostor"
    person_id: str
    probe_file: str
    compared_person_id: str
    score: float


def _quantile_summary(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    arr = np.sort(np.asarray(values, dtype=np.float64))
    n = arr.size
    return {
        "min": round(float(arr[0]), 4),
        "p5": round(float(np.percentile(arr, 5)), 4),
        "median": round(float(np.percentile(arr, 50)), 4),
        "p95": round(float(np.percentile(arr, 95)), 4),
        "max": round(float(arr[-1]), 4),
    }


def _collect_images(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(
        p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in ALLOWED_EXTS
    )


def _extract_single_face_embedding(
    img_path: Path,
    *,
    category: str,
    face_engine: FaceEngineClient,
    settings: Settings,
) -> tuple[np.ndarray | None, dict[str, Any] | None, EvalRejectedImage | None]:
    try:
        processed = normalize_and_reencode_image(img_path.read_bytes(), settings)
    except Exception as exc:
        return None, None, EvalRejectedImage(path=str(img_path), category=category, reason=f"DECODE_ERROR: {exc}")

    bgr = processed.rgb_array[:, :, ::-1].copy()
    try:
        res = face_engine.analyze_frame(
            bgr,
            det_size=settings.ANALYSIS_DET_SIZE,
            max_faces=settings.MAX_FACES_PER_FRAME,
        )
    except Exception as exc:
        return None, None, EvalRejectedImage(path=str(img_path), category=category, reason=f"ENGINE_ERROR: {exc}")

    faces = res.get("faces") or []
    if not faces:
        return None, None, EvalRejectedImage(path=str(img_path), category=category, reason="NO_FACE_DETECTED")

    primary = faces[0]
    det_score = float(primary.get("det_score") or 0.0)
    face_px = float(primary.get("face_px") or 0.0)
    if not classify_probe_quality(
        det_score,
        face_px,
        min_det_score=settings.PROBE_MIN_DET_SCORE,
        min_face_px=settings.PROBE_MIN_FACE_PX,
    ):
        reason = (
            f"LOW_DET_SCORE({det_score:.2f}<{settings.PROBE_MIN_DET_SCORE:.2f})"
            if det_score < settings.PROBE_MIN_DET_SCORE
            else f"FACE_TOO_SMALL({face_px:.1f}<{settings.PROBE_MIN_FACE_PX})"
        )
        return None, None, EvalRejectedImage(path=str(img_path), category=category, reason=reason)

    emb_bytes = primary.get("embedding_bytes")
    if primary.get("embedding_error") or not emb_bytes:
        return None, None, EvalRejectedImage(
            path=str(img_path),
            category=category,
            reason=f"INVALID_EMBEDDING: {primary.get('embedding_error') or 'missing'}",
        )

    vec = validate_normalized_vector(emb_bytes, name="eval_embedding")
    return vec.copy(), res["engine"], None


def run_face_evaluation(
    *,
    eval_dir: Path,
    face_engine: FaceEngineClient,
    settings: Settings,
    csv_path: Path | None = None,
) -> dict[str, Any]:
    """Run in-memory genuine/impostor similarity evaluation without touching DB or storage."""
    if not eval_dir.is_dir():
        raise FileNotFoundError(f"Evaluation directory not found: {eval_dir}")

    face_engine.warmup()

    person_dirs = sorted(
        p for p in eval_dir.iterdir() if p.is_dir() and p.name.lower() != "unknown"
    )
    unknown_dir = eval_dir / "unknown"

    rejected: list[EvalRejectedImage] = []
    gallery_by_person: dict[str, list[tuple[np.ndarray, dict[str, Any]]]] = {}
    probes_by_person: dict[str, list[tuple[str, np.ndarray, dict[str, Any]]]] = {}
    unknown_probes: list[tuple[str, np.ndarray, dict[str, Any]]] = []

    counts = {
        "persons": len(person_dirs),
        "enroll_images": 0,
        "enroll_accepted": 0,
        "probe_images": 0,
        "probe_accepted": 0,
        "unknown_images": 0,
        "unknown_accepted": 0,
    }

    for pdir in person_dirs:
        pid = pdir.name
        for img_path in _collect_images(pdir / "enroll"):
            counts["enroll_images"] += 1
            vec, meta, rej = _extract_single_face_embedding(
                img_path, category="enroll", face_engine=face_engine, settings=settings
            )
            if rej is not None:
                rejected.append(rej)
            elif vec is not None and meta is not None:
                counts["enroll_accepted"] += 1
                gallery_by_person.setdefault(pid, []).append((vec, meta))

        for img_path in _collect_images(pdir / "probe"):
            counts["probe_images"] += 1
            vec, meta, rej = _extract_single_face_embedding(
                img_path, category="probe", face_engine=face_engine, settings=settings
            )
            if rej is not None:
                rejected.append(rej)
            elif vec is not None and meta is not None:
                counts["probe_accepted"] += 1
                probes_by_person.setdefault(pid, []).append((img_path.name, vec, meta))

    for img_path in _collect_images(unknown_dir):
        counts["unknown_images"] += 1
        vec, meta, rej = _extract_single_face_embedding(
            img_path, category="unknown", face_engine=face_engine, settings=settings
        )
        if rej is not None:
            rejected.append(rej)
        elif vec is not None and meta is not None:
            counts["unknown_accepted"] += 1
            unknown_probes.append((img_path.name, vec, meta))

    comparison_rows: list[EvalComparisonRow] = []
    genuine_scores: list[float] = []
    impostor_scores: list[float] = []

    gallery_persons = sorted(gallery_by_person.keys())

    for pid, probe_list in probes_by_person.items():
        for probe_name, p_vec, p_meta in probe_list:
            for g_pid in gallery_persons:
                g_entries = gallery_by_person[g_pid]
                best_score = max(
                    cosine_similarity(p_vec, g_vec, meta_a=p_meta, meta_b=g_meta)
                    for g_vec, g_meta in g_entries
                )
                cls = "genuine" if g_pid == pid else "impostor"
                if cls == "genuine":
                    genuine_scores.append(best_score)
                else:
                    impostor_scores.append(best_score)
                comparison_rows.append(
                    EvalComparisonRow(
                        category=cls,
                        person_id=pid,
                        probe_file=probe_name,
                        compared_person_id=g_pid,
                        score=round(best_score, 6),
                    )
                )

    for u_name, u_vec, u_meta in unknown_probes:
        for g_pid in gallery_persons:
            g_entries = gallery_by_person[g_pid]
            best_score = max(
                cosine_similarity(u_vec, g_vec, meta_a=u_meta, meta_b=g_meta)
                for g_vec, g_meta in g_entries
            )
            impostor_scores.append(best_score)
            comparison_rows.append(
                EvalComparisonRow(
                    category="impostor",
                    person_id="unknown",
                    probe_file=u_name,
                    compared_person_id=g_pid,
                    score=round(best_score, 6),
                )
            )

    if csv_path is not None:
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["category", "person_id", "probe_file", "compared_person_id", "score"])
            for row in comparison_rows:
                writer.writerow([row.category, row.person_id, row.probe_file, row.compared_person_id, f"{row.score:.6f}"])

    n_gen = len(genuine_scores)
    n_imp = len(impostor_scores)
    sweep: list[dict[str, Any]] = []
    zero_fa_threshold: float | None = None
    eer_threshold: float | None = None
    best_eer_diff = float("inf")

    for step_idx in range(15):  # 0.20 .. 0.90 step 0.05
        th = round(0.20 + step_idx * 0.05, 2)
        fa = sum(1 for s in impostor_scores if s >= th)
        fr = sum(1 for s in genuine_scores if s < th)
        far = (fa / n_imp) if n_imp > 0 else 0.0
        frr = (fr / n_gen) if n_gen > 0 else 0.0
        sweep.append(
            {
                "threshold": th,
                "far": round(far, 6),
                "frr": round(frr, 6),
                "false_accepts": fa,
                "false_rejects": fr,
            }
        )
        if n_imp > 0 and fa == 0 and zero_fa_threshold is None:
            zero_fa_threshold = th
        if n_gen > 0 and n_imp > 0:
            diff = abs(far - frr)
            if diff < best_eer_diff:
                best_eer_diff = diff
                eer_threshold = th

    far_95_upper_bound = round(3.0 / n_imp, 6) if n_imp > 0 else None

    return {
        "counts": {
            **counts,
            "rejected_count": len(rejected),
            "genuine_comparisons": n_gen,
            "impostor_comparisons": n_imp,
        },
        "rejected": [
            {"path": r.path, "category": r.category, "reason": r.reason} for r in rejected
        ],
        "genuine_dist": _quantile_summary(genuine_scores),
        "impostor_dist": _quantile_summary(impostor_scores),
        "sweep": sweep,
        "zero_fa_threshold": zero_fa_threshold,
        "eer_threshold": eer_threshold,
        "far_95_upper_bound": far_95_upper_bound,
        "genuine_scores": genuine_scores,
        "impostor_scores": impostor_scores,
        "note": "PROVISIONAL small-sample evaluation; not statistically representative; scores are not probabilities.",
    }
