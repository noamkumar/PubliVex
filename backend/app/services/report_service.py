from __future__ import annotations

from collections.abc import Iterator
import csv
from functools import lru_cache
import hashlib
import io
import os
from pathlib import Path
import threading
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from PIL import Image as PILImage, ImageDraw as PILImageDraw, ImageFont as PILImageFont
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    Image as RLImage,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.backend import begin_write as immediate_transaction
from app.database.base import ensure_utc, to_utc_iso, utc_now
from app.errors import AppError
from app.models.biometric import Person
from app.models.camera import Camera, MediaObject
from app.models.detection import Detection
from app.models.report import ReportExport
from app.models.user import User
from app.services import analytics_service
from app.services.audit_service import record_audit_log
from app.services.biometric_crypto import decrypt_biometric_bytes
from app.services.timezone_utils import format_local_display, parse_date_or_iso_bound, validate_timezone_name
from app.storage import InvalidStorageKeyError, MediaStorageError, build_media_store

VALID_REPORT_TYPES = ("person", "camera", "date", "first_last")
VALID_FORMATS = ("csv", "pdf")
VALID_REASON_CATEGORIES = ("case_investigation", "supervisor_request", "audit", "other")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

_font_lock = threading.Lock()
_registered_font_dirs: dict[str, dict[str, set[int]]] = {}


def csv_safe_cell(value: Any) -> str:
    """Neutralize leading spreadsheet formula characters and stringify safely."""
    text = "" if value is None else str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def _normalize_int_list(raw: Any, *, field_name: str) -> list[int] | None:
    if raw is None or raw == "" or raw == []:
        return None
    items = raw if isinstance(raw, (list, tuple, set)) else [raw]
    out: list[int] = []
    for item in items:
        if item is None or item == "":
            continue
        try:
            val = int(item)
        except (TypeError, ValueError) as exc:
            raise AppError(422, "VALIDATION_ERROR", f"Invalid integer value in {field_name}.") from exc
        if val < 1:
            raise AppError(422, "VALIDATION_ERROR", f"{field_name} identifiers must be >= 1.")
        if val not in out:
            out.append(val)
    return out or None


def normalize_report_filters(filters: dict[str, Any] | None) -> dict[str, Any]:
    raw = dict(filters or {})
    person_ids = _normalize_int_list(raw.get("person_ids"), field_name="person_ids")
    single_person = _normalize_int_list(raw.get("person_id"), field_name="person_id")
    if single_person:
        merged = list(person_ids or [])
        for pid in single_person:
            if pid not in merged:
                merged.append(pid)
        person_ids = merged

    camera_ids = _normalize_int_list(raw.get("camera_ids"), field_name="camera_ids")
    single_cam = _normalize_int_list(raw.get("camera_id"), field_name="camera_id")
    if single_cam:
        merged_c = list(camera_ids or [])
        for cid in single_cam:
            if cid not in merged_c:
                merged_c.append(cid)
        camera_ids = merged_c

    from_ts = raw.get("from") or raw.get("from_ts")
    to_ts = raw.get("to") or raw.get("to_ts")
    policy = str(raw.get("policy") or "confirmed_and_pending").strip() or "confirmed_and_pending"

    active_keys: list[str] = []
    if person_ids:
        active_keys.append("person_ids")
    if camera_ids:
        active_keys.append("camera_ids")
    if from_ts:
        active_keys.append("from")
    if to_ts:
        active_keys.append("to")
    if raw.get("policy"):
        active_keys.append("policy")

    return {
        "person_ids": person_ids,
        "camera_ids": camera_ids,
        "from_ts": str(from_ts).strip() if from_ts else None,
        "to_ts": str(to_ts).strip() if to_ts else None,
        "policy": policy,
        "filter_keys": sorted(active_keys),
    }


def _ensure_pdf_fonts(font_dir: Path) -> dict[str, set[int]]:
    """Register static Noto Sans / Devanagari / Telugu TTF fonts once and cache Unicode codepoints."""
    resolved = str(font_dir.resolve())
    with _font_lock:
        cached = _registered_font_dirs.get(resolved)
        if cached is not None:
            return cached

        font_specs = [
            ("NotoSans", "NotoSans-Regular.ttf"),
            ("NotoSans-Bold", "NotoSans-Bold.ttf"),
            ("NotoSansDevanagari", "NotoSansDevanagari-Regular.ttf"),
            ("NotoSansDevanagari-Bold", "NotoSansDevanagari-Bold.ttf"),
            ("NotoSansTelugu", "NotoSansTelugu-Regular.ttf"),
            ("NotoSansTelugu-Bold", "NotoSansTelugu-Bold.ttf"),
        ]
        cmaps: dict[str, set[int]] = {}
        for font_name, filename in font_specs:
            path = font_dir / filename
            if not path.is_file():
                raise AppError(
                    500,
                    "PDF_FONT_MISSING",
                    f"Required PDF font file is missing: {filename}.",
                )
            try:
                registered = pdfmetrics.getFont(font_name)
            except KeyError:
                registered = TTFont(font_name, str(path))
                pdfmetrics.registerFont(registered)
            char_map = getattr(getattr(registered, "face", None), "charToGlyph", None) or {}
            cmaps[font_name] = set(int(cp) for cp in char_map.keys())

        pdfmetrics.registerFontFamily(
            "NotoSans",
            normal="NotoSans",
            bold="NotoSans-Bold",
        )
        _registered_font_dirs[resolved] = cmaps
        return cmaps


def _pdf_rich_markup(
    value: Any,
    cmaps: dict[str, set[int]],
    unrenderable_counter: list[int],
    *,
    bold: bool = False,
) -> str:
    """Convert text to ReportLab XML switching between NotoSans, Devanagari, and Telugu TTFs.

    Characters absent from all bundled static Noto TTFs (or control codes) are replaced with '?'
    and counted once per field value in `unrenderable_counter[0]`.
    """
    raw = "" if value is None else str(value)
    if not raw:
        return ""

    base_font = "NotoSans-Bold" if bold else "NotoSans"
    deva_font = "NotoSansDevanagari-Bold" if bold else "NotoSansDevanagari"
    tel_font = "NotoSansTelugu-Bold" if bold else "NotoSansTelugu"

    base_cmap = cmaps[base_font]
    deva_cmap = cmaps[deva_font]
    tel_cmap = cmaps[tel_font]

    runs: list[tuple[str, list[str]]] = []
    had_unrenderable = False

    for ch in raw:
        cp = ord(ch)
        if ch in ("\n", "\r", "\t"):
            ch_use = " "
            font_use = base_font
        elif 0x0900 <= cp <= 0x097F and cp in deva_cmap:
            ch_use = ch
            font_use = deva_font
        elif 0x0C00 <= cp <= 0x0C7F and cp in tel_cmap:
            ch_use = ch
            font_use = tel_font
        elif cp >= 32 and cp in base_cmap:
            ch_use = ch
            font_use = base_font
        elif cp >= 32 and cp in deva_cmap:
            ch_use = ch
            font_use = deva_font
        elif cp >= 32 and cp in tel_cmap:
            ch_use = ch
            font_use = tel_font
        else:
            ch_use = "?"
            font_use = base_font
            had_unrenderable = True

        if runs and runs[-1][0] == font_use:
            runs[-1][1].append(ch_use)
        else:
            runs.append((font_use, [ch_use]))

    if had_unrenderable:
        unrenderable_counter[0] += 1

    parts: list[str] = []
    for font_name, chars in runs:
        escaped = xml_escape("".join(chars))
        if font_name == base_font:
            parts.append(escaped)
        else:
            parts.append(f'<font name="{font_name}">{escaped}</font>')
    return "".join(parts)


class _NumberedFooterCanvas(rl_canvas.Canvas):
    """Canvas subclass adding top header band, diagonal-free CONFIDENTIAL watermark, and Page X of Y footer."""

    def __init__(self, *args: Any, header_line: str = "", watermark_line: str = "", **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict[str, Any]] = []
        self._header_line = header_line
        self._watermark_line = watermark_line

    def showPage(self) -> None:
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_page_chrome(num_pages)
            super().showPage()
        super().save()

    def _draw_page_chrome(self, total_pages: int) -> None:
        width, height = self._pagesize
        self.saveState()
        self.setFont("NotoSans", 7.5)
        self.setFillColor(colors.HexColor("#475569"))
        self.drawString(12 * mm, height - 9 * mm, self._header_line[:140])
        self.setFillColor(colors.HexColor("#991B1B"))
        self.drawRightString(width - 12 * mm, height - 9 * mm, self._watermark_line[:110])

        self.setStrokeColor(colors.HexColor("#CBD5E1"))
        self.setLineWidth(0.5)
        self.line(12 * mm, height - 11.5 * mm, width - 12 * mm, height - 11.5 * mm)
        self.line(12 * mm, 12 * mm, width - 12 * mm, 12 * mm)

        self.setFillColor(colors.HexColor("#475569"))
        self.drawString(
            12 * mm,
            8 * mm,
            "PubliVex Prototype - Similarity scores are not probabilities; candidates require human verification.",
        )
        self.drawRightString(width - 12 * mm, 8 * mm, f"Page {self._pageNumber} of {total_pages}")
        self.restoreState()


def _format_person_csv_rows_for_section(
    sec: dict[str, Any],
    *,
    include_names: bool,
    review_policy: str = "required",
) -> list[list[Any]]:
    review_off = review_policy == "off"
    rows: list[list[Any]] = []
    person = sec["person"]
    case_ref = person["case_ref"]
    disp_name = person.get("display_name") or ""
    counts = sec["counts"]

    first_s = sec.get("first_sighting")
    last_c = sec.get("last_confirmed_sighting")
    last_m = sec.get("last_machine_matched_event")
    last_eff = last_m if review_off else last_c
    newer_u = sec.get("newer_unreviewed_candidate")
    if review_off:
        summary_parts = [f"total={counts['total']}"]
    else:
        summary_parts = [f"total={counts['total']} verified={counts['verified']} pending={counts['pending']} rejected={counts['rejected']}"]
    if first_s:
        summary_parts.append(f"first={first_s['camera_code']}@{first_s['event_time_local']}")
    if review_off and last_m:
        summary_parts.append(f"last_detected={last_m['camera_code']}@{last_m['event_time_local']}")
    elif not review_off:
        if last_c:
            summary_parts.append(f"last_confirmed={last_c['camera_code']}@{last_c['event_time_local']}")
        if newer_u:
            summary_parts.append(f"newer_unreviewed={newer_u['camera_code']}@{newer_u['event_time_local']}")

    base_summary = [case_ref]
    if include_names:
        base_summary.append(disp_name)
    base_summary.extend([
        "person_summary",
        "",
        "",
        "",
        "",
        "",
        first_s["event_time_utc"] if first_s else "",
        first_s["event_time_local"] if first_s else "",
        last_eff["event_time_utc"] if last_eff else "",
        last_eff["event_time_local"] if last_eff else "",
        "",
        0,
        counts["total"],
    ])
    if not review_off:
        base_summary.extend([counts["verified"], counts["pending"], counts["rejected"]])
    base_summary.extend(["", "; ".join(summary_parts), ""])
    rows.append(base_summary)

    for v in sec.get("visits") or []:
        row = [case_ref]
        if include_names:
            row.append(disp_name)
        row.extend([
            "visit",
            v["order"],
            v["camera_code"],
            v["camera_name"],
            v["facility_name"],
            v["location_path"],
            v["first_seen_utc"],
            v["first_seen_local"],
            v["last_seen_utc"],
            v["last_seen_local"],
            v["time_basis"],
            v["clock_offset_seconds"],
            v["event_count"],
        ])
        if not review_off:
            row.extend([v["verified_count"], v["pending_count"], v["rejected_count"]])
        row.extend([
            f"{float(v['best_similarity_score']):.4f}",
            ", ".join(v.get("flags") or []),
            v.get("source_label") or "",
        ])
        rows.append(row)

    for g in sec.get("gaps") or []:
        row = [case_ref]
        if include_names:
            row.append(disp_name)
        row.extend([
            "gap_unknown",
            "",
            f"{g['from_camera_code']}->{g['to_camera_code']}",
            "Unknown gap",
            "",
            "",
            g["gap_start_utc"],
            "",
            g["gap_end_utc"],
            "",
            "",
            "",
            "",
        ])
        if not review_off:
            row.extend(["", "", ""])
        row.extend(["", g["note"], ""])
        rows.append(row)

    for u in sec.get("unplaced_events") or []:
        row = [case_ref]
        if include_names:
            row.append(disp_name)
        row.extend([
            "unplaced",
            "",
            u["camera_code"],
            "",
            "",
            u["location_path"],
            "",
            "Time unknown",
            "",
            "Time unknown",
            u["timestamp_source"],
            "",
            1,
        ])
        if not review_off:
            row.extend([
                1 if u["review_status"] == "verified" else 0,
                1 if u["review_status"] == "pending" else 0,
                1 if u["review_status"] == "rejected" else 0,
            ])
        row.extend([
            f"{float(u['similarity_score']):.4f}",
            u["detection_ref"],
            u.get("source_label") or "",
        ])
        rows.append(row)
    return rows


def _csv_columns_for_type(report_type: str, *, include_names: bool, review_policy: str = "required") -> list[str]:
    review_off = review_policy == "off"
    if report_type == "person":
        cols = ["case_ref"]
        if include_names:
            cols.append("display_name")
        cols.extend([
            "row_kind",
            "visit_order",
            "camera_code",
            "camera_name",
            "facility_name",
            "location_path",
            "start_time_utc",
            "start_time_local",
            "end_time_utc",
            "end_time_local",
            "time_basis",
            "clock_offset_seconds",
            "event_count",
        ])
        if not review_off:
            cols.extend(["verified_count", "pending_count", "rejected_count"])
        cols.extend([
            "best_similarity_score",
            "flags_and_notes",
            "source_label",
        ])
        return cols
    if report_type == "camera":
        cols = [
            "camera_code",
            "camera_name",
            "facility_name",
            "location_path",
            "source_type",
            "source_mode",
            "source_label",
            "total_events",
        ]
        if not review_off:
            cols.extend(["verified_count", "pending_count", "rejected_count"])
        cols.extend([
            "distinct_persons",
            "first_event_utc",
            "first_event_local",
            "last_event_utc",
            "last_event_local",
            "processed_seconds",
            "frames_sampled",
            "frames_analyzed",
            "coverage_ratio",
            "low_coverage_sessions",
            "offline_alerts_count",
            "flags",
        ])
        return cols
    if report_type == "date":
        cols = ["local_date", "total_events"]
        if not review_off:
            cols.extend(["verified_count", "pending_count", "rejected_count"])
        cols.extend(["distinct_persons", "active_cameras", "note"])
        return cols
    cols = ["case_ref"]
    if include_names:
        cols.append("display_name")
    cols.extend([
        "case_type",
        "status",
        "first_camera",
        "first_location",
        "first_time_utc",
        "first_time_local",
        ("last_detected_camera" if review_off else "last_confirmed_camera"),
        ("last_detected_location" if review_off else "last_confirmed_location"),
        ("last_detected_time_utc" if review_off else "last_confirmed_time_utc"),
        ("last_detected_time_local" if review_off else "last_confirmed_time_local"),
    ])
    if not review_off:
        cols.extend(["newer_unreviewed_camera", "newer_unreviewed_time_utc"])
    cols.append("total_events")
    if not review_off:
        cols.extend(["verified_count", "pending_count", "rejected_count"])
    cols.extend([
        "time_unknown_count",
        "first_source_label",
        ("last_detected_source_label" if review_off else "last_confirmed_source_label"),
    ])
    return cols


def _metadata_hash_lines(
    header: dict[str, Any],
    *,
    max_rows: int,
    truncated: bool,
    total_available: int | None = None,
) -> list[str]:
    offsets = ", ".join(
        f"{c['camera_code']}={int(c['clock_offset_seconds']):+d}s"
        for c in (header.get("clock_offsets_applied") or [])
    ) or "None"
    mode_str = str(header.get("deployment_mode") or "demo").upper()
    auth_refs = ", ".join(
        f"{a['facility_name']}:{a['legal_basis_ref']} (until {a['valid_until']})"
        for a in (header.get("authorization_references") or [])
    ) or "None"
    lines = [
        f"# PubliVex Report Export - {header['report_type']}",
        f"# Deployment Mode: {mode_str} | Authorization References: {auth_refs}",
        f"# Policy: {header['policy']}",
        f"# Review Policy: {header.get('review_policy', 'required')} ({header.get('review_policy_note', 'Human verification required.')})",
        f"# Timezone: {header['timezone']}",
        f"# Generated By: {header['generated_by']}",
        f"# Generated At UTC: {header['generated_at_utc']}",
        f"# Generated At Local: {header['generated_at_local']}",
        f"# Filter Keys: {', '.join(k for k, v in (header.get('filters') or {}).items() if v not in (None, [], '')) or 'none'}",
        f"# Clock Offsets Applied: {offsets}",
        f"# Calibration: {header['calibration']['label']}",
        f"# Disclaimer: {header['disclaimer']}",
        f"# Row Limit: {max_rows}",
    ]
    if truncated:
        extra = f" (of {total_available})" if total_available is not None else ""
        lines.append(
            f"# Truncation Notice: Export limited to {max_rows} rows{extra}. Narrow filters to inspect remaining records."
        )
    return lines


def _format_csv_line(cells: list[Any], buf: io.StringIO, writer: Any) -> str:
    buf.seek(0)
    buf.truncate(0)
    writer.writerow([csv_safe_cell(c) for c in cells])
    return buf.getvalue()


def _record_export_event_sync(
    db: Session,
    *,
    actor: User,
    report_type: str,
    fmt: str,
    filter_keys: list[str],
    row_count: int,
    include_photos: bool,
    include_names: bool,
    reason_category: str,
    note: str | None,
    file_sha256: str,
    truncated: bool,
) -> ReportExport:
    persisted_note = "redacted" if (note is not None and str(note).strip()) else None
    with immediate_transaction(db, auto_commit=False):
        rec = ReportExport(
            user_id=actor.id,
            report_type=report_type,
            format=fmt,
            filter_keys=list(filter_keys),
            row_count=int(row_count),
            include_photos=bool(include_photos),
            include_names=bool(include_names),
            reason_category=reason_category,
            note=persisted_note,
            file_sha256=file_sha256,
            created_at=utc_now(),
        )
        db.add(rec)
        db.flush()
        record_audit_log(
            db,
            user_id=actor.id,
            action="report_exported",
            entity_type="report_export",
            entity_id=rec.id,
            details={
                "report_type": report_type,
                "format": fmt,
                "filter_keys": list(filter_keys),
                "row_count": int(row_count),
                "include_photos": bool(include_photos),
                "include_names": bool(include_names),
                "truncated": bool(truncated),
                "reason_category": reason_category,
                "sha256": file_sha256,
            },
        )
        db.commit()
    return rec


def _ordered_person_ids_safe(
    db: Session,
    person_ids: list[int] | None,
    *,
    by_case_ref: bool,
) -> list[int]:
    """Fetch matching person IDs in bounded chunks so large filter lists stay under SQLite bind limits."""
    if not person_ids:
        order_cols = (Person.case_ref.asc(), Person.id.asc()) if by_case_ref else (Person.id.asc(),)
        return list(db.scalars(select(Person.id).order_by(*order_cols)).all())

    dedup: dict[int, str] = {}
    for start in range(0, len(person_ids), 500):
        chunk = person_ids[start : start + 500]
        for pid, case_ref in db.execute(select(Person.id, Person.case_ref).where(Person.id.in_(chunk))).all():
            dedup[int(pid)] = str(case_ref)
    if by_case_ref:
        return [pid for pid, _ in sorted(dedup.items(), key=lambda item: (item[1], item[0]))]
    return sorted(dedup.keys())


def _count_detections_for_persons_safe(
    db: Session,
    allowed_statuses: tuple[str, ...],
    person_ids: list[int] | None,
) -> int:
    base_cond = Detection.review_status.in_(allowed_statuses)
    if not person_ids:
        return int(db.scalar(select(func.count(Detection.id)).where(base_cond)) or 0)
    total = 0
    for start in range(0, len(person_ids), 500):
        chunk = person_ids[start : start + 500]
        total += int(db.scalar(select(func.count(Detection.id)).where(base_cond, Detection.person_id.in_(chunk))) or 0)
    return total


def stream_csv_export(
    *,
    session_factory: sessionmaker[Session],
    settings: Settings,
    actor: User,
    report_type: str,
    norm_filters: dict[str, Any],
    tz_name: str | None,
    include_names: bool,
    reason_category: str,
    note: str | None,
) -> tuple[Iterator[bytes], dict[str, str]]:
    """Validate parameters eagerly on a short DB read, then stream UTF-8-BOM CSV with bounded memory."""
    tz_clean, zi = validate_timezone_name(tz_name, default_tz=settings.REPORT_DEFAULT_TZ)
    max_rows = max(1, int(settings.REPORT_MAX_CSV_ROWS))

    # Pre-check filters & header cleanly before sending HTTP 200 headers
    with session_factory() as db:
        policy_clean = analytics_service._validate_policy(norm_filters["policy"])
        person_ids: list[int] | None = norm_filters["person_ids"]
        camera_ids: list[int] | None = norm_filters["camera_ids"]
        from_ts = norm_filters["from_ts"]
        to_ts = norm_filters["to_ts"]

        if report_type == "person" and person_ids and len(person_ids) == 1:
            if db.get(Person, person_ids[0]) is None:
                raise AppError(404, "PERSON_NOT_FOUND", "Person profile not found.")
        if from_ts:
            parse_date_or_iso_bound(from_ts, zi=zi, is_end=False, field_name="from")
        if to_ts:
            parse_date_or_iso_bound(to_ts, zi=zi, is_end=True, field_name="to")

        header_block = analytics_service.build_report_header_block(
            db,
            report_type=report_type,
            policy=policy_clean,
            settings=settings,
            tz_name=tz_clean,
            zi=zi,
            actor=actor,
            filters_meta={
                "person_ids": person_ids or [],
                "camera_ids": camera_ids or [],
                "from_ts": from_ts,
                "to_ts": to_ts,
                "include_names": include_names,
            },
        )

        # Estimate / pre-check truncation for bounded-memory streaming header
        truncated = False
        total_available: int | None = None
        if report_type == "first_last":
            ordered_person_ids = _ordered_person_ids_safe(db, person_ids, by_case_ref=True)
            # Exact count when person_ids specified, or upper-bound pre-count via distinct detections
            if person_ids:
                total_available = len(ordered_person_ids)
                truncated = total_available > max_rows
            else:
                det_person_count = int(
                    db.scalar(
                        select(func.count(func.distinct(Detection.person_id))).where(
                            Detection.review_status.in_(analytics_service.REPORT_POLICIES[policy_clean])
                        )
                    )
                    or 0
                )
                truncated = det_person_count > max_rows
                total_available = det_person_count if truncated else None
        elif report_type == "person":
            ordered_person_ids = _ordered_person_ids_safe(db, person_ids, by_case_ref=False)
            det_count = _count_detections_for_persons_safe(
                db,
                analytics_service.REPORT_POLICIES[policy_clean],
                person_ids,
            )
            # If total candidate rows might exceed max_rows, compute exact row count without keeping strings
            if (2 * det_count + len(ordered_person_ids)) > max_rows:
                counted = 0
                for pid in ordered_person_ids:
                    rep = analytics_service.build_person_report_sync(
                        db,
                        actor=actor,
                        settings=settings,
                        person_id=pid,
                        from_ts=from_ts,
                        to_ts=to_ts,
                        camera_ids=camera_ids,
                        policy=policy_clean,
                        tz_name=tz_clean,
                        include_names=include_names,
                    )
                    for sec in rep["sections"]:
                        v_n = len(sec.get("visits") or [])
                        g_n = len(sec.get("gaps") or [])
                        u_n = len(sec.get("unplaced_events") or [])
                        if v_n == 0 and u_n == 0 and not person_ids:
                            continue
                        counted += 1 + v_n + g_n + u_n
                        if counted > max_rows:
                            truncated = True
                            break
                    if truncated:
                        break
                total_available = counted if truncated else counted
        else:
            ordered_person_ids = []

    def _iter_bytes() -> Iterator[bytes]:
        hasher = hashlib.sha256()
        emitted_rows = 0
        was_truncated = truncated
        s_buf = io.StringIO()
        csv_writer = csv.writer(s_buf, lineterminator="\n")

        def _emit_text(text: str) -> bytes:
            data = text.encode("utf-8")
            hasher.update(data)
            return data

        # Open a read session ONLY for data extraction, close BEFORE writing audit/export row
        with session_factory() as read_db:
            from app.services.analysis.settings_store import get_effective_review_policy  # noqa: PLC0415

            csv_review_policy = get_effective_review_policy(read_db, settings)
            csv_review_off = csv_review_policy == "off"
            cols = _csv_columns_for_type(
                report_type, include_names=include_names, review_policy=csv_review_policy
            )
            if report_type in ("camera", "date"):
                if report_type == "camera":
                    rep = analytics_service.build_camera_report_sync(
                        read_db,
                        actor=actor,
                        settings=settings,
                        person_ids=person_ids,
                        camera_ids=camera_ids,
                        from_ts=from_ts,
                        to_ts=to_ts,
                        policy=policy_clean,
                        tz_name=tz_clean,
                    )
                    all_rows_raw = rep["rows"]
                    if len(all_rows_raw) > max_rows:
                        was_truncated = True
                    meta_lines = _metadata_hash_lines(
                        rep["header"],
                        max_rows=max_rows,
                        truncated=was_truncated,
                        total_available=len(all_rows_raw),
                    )
                    yield _emit_text("\ufeff" + "\n".join(meta_lines) + "\n")
                    yield _emit_text(_format_csv_line(cols, s_buf, csv_writer))

                    batch: list[str] = []
                    for r in all_rows_raw[:max_rows]:
                        cov = r["coverage"]
                        cam_csv_row: list[Any] = [
                            r["camera_code"],
                            r["camera_name"],
                            r["facility_name"],
                            r["location_path"],
                            r["source_type"],
                            r["source_mode"],
                            r.get("source_label") or "",
                            r["total"],
                        ]
                        if not csv_review_off:
                            cam_csv_row.extend([r["verified"], r["pending"], r["rejected"]])
                        cam_csv_row.extend([
                            r["distinct_persons"],
                            r["first_event_utc"] or "",
                            r["first_event_local"] or "",
                            r["last_event_utc"] or "",
                            r["last_event_local"] or "",
                            cov["processed_seconds"],
                            cov["frames_sampled"],
                            cov["frames_analyzed"],
                            cov["ratio"],
                            cov["low_coverage_sessions"],
                            cov["offline_alerts_count"],
                            ", ".join(r.get("flags") or []),
                        ])
                        batch.append(_format_csv_line(cam_csv_row, s_buf, csv_writer))
                        emitted_rows += 1
                        if len(batch) >= 200:
                            yield _emit_text("".join(batch))
                            batch.clear()
                    if batch:
                        yield _emit_text("".join(batch))
                else:
                    rep = analytics_service.build_date_report_sync(
                        read_db,
                        actor=actor,
                        settings=settings,
                        person_ids=person_ids,
                        camera_ids=camera_ids,
                        from_ts=from_ts,
                        to_ts=to_ts,
                        policy=policy_clean,
                        tz_name=tz_clean,
                    )
                    date_rows = list(rep["rows"])
                    tu_row = {
                        "date": "time unknown",
                        "total": rep["time_unknown_row"]["count"],
                        "verified": 0,
                        "pending": 0,
                        "rejected": 0,
                        "distinct_persons": 0,
                        "active_cameras": 0,
                        "note": rep["time_unknown_row"]["label"],
                    }
                    combined = date_rows + [tu_row]
                    if len(combined) > max_rows:
                        was_truncated = True
                    meta_lines = _metadata_hash_lines(
                        rep["header"],
                        max_rows=max_rows,
                        truncated=was_truncated,
                        total_available=len(combined),
                    )
                    yield _emit_text("\ufeff" + "\n".join(meta_lines) + "\n")
                    yield _emit_text(_format_csv_line(cols, s_buf, csv_writer))

                    batch = []
                    for r in combined[:max_rows]:
                        date_csv_row: list[Any] = [r["date"], r["total"]]
                        if not csv_review_off:
                            date_csv_row.extend([r["verified"], r["pending"], r["rejected"]])
                        date_csv_row.extend([r["distinct_persons"], r["active_cameras"], r.get("note", "")])
                        batch.append(_format_csv_line(date_csv_row, s_buf, csv_writer))
                        emitted_rows += 1
                        if len(batch) >= 200:
                            yield _emit_text("".join(batch))
                            batch.clear()
                    if batch:
                        yield _emit_text("".join(batch))

            elif report_type == "first_last":
                meta_lines = _metadata_hash_lines(
                    header_block,
                    max_rows=max_rows,
                    truncated=was_truncated,
                    total_available=total_available,
                )
                yield _emit_text("\ufeff" + "\n".join(meta_lines) + "\n")
                yield _emit_text(_format_csv_line(cols, s_buf, csv_writer))

                batch = []
                batch_size = 100
                for start in range(0, len(ordered_person_ids), batch_size):
                    if emitted_rows >= max_rows:
                        was_truncated = True
                        break
                    chunk_ids = ordered_person_ids[start : start + batch_size]
                    rep = analytics_service.build_first_last_report_sync(
                        read_db,
                        actor=actor,
                        settings=settings,
                        person_ids=chunk_ids,
                        camera_ids=camera_ids,
                        from_ts=from_ts,
                        to_ts=to_ts,
                        policy=policy_clean,
                        tz_name=tz_clean,
                        include_names=include_names,
                    )
                    for item in rep["rows"]:
                        if not person_ids and item["total"] == 0:
                            continue
                        if emitted_rows >= max_rows:
                            was_truncated = True
                            break
                        fs = item.get("first_sighting")
                        lc = item.get("last_machine_matched_event") if csv_review_off else item.get("last_confirmed_sighting")
                        nu = item.get("newer_unreviewed_candidate")
                        row_vals: list[Any] = [item["case_ref"]]
                        if include_names:
                            row_vals.append(item.get("display_name") or "")
                        row_vals.extend([
                            item["case_type"],
                            item["status"],
                            fs["camera_code"] if fs else "",
                            fs["location_path"] if fs else "",
                            fs["event_time_utc"] if fs else "",
                            fs["event_time_local"] if fs else "",
                            lc["camera_code"] if lc else "",
                            lc["location_path"] if lc else "",
                            lc["event_time_utc"] if lc else "",
                            lc["event_time_local"] if lc else "",
                        ])
                        if not csv_review_off:
                            row_vals.extend([
                                nu["camera_code"] if nu else "",
                                nu["event_time_utc"] if nu else "",
                            ])
                        row_vals.append(item["total"])
                        if not csv_review_off:
                            row_vals.extend([item["verified"], item["pending"], item["rejected"]])
                        row_vals.extend([
                            item["time_unknown_count"],
                            fs.get("source_label") or "" if fs else "",
                            lc.get("source_label") or "" if lc else "",
                        ])
                        batch.append(_format_csv_line(row_vals, s_buf, csv_writer))
                        emitted_rows += 1
                    if batch:
                        yield _emit_text("".join(batch))
                        batch.clear()

            else:
                # Stream person report section-by-section with bounded memory
                meta_lines = _metadata_hash_lines(
                    header_block,
                    max_rows=max_rows,
                    truncated=was_truncated,
                    total_available=total_available,
                )
                yield _emit_text("\ufeff" + "\n".join(meta_lines) + "\n")
                yield _emit_text(_format_csv_line(cols, s_buf, csv_writer))

                batch = []
                for pid in ordered_person_ids:
                    if emitted_rows >= max_rows:
                        was_truncated = True
                        break
                    rep = analytics_service.build_person_report_sync(
                        read_db,
                        actor=actor,
                        settings=settings,
                        person_id=pid,
                        from_ts=from_ts,
                        to_ts=to_ts,
                        camera_ids=camera_ids,
                        policy=policy_clean,
                        tz_name=tz_clean,
                        include_names=include_names,
                    )
                    for sec in rep["sections"]:
                        if not person_ids and not sec["visits"] and not sec["unplaced_events"]:
                            continue
                        for row_vals in _format_person_csv_rows_for_section(
                            sec, include_names=include_names, review_policy=csv_review_policy
                        ):
                            if emitted_rows >= max_rows:
                                was_truncated = True
                                break
                            batch.append(_format_csv_line(row_vals, s_buf, csv_writer))
                            emitted_rows += 1
                            if len(batch) >= 200:
                                yield _emit_text("".join(batch))
                                batch.clear()
                        if was_truncated:
                            break
                if batch:
                    yield _emit_text("".join(batch))

        # Write ReportExport + AuditLog using a fresh short write transaction after read_db is closed
        sha256_hex = hasher.hexdigest()
        with session_factory() as write_db:
            _record_export_event_sync(
                write_db,
                actor=actor,
                report_type=report_type,
                fmt="csv",
                filter_keys=norm_filters["filter_keys"],
                row_count=emitted_rows,
                include_photos=False,
                include_names=include_names,
                reason_category=reason_category,
                note=note,
                file_sha256=sha256_hex,
                truncated=was_truncated,
            )

    stamp = utc_now().strftime("%Y%m%d_%H%M%SZ")
    headers = {
        "Content-Disposition": f'attachment; filename="publivex_{report_type}_report_{stamp}.csv"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    return _iter_bytes(), headers


def _load_pil_annotation_font(font_dir: Path, text: str, size: int) -> Any:
    filename = "NotoSans-Bold.ttf"
    for ch in text:
        cp = ord(ch)
        if 0x0900 <= cp <= 0x097F:
            filename = "NotoSansDevanagari-Bold.ttf"
            break
        if 0x0C00 <= cp <= 0x0C7F:
            filename = "NotoSansTelugu-Bold.ttf"
            break
    path = font_dir / filename
    if not path.is_file():
        path = font_dir / "NotoSans-Bold.ttf"
    try:
        return PILImageFont.truetype(str(path), size=size)
    except Exception:
        return PILImageFont.load_default()


def _annotate_snapshot_crop(
    plain_bytes: bytes,
    *,
    bbox_json: dict[str, Any] | None,
    uncertain: bool,
    ambiguous: bool,
    label_text: str | None,
    font_dir: Path,
) -> bytes:
    """Draw detection box and optional name tag onto a context snapshot crop if crop_bbox_norm is present."""
    crop_bbox = (bbox_json or {}).get("crop_bbox_norm")
    if not isinstance(crop_bbox, dict):
        return plain_bytes
    try:
        nx1 = float(crop_bbox["x1"])
        ny1 = float(crop_bbox["y1"])
        nx2 = float(crop_bbox["x2"])
        ny2 = float(crop_bbox["y2"])
    except (KeyError, TypeError, ValueError):
        return plain_bytes

    try:
        with PILImage.open(io.BytesIO(plain_bytes)) as src_im:
            im = src_im.convert("RGB")
    except Exception:
        return plain_bytes

    w, h = im.size
    x1 = max(0, min(w - 1, int(round(nx1 * w))))
    y1 = max(0, min(h - 1, int(round(ny1 * h))))
    x2 = max(0, min(w - 1, int(round(nx2 * w))))
    y2 = max(0, min(h - 1, int(round(ny2 * h))))
    if x2 <= x1 or y2 <= y1:
        return plain_bytes

    is_uncertain = bool(uncertain or ambiguous)
    box_color = (245, 158, 11) if is_uncertain else (34, 197, 94)
    tag_bg = (245, 158, 11) if is_uncertain else (21, 128, 61)
    tag_fg = (17, 24, 39) if is_uncertain else (255, 255, 255)
    stroke = max(2, min(4, int(round(min(w, h) * 0.009))))

    draw = PILImageDraw.Draw(im)
    draw.rectangle([x1, y1, x2, y2], outline=box_color, width=stroke)

    clean_label = str(label_text or "").strip()
    if clean_label:
        font_size = max(11, min(18, int(round(min(w, h) * 0.055))))
        font = _load_pil_annotation_font(font_dir, clean_label, font_size)
        pad_x = 5
        pad_y = 3
        try:
            lbox = draw.textbbox((0, 0), clean_label, font=font)
            tw = max(1, int(lbox[2] - lbox[0]))
            th = max(1, int(lbox[3] - lbox[1]))
            tx_off = int(lbox[0])
            ty_off = int(lbox[1])
        except Exception:
            tw, th = len(clean_label) * 7, 12
            tx_off, ty_off = 0, 0
        pill_w = tw + pad_x * 2
        pill_h = th + pad_y * 2
        px1 = max(0, min(max(0, w - pill_w), x1))
        py1 = y2 + 3
        if py1 + pill_h > h:
            py1 = max(0, y1 - pill_h - 3)
        draw.rectangle([px1, py1, px1 + pill_w, py1 + pill_h], fill=tag_bg)
        draw.text((px1 + pad_x - tx_off, py1 + pad_y - ty_off), clean_label, fill=tag_fg, font=font)

    out_buf = io.BytesIO()
    im.save(out_buf, format="JPEG", quality=90)
    return out_buf.getvalue()


def _collect_report_evidence_photos(
    db: Session,
    *,
    report_type: str,
    person_ids: list[int] | None,
    camera_ids: list[int] | None,
    from_ts: str | None,
    to_ts: str | None,
    policy: str,
    zi: Any,
    tz_clean: str,
    settings: Settings,
    max_photos: int,
    include_names: bool = False,
    review_policy: str = "required",
    uncertain_shows_name: bool = True,
    snapshot_draw_box: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """Load and decrypt up to `max_photos` detection evidence crops matching report filters."""
    rows, _, _, _ = analytics_service._load_filtered_report_detections(
        db,
        zi=zi,
        from_ts=from_ts,
        to_ts=to_ts,
        person_ids=person_ids,
        camera_ids=camera_ids,
        policy=policy,
    )
    with_media = [
        d
        for d in rows
        if d.media is not None
        and d.media.is_active
        and getattr(d.media, "delete_state", "active") == "active"
        and getattr(d, "evidence_state", "active") == "active"
    ]
    total_available = len(with_media)
    selected = with_media[:max_photos]
    store = build_media_store(settings)
    person_map = {
        p.id: (p.case_ref, p.display_name)
        for p in db.scalars(
            select(Person).where(Person.id.in_({d.person_id for d in selected if d.person_id is not None}))
        ).all()
    } if selected else {}

    items: list[dict[str, Any]] = []
    for d in selected:
        try:
            enc = store.get_bytes("detection_evidence", d.media.storage_key)
            plain = decrypt_biometric_bytes(enc, settings)
        except (FileNotFoundError, InvalidStorageKeyError, MediaStorageError, Exception):
            continue
        from app.services.analysis.matcher import zoom_snapshot_to_margin

        plain, eff_bbox_json = zoom_snapshot_to_margin(
            plain,
            bbox_json=getattr(d, "bbox_json", None),
            margin=float(getattr(settings, "EVIDENCE_CONTEXT_MARGIN", 0.4)),
            max_side=int(getattr(settings, "EVIDENCE_MAX_SIDE", 480)),
            quality=int(getattr(settings, "EVIDENCE_JPEG_QUALITY", 90)),
        )
        p_info = person_map.get(d.person_id) if d.person_id is not None else None
        case_ref_val = p_info[0] if p_info is not None else f"PERSON-{d.person_id or 0}"
        disp_name_val = p_info[1] if p_info is not None else None
        is_uncertain = bool(getattr(d, "uncertain", False) or getattr(d, "ambiguous", False))
        tag_label: str | None = None
        if include_names and disp_name_val:
            if is_uncertain:
                tag_label = f"{disp_name_val}?" if uncertain_shows_name else None
            else:
                tag_label = str(disp_name_val)
        draw_box = bool(snapshot_draw_box or getattr(settings, "SNAPSHOT_DRAW_BOX", False))
        annotated = (
            _annotate_snapshot_crop(
                plain,
                bbox_json=eff_bbox_json,
                uncertain=bool(getattr(d, "uncertain", False)),
                ambiguous=bool(getattr(d, "ambiguous", False)),
                label_text=tag_label,
                font_dir=settings.pdf_font_dir_path,
            )
            if draw_box
            else plain
        )
        status_disp = "Detected (machine match)" if review_policy == "off" else d.review_status
        ev_utc = ensure_utc(d.event_time)
        items.append(
            {
                "case_ref": case_ref_val,
                "detection_ref": f"DET-{d.id:06d}",
                "camera_code": d.camera_code_snapshot,
                "score": f"{float(d.similarity_score):.4f}",
                "review_status": status_disp,
                "time_local": format_local_display(ev_utc, zi, tz_clean) if ev_utc else "Time unknown",
                "image_bytes": annotated,
            }
        )
    return items, total_available


def build_pdf_export_bytes(
    db: Session,
    *,
    settings: Settings,
    actor: User,
    report_type: str,
    norm_filters: dict[str, Any],
    tz_name: str | None,
    include_photos: bool,
    include_names: bool,
    reason_category: str,
    note: str | None,
) -> tuple[bytes, dict[str, str]]:
    """Render report as a server-side PDF via ReportLab + Noto fonts and record ReportExport + AuditLog."""
    tz_clean, zi = validate_timezone_name(tz_name, default_tz=settings.REPORT_DEFAULT_TZ)
    cmaps = _ensure_pdf_fonts(settings.pdf_font_dir_path)

    person_ids = norm_filters["person_ids"]
    camera_ids = norm_filters["camera_ids"]
    from_ts = norm_filters["from_ts"]
    to_ts = norm_filters["to_ts"]
    policy = norm_filters["policy"]
    max_rows = max(1, int(settings.REPORT_MAX_PDF_ROWS))
    max_photos = max(1, int(settings.REPORT_MAX_PDF_PHOTOS))

    if report_type == "person":
        pid_arg = person_ids[0] if (person_ids and len(person_ids) == 1) else None
        report = analytics_service.build_person_report_sync(
            db,
            actor=actor,
            settings=settings,
            person_id=pid_arg,
            person_ids=person_ids,
            from_ts=from_ts,
            to_ts=to_ts,
            camera_ids=camera_ids,
            policy=policy,
            tz_name=tz_clean,
            include_names=include_names,
        )
    elif report_type == "camera":
        report = analytics_service.build_camera_report_sync(
            db,
            actor=actor,
            settings=settings,
            person_ids=person_ids,
            camera_ids=camera_ids,
            from_ts=from_ts,
            to_ts=to_ts,
            policy=policy,
            tz_name=tz_clean,
        )
    elif report_type == "date":
        report = analytics_service.build_date_report_sync(
            db,
            actor=actor,
            settings=settings,
            person_ids=person_ids,
            camera_ids=camera_ids,
            from_ts=from_ts,
            to_ts=to_ts,
            policy=policy,
            tz_name=tz_clean,
        )
    else:
        report = analytics_service.build_first_last_report_sync(
            db,
            actor=actor,
            settings=settings,
            person_ids=person_ids,
            camera_ids=camera_ids,
            from_ts=from_ts,
            to_ts=to_ts,
            policy=policy,
            tz_name=tz_clean,
            include_names=include_names,
        )

    header = report["header"]
    unrenderable_counter = [0]

    cell_style = ParagraphStyle(
        "pvx_cell",
        fontName="NotoSans",
        fontSize=7.5,
        leading=9.5,
        alignment=TA_LEFT,
        textColor=colors.HexColor("#0F172A"),
    )
    head_style = ParagraphStyle(
        "pvx_head",
        fontName="NotoSans-Bold",
        fontSize=7.5,
        leading=9.5,
        alignment=TA_LEFT,
        textColor=colors.white,
    )
    meta_style = ParagraphStyle(
        "pvx_meta",
        fontName="NotoSans",
        fontSize=8.5,
        leading=11.5,
        textColor=colors.HexColor("#1E293B"),
    )
    title_style = ParagraphStyle(
        "pvx_title",
        fontName="NotoSans-Bold",
        fontSize=13,
        leading=16,
        textColor=colors.HexColor("#0F172A"),
    )
    warn_style = ParagraphStyle(
        "pvx_warn",
        fontName="NotoSans-Bold",
        fontSize=8.5,
        leading=11.5,
        textColor=colors.HexColor("#991B1B"),
    )

    def _p(val: Any, *, is_head: bool = False) -> Paragraph:
        st = head_style if is_head else cell_style
        return Paragraph(_pdf_rich_markup(val, cmaps, unrenderable_counter, bold=is_head), st)

    pdf_review_policy = str(header.get("review_policy") or "required")
    pdf_review_off = pdf_review_policy == "off"
    raw_rows: list[list[Any]] = []
    if report_type == "person":
        for sec in report["sections"]:
            raw_rows.extend(
                _format_person_csv_rows_for_section(
                    sec, include_names=include_names, review_policy=pdf_review_policy
                )
            )
    elif report_type == "camera":
        for r in report["rows"]:
            cov = r["coverage"]
            raw_rows.append([
                r["camera_code"],
                r["camera_name"],
                r.get("source_label") or "",
                r["location_path"],
                (str(r["total"]) if pdf_review_off else f"{r['total']} (V:{r['verified']} P:{r['pending']} R:{r['rejected']})"),
                r["distinct_persons"],
                r["first_event_local"] or "-",
                r["last_event_local"] or "-",
                f"{cov['processed_seconds']}s / ratio={cov['ratio']}",
                ", ".join(r.get("flags") or []),
            ])
    elif report_type == "date":
        for r in report["rows"]:
            if pdf_review_off:
                raw_rows.append([
                    r["local_date"] if "local_date" in r else r["date"],
                    r["total"],
                    r["distinct_persons"],
                    r["active_cameras"],
                    "",
                ])
            else:
                raw_rows.append([
                    r["local_date"] if "local_date" in r else r["date"],
                    r["total"],
                    r["verified"],
                    r["pending"],
                    r["rejected"],
                    r["distinct_persons"],
                    r["active_cameras"],
                    "",
                ])
        tu = report["time_unknown_row"]
        if pdf_review_off:
            raw_rows.append(["time unknown", tu["count"], 0, 0, tu["label"]])
        else:
            raw_rows.append(["time unknown", tu["count"], 0, 0, 0, 0, 0, tu["label"]])
    else:
        for item in report["rows"]:
            fs = item.get("first_sighting")
            lc = item.get("last_machine_matched_event") if pdf_review_off else item.get("last_confirmed_sighting")
            nu = item.get("newer_unreviewed_candidate")
            row_vals: list[Any] = [item["case_ref"]]
            if include_names:
                row_vals.append(item.get("display_name") or "")
            fs_src = f" [{fs['source_label']}]" if (fs and fs.get("source_label")) else ""
            lc_src = f" [{lc['source_label']}]" if (lc and lc.get("source_label")) else ""
            nu_src = f" [{nu['source_label']}]" if (nu and nu.get("source_label")) else ""
            last_col = (
                f"{lc['camera_code']}{lc_src} @ {lc['event_time_local']}"
                if lc
                else (
                    "-"
                    if pdf_review_off
                    else (
                        "No human-verified sighting (review is optional in demo mode)"
                        if header.get("review_policy") == "optional"
                        else "-"
                    )
                )
            )
            if pdf_review_off:
                row_vals.extend([
                    f"{fs['camera_code']}{fs_src} @ {fs['event_time_local']}" if fs else "-",
                    last_col,
                    item["total"],
                    item["time_unknown_count"],
                ])
            else:
                row_vals.extend([
                    f"{fs['camera_code']}{fs_src} @ {fs['event_time_local']}" if fs else "-",
                    last_col,
                    f"{nu['camera_code']}{nu_src} @ {nu['event_time_local']}" if nu else "-",
                    item["total"],
                    item["verified"],
                    item["pending"],
                    item["rejected"],
                    item["time_unknown_count"],
                ])
            raw_rows.append(row_vals)

    total_rows = len(raw_rows)
    truncated = total_rows > max_rows
    bounded_rows = raw_rows[:max_rows]

    # Pre-load photos if requested
    photo_items: list[dict[str, Any]] = []
    total_photo_candidates = 0
    if include_photos:
        from app.services.analysis.settings_store import LiveOverlaySettingsManager

        ov_cfg = LiveOverlaySettingsManager(settings).load_from_db(db).as_dict()
        photo_items, total_photo_candidates = _collect_report_evidence_photos(
            db,
            report_type=report_type,
            person_ids=person_ids,
            camera_ids=camera_ids,
            from_ts=from_ts,
            to_ts=to_ts,
            policy=policy,
            zi=zi,
            tz_clean=tz_clean,
            settings=settings,
            max_photos=max_photos,
            include_names=include_names,
            review_policy=str(header.get("review_policy") or "required"),
            uncertain_shows_name=bool(ov_cfg.get("uncertain_shows_name", True)),
            snapshot_draw_box=bool(ov_cfg.get("snapshot_draw_box", False)),
        )

    # Build table headers + widths tuned for Landscape A4 (~273mm usable width)
    if report_type == "person":
        col_headers = ["Case Ref"]
        if include_names:
            col_headers.append("Name")
        col_headers.extend([
            "Kind",
            "Cam",
            "Source",
            "Location",
            "Start (Local)",
            "End (Local)",
            ("Detected" if pdf_review_off else "V/P/R"),
            "Score",
            "Notes / Flags",
        ])
        # Project raw_rows down to compact readable wrapped PDF columns
        compact_rows = []
        for r in bounded_rows:
            idx_off = 1 if include_names else 0
            c_row = [r[0]]
            if include_names:
                c_row.append(r[1])
            if pdf_review_off:
                c_row.extend([
                    r[1 + idx_off],  # row_kind
                    r[3 + idx_off],  # camera_code
                    r[16 + idx_off],  # source_label
                    r[6 + idx_off],  # location_path
                    r[8 + idx_off] or r[7 + idx_off],  # start local/utc
                    r[10 + idx_off] or r[9 + idx_off],  # end local/utc
                    r[13 + idx_off],  # event_count
                    r[14 + idx_off],  # best_similarity_score
                    r[15 + idx_off],  # flags_and_notes
                ])
            else:
                c_row.extend([
                    r[1 + idx_off],  # row_kind
                    r[3 + idx_off],  # camera_code
                    r[19 + idx_off],  # source_label
                    r[6 + idx_off],  # location_path
                    r[8 + idx_off] or r[7 + idx_off],  # start local/utc
                    r[10 + idx_off] or r[9 + idx_off],  # end local/utc
                    f"{r[14 + idx_off]}/{r[15 + idx_off]}/{r[16 + idx_off]}",
                    r[17 + idx_off],
                    r[18 + idx_off],
                ])
            compact_rows.append(c_row)
        display_rows = compact_rows
        col_widths = ([22 * mm, 26 * mm] if include_names else [24 * mm]) + [
            16 * mm,
            18 * mm,
            28 * mm,
            (36 * mm if include_names else 40 * mm),
            (30 * mm if include_names else 32 * mm),
            (30 * mm if include_names else 32 * mm),
            16 * mm,
            14 * mm,
            (36 * mm if include_names else 48 * mm),
        ]
    elif report_type == "camera":
        col_headers = ["Camera Code", "Name", "Source", "Location Path", ("Detected" if pdf_review_off else "Events"), "Persons", "First (Local)", "Last (Local)", "Coverage", "Flags"]
        display_rows = bounded_rows
        col_widths = [20 * mm, 24 * mm, 28 * mm, 38 * mm, 26 * mm, 13 * mm, 30 * mm, 30 * mm, 32 * mm, 30 * mm]
    elif report_type == "date":
        if pdf_review_off:
            col_headers = ["Local Date", "Detected", "Persons", "Cameras", "Note"]
            display_rows = bounded_rows
            col_widths = [36 * mm, 28 * mm, 28 * mm, 28 * mm, 151 * mm]
        else:
            col_headers = ["Local Date", "Total", "Verified", "Pending", "Rejected", "Persons", "Cameras", "Note"]
            display_rows = bounded_rows
            col_widths = [28 * mm, 20 * mm, 20 * mm, 20 * mm, 20 * mm, 20 * mm, 20 * mm, 123 * mm]
    else:
        if pdf_review_off:
            col_headers = ["Case Ref"] + (["Name"] if include_names else []) + [
                "First Sighting",
                "Last Detected",
                "Total",
                "Unknown",
            ]
            display_rows = bounded_rows
            col_widths = ([24 * mm, 34 * mm] if include_names else [28 * mm]) + [
                (82 * mm if include_names else 96 * mm),
                (82 * mm if include_names else 96 * mm),
                24 * mm,
                25 * mm,
            ]
        else:
            col_headers = ["Case Ref"] + (["Name"] if include_names else []) + [
                "First Sighting",
                "Last Confirmed",
                "Newer Unreviewed",
                "Total",
                "Verified",
                "Pending",
                "Rejected",
                "Unknown",
            ]
            display_rows = bounded_rows
            col_widths = ([22 * mm, 28 * mm] if include_names else [24 * mm]) + [
                48 * mm,
                48 * mm,
                44 * mm,
                16 * mm,
                16 * mm,
                16 * mm,
                16 * mm,
                17 * mm,
            ]

    # Convert all rows first so we know `unrenderable_counter[0]` before emitting the metadata summary!
    table_data: list[list[Paragraph]] = [[_p(h, is_head=True) for h in col_headers]]
    for r in display_rows:
        table_data.append([_p(cell) for cell in r])

    pdf_buf = io.BytesIO()
    doc = SimpleDocTemplate(
        pdf_buf,
        pagesize=landscape(A4),
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"PubliVex {report_type} Report",
        author=actor.username,
    )

    story: list[Any] = []
    story.append(Paragraph(xml_escape(f"PubliVex {report_type.replace('_', '/').title()} Report"), title_style))
    story.append(Spacer(1, 3 * mm))

    offsets_str = ", ".join(
        f"{c['camera_code']} ({int(c['clock_offset_seconds']):+d}s)"
        for c in (header.get("clock_offsets_applied") or [])
    ) or "None"
    active_f_keys = ", ".join(norm_filters["filter_keys"]) or "none"
    mode_str = str(header.get("deployment_mode") or "demo").upper()
    auth_refs_str = ", ".join(
        f"{a['facility_name']}: {a['legal_basis_ref']}"
        for a in (header.get("authorization_references") or [])
    ) or "None"

    meta_lines = [
        f"Report Type: {report_type} | Mode: {mode_str} | Authorization: {auth_refs_str}",
        f"Policy: {header['policy']} | Review Policy: {header.get('review_policy', 'required')} ({header.get('review_policy_note', 'Human verification required.')}) | Timezone: {tz_clean}",
        f"Generated By: {header['generated_by']} | UTC: {header['generated_at_utc']} | Local: {header['generated_at_local']}",
        f"Filter Keys: {active_f_keys} | Clock Offsets Applied: {offsets_str}",
        f"Calibration: {header['calibration']['label']}",
        f"Disclaimer: {header['disclaimer']}",
    ]
    if header.get("mode_banner"):
        story.append(Paragraph(xml_escape(str(header["mode_banner"])), warn_style))
    if include_photos:
        story.append(Paragraph("SECURITY NOTICE: This export contains biometric images. Handle and dispose per policy.", warn_style))
    for ml in meta_lines:
        story.append(Paragraph(_pdf_rich_markup(ml, cmaps, unrenderable_counter), meta_style))
    if truncated:
        story.append(
            Paragraph(
                f"TRUNCATION NOTICE: Report limited to {max_rows} of {total_rows} rows (REPORT_MAX_PDF_ROWS={max_rows}).",
                warn_style,
            )
        )
    if unrenderable_counter[0] > 0:
        story.append(
            Paragraph(
                f"FONT NOTICE: {unrenderable_counter[0]} values could not be rendered cleanly in PDF fonts and had unsupported characters replaced with '?'.",
                warn_style,
            )
        )
    story.append(
        Paragraph(
            "Script Note: Every row carries ASCII case_ref. Devanagari/Telugu glyphs use static Noto TTF fonts; complex conjunct shaping is limited in ReportLab.",
            meta_style,
        )
    )
    story.append(Spacer(1, 4 * mm))

    tbl = Table(table_data, colWidths=col_widths, repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(tbl)

    if include_photos and photo_items:
        story.append(Spacer(1, 6 * mm))
        story.append(Paragraph(f"Evidence Crops (Contains biometric images - {len(photo_items)} embedded)", warn_style))
        if total_photo_candidates > max_photos:
            story.append(
                Paragraph(
                    f"PHOTO TRUNCATION NOTICE: Embedded {max_photos} of {total_photo_candidates} evidence images (REPORT_MAX_PDF_PHOTOS={max_photos}).",
                    warn_style,
                )
            )
        story.append(Spacer(1, 2 * mm))
        photo_grid_rows: list[list[Any]] = []
        current_pair: list[Any] = []
        for idx, item in enumerate(photo_items):
            img_buf = io.BytesIO(item["image_bytes"])
            # Validate & preserve aspect ratio safely within 32mm x 32mm box
            with PILImage.open(img_buf) as pil_im:
                iw, ih = pil_im.size
            img_buf.seek(0)
            scale = min((30 * mm) / max(1, iw), (30 * mm) / max(1, ih))
            rl_img = RLImage(img_buf, width=iw * scale, height=ih * scale)
            caption = Paragraph(
                xml_escape(
                    f"{item['case_ref']} | {item['detection_ref']}\n"
                    f"Cam: {item['camera_code']} | Score: {item['score']}\n"
                    f"{item['review_status']} | {item['time_local']}"
                ),
                cell_style,
            )
            cell_tbl = Table([[rl_img, caption]], colWidths=[34 * mm, 96 * mm])
            cell_tbl.setStyle(
                TableStyle(
                    [
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("BOX", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
                        ("TOPPADDING", (0, 0), (-1, -1), 3),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                    ]
                )
            )
            current_pair.append(cell_tbl)
            if len(current_pair) == 2:
                photo_grid_rows.append(current_pair)
                current_pair = []
        if current_pair:
            current_pair.append(Spacer(130 * mm, 1 * mm))
            photo_grid_rows.append(current_pair)
        grid_tbl = Table(photo_grid_rows, colWidths=[135 * mm, 135 * mm])
        grid_tbl.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story.append(grid_tbl)

    watermark = f"CONFIDENTIAL - generated by {actor.username} {header['generated_at_utc']}"
    hdr_line = f"PubliVex {report_type.title()} Report | Policy: {header['policy']} | TZ: {tz_clean}"
    doc.build(
        story,
        canvasmaker=lambda *a, **kw: _NumberedFooterCanvas(
            *a,
            header_line=hdr_line,
            watermark_line=watermark,
            **kw,
        ),
    )

    pdf_bytes = pdf_buf.getvalue()
    sha256_hex = hashlib.sha256(pdf_bytes).hexdigest()
    _record_export_event_sync(
        db,
        actor=actor,
        report_type=report_type,
        fmt="pdf",
        filter_keys=norm_filters["filter_keys"],
        row_count=len(bounded_rows),
        include_photos=include_photos,
        include_names=include_names,
        reason_category=reason_category,
        note=note,
        file_sha256=sha256_hex,
        truncated=truncated,
    )

    stamp = utc_now().strftime("%Y%m%d_%H%M%SZ")
    headers = {
        "Content-Disposition": f'attachment; filename="publivex_{report_type}_report_{stamp}.pdf"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    return pdf_bytes, headers


def generate_pdf_font_test_bytes(settings: Settings, *, generated_by: str = "cli") -> bytes:
    """Create a 1-page PDF testing Latin, Devanagari, Telugu conjunct samples & unrenderable-char fallback."""
    cmaps = _ensure_pdf_fonts(settings.pdf_font_dir_path)
    counter = [0]
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=20 * mm,
        bottomMargin=18 * mm,
        title="PubliVex PDF Font Verification",
    )
    heading = ParagraphStyle("h", fontName="NotoSans-Bold", fontSize=14, leading=18, textColor=colors.HexColor("#0F172A"))
    body = ParagraphStyle("b", fontName="NotoSans", fontSize=10.5, leading=15, textColor=colors.HexColor("#1E293B"))
    warn = ParagraphStyle("w", fontName="NotoSans-Bold", fontSize=9.5, leading=13, textColor=colors.HexColor("#991B1B"))

    samples = [
        ("ASCII / Latin:", "Case REF: P-2026-0042 | Camera CAM-01 | Score 0.8421 (similarity score, not probability)"),
        ("Hindi (Devanagari simple):", "राजेश शर्मा — प्रवेश द्वार कैमरा 01 पर संभावित मिलान"),
        ("Hindi (Devanagari conjuncts):", "कृष्णमूर्ति, प्रज्वल, विद्यालय, राष्ट्र, क्षत्रिय, श्रीवास्तव"),
        ("Telugu (simple):", "రాజేష్ కుమార్ — ప్రవేశ ద్వారం కెమెరా 01"),
        ("Telugu (conjuncts / gunintamulu):", "కృష్ణమూర్తి, ప్రజ్ఞ, రాష్ట్రం, విశ్వనాథ్, శ్రీనివాసరావు, క్షేత్రం"),
        ("Unrenderable fallback test (Emoji + CJK):", "Fallback test: 🚀 🔍 中文 日本語 end"),
    ]

    story: list[Any] = [
        Paragraph("PubliVex PDF Font Verification Test (ReportLab + Static Noto TTFs)", heading),
        Spacer(1, 4 * mm),
        Paragraph(
            "Limitations: ReportLab static TTF embedding verifies glyph presence via NotoSans, NotoSansDevanagari, "
            "and NotoSansTelugu, while complex OpenType GSUB/GPOS conjunct shaping may look disconnected visually. "
            "All operational PDF rows therefore retain ASCII case_ref.",
            body,
        ),
        Spacer(1, 4 * mm),
    ]
    rows: list[list[Paragraph]] = [
        [Paragraph("Script Sample", heading), Paragraph("Rendered Output", heading)]
    ]
    for label, txt in samples:
        rows.append(
            [
                Paragraph(_pdf_rich_markup(label, cmaps, counter, bold=True), body),
                Paragraph(_pdf_rich_markup(txt, cmaps, counter), body),
            ]
        )
    tbl = Table(rows, colWidths=[56 * mm, 120 * mm])
    tbl.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F1F5F9")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(tbl)
    story.append(Spacer(1, 5 * mm))
    story.append(
        Paragraph(
            f"Unrenderable value count in this test sheet: {counter[0]} values could not be rendered cleanly.",
            warn,
        )
    )

    utc_str = to_utc_iso(utc_now()) or ""
    doc.build(
        story,
        canvasmaker=lambda *a, **kw: _NumberedFooterCanvas(
            *a,
            header_line="PubliVex PDF Font Verification Sheet",
            watermark_line=f"CONFIDENTIAL - generated by {generated_by} {utc_str}",
            **kw,
        ),
    )
    return buf.getvalue()


def list_report_exports_sync(
    db: Session,
    *,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    total = int(db.scalar(select(func.count(ReportExport.id))) or 0)
    rows = list(
        db.scalars(
            select(ReportExport)
            .order_by(ReportExport.created_at.desc(), ReportExport.id.desc())
            .offset(offset)
            .limit(limit)
        ).all()
    )
    user_ids = {r.user_id for r in rows}
    users_by_id = (
        {u.id: u.username for u in db.scalars(select(User).where(User.id.in_(user_ids))).all()}
        if user_ids
        else {}
    )
    return {
        "items": [
            {
                "id": r.id,
                "user_id": r.user_id,
                "username": users_by_id.get(r.user_id, f"user-{r.user_id}"),
                "report_type": r.report_type,
                "format": r.format,
                "filter_keys": list(r.filter_keys or []),
                "row_count": int(r.row_count),
                "include_photos": bool(r.include_photos),
                "include_names": bool(r.include_names),
                "reason_category": r.reason_category,
                "note": r.note,
                "file_sha256": r.file_sha256,
                "created_at": to_utc_iso(r.created_at),
            }
            for r in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }
