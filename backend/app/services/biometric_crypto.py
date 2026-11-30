from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken
import numpy as np

from app.config import Settings
from app.errors import AppError


def _get_biometric_fernet(settings: Settings) -> Fernet:
    key = (settings.BIOMETRIC_ENCRYPTION_KEY or "").strip()
    if not key:
        raise AppError(500, "BIOMETRIC_KEY_MISSING", "Biometric encryption key is not configured.")
    return Fernet(key.encode("utf-8"))


def encrypt_biometric_bytes(plaintext: bytes, settings: Settings) -> bytes:
    """Encrypt raw biometric media bytes with BIOMETRIC_ENCRYPTION_KEY (never SECRETS_ENCRYPTION_KEY)."""
    return _get_biometric_fernet(settings).encrypt(plaintext)


def decrypt_biometric_bytes(token: bytes, settings: Settings) -> bytes:
    """Decrypt stored biometric bytes with BIOMETRIC_ENCRYPTION_KEY."""
    try:
        return _get_biometric_fernet(settings).decrypt(token)
    except InvalidToken as exc:
        raise AppError(500, "BIOMETRIC_DECRYPT_FAILED", "Stored biometric asset could not be decrypted.") from exc


def encrypt_embedding_vector(vector_bytes: bytes, expected_dimension: int, settings: Settings) -> bytes:
    """Validate little-endian float32 byte length and Fernet-encrypt for DB storage."""
    expected_len = int(expected_dimension) * 4
    if len(vector_bytes) != expected_len:
        raise ValueError(
            f"Invalid embedding vector byte length {len(vector_bytes)}; expected {expected_len} for dimension {expected_dimension}."
        )
    return encrypt_biometric_bytes(vector_bytes, settings)


def decrypt_embedding_vector(token: bytes, expected_dimension: int, settings: Settings) -> np.ndarray:
    """Decrypt stored vector blob and validate exact float32 byte length."""
    raw = decrypt_biometric_bytes(token, settings)
    expected_len = int(expected_dimension) * 4
    if len(raw) != expected_len:
        raise ValueError(
            f"Corrupted embedding vector byte length {len(raw)}; expected {expected_len}."
        )
    return np.frombuffer(raw, dtype="<f4").copy()
