from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from typing import Any

import cv2
import numpy as np


BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURES_DIR = BACKEND_ROOT / "tests" / "fixtures" / "faces"


def _load_face_patch(image_path: Path, size: tuple[int, int] = (150, 180)) -> np.ndarray:
    img = cv2.imread(str(image_path))
    if img is None:
        raise FileNotFoundError(f"Could not read face fixture image: {image_path}")
    return cv2.resize(img, size, interpolation=cv2.INTER_AREA)


def _blank_background(width: int, height: int, cam_label: str, *, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    canvas = np.full((height, width, 3), 215, dtype=np.uint8)
    # Subtle structured corridor texture so background is not flat uniform uint8
    noise = rng.integers(-6, 7, size=(height, width, 3), dtype=np.int16)
    canvas = np.clip(canvas.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    cv2.putText(canvas, cam_label, (24, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (50, 60, 70), 2, cv2.LINE_AA)
    return canvas


def _write_clip(path: Path, frames: list[np.ndarray], *, fps: float = 4.0) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    h, w = frames[0].shape[:2]
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, fps, (w, h))
    if not writer.isOpened():
        raise RuntimeError(f"Failed to open OpenCV VideoWriter for {path}")
    try:
        for fr in frames:
            writer.write(fr)
    finally:
        writer.release()
    return {
        "file": str(path),
        "frames": len(frames),
        "fps": fps,
        "duration_seconds": round(len(frames) / fps, 3),
        "width": w,
        "height": h,
    }


def _paste_patch(frame: np.ndarray, patch: np.ndarray, x: int, y: int) -> np.ndarray:
    out = frame.copy()
    ph, pw = patch.shape[:2]
    fh, fw = out.shape[:2]
    x0 = max(0, min(fw - pw, int(x)))
    y0 = max(0, min(fh - ph, int(y)))
    out[y0 : y0 + ph, x0 : x0 + pw] = patch
    return out


def generate_synthetic_multicam(
    output_dir: Path,
    *,
    fixtures_dir: Path | None = None,
    base_time_utc: datetime | None = None,
    fps: float = 4.0,
) -> dict[str, Any]:
    """Generate 4 deterministic synthetic MP4 clips representing a multi-camera scenario."""
    fdir = fixtures_dir or DEFAULT_FIXTURES_DIR
    patch_a = _load_face_patch(fdir / "person_a_front.jpg", size=(160, 190))
    patch_b = _load_face_patch(fdir / "person_b_front.JPG", size=(160, 190))

    t0 = base_time_utc or (datetime.now(timezone.utc) - timedelta(hours=2)).replace(microsecond=0)
    w, h = 640, 480

    # Clip 1: CAM-M1 (t0 + 0s): Person A appears smoothly, brief 2-frame occlusion, then exits, then Person B enters.
    c1_frames: list[np.ndarray] = []
    total_c1 = int(6 * fps)
    for i in range(total_c1):
        bg = _blank_background(w, h, "CAM-M1 GATE-A", seed=10 + i)
        if 2 <= i <= 15:
            if 9 <= i <= 10:
                # 2-frame occlusion (0.5s): no face pasted
                c1_frames.append(bg)
            else:
                x = 120 + (i - 2) * 16
                c1_frames.append(_paste_patch(bg, patch_a, x, 130))
        elif 18 <= i < total_c1:
            c1_frames.append(_paste_patch(bg, patch_b, 260, 140))
        else:
            c1_frames.append(bg)
    c1_meta = _write_clip(output_dir / "cam_m1.mp4", c1_frames, fps=fps)

    # Clip 2: CAM-M2 (t0 + 180s, raw clock skewed -120s so camera configured with +120s offset -> adjusted t0 + 180s)
    c2_frames: list[np.ndarray] = []
    total_c2 = int(5 * fps)
    for i in range(total_c2):
        bg = _blank_background(w, h, "CAM-M2 HALL-B", seed=100 + i)
        if 4 <= i <= 15:
            x = 220 + (i - 4) * 6
            c2_frames.append(_paste_patch(bg, patch_a, x, 135))
        else:
            c2_frames.append(bg)
    c2_meta = _write_clip(output_dir / "cam_m2.mp4", c2_frames, fps=fps)

    # Clip 3: CAM-M3 (t0 + 360s, gap filler camera): Person B only (zero Person A!).
    c3_frames: list[np.ndarray] = []
    total_c3 = int(4 * fps)
    for i in range(total_c3):
        bg = _blank_background(w, h, "CAM-M3 CORRIDOR-C", seed=200 + i)
        if 4 <= i <= 12:
            c3_frames.append(_paste_patch(bg, patch_b, 230, 140))
        else:
            c3_frames.append(bg)
    c3_meta = _write_clip(output_dir / "cam_m3.mp4", c3_frames, fps=fps)

    # Clip 4: CAM-M4 (t0 + 600s): Person A appears at Exit D.
    c4_frames: list[np.ndarray] = []
    total_c4 = int(4 * fps)
    for i in range(total_c4):
        bg = _blank_background(w, h, "CAM-M4 EXIT-D", seed=300 + i)
        if 3 <= i <= 12:
            c4_frames.append(_paste_patch(bg, patch_a, 240, 140))
        else:
            c4_frames.append(bg)
    c4_meta = _write_clip(output_dir / "cam_m4.mp4", c4_frames, fps=fps)

    manifest = {
        "person_a_enroll": str(fdir / "person_a_front_enroll.jpg"),
        "person_b_enroll": str(fdir / "person_b_front.JPG"),
        "base_time_utc": t0.isoformat(),
        "cameras": [
            {
                **c1_meta,
                "camera_code": "CAM-M1",
                "recording_started_at": t0.isoformat(),
                "clock_offset_seconds": 0,
                "expected_person_a": True,
            },
            {
                **c2_meta,
                "camera_code": "CAM-M2",
                "recording_started_at": (t0 + timedelta(seconds=60)).isoformat(),
                "clock_offset_seconds": 120,  # adjusted start = t0 + 180s
                "expected_person_a": True,
            },
            {
                **c3_meta,
                "camera_code": "CAM-M3",
                "recording_started_at": (t0 + timedelta(seconds=360)).isoformat(),
                "clock_offset_seconds": 0,
                "expected_person_a": False,
            },
            {
                **c4_meta,
                "camera_code": "CAM-M4",
                "recording_started_at": (t0 + timedelta(seconds=600)).isoformat(),
                "clock_offset_seconds": 0,
                "expected_person_a": True,
            },
        ],
    }
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic 4-camera test clips for Phase 7 validation.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=BACKEND_ROOT / "tests" / "fixtures" / "video" / "synthetic_multicam",
        help="Destination directory for synthetic MP4 clips and manifest.json",
    )
    parser.add_argument("--fps", type=float, default=4.0, help="Frames per second for generated clips.")
    args = parser.parse_args()
    manifest = generate_synthetic_multicam(args.out_dir, fps=args.fps)
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
