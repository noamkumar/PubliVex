from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from ai_engine.face_detection.detector import file_sha256_prefix
from ai_engine.face_matching.similarity import NORM_TOLERANCE

ALIGNMENT_SPEC = "arcface_112_5pt_similarity"
EMBEDDING_NORMALIZATION = "l2"
SIMILARITY_METRIC = "cosine"


class ArcFaceRecognizerWrapper:
    """Wraps InsightFace ArcFaceONNX alignment + CNN embedding extraction."""

    def __init__(self, rec_model: Any, *, pack_name: str) -> None:
        from insightface.utils import face_align  # Lazy import inside worker

        self._rec_model = rec_model
        self._face_align = face_align
        model_file = getattr(rec_model, "model_file", None) or "arcface"
        stem = Path(str(model_file)).stem
        self.model_name = f"{pack_name}/{stem}"
        if model_file and Path(str(model_file)).is_file():
            self.model_version = f"{pack_name}-{file_sha256_prefix(model_file)}"
        else:
            self.model_version = f"{pack_name}-unknown"

        out_shape = getattr(rec_model, "output_shape", None)
        if not out_shape or not isinstance(out_shape[-1], int) or out_shape[-1] <= 0:
            raise RuntimeError("Unable to read embedding dimension from loaded recognition model.")
        self.dimension = int(out_shape[-1])
        input_size = getattr(rec_model, "input_size", (112, 112))
        self.input_image_size = int(input_size[0])
        try:
            self.providers_in_use = list(rec_model.session.get_providers())
        except Exception:
            self.providers_in_use = []

    def align_and_extract(
        self,
        bgr_image: np.ndarray,
        landmarks: list[tuple[float, float]],
    ) -> tuple[np.ndarray, np.ndarray]:
        """Align the face via 5-point similarity transform and extract L2-normalized float32 vector."""
        kps_arr = np.asarray(landmarks, dtype=np.float32)
        aligned_bgr = self._face_align.norm_crop(
            bgr_image,
            landmark=kps_arr,
            image_size=self.input_image_size,
            mode="arcface",
        )
        raw_feat = self._rec_model.get_feat(aligned_bgr)
        vec = np.asarray(raw_feat, dtype=np.float32).reshape(-1)
        if vec.size != self.dimension:
            raise ValueError(f"Expected {self.dimension}-D vector, got {vec.size}.")
        if not np.all(np.isfinite(vec)):
            raise ValueError("Model returned non-finite embedding values.")
        norm = float(np.linalg.norm(vec))
        if norm <= 0.0:
            raise ValueError("Model returned zero-norm embedding vector.")
        normed = (vec / norm).astype(np.float32)
        final_norm = float(np.linalg.norm(normed))
        if abs(final_norm - 1.0) > NORM_TOLERANCE:
            raise ValueError(f"Normalized vector norm out of tolerance: {final_norm}.")
        return aligned_bgr, normed
