from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import threading
import time
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import case, event, func, select
from sqlalchemy.orm import Session, joinedload

from app.auth.access import CAMERA_SCOPE_NOTICE, CameraScope, load_camera_scope
from app.config import Settings
from app.database.base import ensure_utc, to_utc_iso, utc_now
from app.errors import AppError
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera
from app.models.detection import Detection, SystemSetting
from app.models.facility import Facility, Location
from app.models.floor_plan import CameraPlacement, FloorPlan
from app.models.processing import ProcessingSession
from app.models.retention import Alert
from app.models.user import User
from app.services import alert_service, floorplan_service, timeline_service
from app.services.analysis.settings_store import MATCHING_CALIBRATION_KEY, get_effective_review_policy
from app.services.facility_service import build_location_path
from app.services.processing_service import ACTIVE_PROCESSING_STATUSES
from app.services.timezone_utils import (
    format_local_display,
    format_local_iso,
    local_day_bounds_utc,
    parse_date_or_iso_bound,
    validate_timezone_name,
)

REPORT_POLICIES = {
    "confirmed_only": ("verified",),
    "confirmed_and_pending": ("verified", "pending"),
    "all_non_rejected": ("verified", "pending"),
    "include_rejected": ("verified", "pending", "rejected"),
}

COMMON_DISCLAIMER = (
    "Similarity scores are not probabilities. Candidates are not identity decisions. "
    "Absence of a sighting does not mean absence of the person; footage coverage is incomplete."
)

SIGHTING_MAP_LEGEND = "Numbers show the order of sightings, not a route. Gaps are unknown."

_cache_lock = threading.Lock()
_cache_epoch = 0
_dashboard_cache: dict[tuple[str, str], tuple[float, int, dict[str, Any]]] = {}


def invalidate_dashboard_cache() -> None:
    global _cache_epoch
    with _cache_lock:
        _cache_epoch += 1
        _dashboard_cache.clear()


@event.listens_for(Session, "after_commit")
def _on_any_session_commit(_session: Session) -> None:
    invalidate_dashboard_cache()


def _map_policy_to_timeline_filter(policy: str) -> Literal["confirmed_only", "confirmed_and_pending", "all"]:
    if policy == "confirmed_only":
        return "confirmed_only"
    if policy in {"confirmed_and_pending", "all_non_rejected"}:
        return "confirmed_and_pending"
    if policy == "include_rejected":
        return "all"
    raise AppError(422, "VALIDATION_ERROR", f"Unsupported report policy: {policy!r}.", {"policy": "Invalid policy."})


def _validate_policy(policy: str | None) -> str:
    val = (policy or "confirmed_and_pending").strip()
    if val not in REPORT_POLICIES:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            f"Policy must be one of: {', '.join(REPORT_POLICIES.keys())}.",
            {"policy": "Unsupported review policy."},
        )
    return val


def get_calibration_status_info(db: Session) -> dict[str, Any]:
    row = db.get(SystemSetting, MATCHING_CALIBRATION_KEY)
    raw = dict(row.value_json) if row is not None and isinstance(row.value_json, dict) else None
    if not raw:
        return {
            "calibrated": False,
            "label": "NOT CALIBRATED",
            "recorded_at": None,
            "genuine_comparisons": 0,
            "impostor_comparisons": 0,
            "notice": "Prototype - matching has not been validated on a real evaluation set. Every candidate needs human review.",
        }
    g = int(raw.get("genuine_comparisons") or len(raw.get("genuine_scores") or []))
    m = int(raw.get("impostor_comparisons") or len(raw.get("impostor_scores") or []))
    rec_at = raw.get("recorded_at")
    date_part = str(rec_at)[:10] if rec_at else "unknown date"
    return {
        "calibrated": True,
        "label": f"Calibrated on {g} genuine / {m} impostor comparisons on {date_part} - provisional",
        "recorded_at": rec_at,
        "genuine_comparisons": g,
        "impostor_comparisons": m,
        "notice": f"Matching calibrated on {g} genuine / {m} impostor comparisons - provisional. Every candidate needs human review.",
    }


def get_alerts_summary_sync(
    db: Session,
    *,
    unacked_warn_seconds: int = 300,
    now: datetime | None = None,
    allowed_camera_ids: frozenset[int] | set[int] | None = None,
) -> dict[str, Any]:
    ref_now = ensure_utc(now) or utc_now()
    q = select(
        Alert.alert_type,
        Alert.priority,
        Alert.status,
        func.count(Alert.id),
        func.min(Alert.created_at),
    )
    if allowed_camera_ids is not None:
        if not allowed_camera_ids:
            rows = []
        else:
            q = q.where(Alert.camera_id.in_(sorted(allowed_camera_ids)))
            rows = list(db.execute(q.group_by(Alert.alert_type, Alert.priority, Alert.status)).all())
    else:
        rows = list(db.execute(q.group_by(Alert.alert_type, Alert.priority, Alert.status)).all())
    open_by_type = {"potential_match": 0, "camera_offline": 0}
    active_by_type = {"potential_match": 0, "camera_offline": 0}
    open_total = 0
    acknowledged_total = 0
    resolved_total = 0
    elevated_open = 0
    elevated_active = 0
    oldest_open_dt: datetime | None = None

    for a_type, prio, st, cnt_raw, min_created in rows:
        cnt = int(cnt_raw or 0)
        if st == "open":
            open_total += cnt
            if a_type in open_by_type:
                open_by_type[a_type] += cnt
                active_by_type[a_type] += cnt
            if prio == "elevated":
                elevated_open += cnt
                elevated_active += cnt
            mc = ensure_utc(min_created)
            if mc is not None and (oldest_open_dt is None or mc < oldest_open_dt):
                oldest_open_dt = mc
        elif st == "acknowledged":
            acknowledged_total += cnt
            if a_type in active_by_type:
                active_by_type[a_type] += cnt
            if prio == "elevated":
                elevated_active += cnt
        elif st == "resolved":
            resolved_total += cnt

    warn_cutoff = ref_now - timedelta(seconds=max(1, int(unacked_warn_seconds)))
    warn_q = select(func.count(Alert.id)).where(
        Alert.alert_type == "potential_match",
        Alert.status == "open",
        Alert.created_at <= warn_cutoff,
    )
    if allowed_camera_ids is not None:
        if not allowed_camera_ids:
            unacked_warn_count = 0
        else:
            unacked_warn_count = int(db.scalar(warn_q.where(Alert.camera_id.in_(sorted(allowed_camera_ids)))) or 0)
    else:
        unacked_warn_count = int(db.scalar(warn_q) or 0)
    oldest_age = (
        round(max(0.0, (ref_now - oldest_open_dt).total_seconds()), 1)
        if oldest_open_dt is not None
        else 0.0
    )

    return {
        "open_total": open_total,
        "acknowledged_total": acknowledged_total,
        "resolved_total": resolved_total,
        "active_total": open_total + acknowledged_total,
        "open_by_type": open_by_type,
        "active_by_type": active_by_type,
        "elevated_open": elevated_open,
        "elevated_active": elevated_active,
        "unacked_warn_count": unacked_warn_count,
        "oldest_open_created_at": to_utc_iso(oldest_open_dt),
        "oldest_open_age_seconds": oldest_age,
    }


def get_dashboard_detection_counts_sync(
    db: Session,
    *,
    now: datetime | None = None,
    scope: CameraScope | None = None,
) -> dict[str, int]:
    ref_now = ensure_utc(now) or utc_now()
    cutoff_15m = ref_now - timedelta(minutes=15)

    grp_stmt = select(Detection.review_status, func.count(Detection.id))
    rec_stmt = select(func.count(Detection.id)).where(
        func.coalesce(Detection.event_time, Detection.ingested_at) >= cutoff_15m
    )
    if scope is not None and not scope.is_all:
        grp_stmt = scope.filter(grp_stmt, Detection.camera_id)
        rec_stmt = scope.filter(rec_stmt, Detection.camera_id)

    grouped = dict(db.execute(grp_stmt.group_by(Detection.review_status)).all())
    pending = int(grouped.get("pending", 0))
    verified = int(grouped.get("verified", 0))
    rejected = int(grouped.get("rejected", 0))
    total_events = pending + verified + rejected
    recent_15m = int(db.scalar(rec_stmt) or 0)
    return {
        "total_detections": total_events,
        "pending_reviews": pending,
        "verified_count": verified,
        "rejected_count": rejected,
        "detections_last_15m": recent_15m,
    }


def _serialize_candidate_brief(det: Detection, zi: ZoneInfo, tz_name: str) -> dict[str, Any]:
    ev_dt = det.event_time
    disp_dt = det.event_time or det.ingested_at
    return {
        "id": det.id,
        "detection_ref": f"DET-{det.id:06d}",
        "person_id": det.person_id,
        "case_ref": det.case_ref_snapshot,
        "camera_id": det.camera_id,
        "camera_code": det.camera_code_snapshot,
        "camera_name": det.camera_name_snapshot,
        "facility_name": det.facility_snapshot,
        "location_path": det.location_path_snapshot,
        "event_time": to_utc_iso(ev_dt),
        "event_time_local": format_local_iso(ev_dt, zi) if ev_dt is not None else None,
        "event_time_display": format_local_display(ev_dt, zi, tz_name) if ev_dt is not None else "Time unknown",
        "ingested_at": to_utc_iso(det.ingested_at),
        "ingested_at_display": format_local_display(disp_dt, zi, tz_name),
        "timestamp_source": det.timestamp_source,
        "similarity_score": round(float(det.similarity_score), 4),
        "threshold_used": round(float(det.threshold_used), 4),
        "score_display": f"{float(det.similarity_score):.2f} (not a probability)",
        "review_status": det.review_status,
        "evidence_state": det.evidence_state,
        "has_evidence": bool(det.media_id is not None and det.evidence_state == "active"),
        "uncertain": bool(det.uncertain),
        "ambiguous": bool(det.ambiguous),
        "track_conflict": bool(det.track_conflict),
        "sighting_count": int(det.sighting_count),
    }


def _overlay_runtime_camera_and_processing(
    base_payload: dict[str, Any],
    *,
    db: Session,
    settings: Settings,
    runtime: Any,
    now_utc: datetime,
) -> dict[str, Any]:
    """Attach live in-memory StreamManager/Gateway/FaceEngine runtime metrics onto cached DB summary."""
    cameras_strip: list[dict[str, Any]] = []
    processing_rows: list[dict[str, Any]] = []
    cameras_online = 0
    active_processing_sources = 0

    eng_status = runtime.face_engine.status() if runtime is not None else {"state": "not_loaded"}
    gallery_size = 0
    gallery_excluded = 0
    if runtime is not None and getattr(runtime, "gallery_cache", None) is not None:
        gm = runtime.gallery_cache.current_metrics()
        gallery_size = int(gm.get("gallery_size") or 0)
        gallery_excluded = int(gm.get("gallery_excluded_incompatible") or 0)

    cam_status_by_id: dict[int, str] = {}
    for item in base_payload["_raw_cameras"]:
        cam_id = int(item["id"])
        is_enabled = bool(item["is_enabled"])
        eff_status = "disabled" if not is_enabled else str(item["db_status"])
        stream_summary = None
        proc_summary = None

        if runtime is not None and item["source_type"] == "MOBILE" and item["source_mode"] == "LIVE":
            stream_summary = runtime.gateway.get_camera_summary(cam_id)
            st = (stream_summary or {}).get("state")
            if is_enabled:
                if st == "connected":
                    eff_status = "online"
                elif st == "connecting":
                    eff_status = "connecting"
                elif st == "reconnecting":
                    eff_status = "offline"

        if runtime is not None and getattr(runtime, "stream_manager", None) is not None:
            proc_summary = dict(runtime.stream_manager.get_camera_processing_summary(cam_id))
            if getattr(runtime, "analysis_scheduler", None) is not None:
                proc_summary["analysis"] = runtime.analysis_scheduler.get_camera_analysis_summary(cam_id)
            proc_state = str(proc_summary.get("state") or "idle")
            if proc_state in ACTIVE_PROCESSING_STATUSES:
                active_processing_sources += 1
            if is_enabled and item["source_type"] == "CCTV" and proc_state == "running":
                eff_status = "online"
            elif is_enabled and item["source_type"] == "CCTV" and proc_state in {"reconnecting", "failed"}:
                eff_status = "offline" if proc_state == "reconnecting" else "error"

            last_frame_at = proc_summary.get("last_frame_at")
            last_frame_age_s: float | None = None
            if last_frame_at:
                try:
                    lf_dt = ensure_utc(datetime.fromisoformat(str(last_frame_at).replace("Z", "+00:00")))
                    if lf_dt is not None:
                        last_frame_age_s = round(max(0.0, (now_utc - lf_dt).total_seconds()), 1)
                except ValueError:
                    pass

            anl = proc_summary.get("analysis") or {}
            cov = anl.get("coverage") or {}
            processing_rows.append(
                {
                    "camera_id": cam_id,
                    "camera_code": item["camera_code"],
                    "camera_name": item["name"],
                    "source_type": item["source_type"],
                    "source_mode": item["source_mode"],
                    "location_path": item["location_path"],
                    "session_state": proc_state,
                    "analysis_state": str(anl.get("state") or "off"),
                    "coverage_ratio": float(cov.get("ratio") or 0.0),
                    "rolling_60s_ratio": float(cov.get("rolling_60s_ratio") or 0.0),
                    "low_coverage_warning": bool(cov.get("low_coverage_warning", False)),
                    "warn_threshold": float(cov.get("warn_threshold") or settings.COVERAGE_WARN),
                    "engine_state": str(eng_status.get("state") or "not_loaded"),
                    "gallery_size": int(anl.get("gallery_size") or gallery_size),
                    "gallery_excluded_incompatible": int(
                        anl.get("gallery_excluded_incompatible") or gallery_excluded
                    ),
                    "last_frame_age_seconds": last_frame_age_s,
                    "analysis_fps": float(anl.get("analysis_fps") or 0.0),
                }
            )
        else:
            processing_rows.append(
                {
                    "camera_id": cam_id,
                    "camera_code": item["camera_code"],
                    "camera_name": item["name"],
                    "source_type": item["source_type"],
                    "source_mode": item["source_mode"],
                    "location_path": item["location_path"],
                    "session_state": "idle",
                    "analysis_state": "off",
                    "coverage_ratio": 0.0,
                    "rolling_60s_ratio": 0.0,
                    "low_coverage_warning": False,
                    "warn_threshold": float(settings.COVERAGE_WARN),
                    "engine_state": str(eng_status.get("state") or "not_loaded"),
                    "gallery_size": gallery_size,
                    "gallery_excluded_incompatible": gallery_excluded,
                    "last_frame_age_seconds": None,
                    "analysis_fps": 0.0,
                }
            )

        if is_enabled and eff_status == "online":
            cameras_online += 1
        cam_status_by_id[cam_id] = eff_status

        cameras_strip.append(
            {
                "id": cam_id,
                "camera_code": item["camera_code"],
                "name": item["name"],
                "source_type": item["source_type"],
                "source_mode": item["source_mode"],
                "is_enabled": is_enabled,
                "status": eff_status,
                "last_tested_at": item["last_tested_at"],
                "last_test_message": item["last_test_message"],
                "updated_at": item["updated_at"],
                "location_id": item["location_id"],
                "location_path": item["location_path"],
                "facility_id": item["facility_id"],
                "facility_name": item["facility_name"],
                "stream": stream_summary,
                "processing": proc_summary,
                "placement": item["placement"],
            }
        )

    compact_plans = []
    for pl in base_payload["_compact_plans_base"]:
        markers = [
            {**mk, "status": cam_status_by_id.get(mk["camera_id"], mk["status"])}
            for mk in pl["markers"]
        ]
        compact_plans.append({**pl, "markers": markers})

    out = {k: v for k, v in base_payload.items() if not k.startswith("_")}
    out["kpis"] = {
        **out["kpis"],
        "cameras_online": cameras_online,
        "active_processing_sources": active_processing_sources,
    }
    out["camera_strip"] = cameras_strip
    out["processing_rows"] = processing_rows
    out["compact_floor_plans"] = compact_plans
    return out


def get_dashboard_summary_sync(
    db: Session,
    *,
    tz_name: str | None,
    settings: Settings,
    runtime: Any = None,
    use_cache: bool = True,
    now: datetime | None = None,
    actor: User | None = None,
    scope: CameraScope | None = None,
) -> dict[str, Any]:
    tz_clean, zi = validate_timezone_name(tz_name, default_tz=settings.REPORT_DEFAULT_TZ)
    ref_now = ensure_utc(now) or utc_now()
    bind = db.get_bind()
    db_url = str(bind.url) if bind is not None else settings.DATABASE_URL
    cache_ttl = float(settings.DASHBOARD_CACHE_SECONDS)
    eff_scope = scope or (load_camera_scope(db, actor) if actor is not None else None)
    scope_cache_key: Any = (
        "all"
        if (eff_scope is None or eff_scope.is_all)
        else tuple(sorted(eff_scope.allowed_camera_ids))
    )

    if use_cache and cache_ttl > 0.0 and now is None:
        now_m = time.monotonic()
        with _cache_lock:
            hit = _dashboard_cache.get((db_url, tz_clean, scope_cache_key))
            if hit is not None:
                expires_m, epoch_val, cached_base = hit
                if epoch_val == _cache_epoch and now_m <= expires_m:
                    return _overlay_runtime_camera_and_processing(
                        cached_base,
                        db=db,
                        settings=settings,
                        runtime=runtime,
                        now_utc=ref_now,
                    )

    day_label, day_start_utc, day_end_utc = local_day_bounds_utc(ref_now, zi)
    calibration = get_calibration_status_info(db)
    alerts_summary = get_alerts_summary_sync(
        db,
        unacked_warn_seconds=int(settings.ALERT_UNACKED_WARN_SECONDS),
        now=ref_now,
        allowed_camera_ids=(None if (eff_scope is None or eff_scope.is_all) else eff_scope.allowed_camera_ids),
    )
    det_counts = get_dashboard_detection_counts_sync(db, now=ref_now, scope=eff_scope)

    registered_faces = int(
        db.scalar(
            select(func.count(func.distinct(Person.id)))
            .join(FaceEmbedding, FaceEmbedding.person_id == Person.id)
            .where(Person.status == "active", FaceEmbedding.is_active.is_(True))
        )
        or 0
    )
    total_active_persons = int(
        db.scalar(select(func.count(Person.id)).where(Person.status == "active")) or 0
    )

    today_stmt = select(Detection.review_status, func.count(Detection.id)).where(
        Detection.event_time.is_not(None),
        Detection.event_time >= day_start_utc,
        Detection.event_time < day_end_utc,
    )
    reviewed_stmt = select(func.count(Detection.id)).where(
        Detection.review_status.in_(("verified", "rejected")),
        Detection.reviewed_at.is_not(None),
        Detection.reviewed_at >= day_start_utc,
        Detection.reviewed_at < day_end_utc,
    )
    unk_stmt = select(func.count(Detection.id)).where(Detection.event_time.is_(None))
    latest_stmt = select(Detection).order_by(
        func.coalesce(Detection.event_time, Detection.ingested_at).desc(), Detection.id.desc()
    )
    pending_first_expr = case((Detection.review_status == "pending", 0), else_=1)
    feed_stmt = select(Detection).order_by(
        pending_first_expr.asc(),
        func.coalesce(Detection.event_time, Detection.ingested_at).desc(),
        Detection.id.desc(),
    )
    if eff_scope is not None and not eff_scope.is_all:
        today_stmt = eff_scope.filter(today_stmt, Detection.camera_id)
        reviewed_stmt = eff_scope.filter(reviewed_stmt, Detection.camera_id)
        unk_stmt = eff_scope.filter(unk_stmt, Detection.camera_id)
        latest_stmt = eff_scope.filter(latest_stmt, Detection.camera_id)
        feed_stmt = eff_scope.filter(feed_stmt, Detection.camera_id)

    today_by_status = dict(db.execute(today_stmt.group_by(Detection.review_status)).all())
    verified_today = int(today_by_status.get("verified", 0))
    pending_today = int(today_by_status.get("pending", 0))
    rejected_today = int(today_by_status.get("rejected", 0))
    candidate_events_today = verified_today + pending_today + rejected_today

    reviewed_today = int(db.scalar(reviewed_stmt) or 0)
    time_unknown_count = int(db.scalar(unk_stmt) or 0)

    latest_det_row = db.scalar(latest_stmt.limit(1))
    latest_candidate = _serialize_candidate_brief(latest_det_row, zi, tz_clean) if latest_det_row is not None else None

    feed_rows = list(db.scalars(feed_stmt.limit(10)).all())
    live_candidate_feed = [_serialize_candidate_brief(d, zi, tz_clean) for d in feed_rows]

    recent_alerts_page = alert_service.list_alerts_sync(
        db,
        alert_type="all",
        status="all",
        priority="all",
        zi=zi,
        tz_name=tz_clean,
        unacked_warn_seconds=int(settings.ALERT_UNACKED_WARN_SECONDS),
        page=1,
        page_size=10,
        now=ref_now,
        scope=eff_scope,
    )

    fac_map = {f.id: f for f in db.scalars(select(Facility)).all()}
    loc_map = {l.id: l for l in db.scalars(select(Location)).all()}
    all_plans = list(
        db.scalars(select(FloorPlan).where(FloorPlan.is_active.is_(True)).order_by(FloorPlan.sort_order.asc(), FloorPlan.id.asc())).all()
    )
    all_plans_map = {fp.id: fp for fp in db.scalars(select(FloorPlan)).all()}
    placements_by_cam = {pl.camera_id: pl for pl in db.scalars(select(CameraPlacement)).all()}
    cam_stmt = select(Camera).order_by(Camera.id.asc())
    if eff_scope is not None and not eff_scope.is_all:
        cam_stmt = eff_scope.filter(cam_stmt, Camera.id)
        cams = list(db.scalars(cam_stmt).all())
        allowed_fac_ids = {
            loc_map[c.location_id].facility_id
            for c in cams
            if c.location_id in loc_map
        }
        all_plans = [fp for fp in all_plans if fp.facility_id in allowed_fac_ids]
    else:
        cams = list(db.scalars(cam_stmt).all())

    raw_cameras: list[dict[str, Any]] = []
    compact_markers_by_plan: dict[int, list[dict[str, Any]]] = {fp.id: [] for fp in all_plans}
    cameras_enabled = 0
    for cam in cams:
        if cam.is_enabled:
            cameras_enabled += 1
        loc = loc_map.get(cam.location_id)
        fac = fac_map.get(loc.facility_id) if loc is not None else None
        loc_path = build_location_path(loc, loc_map, fac.name) if (loc and fac) else ""
        pl = placements_by_cam.get(cam.id)
        fp = all_plans_map.get(pl.floor_plan_id) if pl is not None else None
        eval_pl = floorplan_service.evaluate_placement_status(cam, pl, fp, loc_map)
        raw_cameras.append(
            {
                "id": cam.id,
                "camera_code": cam.camera_code,
                "name": cam.name,
                "source_type": cam.source_type,
                "source_mode": cam.source_mode,
                "is_enabled": bool(cam.is_enabled),
                "db_status": cam.status,
                "last_tested_at": to_utc_iso(cam.last_tested_at),
                "last_test_message": cam.last_test_message,
                "updated_at": to_utc_iso(cam.updated_at),
                "location_id": cam.location_id,
                "location_path": loc_path,
                "facility_id": fac.id if fac else None,
                "facility_name": fac.name if fac else "",
                "placement": eval_pl,
            }
        )
        if eval_pl["status"] == "placed" and fp is not None and fp.id in compact_markers_by_plan:
            compact_markers_by_plan[fp.id].append(
                {
                    "camera_id": cam.id,
                    "camera_code": cam.camera_code,
                    "name": cam.name,
                    "location_path": loc_path,
                    "x_norm": eval_pl["x_norm"],
                    "y_norm": eval_pl["y_norm"],
                    "status": "disabled" if not cam.is_enabled else cam.status,
                }
            )

    compact_plans_base = [
        {
            "id": fp.id,
            "name": fp.name,
            "facility_id": fp.facility_id,
            "facility_name": fac_map[fp.facility_id].name if fp.facility_id in fac_map else "",
            "width_px": fp.width_px,
            "height_px": fp.height_px,
            "aspect_ratio": round(float(fp.width_px) / max(1.0, float(fp.height_px)), 6),
            "image_url": f"/api/floor-plans/{fp.id}/image",
            "markers": compact_markers_by_plan.get(fp.id, []),
        }
        for fp in all_plans
    ]

    base_payload: dict[str, Any] = {
        "timezone": tz_clean,
        "today_local": day_label,
        "generated_at": to_utc_iso(ref_now),
        "generated_at_local": format_local_display(ref_now, zi, tz_clean),
        "review_policy": get_effective_review_policy(db, settings),
        "calibration": calibration,
        "kpis": {
            "registered_faces": registered_faces,
            "total_active_persons": total_active_persons,
            "cameras_online": 0,
            "cameras_enabled": cameras_enabled,
            "cameras_total": len(cams),
            "max_active_sources": int(settings.MAX_ACTIVE_SOURCES),
            "active_processing_sources": 0,
            "max_concurrent_processing": int(settings.MAX_CONCURRENT_PROCESSING),
            "candidate_events_today": candidate_events_today,
            "verified_today": verified_today,
            "pending_today": pending_today,
            "rejected_today": rejected_today,
            "reviewed_today": reviewed_today,
            "pending_reviews": det_counts["pending_reviews"],
            "verified_total": det_counts["verified_count"],
            "rejected_total": det_counts["rejected_count"],
            "total_detections": det_counts["total_detections"],
            "detections_last_15m": det_counts["detections_last_15m"],
            "time_unknown_detections": time_unknown_count,
            "open_alerts": alerts_summary["open_total"],
            "elevated_open_alerts": alerts_summary["elevated_open"],
        },
        "alerts_summary": alerts_summary,
        "latest_candidate": latest_candidate,
        "live_candidate_feed": live_candidate_feed,
        "recent_alerts": recent_alerts_page["items"],
        "camera_scope_notice": (
            CAMERA_SCOPE_NOTICE if (eff_scope is not None and not eff_scope.is_all) else None
        ),
        "_raw_cameras": raw_cameras,
        "_compact_plans_base": compact_plans_base,
    }

    if use_cache and cache_ttl > 0.0 and now is None:
        with _cache_lock:
            _dashboard_cache[(db_url, tz_clean, scope_cache_key)] = (
                time.monotonic() + cache_ttl,
                _cache_epoch,
                base_payload,
            )

    return _overlay_runtime_camera_and_processing(
        base_payload,
        db=db,
        settings=settings,
        runtime=runtime,
        now_utc=ref_now,
    )


def get_dashboard_series_sync(
    db: Session,
    *,
    bucket: Literal["hour", "day"] = "hour",
    from_ts: str | None = None,
    to_ts: str | None = None,
    tz_name: str | None = None,
    group: Literal["review_status", "camera"] = "review_status",
    default_tz: str = "UTC",
    now: datetime | None = None,
    actor: User | None = None,
    scope: CameraScope | None = None,
) -> dict[str, Any]:
    tz_clean, zi = validate_timezone_name(tz_name, default_tz=default_tz)
    ref_now = ensure_utc(now) or utc_now()
    local_now = ref_now.astimezone(zi)

    from_dt = parse_date_or_iso_bound(from_ts, zi=zi, is_end=False, field_name="from")
    to_dt = parse_date_or_iso_bound(to_ts, zi=zi, is_end=True, field_name="to")

    if to_dt is None:
        if bucket == "hour":
            to_local = local_now.replace(minute=59, second=59, microsecond=999999)
        else:
            to_local = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
        to_dt = to_local.astimezone(timezone.utc)
    if from_dt is None:
        if bucket == "hour":
            start_local = (to_dt.astimezone(zi).replace(minute=0, second=0, microsecond=0)) - timedelta(hours=23)
        else:
            start_local = (to_dt.astimezone(zi).replace(hour=0, minute=0, second=0, microsecond=0)) - timedelta(days=6)
        from_dt = start_local.astimezone(timezone.utc)

    # Enumerate continuous zero-filled local buckets
    bucket_keys: list[str] = []
    cur_local = from_dt.astimezone(zi)
    end_local = to_dt.astimezone(zi)
    if bucket == "hour":
        cur_local = cur_local.replace(minute=0, second=0, microsecond=0)
        end_mark = end_local.replace(minute=0, second=0, microsecond=0)
        step = timedelta(hours=1)
        fmt = lambda dt: dt.strftime("%Y-%m-%d %H:00")
    else:
        cur_local = cur_local.replace(hour=0, minute=0, second=0, microsecond=0)
        end_mark = end_local.replace(hour=0, minute=0, second=0, microsecond=0)
        step = timedelta(days=1)
        fmt = lambda dt: dt.strftime("%Y-%m-%d")

    guard = 0
    while cur_local <= end_mark and guard < 2000:
        bucket_keys.append(fmt(cur_local))
        cur_local = cur_local + step
        guard += 1

    # Query timed detections inside [from_dt, to_dt] + count NULL event_time globally cleanly
    eff_scope = scope or (load_camera_scope(db, actor) if actor is not None else None)
    series_stmt = select(
        Detection.event_time,
        Detection.review_status,
        Detection.camera_id,
        Detection.camera_code_snapshot,
        Detection.camera_name_snapshot,
    ).where(
        Detection.event_time.is_not(None),
        Detection.event_time >= from_dt,
        Detection.event_time <= to_dt,
    )
    unk_series_stmt = select(func.count(Detection.id)).where(Detection.event_time.is_(None))
    if eff_scope is not None and not eff_scope.is_all:
        series_stmt = eff_scope.filter(series_stmt, Detection.camera_id)
        unk_series_stmt = eff_scope.filter(unk_series_stmt, Detection.camera_id)
    rows = list(db.execute(series_stmt).all())
    time_unknown_count = int(db.scalar(unk_series_stmt) or 0)

    bucket_map: dict[str, dict[str, Any]] = {
        k: {"bucket": k, "total": 0, "pending": 0, "verified": 0, "rejected": 0, "by_camera": {}}
        for k in bucket_keys
    }
    by_camera: dict[int, dict[str, Any]] = {}
    by_status = {"pending": 0, "verified": 0, "rejected": 0}
    total_placed = 0

    for ev_dt_raw, r_status, cam_id, cam_code, cam_name in rows:
        ev_utc = ensure_utc(ev_dt_raw)
        if ev_utc is None:
            continue
        b_key = fmt(ev_utc.astimezone(zi))
        if b_key not in bucket_map:
            bucket_map[b_key] = {"bucket": b_key, "total": 0, "pending": 0, "verified": 0, "rejected": 0, "by_camera": {}}
        b = bucket_map[b_key]
        b["total"] += 1
        total_placed += 1
        if r_status in {"pending", "verified", "rejected"}:
            b[r_status] += 1
            by_status[r_status] += 1
        cam_key = str(cam_code or cam_id)
        b["by_camera"][cam_key] = int(b["by_camera"].get(cam_key, 0)) + 1

        cam_entry = by_camera.setdefault(
            int(cam_id),
            {
                "camera_id": int(cam_id),
                "camera_code": str(cam_code),
                "camera_name": str(cam_name),
                "total": 0,
                "pending": 0,
                "verified": 0,
                "rejected": 0,
            },
        )
        cam_entry["total"] += 1
        if r_status in {"pending", "verified", "rejected"}:
            cam_entry[r_status] += 1

    ordered_buckets = [bucket_map[k] for k in sorted(bucket_map.keys())]
    camera_breakdown = sorted(by_camera.values(), key=lambda x: (-x["total"], x["camera_code"]))
    review_breakdown = [
        {"review_status": "pending", "count": by_status["pending"]},
        {"review_status": "verified", "count": by_status["verified"]},
        {"review_status": "rejected", "count": by_status["rejected"]},
    ]

    return {
        "timezone": tz_clean,
        "bucket": bucket,
        "group": group,
        "from": to_utc_iso(from_dt),
        "to": to_utc_iso(to_dt),
        "from_local": format_local_iso(from_dt, zi),
        "to_local": format_local_iso(to_dt, zi),
        "buckets": ordered_buckets,
        "by_camera": camera_breakdown,
        "by_review_status": review_breakdown,
        "totals": {
            "placed_total": total_placed,
            "time_unknown_count": time_unknown_count,
            "pending": by_status["pending"],
            "verified": by_status["verified"],
            "rejected": by_status["rejected"],
        },
    }


def get_tracking_map_sync(
    db: Session,
    *,
    person_id: int,
    actor: User,
    settings: Settings,
    status_filter: Literal["confirmed_only", "confirmed_and_pending", "all"] = "confirmed_and_pending",
    from_ts: str | None = None,
    to_ts: str | None = None,
    camera_id: int | None = None,
    tz_name: str | None = None,
) -> dict[str, Any]:
    tz_clean, zi = validate_timezone_name(tz_name, default_tz=settings.REPORT_DEFAULT_TZ)
    timeline = timeline_service.get_person_timeline_sync(
        db,
        person_id=person_id,
        actor=actor,
        settings=settings,
        status_filter=status_filter,
        from_ts=from_ts,
        to_ts=to_ts,
        camera_id=camera_id,
        record_audit=False,
    )

    fac_map = {f.id: f for f in db.scalars(select(Facility)).all()}
    loc_map = {l.id: l for l in db.scalars(select(Location)).all()}
    all_plans = list(
        db.scalars(select(FloorPlan).order_by(FloorPlan.sort_order.asc(), FloorPlan.id.asc())).all()
    )
    all_plans_map = {fp.id: fp for fp in all_plans}
    eff_scope = load_camera_scope(db, actor)
    cam_stmt = select(Camera)
    if not eff_scope.is_all:
        cam_stmt = eff_scope.filter(cam_stmt, Camera.id)
    cams_list = list(db.scalars(cam_stmt).all())
    cams_map = {c.id: c for c in cams_list}
    placements_by_cam = {pl.camera_id: pl for pl in db.scalars(select(CameraPlacement)).all()}

    active_plans = [fp for fp in all_plans if fp.is_active]
    if not eff_scope.is_all:
        allowed_fac_ids = {
            loc_map[c.location_id].facility_id
            for c in cams_list
            if c.location_id in loc_map
        }
        active_plans = [fp for fp in active_plans if fp.facility_id in allowed_fac_ids]
    markers_by_plan_cam: dict[int, dict[int, dict[str, Any]]] = {fp.id: {} for fp in active_plans}
    plan_sighting_counts: dict[int, int] = {fp.id: 0 for fp in active_plans}
    plan_visit_counts: dict[int, int] = {fp.id: 0 for fp in active_plans}

    unplaced_by_cam: dict[int, dict[str, Any]] = {}
    stale_by_cam: dict[int, dict[str, Any]] = {}

    for order_idx, visit in enumerate(timeline.visits, start=1):
        cam_id = int(visit.camera_id)
        cam_obj = cams_map.get(cam_id)
        pl_obj = placements_by_cam.get(cam_id)
        fp_obj = all_plans_map.get(pl_obj.floor_plan_id) if pl_obj is not None else None

        if cam_obj is not None:
            eval_info = floorplan_service.evaluate_placement_status(cam_obj, pl_obj, fp_obj, loc_map)
        else:
            eval_info = {"status": "unplaced", "reason": "camera_not_found"}

        first_dt = ensure_utc(datetime.fromisoformat(visit.first_seen_at.replace("Z", "+00:00")))
        last_dt = ensure_utc(datetime.fromisoformat(visit.last_seen_at.replace("Z", "+00:00")))
        event_ids = [d.id for d in visit.detections]
        thumb_det_id = next((d.id for d in visit.detections if d.has_evidence), event_ids[0] if event_ids else None)

        visit_entry = {
            "visit_id": visit.visit_id,
            "order": order_idx,
            "first_time": visit.first_seen_at,
            "last_time": visit.last_seen_at,
            "first_time_local": format_local_display(first_dt, zi, tz_clean),
            "last_time_local": format_local_display(last_dt, zi, tz_clean),
            "event_ids": event_ids,
            "sighting_count": int(visit.sighting_count_sum),
            "status_counts": {
                "verified": int(visit.verified_count),
                "pending": int(visit.pending_count),
                "rejected": int(visit.rejected_count),
            },
            "best_similarity_score": float(visit.best_similarity_score),
            "thumbnail_detection_id": thumb_det_id,
            "is_first_sighting": bool(visit.is_first_sighting),
            "is_last_confirmed_sighting": bool(visit.is_last_confirmed_sighting),
            "camera_relocated": bool(visit.camera_relocated),
        }

        cam_summary = {
            "camera_id": cam_id,
            "camera_code": visit.camera_code,
            "camera_name": visit.camera_name,
            "facility_name": visit.facility_name,
            "location_path": visit.location_path,
            "status": cam_obj.status if cam_obj is not None else "unknown",
        }

        if eval_info["status"] == "placed" and fp_obj is not None and pl_obj is not None:
            cam_markers = markers_by_plan_cam.setdefault(fp_obj.id, {})
            if cam_id not in cam_markers:
                cam_markers[cam_id] = {
                    "camera": cam_summary,
                    "x_norm": float(pl_obj.x_norm),
                    "y_norm": float(pl_obj.y_norm),
                    "status": "disabled" if (cam_obj and not cam_obj.is_enabled) else cam_summary["status"],
                    "note": pl_obj.note,
                    "has_first_sighting": False,
                    "has_last_confirmed_sighting": False,
                    "has_last_machine_matched_event": False,
                    "visits": [],
                }
            mk = cam_markers[cam_id]
            mk["visits"].append(visit_entry)
            if visit_entry["is_first_sighting"]:
                mk["has_first_sighting"] = True
            if visit_entry["is_last_confirmed_sighting"]:
                mk["has_last_confirmed_sighting"] = True
            if (
                timeline.last_machine_matched_event is not None
                and timeline.last_machine_matched_event.id in visit_entry["event_ids"]
            ):
                mk["has_last_machine_matched_event"] = True
            plan_visit_counts[fp_obj.id] = plan_visit_counts.get(fp_obj.id, 0) + 1
            plan_sighting_counts[fp_obj.id] = plan_sighting_counts.get(fp_obj.id, 0) + int(visit.sighting_count_sum)
        elif eval_info["status"] == "stale":
            if cam_id not in stale_by_cam:
                stale_by_cam[cam_id] = {
                    "camera": cam_summary,
                    "floor_plan_id": fp_obj.id if fp_obj else None,
                    "floor_plan_name": fp_obj.name if fp_obj else "",
                    "reason": eval_info.get("reason") or "camera location changed",
                    "visits": [],
                }
            stale_by_cam[cam_id]["visits"].append(visit_entry)
        else:
            if cam_id not in unplaced_by_cam:
                unplaced_by_cam[cam_id] = {
                    "camera": cam_summary,
                    "reason": eval_info.get("reason") or "unplaced",
                    "visits": [],
                }
            unplaced_by_cam[cam_id]["visits"].append(visit_entry)

    plans_out = []
    for fp in active_plans:
        plan_meta = floorplan_service._serialize_plan(fp, fac_map=fac_map, loc_map=loc_map)  # noqa: SLF001
        plan_meta["visit_count"] = plan_visit_counts.get(fp.id, 0)
        plan_meta["sighting_count"] = plan_sighting_counts.get(fp.id, 0)
        marker_list = list(markers_by_plan_cam.get(fp.id, {}).values())
        marker_list.sort(key=lambda m: min(v["order"] for v in m["visits"]))
        plans_out.append({"plan": plan_meta, "markers": marker_list})

    map_warnings: list[str] = []
    if timeline.has_order_uncertainty:
        map_warnings.append("Some sightings have ambiguous or unknown clock ordering; check timeline gap/overlap flags.")
    if timeline.has_same_person_overlap:
        map_warnings.append("Overlapping sightings detected across cameras at the same time.")
    if timeline.track_conflict_count:
        map_warnings.append(f"{timeline.track_conflict_count} detection(s) carry a within-camera track conflict flag.")

    return {
        "person": timeline.person.model_dump(),
        "timezone": tz_clean,
        "policy": status_filter,
        "legend": SIGHTING_MAP_LEGEND,
        "disclaimer": timeline.disclaimer,
        "review_policy": timeline.review_policy,
        "first_sighting": timeline.first_sighting.model_dump() if timeline.first_sighting else None,
        "last_confirmed_sighting": (
            timeline.last_confirmed_sighting.model_dump() if timeline.last_confirmed_sighting else None
        ),
        "last_machine_matched_event": (
            timeline.last_machine_matched_event.model_dump() if timeline.last_machine_matched_event else None
        ),
        "last_confirmed_caption": timeline.last_confirmed_caption,
        "plans": plans_out,
        "unplaced_cameras": list(unplaced_by_cam.values()),
        "stale_placements": list(stale_by_cam.values()),
        "unplaced_events": [e.model_dump() for e in timeline.unplaced_events],
        "warnings": map_warnings,
        "has_order_uncertainty": timeline.has_order_uncertainty,
        "has_same_person_overlap": timeline.has_same_person_overlap,
        "truncated": timeline.truncated,
        "truncation_message": timeline.truncation_message,
        "camera_scope_notice": timeline.camera_scope_notice,
    }


def _load_filtered_report_detections(
    db: Session,
    *,
    zi: ZoneInfo,
    from_ts: str | None,
    to_ts: str | None,
    person_ids: list[int] | None,
    camera_ids: list[int] | None,
    policy: str,
    scope: CameraScope | None = None,
) -> tuple[list[Detection], datetime | None, datetime | None, str]:
    clean_policy = _validate_policy(policy)
    allowed_statuses = REPORT_POLICIES[clean_policy]
    from_dt = parse_date_or_iso_bound(from_ts, zi=zi, is_end=False, field_name="from_ts")
    to_dt = parse_date_or_iso_bound(to_ts, zi=zi, is_end=True, field_name="to_ts")

    stmt = (
        select(Detection)
        .options(joinedload(Detection.camera), joinedload(Detection.person))
        .where(Detection.review_status.in_(allowed_statuses))
    )
    if scope is not None and not scope.is_all:
        stmt = scope.filter(stmt, Detection.camera_id)
    if person_ids:
        stmt = stmt.where(Detection.person_id.in_(person_ids))
    if camera_ids:
        stmt = stmt.where(Detection.camera_id.in_(camera_ids))
    if from_dt is not None:
        # Unknown-clock events (event_time IS NULL) stay visible only when no strict date cutoff or via ingested_at?
        # Hard rule: NULL event_time is NEVER placed on a day; only placed events match date bounds unless unplaced report requested.
        stmt = stmt.where(Detection.event_time.is_not(None), Detection.event_time >= from_dt)
    if to_dt is not None:
        stmt = stmt.where(Detection.event_time.is_not(None), Detection.event_time <= to_dt)

    rows = list(
        db.scalars(
            stmt.order_by(func.coalesce(Detection.event_time, Detection.ingested_at).asc(), Detection.id.asc())
        )
        .unique()
        .all()
    )
    return rows, from_dt, to_dt, clean_policy


def _clock_offsets_note(cams: list[Camera]) -> list[dict[str, Any]]:
    return [
        {
            "camera_id": c.id,
            "camera_code": c.camera_code,
            "camera_name": c.name,
            "clock_offset_seconds": int(c.clock_offset_seconds),
            "clock_note": c.clock_note,
            "rule": "Applies only to recorded/operator-declared timestamps (never live server_receive).",
        }
        for c in cams
        if int(getattr(c, "clock_offset_seconds", 0) or 0) != 0 or bool(getattr(c, "clock_note", None))
    ]


def build_report_header_block(
    db: Session,
    *,
    report_type: str,
    policy: str,
    tz_name: str,
    zi: ZoneInfo,
    actor: User,
    filters_meta: dict[str, Any],
    truncated: bool = False,
    truncation_note: str | None = None,
    now: datetime | None = None,
    scope: CameraScope | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    ref_now = ensure_utc(now) or utc_now()
    eff_scope = scope or load_camera_scope(db, actor)
    cam_stmt = select(Camera).order_by(Camera.id.asc())
    if not eff_scope.is_all:
        cam_stmt = eff_scope.filter(cam_stmt, Camera.id)
    cams = list(db.scalars(cam_stmt).all())
    cal = get_calibration_status_info(db)
    mode = settings.deployment_mode_normalized if settings is not None else "demo"
    review_policy = get_effective_review_policy(db, settings) if settings is not None else "required"
    review_policy_note = (
        "Human review is optional in demo mode; unverified records are machine matches only."
        if review_policy == "optional"
        else "Human verification required."
    )
    auth_refs: list[dict[str, Any]] = []
    from sqlalchemy import inspect as sa_inspect

    bind = db.get_bind()
    if bind is not None and sa_inspect(bind).has_table("authorization_records"):
        from app.services.authorization_service import list_active_authorization_references

        auth_refs = list_active_authorization_references(db, now=ref_now)
    return {
        "report_type": report_type,
        "policy": policy,
        "review_policy": review_policy,
        "review_policy_note": review_policy_note,
        "filters": filters_meta,
        "timezone": tz_name,
        "generated_by": actor.username,
        "generated_at_utc": to_utc_iso(ref_now),
        "generated_at_local": format_local_display(ref_now, zi, tz_name),
        "clock_offsets_applied": _clock_offsets_note(cams),
        "calibration": cal,
        "disclaimer": COMMON_DISCLAIMER,
        "camera_scope_notice": CAMERA_SCOPE_NOTICE if not eff_scope.is_all else None,
        "deployment_mode": mode,
        "mode_banner": (
            "DEMONSTRATION MODE - use only with consenting participants. Review is optional here; names shown are machine matches."
            if mode == "demo"
            else None
        ),
        "authorization_references": auth_refs,
        "truncated": bool(truncated),
        "truncation_note": truncation_note,
    }


def build_person_report_sync(
    db: Session,
    *,
    actor: User,
    settings: Settings,
    person_id: int | None = None,
    person_ids: list[int] | None = None,
    from_ts: str | None = None,
    to_ts: str | None = None,
    camera_ids: list[int] | None = None,
    policy: str = "confirmed_and_pending",
    tz_name: str | None = None,
    include_names: bool = False,
) -> dict[str, Any]:
    tz_clean, zi = validate_timezone_name(tz_name, default_tz=settings.REPORT_DEFAULT_TZ)
    clean_policy = _validate_policy(policy)
    tl_filter = _map_policy_to_timeline_filter(clean_policy)

    if person_id is not None:
        persons = [db.get(Person, person_id)]
        if persons[0] is None:
            raise AppError(404, "PERSON_NOT_FOUND", "Person profile not found.")
    elif person_ids:
        persons_map: dict[int, Person] = {}
        for i in range(0, len(person_ids), 500):
            chunk = person_ids[i : i + 500]
            for row in db.scalars(select(Person).where(Person.id.in_(chunk))).all():
                persons_map[int(row.id)] = row
        persons = sorted(persons_map.values(), key=lambda p: p.id)
    else:
        persons = list(db.scalars(select(Person).order_by(Person.id.asc())).all())

    single_cam = camera_ids[0] if (camera_ids and len(camera_ids) == 1) else None
    allowed_cam_set = set(camera_ids) if camera_ids else None

    person_sections: list[dict[str, Any]] = []
    totals = {"persons": 0, "total_events": 0, "verified": 0, "pending": 0, "rejected": 0, "unplaced_events": 0}

    for p in persons:
        assert p is not None
        tl = timeline_service.get_person_timeline_sync(
            db,
            person_id=p.id,
            actor=actor,
            settings=settings,
            status_filter=tl_filter,
            from_ts=from_ts,
            to_ts=to_ts,
            camera_id=single_cam,
            record_audit=False,
        )
        visits = tl.visits
        unplaced = tl.unplaced_events
        if allowed_cam_set is not None and len(allowed_cam_set) > 1:
            visits = [v for v in visits if v.camera_id in allowed_cam_set]
            unplaced = [u for u in unplaced if u.camera_id in allowed_cam_set]

        if person_id is None and not visits and not unplaced:
            continue

        all_dets = [d for v in visits for d in v.detections] + list(unplaced)
        v_cnt = sum(1 for d in all_dets if d.review_status == "verified")
        p_cnt = sum(1 for d in all_dets if d.review_status == "pending")
        r_cnt = sum(1 for d in all_dets if d.review_status == "rejected")
        ev_cnt = len(all_dets)

        newer_unreviewed = None
        last_conf_dt = None
        if tl.last_confirmed_sighting is not None:
            raw_last = tl.last_confirmed_sighting.adjusted_event_time or tl.last_confirmed_sighting.event_time
            if raw_last:
                last_conf_dt = ensure_utc(datetime.fromisoformat(raw_last.replace("Z", "+00:00")))
        for d in sorted(
            [x for x in all_dets if x.review_status == "pending" and (x.adjusted_event_time or x.event_time)],
            key=lambda x: str(x.adjusted_event_time or x.event_time),
            reverse=True,
        ):
            d_raw = d.adjusted_event_time or d.event_time
            d_dt = ensure_utc(datetime.fromisoformat(d_raw.replace("Z", "+00:00"))) if d_raw else None
            if d_dt is not None and (last_conf_dt is None or d_dt > last_conf_dt):
                newer_unreviewed = {
                    "detection_ref": f"DET-{d.id:06d}",
                    "camera_code": d.camera_code_snapshot,
                    "location_path": d.location_path_snapshot,
                    "event_time_utc": to_utc_iso(d_dt),
                    "event_time_local": format_local_display(d_dt, zi, tz_clean),
                }
                break

        visit_rows = []
        for idx, v in enumerate(visits, start=1):
            f_dt = ensure_utc(datetime.fromisoformat(v.first_seen_at.replace("Z", "+00:00")))
            l_dt = ensure_utc(datetime.fromisoformat(v.last_seen_at.replace("Z", "+00:00")))
            bases = sorted({d.timestamp_source for d in v.detections})
            flags: list[str] = []
            if v.clock_adjusted:
                flags.append(f"clock_offset:{v.clock_offset_seconds:+d}s")
            if v.order_uncertain:
                flags.append("order_uncertain")
            if v.same_person_overlap:
                flags.append("same_person_overlap")
            if v.camera_relocated:
                flags.append("camera_relocated")
            if v.track_conflict:
                flags.append("track_conflict")

            visit_rows.append(
                {
                    "order": idx,
                    "camera_id": v.camera_id,
                    "camera_code": v.camera_code,
                    "camera_name": v.camera_name,
                    "facility_name": v.facility_name,
                    "location_path": v.location_path,
                    "first_seen_utc": v.first_seen_at,
                    "first_seen_local": format_local_display(f_dt, zi, tz_clean),
                    "last_seen_utc": v.last_seen_at,
                    "last_seen_local": format_local_display(l_dt, zi, tz_clean),
                    "time_basis": ", ".join(bases) if bases else "server_receive",
                    "clock_offset_seconds": v.clock_offset_seconds,
                    "event_count": len(v.detections),
                    "verified_count": v.verified_count,
                    "pending_count": v.pending_count,
                    "rejected_count": v.rejected_count,
                    "best_similarity_score": round(float(v.best_similarity_score), 4),
                    "flags": flags,
                }
            )

        gap_rows = [
            {
                "label": "Unknown",
                "from_camera_code": g.from_camera_code,
                "to_camera_code": g.to_camera_code,
                "gap_start_utc": g.gap_start,
                "gap_end_utc": g.gap_end,
                "duration_seconds": g.duration_seconds,
                "low_coverage_count": g.low_coverage_count,
                "unknown_clock_sessions_count": g.unknown_clock_sessions_count,
                "note": g.note,
            }
            for g in tl.gaps
        ]

        first_info = None
        if tl.first_sighting is not None:
            raw_f = tl.first_sighting.adjusted_event_time or tl.first_sighting.event_time
            f_dt = ensure_utc(datetime.fromisoformat(raw_f.replace("Z", "+00:00"))) if raw_f else None
            first_info = {
                "detection_ref": f"DET-{tl.first_sighting.id:06d}",
                "camera_code": tl.first_sighting.camera_code_snapshot,
                "camera_name": tl.first_sighting.camera_name_snapshot,
                "location_path": tl.first_sighting.location_path_snapshot,
                "event_time_utc": to_utc_iso(f_dt),
                "event_time_local": format_local_display(f_dt, zi, tz_clean),
            }

        last_conf_info = None
        if tl.last_confirmed_sighting is not None:
            raw_lc = tl.last_confirmed_sighting.adjusted_event_time or tl.last_confirmed_sighting.event_time
            lc_dt = ensure_utc(datetime.fromisoformat(raw_lc.replace("Z", "+00:00"))) if raw_lc else None
            last_conf_info = {
                "detection_ref": f"DET-{tl.last_confirmed_sighting.id:06d}",
                "camera_code": tl.last_confirmed_sighting.camera_code_snapshot,
                "camera_name": tl.last_confirmed_sighting.camera_name_snapshot,
                "location_path": tl.last_confirmed_sighting.location_path_snapshot,
                "event_time_utc": to_utc_iso(lc_dt),
                "event_time_local": format_local_display(lc_dt, zi, tz_clean),
            }

        person_header: dict[str, Any] = {
            "person_id": p.id,
            "case_ref": p.case_ref,
            "case_type": p.case_type,
            "status": p.status,
        }
        if include_names:
            person_header["display_name"] = p.display_name

        person_sections.append(
            {
                "person": person_header,
                "first_sighting": first_info,
                "last_confirmed_sighting": last_conf_info,
                "last_machine_matched_event": (
                    {
                        "detection_ref": f"DET-{tl.last_machine_matched_event.id:06d}",
                        "camera_code": tl.last_machine_matched_event.camera_code_snapshot,
                        "camera_name": tl.last_machine_matched_event.camera_name_snapshot,
                        "location_path": tl.last_machine_matched_event.location_path_snapshot,
                        "event_time_utc": to_utc_iso(
                            ensure_utc(
                                datetime.fromisoformat(
                                    (tl.last_machine_matched_event.adjusted_event_time or tl.last_machine_matched_event.event_time).replace("Z", "+00:00")
                                )
                            )
                        )
                        if (tl.last_machine_matched_event.adjusted_event_time or tl.last_machine_matched_event.event_time)
                        else None,
                        "event_time_local": format_local_display(
                            ensure_utc(
                                datetime.fromisoformat(
                                    (tl.last_machine_matched_event.adjusted_event_time or tl.last_machine_matched_event.event_time).replace("Z", "+00:00")
                                )
                            ),
                            zi,
                            tz_clean,
                        )
                        if (tl.last_machine_matched_event.adjusted_event_time or tl.last_machine_matched_event.event_time)
                        else None,
                    }
                    if tl.last_machine_matched_event is not None
                    else None
                ),
                "last_confirmed_caption": tl.last_confirmed_caption,
                "newer_unreviewed_candidate": newer_unreviewed,
                "counts": {
                    "total": ev_cnt,
                    "verified": v_cnt,
                    "pending": p_cnt,
                    "rejected": r_cnt,
                    "unplaced": len(unplaced),
                },
                "visits": visit_rows,
                "gaps": gap_rows,
                "unplaced_events": [
                    {
                        "detection_ref": f"DET-{u.id:06d}",
                        "camera_code": u.camera_code_snapshot,
                        "location_path": u.location_path_snapshot,
                        "timestamp_source": u.timestamp_source,
                        "review_status": u.review_status,
                        "similarity_score": round(float(u.similarity_score), 4),
                    }
                    for u in unplaced
                ],
            }
        )
        totals["persons"] += 1
        totals["total_events"] += ev_cnt
        totals["verified"] += v_cnt
        totals["pending"] += p_cnt
        totals["rejected"] += r_cnt
        totals["unplaced_events"] += len(unplaced)

    header = build_report_header_block(
        db,
        report_type="person",
        policy=clean_policy,
        tz_name=tz_clean,
        zi=zi,
        actor=actor,
        settings=settings,
        filters_meta={
            "person_id": person_id,
            "camera_ids": camera_ids or [],
            "from_ts": from_ts,
            "to_ts": to_ts,
            "include_names": include_names,
        },
    )
    return {
        "header": header,
        "sections": person_sections,
        "totals": totals,
    }


def build_camera_report_sync(
    db: Session,
    *,
    actor: User,
    settings: Settings,
    person_ids: list[int] | None = None,
    camera_ids: list[int] | None = None,
    from_ts: str | None = None,
    to_ts: str | None = None,
    policy: str = "confirmed_and_pending",
    tz_name: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    ref_now = ensure_utc(now) or utc_now()
    tz_clean, zi = validate_timezone_name(tz_name, default_tz=settings.REPORT_DEFAULT_TZ)
    eff_scope = load_camera_scope(db, actor)
    rows, from_dt, to_dt, clean_policy = _load_filtered_report_detections(
        db,
        zi=zi,
        from_ts=from_ts,
        to_ts=to_ts,
        person_ids=person_ids,
        camera_ids=camera_ids,
        policy=policy,
        scope=eff_scope,
    )

    fac_map = {f.id: f for f in db.scalars(select(Facility)).all()}
    loc_map = {l.id: l for l in db.scalars(select(Location)).all()}
    cam_stmt = select(Camera).order_by(Camera.id.asc())
    if not eff_scope.is_all:
        cam_stmt = eff_scope.filter(cam_stmt, Camera.id)
    if camera_ids:
        cam_stmt = cam_stmt.where(Camera.id.in_(camera_ids))
    cams = list(db.scalars(cam_stmt).all())

    # Group detections by camera
    dets_by_cam: dict[int, list[Detection]] = defaultdict(list)
    for d in rows:
        dets_by_cam[d.camera_id].append(d)

    # Processing coverage & offline periods overlapping [from_dt, to_dt]
    sess_stmt = select(ProcessingSession)
    if not eff_scope.is_all:
        sess_stmt = eff_scope.filter(sess_stmt, ProcessingSession.camera_id)
    if camera_ids:
        sess_stmt = sess_stmt.where(ProcessingSession.camera_id.in_(camera_ids))
    sessions = list(db.scalars(sess_stmt).all())

    off_stmt = select(Alert).where(Alert.alert_type == "camera_offline")
    if not eff_scope.is_all:
        off_stmt = eff_scope.filter(off_stmt, Alert.camera_id)
    if camera_ids:
        off_stmt = off_stmt.where(Alert.camera_id.in_(camera_ids))
    offline_alerts = list(db.scalars(off_stmt).all())

    eff_start = from_dt
    eff_end = to_dt or ref_now

    cam_rows: list[dict[str, Any]] = []
    totals = {"total": 0, "verified": 0, "pending": 0, "rejected": 0, "distinct_persons": 0}
    distinct_person_all: set[int] = set()

    for cam in cams:
        cdets = dets_by_cam.get(cam.id, [])
        loc = loc_map.get(cam.location_id)
        fac = fac_map.get(loc.facility_id) if loc else None
        loc_path = build_location_path(loc, loc_map, fac.name) if (loc and fac) else ""

        v_cnt = sum(1 for d in cdets if d.review_status == "verified")
        p_cnt = sum(1 for d in cdets if d.review_status == "pending")
        r_cnt = sum(1 for d in cdets if d.review_status == "rejected")
        c_persons = {int(d.person_id) for d in cdets if d.person_id is not None}
        distinct_person_all |= c_persons

        timed = [ensure_utc(d.event_time) for d in cdets if d.event_time is not None]
        first_ev = min(timed) if timed else None
        last_ev = max(timed) if timed else None
        flags: list[str] = []
        if any(bool(d.track_conflict) for d in cdets):
            flags.append("track_conflict")
        if any(bool(d.uncertain) for d in cdets):
            flags.append("uncertain_events")
        if any(bool(d.ambiguous) for d in cdets):
            flags.append("ambiguous_events")
        if int(cam.clock_offset_seconds or 0) != 0:
            flags.append(f"clock_offset:{cam.clock_offset_seconds:+d}s")

        # Coverage over overlapping processing sessions
        cam_sessions = [s for s in sessions if s.camera_id == cam.id]
        processed_seconds = 0.0
        frames_sampled = 0
        frames_analyzed = 0
        overlapping_session_count = 0
        low_coverage_count = 0

        for s in cam_sessions:
            s_start = ensure_utc(s.started_at)
            s_end = ensure_utc(s.ended_at) or ref_now
            if s_start is None:
                continue
            ov_start = max(s_start, eff_start) if eff_start is not None else s_start
            ov_end = min(s_end, eff_end)
            if ov_end <= ov_start:
                continue
            overlapping_session_count += 1
            processed_seconds += (ov_end - ov_start).total_seconds()
            fs = int(s.frames_sampled or 0)
            fa = int(s.frames_analyzed or 0)
            frames_sampled += fs
            frames_analyzed += fa
            if fs > 0 and (fa / fs) < float(settings.COVERAGE_WARN):
                low_coverage_count += 1

        cam_off = []
        for al in offline_alerts:
            if al.camera_id != cam.id:
                continue
            al_start = ensure_utc(al.created_at)
            al_end = ensure_utc(al.resolved_at) or ref_now
            if al_start is None:
                continue
            if eff_start is not None and al_end < eff_start:
                continue
            if al_start > eff_end:
                continue
            cam_off.append(
                {
                    "alert_id": al.id,
                    "status": al.status,
                    "resolution": al.resolution,
                    "started_utc": to_utc_iso(al_start),
                    "ended_utc": to_utc_iso(al.resolved_at),
                    "occurrence_count": int(al.occurrence_count or 1),
                }
            )

        cov_ratio = round(frames_analyzed / frames_sampled, 4) if frames_sampled > 0 else 0.0
        cam_rows.append(
            {
                "camera_id": cam.id,
                "camera_code": cam.camera_code,
                "camera_name": cam.name,
                "facility_name": fac.name if fac else "",
                "location_path": loc_path,
                "source_type": cam.source_type,
                "source_mode": cam.source_mode,
                "total": len(cdets),
                "verified": v_cnt,
                "pending": p_cnt,
                "rejected": r_cnt,
                "distinct_persons": len(c_persons),
                "first_event_utc": to_utc_iso(first_ev),
                "first_event_local": format_local_display(first_ev, zi, tz_clean) if first_ev else None,
                "last_event_utc": to_utc_iso(last_ev),
                "last_event_local": format_local_display(last_ev, zi, tz_clean) if last_ev else None,
                "flags": flags,
                "coverage": {
                    "sessions_count": overlapping_session_count,
                    "processed_seconds": round(processed_seconds, 1),
                    "frames_sampled": frames_sampled,
                    "frames_analyzed": frames_analyzed,
                    "ratio": cov_ratio,
                    "low_coverage_sessions": low_coverage_count,
                    "offline_alerts_count": len(cam_off),
                    "offline_periods": cam_off,
                    "caveat": "Absence of a sighting does not mean absence of the person; footage coverage is incomplete.",
                },
            }
        )
        totals["total"] += len(cdets)
        totals["verified"] += v_cnt
        totals["pending"] += p_cnt
        totals["rejected"] += r_cnt

    totals["distinct_persons"] = len(distinct_person_all)
    header = build_report_header_block(
        db,
        report_type="camera",
        policy=clean_policy,
        tz_name=tz_clean,
        zi=zi,
        actor=actor,
        settings=settings,
        filters_meta={"person_ids": person_ids or [], "camera_ids": camera_ids or [], "from_ts": from_ts, "to_ts": to_ts},
        now=ref_now,
    )
    return {"header": header, "rows": cam_rows, "totals": totals}


def build_date_report_sync(
    db: Session,
    *,
    actor: User,
    settings: Settings,
    person_ids: list[int] | None = None,
    camera_ids: list[int] | None = None,
    from_ts: str | None = None,
    to_ts: str | None = None,
    policy: str = "confirmed_and_pending",
    tz_name: str | None = None,
) -> dict[str, Any]:
    tz_clean, zi = validate_timezone_name(tz_name, default_tz=settings.REPORT_DEFAULT_TZ)
    eff_scope = load_camera_scope(db, actor)
    rows, from_dt, to_dt, clean_policy = _load_filtered_report_detections(
        db,
        zi=zi,
        from_ts=from_ts,
        to_ts=to_ts,
        person_ids=person_ids,
        camera_ids=camera_ids,
        policy=policy,
        scope=eff_scope,
    )

    # Also count NULL event_time matching same policy/person/camera separately (NEVER placed on a day)
    allowed_statuses = REPORT_POLICIES[clean_policy]
    null_stmt = select(func.count(Detection.id)).where(
        Detection.event_time.is_(None),
        Detection.review_status.in_(allowed_statuses),
    )
    if not eff_scope.is_all:
        null_stmt = eff_scope.filter(null_stmt, Detection.camera_id)
    if person_ids:
        null_stmt = null_stmt.where(Detection.person_id.in_(person_ids))
    if camera_ids:
        null_stmt = null_stmt.where(Detection.camera_id.in_(camera_ids))
    time_unknown_count = int(db.scalar(null_stmt) or 0)

    by_day: dict[str, dict[str, Any]] = {}
    all_persons: set[int] = set()
    all_cameras: set[int] = set()

    for d in rows:
        ev_utc = ensure_utc(d.event_time)
        if ev_utc is None:
            continue
        day_str = ev_utc.astimezone(zi).date().isoformat()
        bucket = by_day.setdefault(
            day_str,
            {
                "date": day_str,
                "total": 0,
                "verified": 0,
                "rejected": 0,
                "pending": 0,
                "persons": set(),
                "cameras": set(),
            },
        )
        bucket["total"] += 1
        if d.review_status in {"verified", "rejected", "pending"}:
            bucket[d.review_status] += 1
        if d.person_id is not None:
            bucket["persons"].add(int(d.person_id))
            all_persons.add(int(d.person_id))
        bucket["cameras"].add(int(d.camera_id))
        all_cameras.add(int(d.camera_id))

    ordered_rows = []
    sum_placed = 0
    sum_ver = 0
    sum_rej = 0
    sum_pen = 0
    for day_str in sorted(by_day.keys()):
        b = by_day[day_str]
        ordered_rows.append(
            {
                "date": day_str,
                "total": b["total"],
                "verified": b["verified"],
                "rejected": b["rejected"],
                "pending": b["pending"],
                "distinct_persons": len(b["persons"]),
                "active_cameras": len(b["cameras"]),
            }
        )
        sum_placed += b["total"]
        sum_ver += b["verified"]
        sum_rej += b["rejected"]
        sum_pen += b["pending"]

    # Include unplaced NULL-clock count only when no explicit date range filter hid unplaced events or report globally
    totals = {
        "placed_total": sum_placed,
        "time_unknown_count": time_unknown_count,
        "total_including_time_unknown": sum_placed + time_unknown_count,
        "verified": sum_ver,
        "rejected": sum_rej,
        "pending": sum_pen,
        "distinct_persons": len(all_persons),
        "active_cameras": len(all_cameras),
    }

    header = build_report_header_block(
        db,
        report_type="date",
        policy=clean_policy,
        tz_name=tz_clean,
        zi=zi,
        actor=actor,
        settings=settings,
        filters_meta={"person_ids": person_ids or [], "camera_ids": camera_ids or [], "from_ts": from_ts, "to_ts": to_ts},
    )
    return {
        "header": header,
        "rows": ordered_rows,
        "time_unknown_row": {"label": f"time unknown: {time_unknown_count} events", "count": time_unknown_count},
        "totals": totals,
    }


def build_first_last_report_sync(
    db: Session,
    *,
    actor: User,
    settings: Settings,
    person_ids: list[int] | None = None,
    camera_ids: list[int] | None = None,
    from_ts: str | None = None,
    to_ts: str | None = None,
    policy: str = "confirmed_and_pending",
    tz_name: str | None = None,
    include_names: bool = False,
) -> dict[str, Any]:
    tz_clean, zi = validate_timezone_name(tz_name, default_tz=settings.REPORT_DEFAULT_TZ)
    clean_policy = _validate_policy(policy)
    tl_filter = _map_policy_to_timeline_filter(clean_policy)

    if person_ids:
        persons_map: dict[int, Person] = {}
        for i in range(0, len(person_ids), 500):
            chunk = person_ids[i : i + 500]
            for row in db.scalars(select(Person).where(Person.id.in_(chunk))).all():
                persons_map[int(row.id)] = row
        persons = sorted(persons_map.values(), key=lambda p: (p.case_ref, p.id))
    else:
        persons = list(db.scalars(select(Person).order_by(Person.case_ref.asc(), Person.id.asc())).all())

    single_cam = camera_ids[0] if (camera_ids and len(camera_ids) == 1) else None
    allowed_cam_set = set(camera_ids) if camera_ids else None
    allowed_statuses = REPORT_POLICIES[clean_policy]

    eff_scope = load_camera_scope(db, actor)
    person_has_dets: set[int] = set()
    p_id_list = [int(p.id) for p in persons]
    for i in range(0, len(p_id_list), 500):
        chunk = p_id_list[i : i + 500]
        det_check = select(func.distinct(Detection.person_id)).where(
            Detection.person_id.in_(chunk),
            Detection.review_status.in_(allowed_statuses),
        )
        if not eff_scope.is_all:
            det_check = eff_scope.filter(det_check, Detection.camera_id)
        if camera_ids and len(camera_ids) <= 500:
            det_check = det_check.where(Detection.camera_id.in_(camera_ids))
        person_has_dets.update(int(x) for x in db.scalars(det_check).all())

    rows_out: list[dict[str, Any]] = []
    totals = {"persons": 0, "total_events": 0, "verified": 0, "pending": 0, "rejected": 0, "with_confirmed": 0}

    for p in persons:
        if p.id not in person_has_dets:
            if not person_ids:
                continue
            item_empty: dict[str, Any] = {
                "person_id": p.id,
                "case_ref": p.case_ref,
                "case_type": p.case_type,
                "status": p.status,
                "first_sighting": None,
                "last_confirmed_sighting": None,
                "newer_unreviewed_candidate": None,
                "total": 0,
                "verified": 0,
                "pending": 0,
                "rejected": 0,
                "time_unknown_count": 0,
            }
            if include_names:
                item_empty["display_name"] = p.display_name
            rows_out.append(item_empty)
            totals["persons"] += 1
            continue

        tl = timeline_service.get_person_timeline_sync(
            db,
            person_id=p.id,
            actor=actor,
            settings=settings,
            status_filter=tl_filter,
            from_ts=from_ts,
            to_ts=to_ts,
            camera_id=single_cam,
            record_audit=False,
        )
        visits = tl.visits
        unplaced = tl.unplaced_events
        if allowed_cam_set is not None and len(allowed_cam_set) > 1:
            visits = [v for v in visits if v.camera_id in allowed_cam_set]
            unplaced = [u for u in unplaced if u.camera_id in allowed_cam_set]
        all_dets = [d for v in visits for d in v.detections] + list(unplaced)
        if not all_dets and not person_ids:
            continue

        # Compute first & last_confirmed directly consistent with timeline
        placed_dets = [d for d in all_dets if (d.adjusted_event_time or d.event_time) is not None]
        first_det = None
        if placed_dets:
            non_rej = [d for d in placed_dets if d.review_status != "rejected"] or placed_dets
            first_det = min(non_rej, key=lambda d: (str(d.adjusted_event_time or d.event_time), d.id))

        ver_dets = [d for d in placed_dets if d.review_status == "verified"]
        last_conf = max(ver_dets, key=lambda d: (str(d.adjusted_event_time or d.event_time), d.id)) if ver_dets else None
        non_rej_placed = [d for d in placed_dets if d.review_status != "rejected"]
        last_mach = max(non_rej_placed, key=lambda d: (str(d.adjusted_event_time or d.event_time), d.id)) if non_rej_placed else None

        last_conf_raw = (last_conf.adjusted_event_time or last_conf.event_time) if last_conf else None
        pen_dets = [d for d in placed_dets if d.review_status == "pending"]
        newer_unreviewed = None
        if pen_dets:
            newest_pen = max(pen_dets, key=lambda d: (str(d.adjusted_event_time or d.event_time), d.id))
            np_raw = newest_pen.adjusted_event_time or newest_pen.event_time
            if last_conf_raw is None or (np_raw and np_raw > last_conf_raw):
                np_dt = ensure_utc(datetime.fromisoformat(np_raw.replace("Z", "+00:00"))) if np_raw else None
                newer_unreviewed = {
                    "detection_ref": f"DET-{newest_pen.id:06d}",
                    "camera_code": newest_pen.camera_code_snapshot,
                    "location_path": newest_pen.location_path_snapshot,
                    "event_time_utc": to_utc_iso(np_dt),
                    "event_time_local": format_local_display(np_dt, zi, tz_clean) if np_dt else None,
                }

        def _fmt_milestone(d: Any) -> dict[str, Any] | None:
            if d is None:
                return None
            raw_t = d.adjusted_event_time or d.event_time
            dt_u = ensure_utc(datetime.fromisoformat(raw_t.replace("Z", "+00:00"))) if raw_t else None
            return {
                "detection_ref": f"DET-{d.id:06d}",
                "camera_id": d.camera_id,
                "camera_code": d.camera_code_snapshot,
                "camera_name": d.camera_name_snapshot,
                "location_path": d.location_path_snapshot,
                "event_time_utc": to_utc_iso(dt_u),
                "event_time_local": format_local_display(dt_u, zi, tz_clean) if dt_u else None,
            }

        v_cnt = sum(1 for d in all_dets if d.review_status == "verified")
        p_cnt = sum(1 for d in all_dets if d.review_status == "pending")
        r_cnt = sum(1 for d in all_dets if d.review_status == "rejected")

        item: dict[str, Any] = {
            "person_id": p.id,
            "case_ref": p.case_ref,
            "case_type": p.case_type,
            "status": p.status,
            "first_sighting": _fmt_milestone(first_det),
            "last_confirmed_sighting": _fmt_milestone(last_conf),
            "last_machine_matched_event": _fmt_milestone(last_mach),
            "last_confirmed_caption": tl.last_confirmed_caption,
            "newer_unreviewed_candidate": newer_unreviewed,
            "total": len(all_dets),
            "verified": v_cnt,
            "pending": p_cnt,
            "rejected": r_cnt,
            "time_unknown_count": len(unplaced),
        }
        if include_names:
            item["display_name"] = p.display_name

        rows_out.append(item)
        totals["persons"] += 1
        totals["total_events"] += len(all_dets)
        totals["verified"] += v_cnt
        totals["pending"] += p_cnt
        totals["rejected"] += r_cnt
        if last_conf is not None:
            totals["with_confirmed"] += 1

    header = build_report_header_block(
        db,
        report_type="first_last",
        policy=clean_policy,
        tz_name=tz_clean,
        zi=zi,
        actor=actor,
        settings=settings,
        filters_meta={
            "person_ids": person_ids or [],
            "camera_ids": camera_ids or [],
            "from_ts": from_ts,
            "to_ts": to_ts,
            "include_names": include_names,
        },
    )
    return {"header": header, "rows": rows_out, "totals": totals}
