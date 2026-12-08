"""CCTV on-screen timestamp OCR reader and multi-frame clock verification."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import re
import threading
import time
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import cv2
import numpy as np

try:
    from rapidocr_onnxruntime import RapidOCR as _RapidOCR

    _OCR_IMPORT_ERROR: str | None = None
except Exception as exc:  # pragma: no cover - guarded optional dependency fallback
    _RapidOCR = None
    _OCR_IMPORT_ERROR = str(exc)

_OCR_LOCK = threading.Lock()
_OCR_SINGLETON: Any = None

_WEEKDAY_RE = re.compile(
    r"\b(?:mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\b",
    re.IGNORECASE,
)
_LABEL_RE = re.compile(
    r"(?:\[\s*rec\s*\]|\brec\b|\blive\b|\bcam[-_\s]*\d+\b|\bch[-_\s]*\d+\b)",
    re.IGNORECASE,
)
_PRESERVE_TOKEN_RE = re.compile(r"^(?:am|pm)$", re.IGNORECASE)
_DIGIT_TRANSLATE = str.maketrans({"O": "0", "o": "0", "I": "1", "i": "1", "l": "1", "|": "1", "Z": "2", "z": "2", "S": "5", "s": "5", "B": "8"})

_YMD_DT_RE = re.compile(
    r"(?<!\d)(19\d{2}|20\d{2})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{1,2})"
    r"(?:[\sT,_-]+(\d{1,2})\s*[:.]\s*(\d{1,2})(?:\s*[:.]\s*(\d{1,2}))?(?:\s*(AM|PM))?)(?!\d)",
    re.IGNORECASE,
)
_DMY_MDY_DT_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*((?:19|20)\d{2})"
    r"(?:[\sT,_-]+(\d{1,2})\s*[:.]\s*(\d{1,2})(?:\s*[:.]\s*(\d{1,2}))?(?:\s*(AM|PM))?)(?!\d)",
    re.IGNORECASE,
)
_TIME_THEN_YMD_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*[:.]\s*(\d{1,2})(?:\s*[:.]\s*(\d{1,2}))?\s*(AM|PM)?"
    r"[\s,_-]+(19\d{2}|20\d{2})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{1,2})(?!\d)",
    re.IGNORECASE,
)
_TIME_THEN_DMY_MDY_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*[:.]\s*(\d{1,2})(?:\s*[:.]\s*(\d{1,2}))?\s*(AM|PM)?"
    r"[\s,_-]+(\d{1,2})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*((?:19|20)\d{2})(?!\d)",
    re.IGNORECASE,
)

# Top and bottom full-width OSD bands cover left/center/right overlays in 2 passes instead of 4 overlapping corners.
_AUTO_ROIS: list[tuple[float, float, float, float]] = [
    (0.0, 0.0, 1.0, 0.25),      # top strip
    (0.0, 0.75, 1.0, 0.25),     # bottom strip
]


@dataclass(frozen=True, slots=True)
class ParsedTimestamp:
    naive_dt: datetime | None
    utc_dt: datetime | None
    inferred_format: str | None
    ambiguous_date: bool
    mdy_naive: datetime | None
    dmy_naive: datetime | None
    matched_text: str


def is_ocr_available() -> bool:
    """Return True when rapidocr-onnxruntime can be imported cleanly."""
    return _RapidOCR is not None


def get_ocr_info() -> dict[str, Any]:
    """Return OCR availability and runtime metadata without forcing model weights load."""
    return {
        "ocr_available": is_ocr_available(),
        "ocr_engine": "rapidocr-onnxruntime" if is_ocr_available() else None,
        "ocr_error": _OCR_IMPORT_ERROR,
    }


def get_ocr_instance() -> Any:
    """Lazily construct and cache the RapidOCR runtime instance with bounded CPU threads."""
    global _OCR_SINGLETON
    if _RapidOCR is None:
        raise RuntimeError(f"OCR unavailable: {_OCR_IMPORT_ERROR or 'rapidocr-onnxruntime not installed'}")
    with _OCR_LOCK:
        if _OCR_SINGLETON is None:
            try:
                _OCR_SINGLETON = _RapidOCR(
                    use_cls=False,
                    intra_op_num_threads=1,
                    inter_op_num_threads=1,
                )
            except TypeError:
                _OCR_SINGLETON = _RapidOCR(use_cls=False)
        return _OCR_SINGLETON


def _safe_zoneinfo(tz_name: str | None) -> ZoneInfo:
    clean = str(tz_name or "UTC").strip() or "UTC"
    try:
        return ZoneInfo(clean)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def _clean_ocr_text(raw: str) -> str:
    txt = str(raw or "").replace("\r", "\n")
    txt = _WEEKDAY_RE.sub(" ", txt)
    txt = _LABEL_RE.sub(" ", txt)
    # Split concatenated AM/PM ("00:19:24AM" -> "00:19:24 AM") before token repair.
    txt = re.sub(r"([0-9OoIl|SZBz])(AM|PM)\b", r"\1 \2", txt, flags=re.IGNORECASE)
    lines_out: list[str] = []
    for line in txt.split("\n"):
        parts = line.split()
        repaired: list[str] = []
        for tok in parts:
            if _PRESERVE_TOKEN_RE.match(tok):
                repaired.append(tok.upper())
                continue
            # Repair common OCR digit confusions inside numeric/date/time tokens only.
            if re.fullmatch(r"[0-9OoIl|SZBz:/.,-]+", tok):
                repaired.append(tok.translate(_DIGIT_TRANSLATE))
            else:
                repaired.append(tok)
        joined = " ".join(repaired).strip()
        if joined:
            lines_out.append(joined)
    return "\n".join(lines_out)


def _resolve_hour(hour_raw: int, ampm: str | None) -> int | None:
    if ampm:
        tag = ampm.strip().upper()
        if hour_raw < 0 or hour_raw > 23:
            return None
        if tag == "AM":
            if hour_raw > 12:
                return None
            return 0 if hour_raw in (0, 12) else hour_raw
        if tag == "PM":
            if hour_raw > 12:
                return hour_raw if 13 <= hour_raw <= 23 else None
            return 12 if hour_raw == 12 else hour_raw + 12
        return None
    if 0 <= hour_raw <= 23:
        return hour_raw
    return None


def _try_build_dt(
    year: int, month: int, day: int, hour: int, minute: int, second: int, ampm: str | None
) -> datetime | None:
    eff_hour = _resolve_hour(hour, ampm)
    if eff_hour is None:
        return None
    if not (1990 <= year <= 2099 and 1 <= month <= 12 and 1 <= day <= 31 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None
    try:
        return datetime(year, month, day, eff_hour, minute, second)
    except ValueError:
        return None


def parse_overlay_timestamp(
    raw_text: str,
    *,
    date_format: str = "auto",
    timezone_name: str = "UTC",
) -> ParsedTimestamp | None:
    """Parse CCTV overlay date+time text with ambiguity detection and timezone localization."""
    cleaned = _clean_ocr_text(raw_text)
    if not cleaned:
        return None
    zi = _safe_zoneinfo(timezone_name)
    pref = str(date_format or "auto").strip().upper()
    if pref not in {"AUTO", "MDY", "DMY", "YMD"}:
        pref = "AUTO"

    # 1. Unambiguous YYYY-MM-DD HH:MM:SS (or time-first variant)
    m_ymd = _YMD_DT_RE.search(cleaned)
    if m_ymd:
        y, mo, d = int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))
        h, mi, s = int(m_ymd.group(4)), int(m_ymd.group(5)), int(m_ymd.group(6) or 0)
        ampm = m_ymd.group(7)
        dt_n = _try_build_dt(y, mo, d, h, mi, s, ampm)
        if dt_n is not None:
            dt_u = dt_n.replace(tzinfo=zi).astimezone(timezone.utc)
            return ParsedTimestamp(
                naive_dt=dt_n,
                utc_dt=dt_u,
                inferred_format="YMD",
                ambiguous_date=False,
                mdy_naive=None,
                dmy_naive=None,
                matched_text=m_ymd.group(0),
            )

    m_tymd = _TIME_THEN_YMD_RE.search(cleaned)
    if m_tymd:
        h, mi, s = int(m_tymd.group(1)), int(m_tymd.group(2)), int(m_tymd.group(3) or 0)
        ampm = m_tymd.group(4)
        y, mo, d = int(m_tymd.group(5)), int(m_tymd.group(6)), int(m_tymd.group(7))
        dt_n = _try_build_dt(y, mo, d, h, mi, s, ampm)
        if dt_n is not None:
            dt_u = dt_n.replace(tzinfo=zi).astimezone(timezone.utc)
            return ParsedTimestamp(
                naive_dt=dt_n,
                utc_dt=dt_u,
                inferred_format="YMD",
                ambiguous_date=False,
                mdy_naive=None,
                dmy_naive=None,
                matched_text=m_tymd.group(0),
            )

    # 2. Numeric A/B/YYYY + time (either date-first or time-first)
    a = b = y = h = mi = s = 0
    ampm: str | None = None
    matched_str = ""
    m_dmy_mdy = _DMY_MDY_DT_RE.search(cleaned)
    m_tdmy = _TIME_THEN_DMY_MDY_RE.search(cleaned) if m_dmy_mdy is None else None
    if m_dmy_mdy is not None:
        a, b, y = int(m_dmy_mdy.group(1)), int(m_dmy_mdy.group(2)), int(m_dmy_mdy.group(3))
        h, mi, s = int(m_dmy_mdy.group(4)), int(m_dmy_mdy.group(5)), int(m_dmy_mdy.group(6) or 0)
        ampm = m_dmy_mdy.group(7)
        matched_str = m_dmy_mdy.group(0)
    elif m_tdmy is not None:
        h, mi, s = int(m_tdmy.group(1)), int(m_tdmy.group(2)), int(m_tdmy.group(3) or 0)
        ampm = m_tdmy.group(4)
        a, b, y = int(m_tdmy.group(5)), int(m_tdmy.group(6)), int(m_tdmy.group(7))
        matched_str = m_tdmy.group(0)
    else:
        return None

    mdy_dt = _try_build_dt(y, a, b, h, mi, s, ampm)
    dmy_dt = _try_build_dt(y, b, a, h, mi, s, ampm)
    if mdy_dt is None and dmy_dt is None:
        return None

    if mdy_dt is not None and dmy_dt is None:
        dt_u = mdy_dt.replace(tzinfo=zi).astimezone(timezone.utc)
        return ParsedTimestamp(mdy_dt, dt_u, "MDY", False, mdy_dt, None, matched_str)
    if dmy_dt is not None and mdy_dt is None:
        dt_u = dmy_dt.replace(tzinfo=zi).astimezone(timezone.utc)
        return ParsedTimestamp(dmy_dt, dt_u, "DMY", False, None, dmy_dt, matched_str)

    # Both MDY and DMY valid
    assert mdy_dt is not None and dmy_dt is not None
    if mdy_dt == dmy_dt:
        dt_u = mdy_dt.replace(tzinfo=zi).astimezone(timezone.utc)
        return ParsedTimestamp(mdy_dt, dt_u, "DMY" if pref == "DMY" else "MDY", False, mdy_dt, dmy_dt, matched_str)
    if pref == "MDY":
        dt_u = mdy_dt.replace(tzinfo=zi).astimezone(timezone.utc)
        return ParsedTimestamp(mdy_dt, dt_u, "MDY", False, mdy_dt, dmy_dt, matched_str)
    if pref == "DMY":
        dt_u = dmy_dt.replace(tzinfo=zi).astimezone(timezone.utc)
        return ParsedTimestamp(dmy_dt, dt_u, "DMY", False, mdy_dt, dmy_dt, matched_str)

    return ParsedTimestamp(
        naive_dt=None,
        utc_dt=None,
        inferred_format=None,
        ambiguous_date=True,
        mdy_naive=mdy_dt,
        dmy_naive=dmy_dt,
        matched_text=matched_str,
    )


def _crop_roi(bgr: np.ndarray, roi_norm: dict[str, Any] | tuple[float, float, float, float]) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    h, w = bgr.shape[:2]
    if isinstance(roi_norm, tuple):
        rx, ry, rw, rh = roi_norm
    else:
        rx = float(roi_norm.get("x", 0.0))
        ry = float(roi_norm.get("y", 0.0))
        rw = float(roi_norm.get("w", 1.0))
        rh = float(roi_norm.get("h", 1.0))
    rx = max(0.0, min(0.98, rx))
    ry = max(0.0, min(0.98, ry))
    rw = max(0.02, min(1.0 - rx, rw))
    rh = max(0.02, min(1.0 - ry, rh))
    x1 = max(0, min(w - 2, int(round(rx * w))))
    y1 = max(0, min(h - 2, int(round(ry * h))))
    x2 = max(x1 + 2, min(w, int(round((rx + rw) * w))))
    y2 = max(y1 + 2, min(h, int(round((ry + rh) * h))))
    return bgr[y1:y2, x1:x2], (x1, y1, x2, y2)


def _prepare_ocr_crop(crop: np.ndarray, *, enhance: bool = False) -> tuple[np.ndarray, float, int]:
    ch, cw = crop.shape[:2]
    scale = 1.0
    if ch < 32:
        scale = 2.5
    elif ch < 48 or cw < 180:
        scale = 1.75
    elif cw > 960:
        scale = 960.0 / float(cw)
    if scale != 1.0:
        interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
        work = cv2.resize(crop, (max(8, int(round(cw * scale))), max(8, int(round(ch * scale)))), interpolation=interp)
    else:
        work = crop
    if enhance:
        gray = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
        clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(4, 4))
        norm = clahe.apply(gray)
        _, otsu = cv2.threshold(norm, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        work = cv2.cvtColor(otsu, cv2.COLOR_GRAY2BGR)
    pad = 16
    padded = cv2.copyMakeBorder(work, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    return padded, scale, pad


def _group_ocr_lines(raw_boxes: list[Any], *, pad: int, scale: float) -> tuple[list[str], float, tuple[int, int, int, int] | None]:
    items: list[tuple[float, float, float, str, float, tuple[float, float, float, float]]] = []
    for entry in raw_boxes or []:
        if not entry or len(entry) < 3:
            continue
        poly, text, conf = entry[0], str(entry[1] or "").strip(), float(entry[2] or 0.0)
        if not text:
            continue
        xs = [(float(pt[0]) - pad) / scale for pt in poly]
        ys = [(float(pt[1]) - pad) / scale for pt in poly]
        bx1, bx2 = min(xs), max(xs)
        by1, by2 = min(ys), max(ys)
        cy = 0.5 * (by1 + by2)
        bh = max(4.0, by2 - by1)
        items.append((cy, bx1, bh, text, conf, (bx1, by1, bx2, by2)))

    if not items:
        return [], 0.0, None

    items.sort(key=lambda t: (t[0], t[1]))
    rows: list[list[tuple[float, float, float, str, float, tuple[float, float, float, float]]]] = []
    for item in items:
        if not rows:
            rows.append([item])
            continue
        prev = rows[-1][0]
        tol = 0.65 * max(prev[2], item[2])
        if abs(item[0] - prev[0]) <= tol:
            rows[-1].append(item)
        else:
            rows.append([item])

    lines: list[str] = []
    confs: list[float] = []
    all_x1: list[float] = []
    all_y1: list[float] = []
    all_x2: list[float] = []
    all_y2: list[float] = []
    for row in rows:
        row.sort(key=lambda t: t[1])
        lines.append(" ".join(t[3] for t in row))
        for t in row:
            confs.append(t[4])
            all_x1.append(t[5][0])
            all_y1.append(t[5][1])
            all_x2.append(t[5][2])
            all_y2.append(t[5][3])

    bbox = (
        int(max(0, round(min(all_x1)))),
        int(max(0, round(min(all_y1)))),
        int(max(1, round(max(all_x2)))),
        int(max(1, round(max(all_y2)))),
    )
    avg_conf = sum(confs) / max(1, len(confs))
    return lines, round(float(avg_conf), 4), bbox


def _build_parse_candidates(lines: list[str]) -> list[str]:
    if not lines:
        return []
    candidates = ["\n".join(lines), " ".join(lines)]
    for i in range(len(lines) - 1):
        candidates.append(f"{lines[i]}\n{lines[i + 1]}")
        candidates.append(f"{lines[i]} {lines[i + 1]}")
    candidates.extend(lines)
    return candidates


def read_timestamp_from_bgr(
    bgr_image: np.ndarray,
    *,
    roi_norm: dict[str, Any] | tuple[float, float, float, float] | None = None,
    date_format: str = "auto",
    timezone_name: str = "UTC",
    ocr_instance: Any = None,
    enhance_on_empty: bool = True,
) -> dict[str, Any]:
    """Run RapidOCR on a BGR image/ROI and parse any CCTV overlay timestamp."""
    if not is_ocr_available() and ocr_instance is None:
        return {
            "found": False,
            "ocr_available": False,
            "raw_text": "",
            "lines": [],
            "confidence": 0.0,
            "parsed_utc": None,
            "parsed_naive": None,
            "inferred_format": None,
            "ambiguous_date": False,
            "mdy_naive": None,
            "dmy_naive": None,
            "matched_roi_norm": None,
        }

    h, w = bgr_image.shape[:2]
    if roi_norm is not None:
        crop, (ox1, oy1, _, _) = _crop_roi(bgr_image, roi_norm)
    else:
        crop = bgr_image
        ox1, oy1 = 0, 0

    ocr = ocr_instance or get_ocr_instance()

    last_lines: list[str] = []
    last_conf = 0.0
    enhance_modes = (False, True)
    for enhance in enhance_modes:
        if enhance and not enhance_on_empty and not last_lines:
            continue
        if enhance and roi_norm is None and not last_lines:
            continue
        prep, scale, pad = _prepare_ocr_crop(crop, enhance=enhance)
        raw_res, _ = ocr(prep, use_cls=False)
        lines, conf, rel_box = _group_ocr_lines(raw_res or [], pad=pad, scale=scale)
        if lines and not last_lines:
            last_lines = lines
            last_conf = conf
        for cand in _build_parse_candidates(lines):
            parsed = parse_overlay_timestamp(cand, date_format=date_format, timezone_name=timezone_name)
            if parsed is not None:
                matched_roi = None
                if rel_box is not None and w > 0 and h > 0:
                    ax1 = ox1 + rel_box[0]
                    ay1 = oy1 + rel_box[1]
                    ax2 = ox1 + rel_box[2]
                    ay2 = oy1 + rel_box[3]
                    mx = max(12.0, 0.03 * w)
                    my = max(8.0, 0.03 * h)
                    rx1 = max(0.0, (ax1 - mx) / w)
                    ry1 = max(0.0, (ay1 - my) / h)
                    rx2 = min(1.0, (ax2 + mx) / w)
                    ry2 = min(1.0, (ay2 + my) / h)
                    matched_roi = {
                        "x": round(rx1, 4),
                        "y": round(ry1, 4),
                        "w": round(max(0.05, rx2 - rx1), 4),
                        "h": round(max(0.04, ry2 - ry1), 4),
                    }
                return {
                    "found": True,
                    "ocr_available": True,
                    "raw_text": "\n".join(lines),
                    "lines": lines,
                    "confidence": conf,
                    "parsed_utc": parsed.utc_dt.isoformat() if parsed.utc_dt is not None else None,
                    "parsed_naive": parsed.naive_dt.isoformat() if parsed.naive_dt is not None else None,
                    "inferred_format": parsed.inferred_format,
                    "ambiguous_date": bool(parsed.ambiguous_date),
                    "mdy_naive": parsed.mdy_naive.isoformat() if parsed.mdy_naive is not None else None,
                    "dmy_naive": parsed.dmy_naive.isoformat() if parsed.dmy_naive is not None else None,
                    "matched_text": parsed.matched_text,
                    "matched_roi_norm": matched_roi,
                }

    return {
        "found": False,
        "ocr_available": True,
        "raw_text": "\n".join(last_lines),
        "lines": last_lines,
        "confidence": last_conf,
        "parsed_utc": None,
        "parsed_naive": None,
        "inferred_format": None,
        "ambiguous_date": False,
        "mdy_naive": None,
        "dmy_naive": None,
        "matched_roi_norm": None,
    }


def _encode_roi_preview(bgr: np.ndarray, roi_norm: dict[str, float]) -> str | None:
    try:
        crop, _ = _crop_roi(bgr, roi_norm)
        ch, cw = crop.shape[:2]
        if cw < 320:
            scale = min(3.0, 320.0 / max(1, cw))
            crop = cv2.resize(crop, (int(round(cw * scale)), int(round(ch * scale))), interpolation=cv2.INTER_CUBIC)
        ok, buf = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        if not ok:
            return None
        return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")
    except Exception:
        return None


def _fit_time_progression(
    samples: list[dict[str, Any]],
    *,
    tolerance_seconds: float,
    timezone_name: str,
) -> dict[str, Any]:
    zi = _safe_zoneinfo(timezone_name)
    valid = [s for s in samples if s.get("parsed_utc") is not None]
    if len(valid) < 2:
        return {
            "verdict": "not_found",
            "slope": None,
            "max_residual_seconds": None,
            "base_utc": None,
            "reason": "Too few readable timestamp frames across sampled video.",
        }

    xs = np.array([float(s["pts_seconds"]) for s in valid], dtype=np.float64)
    ts = np.array(
        [datetime.fromisoformat(str(s["parsed_utc"]).replace("Z", "+00:00")).timestamp() for s in valid],
        dtype=np.float64,
    )
    pts_span = float(xs.max() - xs.min())
    ts_span = float(ts.max() - ts.min())

    if pts_span >= 2.0 and ts_span < 1.0:
        return {
            "verdict": "not_advancing",
            "slope": 0.0,
            "max_residual_seconds": round(pts_span, 3),
            "base_utc": None,
            "reason": f"On-screen clock did not advance across {pts_span:.1f}s of video.",
        }

    if pts_span < 0.05:
        slope = 1.0
        intercept = float(np.median(ts - xs))
    else:
        # Linear least squares: t = slope * pts + intercept
        x_mean = float(xs.mean())
        t_mean = float(ts.mean())
        denom = float(np.sum((xs - x_mean) ** 2))
        slope = float(np.sum((xs - x_mean) * (ts - t_mean)) / denom) if denom > 1e-9 else 1.0
        intercept = t_mean - slope * x_mean

    residuals = np.abs(ts - (slope * xs + intercept))
    max_res = float(residuals.max()) if residuals.size else 0.0
    # Base UTC anchored at slope=1.0 median offset for clean interpolation.
    base_epoch = float(np.median(ts - xs))
    base_dt_utc = datetime.fromtimestamp(base_epoch, tz=timezone.utc)
    base_dt_local = base_dt_utc.astimezone(zi)

    if slope < 0.80 or slope > 1.25 or max_res > float(tolerance_seconds):
        return {
            "verdict": "inconsistent",
            "slope": round(slope, 4),
            "max_residual_seconds": round(max_res, 3),
            "base_utc": None,
            "reason": (
                f"Clock progression failed real-time fit (slope={slope:.3f}, max_residual={max_res:.2f}s > {tolerance_seconds:.1f}s)."
            ),
        }

    return {
        "verdict": "verified",
        "slope": round(slope, 4),
        "max_residual_seconds": round(max_res, 3),
        "base_utc": base_dt_utc.isoformat(),
        "base_local": base_dt_local.isoformat(),
        "reason": f"Verified real-time clock progression across {len(valid)}/{len(samples)} sampled frames.",
    }


def detect_video_time_overlay(
    video_path: str,
    *,
    roi_norm: dict[str, Any] | None = None,
    date_format: str = "auto",
    timezone_name: str = "UTC",
    sample_frames: int = 7,
    tolerance_seconds: float = 3.0,
    timeout_seconds: float = 12.0,
    ocr_fn: Callable[[np.ndarray, dict[str, Any] | tuple[float, float, float, float] | None, str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Sample frames from a video, discover/read the OSD clock, and verify real-time progression."""
    if ocr_fn is None and not is_ocr_available():
        return {
            "ocr_available": False,
            "verdict": "not_found",
            "detected_roi_norm": roi_norm,
            "detected_format": None,
            "inferred_timezone": timezone_name,
            "base_utc": None,
            "slope": None,
            "max_residual_seconds": None,
            "suggested_options": [],
            "roi_preview_data_url": None,
            "samples": [],
            "reason": "OCR package rapidocr-onnxruntime is not installed.",
        }

    def _run_ocr(bgr_img: np.ndarray, roi: Any, df: str, tz: str, *, enhance_on_empty: bool = True) -> dict[str, Any]:
        if ocr_fn is not None:
            return ocr_fn(bgr_img, roi, df, tz)
        return read_timestamp_from_bgr(
            bgr_img,
            roi_norm=roi,
            date_format=df,
            timezone_name=tz,
            enhance_on_empty=enhance_on_empty,
        )

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video file for OCR: {video_path}")

    t_start = time.perf_counter()
    try:
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if fps <= 0.0 or fps > 240.0:
            fps = 25.0

        count = max(2, int(sample_frames))
        if frame_count >= count:
            indices = [int(round(i * (frame_count - 1) / (count - 1))) for i in range(count)]
        elif frame_count > 0:
            indices = list(range(frame_count))
        else:
            indices = [0]

        active_roi: dict[str, float] | None = (
            {
                "x": float(roi_norm["x"]),
                "y": float(roi_norm["y"]),
                "w": float(roi_norm["w"]),
                "h": float(roi_norm["h"]),
            }
            if isinstance(roi_norm, dict)
            else None
        )
        preview_data_url: str | None = None
        sample_records: list[dict[str, Any]] = []
        raw_hits: list[dict[str, Any]] = []
        discovery_attempts = 0
        mid_idx = indices[len(indices) // 2] if indices else 0
        budget_s = max(2.0, float(timeout_seconds or 12.0))

        for idx in indices:
            if (time.perf_counter() - t_start) >= budget_s:
                break
            cap.set(cv2.CAP_PROP_POS_FRAMES, float(idx))
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            pos_msec = float(cap.get(cv2.CAP_PROP_POS_MSEC) or 0.0)
            pts_sec = (pos_msec / 1000.0) if pos_msec > 0.0 else (float(idx) / fps)

            hit: dict[str, Any] | None = None
            if active_roi is None:
                if discovery_attempts >= 2:
                    break
                if discovery_attempts == 1 and idx != mid_idx and idx != indices[-1]:
                    continue
                discovery_attempts += 1
                any_text_lines = False
                for cand_roi in _AUTO_ROIS:
                    if (time.perf_counter() - t_start) >= budget_s:
                        break
                    res = _run_ocr(frame, cand_roi, date_format, timezone_name, enhance_on_empty=False)
                    if res.get("lines"):
                        any_text_lines = True
                    if res.get("found"):
                        hit = res
                        active_roi = res.get("matched_roi_norm") or {
                            "x": cand_roi[0],
                            "y": cand_roi[1],
                            "w": cand_roi[2],
                            "h": cand_roi[3],
                        }
                        break
                if hit is None and discovery_attempts == 1 and any_text_lines and (time.perf_counter() - t_start) < budget_s:
                    res = _run_ocr(frame, None, date_format, timezone_name, enhance_on_empty=False)
                    if res.get("found"):
                        hit = res
                        active_roi = res.get("matched_roi_norm") or {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}
                if hit is None and discovery_attempts >= 2:
                    break
            else:
                hit = _run_ocr(frame, active_roi, date_format, timezone_name)

            if active_roi is not None and preview_data_url is None:
                preview_data_url = _encode_roi_preview(frame, active_roi)

            if hit is not None:
                raw_hits.append({"pts_seconds": round(pts_sec, 3), "frame_index": idx, **hit})
                sample_records.append(
                    {
                        "frame_index": idx,
                        "pts_seconds": round(pts_sec, 3),
                        "raw_text": hit.get("raw_text") or "",
                        "confidence": float(hit.get("confidence") or 0.0),
                        "parsed_utc": hit.get("parsed_utc"),
                        "parsed_naive": hit.get("parsed_naive"),
                        "inferred_format": hit.get("inferred_format"),
                        "ambiguous_date": bool(hit.get("ambiguous_date")),
                    }
                )
    finally:
        cap.release()

    # Check whether any disambiguated frame resolves MDY vs DMY across all hits.
    resolved_fmts = {h["inferred_format"] for h in raw_hits if h.get("inferred_format") in {"MDY", "DMY", "YMD"}}
    ambig_hits = [h for h in raw_hits if h.get("ambiguous_date")]

    if ambig_hits and not resolved_fmts and str(date_format or "auto").upper() == "AUTO":
        sample0 = ambig_hits[0]
        opts = []
        if sample0.get("mdy_naive"):
            opts.append({"format": "MDY", "label": "MM/DD/YYYY", "example": sample0["mdy_naive"]})
        if sample0.get("dmy_naive"):
            opts.append({"format": "DMY", "label": "DD/MM/YYYY", "example": sample0["dmy_naive"]})
        return {
            "ocr_available": True,
            "verdict": "ambiguous_date_format",
            "detected_roi_norm": active_roi,
            "detected_format": None,
            "inferred_timezone": timezone_name,
            "base_utc": None,
            "slope": None,
            "max_residual_seconds": None,
            "suggested_options": opts,
            "roi_preview_data_url": preview_data_url,
            "samples": sample_records,
            "elapsed_ms": round((time.perf_counter() - t_start) * 1000.0, 1),
            "reason": "Date day/month order is ambiguous (both <= 12). Select MM/DD/YYYY or DD/MM/YYYY.",
        }

    # If one frame in the sequence disambiguated MDY/DMY while others looked ambiguous, re-parse!
    detected_fmt = next(iter(resolved_fmts), None)
    if ambig_hits and detected_fmt in {"MDY", "DMY"}:
        for h_rec, s_rec in zip(raw_hits, sample_records):
            if h_rec.get("ambiguous_date") and h_rec.get("raw_text"):
                reparsed = parse_overlay_timestamp(
                    h_rec["raw_text"], date_format=detected_fmt, timezone_name=timezone_name
                )
                if reparsed and reparsed.utc_dt is not None:
                    s_rec["parsed_utc"] = reparsed.utc_dt.isoformat()
                    s_rec["parsed_naive"] = reparsed.naive_dt.isoformat() if reparsed.naive_dt else None
                    s_rec["inferred_format"] = reparsed.inferred_format
                    s_rec["ambiguous_date"] = False

    fit = _fit_time_progression(
        sample_records,
        tolerance_seconds=float(tolerance_seconds),
        timezone_name=timezone_name,
    )
    return {
        "ocr_available": True,
        "verdict": fit["verdict"],
        "detected_roi_norm": active_roi,
        "detected_format": detected_fmt or (str(date_format).upper() if str(date_format).lower() != "auto" else None),
        "inferred_timezone": _safe_zoneinfo(timezone_name).key,
        "base_utc": fit["base_utc"],
        "slope": fit["slope"],
        "max_residual_seconds": fit["max_residual_seconds"],
        "suggested_options": [],
        "roi_preview_data_url": preview_data_url,
        "samples": sample_records,
        "elapsed_ms": round((time.perf_counter() - t_start) * 1000.0, 1),
        "reason": fit["reason"],
    }
