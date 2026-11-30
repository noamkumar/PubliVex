from __future__ import annotations

import base64
import io

import numpy as np
from PIL import Image


def rgb_to_bgr(rgb_image: np.ndarray) -> np.ndarray:
    """Convert an HxWx3 uint8 RGB numpy array into contiguous BGR for InsightFace/OpenCV."""
    arr = np.asarray(rgb_image)
    if arr.ndim != 3 or arr.shape[2] != 3 or arr.dtype != np.uint8:
        raise ValueError("Expected HxWx3 uint8 RGB array.")
    return np.ascontiguousarray(arr[..., ::-1], dtype=np.uint8)


def encode_png_data_url(bgr_image: np.ndarray) -> str:
    """Encode an HxWx3 uint8 BGR array as a base64 PNG data URL without touching disk."""
    arr = np.asarray(bgr_image)
    if arr.ndim != 3 or arr.shape[2] != 3 or arr.dtype != np.uint8:
        raise ValueError("Expected HxWx3 uint8 BGR array.")
    rgb = np.ascontiguousarray(arr[..., ::-1], dtype=np.uint8)
    pil_img = Image.fromarray(rgb, mode="RGB")
    buf = io.BytesIO()
    pil_img.save(buf, format="PNG")
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"
