from __future__ import annotations

from typing import Any, Mapping

import numpy as np

NORM_TOLERANCE = 1e-3
COMPATIBILITY_FIELDS = (
    "model_name",
    "model_version",
    "dimension",
    "alignment_spec",
    "embedding_normalization",
)


class IncompatibleEmbeddingError(ValueError):
    """Raised when attempting to compare embeddings from incompatible models or configs."""


def validate_normalized_vector(
    vector: np.ndarray | list[float] | bytes,
    *,
    expected_dim: int | None = None,
    name: str = "embedding",
) -> np.ndarray:
    """Validate that vector is finite 1D float32 with L2 norm within NORM_TOLERANCE of 1.0."""
    if isinstance(vector, (bytes, bytearray, memoryview)):
        arr = np.frombuffer(vector, dtype="<f4")
    else:
        arr = np.asarray(vector, dtype=np.float32)

    if arr.ndim != 1 or arr.size == 0:
        raise ValueError(f"{name} must be a non-empty 1D vector.")
    if expected_dim is not None and arr.size != expected_dim:
        raise ValueError(f"{name} dimension mismatch: expected {expected_dim}, got {arr.size}.")
    if not np.all(np.isfinite(arr)):
        raise ValueError(f"{name} contains non-finite values (NaN or Inf).")

    norm = float(np.linalg.norm(arr))
    if abs(norm - 1.0) > NORM_TOLERANCE:
        raise ValueError(f"{name} must be L2-normalized (norm={norm:.6f}, expected 1.0 +/- {NORM_TOLERANCE}).")
    return arr


def _read_field(meta: Any, field: str) -> Any:
    if isinstance(meta, Mapping):
        return meta.get(field)
    return getattr(meta, field, None)


def are_compatible(meta_a: Any, meta_b: Any) -> tuple[bool, str | None]:
    """Check whether two embedding metadata descriptors can be meaningfully compared."""
    mismatches: list[str] = []
    for field in COMPATIBILITY_FIELDS:
        val_a = _read_field(meta_a, field)
        val_b = _read_field(meta_b, field)
        if val_a is None or val_b is None or val_a != val_b:
            mismatches.append(f"{field} ({val_a!r} != {val_b!r})")
    if mismatches:
        return False, "Incompatible embeddings: " + ", ".join(mismatches)
    return True, None


def check_compatible(meta_a: Any, meta_b: Any) -> None:
    """Raise IncompatibleEmbeddingError if embedding metadata differs on model/version/dimension/alignment/norm."""
    ok, reason = are_compatible(meta_a, meta_b)
    if not ok:
        raise IncompatibleEmbeddingError(reason or "Incompatible embeddings.")


def cosine_similarity(
    vec_a: np.ndarray | list[float] | bytes,
    vec_b: np.ndarray | list[float] | bytes,
    *,
    meta_a: Any = None,
    meta_b: Any = None,
) -> float:
    """Compute cosine similarity between two L2-normalized vectors.

    Refuses vectors that differ in dimension, have non-finite values, deviate from
    unit norm by more than 1e-3, or carry incompatible model metadata.
    """
    if meta_a is not None or meta_b is not None:
        if meta_a is None or meta_b is None:
            raise IncompatibleEmbeddingError("Both metadata records must be supplied when checking compatibility.")
        check_compatible(meta_a, meta_b)

    a = validate_normalized_vector(vec_a, name="vec_a")
    b = validate_normalized_vector(vec_b, expected_dim=a.size, name="vec_b")
    score = float(np.dot(a, b))
    if score > 1.0:
        score = 1.0
    elif score < -1.0:
        score = -1.0
    return score
