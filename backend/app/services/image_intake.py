from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import io
import os
import tempfile
import time

import cv2
from fastapi import UploadFile
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import Settings
from app.errors import AppError

UPLOAD_CHUNK_BYTES = 64 * 1024
ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG"}


@dataclass(frozen=True, slots=True)
class ProcessedFaceImage:
    rgb_array: np.ndarray
    jpeg_bytes: bytes
    width: int
    height: int
    sha256: str
    decode_ms: float


@dataclass(frozen=True, slots=True)
class ProcessedFloorPlanImage:
    image_bytes: bytes
    mime_type: str
    ext: str
    width: int
    height: int
    sha256: str


async def stream_image_upload_bytes(upload_file: UploadFile, max_mb: int, *, field_name: str = "photo") -> bytes:
    """Stream upload into a spooled temp file enforcing byte cap without trusting Content-Length."""
    max_bytes = int(max_mb) * 1024 * 1024
    fd, tmp_name = tempfile.mkstemp(prefix="pvx_img_", suffix=".upload")
    total = 0
    try:
        with os.fdopen(fd, "wb") as handle:
            while True:
                chunk = await upload_file.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise AppError(
                        413,
                        "IMAGE_TOO_LARGE",
                        f"Uploaded image exceeds maximum {max_mb} MB limit.",
                        {field_name: f"File size exceeds {max_mb} MB limit."},
                    )
                handle.write(chunk)

        if total == 0:
            raise AppError(
                422,
                "INVALID_IMAGE",
                "Uploaded image is empty.",
                {field_name: "Uploaded image is empty."},
            )

        with open(tmp_name, "rb") as reader:
            return reader.read()
    finally:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass


def _decode_exif_oriented_pil(
    raw_bytes: bytes,
    *,
    max_pixels: int,
    field_name: str = "photo",
) -> tuple[Image.Image, str]:
    """Validate real PNG/JPEG bytes safely, block pixel bombs/animations, apply EXIF orientation."""
    if not raw_bytes:
        raise AppError(422, "INVALID_IMAGE", "Uploaded image is empty.", {field_name: "Uploaded image is empty."})

    prev_max_pixels = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max(max_pixels, 1)
    try:
        try:
            img = Image.open(io.BytesIO(raw_bytes))
        except Image.DecompressionBombError as exc:
            raise AppError(
                422,
                "IMAGE_DIMENSIONS_TOO_LARGE",
                f"Image pixel count exceeds safe limit ({max_pixels} pixels).",
                {field_name: "Image dimensions exceed maximum allowed pixel limit."},
            ) from exc
        except (UnidentifiedImageError, OSError, SyntaxError) as exc:
            raise AppError(
                422,
                "INVALID_IMAGE",
                "Uploaded file could not be decoded as a valid image.",
                {field_name: "Upload a valid JPEG or PNG image."},
            ) from exc

        orig_format = (img.format or "").upper()
        if orig_format not in ALLOWED_IMAGE_FORMATS:
            raise AppError(
                422,
                "UNSUPPORTED_IMAGE_TYPE",
                "Unsupported image format. Only JPEG and PNG files are accepted.",
                {field_name: "Only JPEG and PNG images are accepted."},
            )

        if getattr(img, "is_animated", False) or getattr(img, "n_frames", 1) > 1:
            raise AppError(
                422,
                "UNSUPPORTED_IMAGE_TYPE",
                "Animated images are not supported.",
                {field_name: "Animated images are not supported."},
            )

        raw_w, raw_h = img.size
        if raw_w <= 0 or raw_h <= 0:
            raise AppError(422, "INVALID_IMAGE", "Invalid image dimensions.", {field_name: "Invalid image dimensions."})
        if raw_w * raw_h > max_pixels:
            raise AppError(
                422,
                "IMAGE_DIMENSIONS_TOO_LARGE",
                f"Image resolution ({raw_w}x{raw_h}) exceeds maximum {max_pixels} pixels.",
                {field_name: f"Image exceeds {max_pixels} maximum pixels."},
            )

        try:
            img.load()
            oriented = ImageOps.exif_transpose(img)
            oriented.load()
        except Image.DecompressionBombError as exc:
            raise AppError(
                422,
                "IMAGE_DIMENSIONS_TOO_LARGE",
                f"Image exceeds safe pixel limit ({max_pixels} pixels).",
                {field_name: "Image dimensions exceed maximum allowed pixel limit."},
            ) from exc
        except (OSError, SyntaxError, ValueError) as exc:
            raise AppError(
                422,
                "INVALID_IMAGE",
                "Image data appears truncated or corrupted.",
                {field_name: "Image data appears truncated or corrupted."},
            ) from exc

        w, h = oriented.size
        if w * h > max_pixels:
            raise AppError(
                422,
                "IMAGE_DIMENSIONS_TOO_LARGE",
                f"Oriented image ({w}x{h}) exceeds maximum {max_pixels} pixels.",
                {field_name: f"Image exceeds {max_pixels} maximum pixels."},
            )
        return oriented, orig_format
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max_pixels


def normalize_and_reencode_image(raw_bytes: bytes, settings: Settings) -> ProcessedFaceImage:
    """Verify real JPEG/PNG, block pixel bombs/animations, EXIF-orient, strip metadata, and re-encode JPEG 95."""
    t0 = time.perf_counter()
    max_pixels = int(settings.FACE_MAX_PIXELS)
    max_side = int(settings.FACE_STORE_MAX_SIDE)
    oriented, _ = _decode_exif_oriented_pil(raw_bytes, max_pixels=max_pixels, field_name="photo")

    # Composite alpha onto pure white or normalize non-RGB modes (grayscale/CMYK/palette)
    has_alpha = oriented.mode in {"RGBA", "LA"} or (
        oriented.mode == "P" and "transparency" in oriented.info
    )
    if has_alpha:
        rgba = oriented.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.split()[3])
        rgb_img = canvas
    elif oriented.mode != "RGB":
        rgb_img = oriented.convert("RGB")
    else:
        rgb_img = oriented

    w, h = rgb_img.size
    rgb_arr = np.asarray(rgb_img, dtype=np.uint8)
    long_side = max(w, h)
    if long_side > max_side:
        scale = max_side / float(long_side)
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        rgb_arr = cv2.resize(rgb_arr, (new_w, new_h), interpolation=cv2.INTER_AREA)

    clean_pil = Image.fromarray(rgb_arr, mode="RGB")
    out_buf = io.BytesIO()
    clean_pil.save(out_buf, format="JPEG", quality=95)
    jpeg_bytes = out_buf.getvalue()

    stored_pil = Image.open(io.BytesIO(jpeg_bytes))
    stored_pil.load()
    final_rgb = np.ascontiguousarray(np.asarray(stored_pil.convert("RGB"), dtype=np.uint8))
    final_h, final_w = int(final_rgb.shape[0]), int(final_rgb.shape[1])
    checksum = hashlib.sha256(jpeg_bytes).hexdigest()
    decode_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return ProcessedFaceImage(
        rgb_array=final_rgb,
        jpeg_bytes=jpeg_bytes,
        width=final_w,
        height=final_h,
        sha256=checksum,
        decode_ms=decode_ms,
    )


def normalize_and_reencode_floorplan_bytes(raw_bytes: bytes, settings: Settings) -> ProcessedFloorPlanImage:
    """Validate floor-plan PNG/JPEG, EXIF-orient, resize to FLOORPLAN_MAX_SIDE, and re-encode without metadata."""
    max_pixels = int(settings.FLOORPLAN_MAX_PIXELS)
    max_side = int(settings.FLOORPLAN_MAX_SIDE)
    oriented, orig_format = _decode_exif_oriented_pil(raw_bytes, max_pixels=max_pixels, field_name="file")

    if orig_format == "PNG":
        target_img = oriented.convert("RGBA" if oriented.mode in {"RGBA", "LA", "P"} else "RGB")
        mime_type = "image/png"
        ext = "png"
    else:
        target_img = oriented.convert("RGB")
        mime_type = "image/jpeg"
        ext = "jpg"

    w, h = target_img.size
    long_side = max(w, h)
    if long_side > max_side:
        scale = max_side / float(long_side)
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        target_img = target_img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    # Fresh Image strips all EXIF, ICC, XMP, and text metadata chunks cleanly
    clean_img = Image.new(target_img.mode, target_img.size)
    clean_img.paste(target_img)

    out_buf = io.BytesIO()
    if orig_format == "PNG":
        clean_img.save(out_buf, format="PNG", optimize=True)
    else:
        clean_img.save(out_buf, format="JPEG", quality=92)
    out_bytes = out_buf.getvalue()
    final_w, final_h = clean_img.size
    return ProcessedFloorPlanImage(
        image_bytes=out_bytes,
        mime_type=mime_type,
        ext=ext,
        width=final_w,
        height=final_h,
        sha256=hashlib.sha256(out_bytes).hexdigest(),
    )


async def intake_uploaded_face_image(upload_file: UploadFile, settings: Settings) -> ProcessedFaceImage:
    raw_bytes = await stream_image_upload_bytes(upload_file, settings.FACE_MAX_UPLOAD_MB, field_name="photo")
    return await asyncio.to_thread(normalize_and_reencode_image, raw_bytes, settings)


async def intake_uploaded_floorplan_image(upload_file: UploadFile, settings: Settings) -> ProcessedFloorPlanImage:
    raw_bytes = await stream_image_upload_bytes(upload_file, settings.FLOORPLAN_MAX_MB, field_name="file")
    return await asyncio.to_thread(normalize_and_reencode_floorplan_bytes, raw_bytes, settings)
