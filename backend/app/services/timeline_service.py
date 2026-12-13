from __future__ import annotations

from collections import OrderedDict, defaultdict
from datetime import datetime, timedelta, timezone
import threading
import time
from typing import Any, Callable, Literal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.auth.access import CAMERA_SCOPE_NOTICE, load_camera_scope
from app.config import Settings
from app.database.backend import casefold_search as unicode_casefold_contains, write_with_retry
from app.database.base import to_utc_iso, utc_now
from app.errors import AppError
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import Camera, VideoSource
from app.models.detection import Detection, TrackEvent
from app.models.facility import Facility, Location
from app.models.processing import ProcessingSession
from app.models.user import User
from app.schemas.timeline import (
    TIMELINE_DISCLAIMER,
    PersonTimelineResponse,
    TimelineCameraCoverageOut,
    TimelineCameraRecordOut,
    TimelineCamerasResponse,
    TimelineCameraSummaryItemOut,
    TimelineDetectionItemOut,
    TimelineGapOut,
    TimelinePersonListResponse,
    TimelinePersonSummaryOut,
    TimelineVisitOut,
)
from app.services.audit_service import record_audit_log
from app.services.facility_service import build_location_path
from app.services.source_labels import derive_detection_source, format_camera_snapshot_label

_TIMELINE_AUDIT_THROTTLE_SECONDS = 60.0
_audit_lock = threading.Lock()
_timeline_audit_last: OrderedDict[tuple[int, int], float] = OrderedDict()

_VALID_STATUS_FILTERS = {"confirmed_only", "confirmed_and_pending", "all"}


def reset_timeline_audit_throttle() -> None:
    """Clear audit throttle cache cleanly for unit tests."""
    with _audit_lock:
        _timeline_audit_last.clear()


def _parse_iso_utc(raw: str | None, *, field_name: str) -> datetime | None:
    if raw is None or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            f"Invalid ISO datetime for {field_name}.",
            {field_name: "Provide an ISO-8601 datetime."},
        ) from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _has_active_reference_image(person: Person) -> bool:
    for emb in person.embeddings or []:
        if emb.is_active and emb.source_media is not None and emb.source_media.is_active:
            return True
    return False


def _is_clock_offset_eligible(timestamp_source: str | None) -> bool:
    """Clock offset applies ONLY to recorded/operator-declared timestamps, never live server_receive."""
    return (timestamp_source or "").strip().lower() in {"recording_start", "recording_start_plus_pts"}


def _camera_uncertainty_seconds(cam: Camera | None, *, timestamp_source: str | None = None) -> float:
    ts_src = (timestamp_source or "").strip().lower()
    if ts_src == "server_receive":
        return 2.0
    if cam is None:
        return 2.0
    if _is_clock_offset_eligible(ts_src) or cam.source_mode == "RECORDED":
        offset = int(getattr(cam, "clock_offset_seconds", 0) or 0)
        note = getattr(cam, "clock_note", None)
        return 5.0 if (offset != 0 or bool(note)) else 60.0
    return 2.0


def _adjust_event_times(
    row: Detection,
    cam: Camera | None,
    *,
    current_cam_location_path: str | None = None,
) -> dict[str, Any]:
    raw_ev = _as_utc(row.event_time)
    raw_first = _as_utc(row.first_seen_at) or raw_ev
    raw_last = _as_utc(row.last_seen_at) or raw_ev
    eligible = _is_clock_offset_eligible(row.timestamp_source)
    raw_offset = int(getattr(cam, "clock_offset_seconds", 0) or 0) if cam is not None else 0
    offset_s = raw_offset if (eligible and raw_ev is not None) else 0
    note = (getattr(cam, "clock_note", None) if eligible else None) if cam is not None else None
    delta = timedelta(seconds=offset_s)

    adj_ev = (raw_ev + delta) if raw_ev is not None else None
    adj_first = (raw_first + delta) if raw_first is not None else adj_ev
    adj_last = (raw_last + delta) if raw_last is not None else adj_ev
    if adj_first is not None and adj_last is not None and adj_last < adj_first:
        adj_last = adj_first

    u_s = _camera_uncertainty_seconds(cam, timestamp_source=row.timestamp_source) if adj_ev is not None else None
    u_start = (adj_first - timedelta(seconds=u_s)) if (adj_first is not None and u_s is not None) else None
    u_end = (adj_last + timedelta(seconds=u_s)) if (adj_last is not None and u_s is not None) else None

    relocated = False
    if cam is not None and getattr(cam, "deleted_at", None) is None:
        if row.location_id is not None and cam.location_id is not None and row.location_id != cam.location_id:
            relocated = True
        elif current_cam_location_path and row.location_path_snapshot != current_cam_location_path:
            relocated = True

    cam_code_disp, cam_name_disp, cam_deleted = format_camera_snapshot_label(
        camera=cam,
        code_snapshot=row.camera_code_snapshot,
        name_snapshot=row.camera_name_snapshot,
    )

    links = list(row.track_links or [])
    primary_track = links[0].track if links and links[0].track is not None else None
    local_track_id = int(primary_track.local_track_id) if primary_track is not None else None
    sess = getattr(row, "processing_session", None)
    src_type = (sess.source_type if sess is not None else None) or (cam.source_type if cam is not None else None)
    src_mode = (sess.source_mode if sess is not None else None) or (cam.source_mode if cam is not None else None)
    _, src_label = derive_detection_source(src_type, src_mode)

    return {
        "row": row,
        "cam": cam,
        "camera_code_disp": cam_code_disp,
        "camera_name_disp": cam_name_disp,
        "camera_deleted": cam_deleted,
        "raw_ev": raw_ev,
        "raw_first": raw_first,
        "raw_last": raw_last,
        "adj_ev": adj_ev,
        "adj_first": adj_first,
        "adj_last": adj_last,
        "offset_seconds": offset_s,
        "clock_note": note,
        "clock_adjusted": offset_s != 0,
        "uncertainty_seconds": u_s,
        "u_start": u_start,
        "u_end": u_end,
        "order_uncertain": False,
        "same_person_overlap": False,
        "camera_relocated": relocated,
        "current_camera_location_path": current_cam_location_path,
        "local_track_id": local_track_id,
        "source_mode": src_mode,
        "source_type": src_type,
        "source_label": src_label,
    }


def _build_person_summary(
    person: Person,
    detections: list[Detection],
    cam_map: dict[int, Camera],
    *,
    review_policy: str = "required",
) -> TimelinePersonSummaryOut:
    verified = 0
    pending = 0
    rejected = 0
    unplaced = 0
    conflicts = 0
    confirmed_cams: set[int] = set()
    first_sighting_dt: datetime | None = None
    last_confirmed_item: tuple[datetime, int, Detection, Camera | None] | None = None

    for det in detections:
        cam = cam_map.get(det.camera_id)
        adj = _adjust_event_times(det, cam)
        adj_ev = adj["adj_ev"]
        if bool(getattr(det, "track_conflict", False)):
            conflicts += 1
        if det.review_status == "verified":
            verified += 1
            confirmed_cams.add(det.camera_id)
            if adj_ev is not None:
                cand_key = (adj_ev, det.id)
                if last_confirmed_item is None or cand_key > (last_confirmed_item[0], last_confirmed_item[1]):
                    last_confirmed_item = (adj_ev, det.id, det, cam)
        elif det.review_status == "pending":
            pending += 1
        elif det.review_status == "rejected":
            rejected += 1

        if det.review_status != "rejected":
            if adj_ev is None:
                unplaced += 1
            elif first_sighting_dt is None or adj_ev < first_sighting_dt:
                first_sighting_dt = adj_ev

    return TimelinePersonSummaryOut(
        person_id=person.id,
        case_ref=person.case_ref,
        display_name=person.display_name,
        case_type=person.case_type,
        status=person.status,
        has_reference_image=_has_active_reference_image(person),
        is_read_only=(person.status != "active"),
        total_events=len(detections),
        verified_count=0 if review_policy == "off" else verified,
        pending_count=0 if review_policy == "off" else pending,
        rejected_count=0 if review_policy == "off" else rejected,
        unplaced_count=unplaced,
        track_conflict_count=conflicts,
        distinct_cameras_confirmed=len(confirmed_cams),
        first_sighting_at=to_utc_iso(first_sighting_dt),
        last_confirmed_at=to_utc_iso(last_confirmed_item[0]) if last_confirmed_item else None,
        last_confirmed_camera_code=(
            format_camera_snapshot_label(
                camera=last_confirmed_item[3],
                code_snapshot=last_confirmed_item[2].camera_code_snapshot,
                name_snapshot=last_confirmed_item[2].camera_name_snapshot,
            )[0]
            if last_confirmed_item
            else None
        ),
        last_confirmed_camera_name=(
            format_camera_snapshot_label(
                camera=last_confirmed_item[3],
                code_snapshot=last_confirmed_item[2].camera_code_snapshot,
                name_snapshot=last_confirmed_item[2].camera_name_snapshot,
            )[1]
            if last_confirmed_item
            else None
        ),
        last_confirmed_location_path=(
            last_confirmed_item[2].location_path_snapshot if last_confirmed_item else None
        ),
    )


def list_timeline_persons_sync(
    db: Session,
    *,
    q: str | None = None,
    case_type: str | None = None,
    status_filter: str | None = None,
    with_events_only: bool = False,
    scope: Any = None,
    settings: Settings | None = None,
) -> TimelinePersonListResponse:
    stmt = (
        select(Person)
        .options(joinedload(Person.embeddings).joinedload(FaceEmbedding.source_media))
        .order_by(Person.created_at.desc())
    )
    if case_type and case_type != "all":
        stmt = stmt.where(Person.case_type == case_type)
    if status_filter and status_filter != "all":
        stmt = stmt.where(Person.status == status_filter)
    if q and q.strip():
        stmt = stmt.where(
            or_(
                unicode_casefold_contains(Person.display_name, q),
                unicode_casefold_contains(Person.case_ref, q),
            )
        )

    persons = list(db.scalars(stmt).unique().all())
    if not persons:
        return TimelinePersonListResponse(items=[], total=0)

    pids = [p.id for p in persons]
    det_stmt = (
        select(Detection)
        .options(joinedload(Detection.track_links).joinedload(TrackEvent.track))
        .where(Detection.person_id.in_(pids))
    )
    cam_stmt = select(Camera)
    if scope is not None and not scope.is_all:
        det_stmt = scope.filter(det_stmt, Detection.camera_id)
        cam_stmt = scope.filter(cam_stmt, Camera.id)
    dets = list(db.scalars(det_stmt).unique().all())
    cams = {c.id: c for c in db.scalars(cam_stmt).all()}

    by_person: dict[int, list[Detection]] = defaultdict(list)
    for d in dets:
        if d.person_id is not None:
            by_person[d.person_id].append(d)

    from app.config import get_settings
    from app.services.analysis.settings_store import get_effective_review_policy

    eff_policy = get_effective_review_policy(db, settings or get_settings())
    summaries: list[TimelinePersonSummaryOut] = []
    for p in persons:
        p_dets = by_person.get(p.id, [])
        if with_events_only and not p_dets:
            continue
        summaries.append(_build_person_summary(p, p_dets, cams, review_policy=eff_policy))

    summaries.sort(
        key=lambda item: (
            1 if item.last_confirmed_at else 0,
            item.last_confirmed_at or item.first_sighting_at or "",
            item.total_events,
            -item.person_id,
        ),
        reverse=True,
    )
    return TimelinePersonListResponse(items=summaries, total=len(summaries))


def _to_timeline_detection_out(
    item: dict[str, Any],
    *,
    is_first_sighting: bool = False,
    is_last_confirmed_sighting: bool = False,
) -> TimelineDetectionItemOut:
    row: Detection = item["row"]
    return TimelineDetectionItemOut(
        id=row.id,
        person_id=row.person_id,
        case_ref_snapshot=row.case_ref_snapshot,
        camera_id=row.camera_id,
        camera_code_snapshot=item.get("camera_code_disp") or row.camera_code_snapshot,
        camera_name_snapshot=item.get("camera_name_disp") or row.camera_name_snapshot,
        camera_deleted=bool(item.get("camera_deleted", False)),
        facility_snapshot=row.facility_snapshot,
        location_path_snapshot=row.location_path_snapshot,
        source_mode=item["source_mode"],
        source_type=item["source_type"],
        source_label=item.get("source_label") or "Unknown source",
        processing_session_id=row.processing_session_id,
        event_time=to_utc_iso(item["raw_ev"]),
        first_seen_at=to_utc_iso(item["raw_first"]),
        last_seen_at=to_utc_iso(item["raw_last"]),
        adjusted_event_time=to_utc_iso(item["adj_ev"]),
        adjusted_first_seen_at=to_utc_iso(item["adj_first"]),
        adjusted_last_seen_at=to_utc_iso(item["adj_last"]),
        clock_offset_seconds=item["offset_seconds"],
        clock_note=item["clock_note"],
        clock_adjusted=item["clock_adjusted"],
        uncertainty_seconds=item["uncertainty_seconds"],
        uncertainty_start=to_utc_iso(item["u_start"]),
        uncertainty_end=to_utc_iso(item["u_end"]),
        order_uncertain=bool(item["order_uncertain"]),
        same_person_overlap=bool(item.get("same_person_overlap")),
        camera_relocated=bool(item.get("camera_relocated")),
        current_camera_location_path=item.get("current_camera_location_path"),
        video_pts_ms_first=row.video_pts_ms_first,
        video_pts_ms_last=row.video_pts_ms_last,
        timestamp_source=row.timestamp_source,
        similarity_score=round(float(row.similarity_score), 6),
        threshold_used=round(float(row.threshold_used), 6),
        ambiguous=bool(row.ambiguous),
        uncertain=bool(row.uncertain),
        track_conflict=bool(getattr(row, "track_conflict", False)),
        local_track_id=item["local_track_id"],
        local_track_scope_note=(
            "Within-camera session track only; never a person identity."
            if item["local_track_id"] is not None
            else None
        ),
        sighting_count=int(row.sighting_count),
        evidence_replacements=int(getattr(row, "evidence_replacements", 0) or 0),
        bbox_json=dict(getattr(row, "bbox_json", None) or {}),
        review_status=row.review_status,
        has_evidence=bool(
            row.media_id
            and row.media
            and row.media.is_active
            and getattr(row.media, "delete_state", "active") == "active"
            and getattr(row, "evidence_state", "active") == "active"
        ),
        is_first_sighting=is_first_sighting,
        is_last_confirmed_sighting=is_last_confirmed_sighting,
        evidence_url=f"/api/detections/{row.id}/evidence",
    )


def _record_throttled_timeline_audit(
    db: Session,
    *,
    actor: User,
    person: Person,
    status_filter: str,
    event_count: int,
    clock: Callable[[], float],
) -> None:
    now_mono = clock()
    key = (int(actor.id), int(person.id))
    should_record = False
    with _audit_lock:
        last_t = _timeline_audit_last.get(key)
        if last_t is None or (now_mono - last_t) >= _TIMELINE_AUDIT_THROTTLE_SECONDS:
            should_record = True
            _timeline_audit_last[key] = now_mono
            _timeline_audit_last.move_to_end(key)
            while len(_timeline_audit_last) > 512:
                _timeline_audit_last.popitem(last=False)
    if should_record:
        actor_id = int(actor.id)
        person_id_val = int(person.id)
        case_ref_val = person.case_ref

        def _audit_tx(session: Session) -> None:
            record_audit_log(
                session,
                user_id=actor_id,
                action="person_timeline_viewed",
                entity_type="person",
                entity_id=case_ref_val,
                details={
                    "person_id": person_id_val,
                    "status_filter": status_filter,
                    "events_returned": event_count,
                },
            )

        write_with_retry(db, _audit_tx, immediate=True)


def get_person_timeline_sync(
    db: Session,
    *,
    person_id: int,
    actor: User,
    settings: Settings,
    status_filter: Literal["confirmed_only", "confirmed_and_pending", "all"] = "confirmed_and_pending",
    from_ts: str | None = None,
    to_ts: str | None = None,
    camera_id: int | None = None,
    clock: Callable[[], float] = time.monotonic,
    record_audit: bool = True,
) -> PersonTimelineResponse:
    if status_filter not in _VALID_STATUS_FILTERS:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Invalid status_filter value.",
            {"status_filter": "Use confirmed_only, confirmed_and_pending, or all."},
        )

    dt_from = _parse_iso_utc(from_ts, field_name="from_ts")
    dt_to = _parse_iso_utc(to_ts, field_name="to_ts")

    person = db.scalar(
        select(Person)
        .options(joinedload(Person.embeddings).joinedload(FaceEmbedding.source_media))
        .where(Person.id == person_id)
    )
    if person is None:
        raise AppError(404, "PERSON_NOT_FOUND", "Enrolled person not found.")

    scope = load_camera_scope(db, actor)

    det_stmt = (
        select(Detection)
        .options(
            joinedload(Detection.media),
            joinedload(Detection.processing_session),
            joinedload(Detection.track_links).joinedload(TrackEvent.track),
        )
        .where(Detection.person_id == person_id)
        .order_by(Detection.id.asc())
    )
    if not scope.is_all:
        det_stmt = scope.filter(det_stmt, Detection.camera_id)
    all_dets = list(db.scalars(det_stmt).unique().all())

    cam_stmt = select(Camera).options(
        joinedload(Camera.location),
        joinedload(Camera.video_source).joinedload(VideoSource.upload_media),
    )
    if not scope.is_all:
        cam_stmt = scope.filter(cam_stmt, Camera.id)
    cams = list(db.scalars(cam_stmt).all())
    cam_map = {c.id: c for c in cams}
    facs = {f.id: f for f in db.scalars(select(Facility)).all()}
    all_locs = list(db.scalars(select(Location)).all())
    locs_by_fac: dict[int, dict[int, Location]] = defaultdict(dict)
    for loc in all_locs:
        locs_by_fac[loc.facility_id][loc.id] = loc

    cam_loc_paths: dict[int, tuple[str, str]] = {}
    for c in cams:
        if c.location is not None:
            f_row = facs.get(c.location.facility_id)
            f_name = f_row.name if f_row else "Unknown facility"
            l_path = build_location_path(c.location, locs_by_fac[c.location.facility_id], f_name)
        else:
            f_name = "Unknown facility"
            l_path = "Unknown location"
        cam_loc_paths[c.id] = (f_name, l_path)

    from app.services.analysis.settings_store import get_effective_review_policy

    eff_review_policy = get_effective_review_policy(db, settings)
    person_summary = _build_person_summary(person, all_dets, cam_map, review_policy=eff_review_policy)

    allowed_statuses = (
        {"verified"}
        if status_filter == "confirmed_only"
        else {"verified", "pending"}
        if status_filter == "confirmed_and_pending"
        else {"verified", "pending", "rejected"}
    )

    adjusted_all = [
        _adjust_event_times(
            d,
            cam_map.get(d.camera_id),
            current_cam_location_path=cam_loc_paths.get(d.camera_id, (None, None))[1],
        )
        for d in all_dets
    ]

    filtered: list[dict[str, Any]] = []
    for item in adjusted_all:
        row: Detection = item["row"]
        if row.review_status not in allowed_statuses:
            continue
        if camera_id is not None and row.camera_id != camera_id:
            continue
        adj_ev = item["adj_ev"]
        if adj_ev is not None:
            if dt_from is not None and adj_ev < dt_from:
                continue
            if dt_to is not None and adj_ev > dt_to:
                continue
        elif dt_from is not None or dt_to is not None:
            continue
        filtered.append(item)

    max_events = max(1, int(settings.TIMELINE_MAX_EVENTS))
    truncated = False
    truncation_message: str | None = None
    if len(filtered) > max_events:
        omitted = len(filtered) - max_events
        filtered.sort(
            key=lambda it: (
                it["adj_ev"] or _as_utc(it["row"].ingested_at) or datetime.min.replace(tzinfo=timezone.utc),
                it["row"].id,
            )
        )
        filtered = filtered[-max_events:]
        truncated = True
        truncation_message = (
            f"Timeline truncated to the latest {max_events} events ({omitted} older event(s) omitted). "
            "Narrow the date range or camera filter to view earlier sightings."
        )

    placed = [it for it in filtered if it["adj_ev"] is not None]
    unplaced = [it for it in filtered if it["adj_ev"] is None]
    placed.sort(key=lambda it: (it["adj_ev"], it["row"].id))
    unplaced.sort(key=lambda it: (_as_utc(it["row"].ingested_at) or datetime.min.replace(tzinfo=timezone.utc), it["row"].video_pts_ms_first or 0.0, it["row"].id))

    # Detect overlapping core sighting intervals (same_person_overlap) and uncertainty overlaps across distinct cameras
    has_order_uncertainty = False
    has_same_person_overlap = False
    for i in range(len(placed)):
        for j in range(i + 1, len(placed)):
            a = placed[i]
            b = placed[j]
            if a["row"].camera_id == b["row"].camera_id:
                continue
            if a["adj_first"] is not None and a["adj_last"] is not None and b["adj_first"] is not None and b["adj_last"] is not None:
                if max(a["adj_first"], b["adj_first"]) <= min(a["adj_last"], b["adj_last"]):
                    a["same_person_overlap"] = True
                    b["same_person_overlap"] = True
                    has_same_person_overlap = True
            if a["u_start"] is None or a["u_end"] is None or b["u_start"] is None or b["u_end"] is None:
                continue
            if a["u_end"] < b["u_start"]:
                if (b["u_start"] - a["u_end"]).total_seconds() > 120.0:
                    break
                continue
            if max(a["u_start"], b["u_start"]) <= min(a["u_end"], b["u_end"]):
                a["order_uncertain"] = True
                b["order_uncertain"] = True
                has_order_uncertainty = True

    first_sighting_id: int | None = None
    for it in placed:
        if it["row"].review_status != "rejected":
            first_sighting_id = it["row"].id
            break
    if first_sighting_id is None and placed:
        first_sighting_id = placed[0]["row"].id

    last_confirmed_id: int | None = None
    for it in reversed(placed):
        if it["row"].review_status == "verified":
            last_confirmed_id = it["row"].id
            break

    last_machine_matched_id: int | None = None
    for it in reversed(placed):
        if it["row"].review_status != "rejected":
            last_machine_matched_id = it["row"].id
            break

    first_sighting_out: TimelineDetectionItemOut | None = None
    last_confirmed_out: TimelineDetectionItemOut | None = None
    last_machine_matched_out: TimelineDetectionItemOut | None = None

    # Group consecutive placed sightings on same camera within continuous visit / 300s break
    visit_groups: list[list[dict[str, Any]]] = []
    for it in placed:
        if not visit_groups:
            visit_groups.append([it])
            continue
        prev_group = visit_groups[-1]
        prev_it = prev_group[-1]
        same_cam = prev_it["row"].camera_id == it["row"].camera_id
        same_track = (
            prev_it["local_track_id"] is not None
            and it["local_track_id"] is not None
            and prev_it["local_track_id"] == it["local_track_id"]
            and prev_it["row"].processing_session_id == it["row"].processing_session_id
        )
        gap_in_cam_s = (it["adj_first"] - prev_it["adj_last"]).total_seconds()
        if same_cam and (same_track or gap_in_cam_s <= 300.0):
            prev_group.append(it)
        else:
            visit_groups.append([it])

    visits_out: list[TimelineVisitOut] = []
    visit_bounds: list[tuple[datetime, datetime, int, str]] = []
    for idx, grp in enumerate(visit_groups, start=1):
        det_outs: list[TimelineDetectionItemOut] = []
        v_has_first = False
        v_has_last_conf = False
        for it in grp:
            is_fs = it["row"].id == first_sighting_id
            is_lc = it["row"].id == last_confirmed_id
            if is_fs:
                v_has_first = True
            if is_lc:
                v_has_last_conf = True
            dto = _to_timeline_detection_out(
                it,
                is_first_sighting=is_fs,
                is_last_confirmed_sighting=is_lc,
            )
            det_outs.append(dto)
            if is_fs:
                first_sighting_out = dto
            if is_lc:
                last_confirmed_out = dto
            if it["row"].id == last_machine_matched_id:
                last_machine_matched_out = dto

        first_it = grp[0]
        last_it = grp[-1]
        v_adj_first = min(it["adj_first"] for it in grp)
        v_adj_last = max(it["adj_last"] for it in grp)
        v_raw_first = min(it["raw_first"] for it in grp)
        v_raw_last = max(it["raw_last"] for it in grp)
        v_u_start = min(it["u_start"] for it in grp)
        v_u_end = max(it["u_end"] for it in grp)
        v_u_sec = max(float(it["uncertainty_seconds"] or 0.0) for it in grp)

        visits_out.append(
            TimelineVisitOut(
                visit_id=f"visit-{idx}",
                camera_id=first_it["row"].camera_id,
                camera_code=first_it.get("camera_code_disp") or first_it["row"].camera_code_snapshot,
                camera_name=first_it.get("camera_name_disp") or first_it["row"].camera_name_snapshot,
                camera_deleted=bool(first_it.get("camera_deleted", False)),
                facility_name=first_it["row"].facility_snapshot,
                location_path=first_it["row"].location_path_snapshot,
                source_type=first_it["source_type"],
                source_mode=first_it["source_mode"],
                source_label=first_it.get("source_label") or "Unknown source",
                first_seen_at=to_utc_iso(v_adj_first) or "",
                last_seen_at=to_utc_iso(v_adj_last) or "",
                raw_first_seen_at=to_utc_iso(v_raw_first) or "",
                raw_last_seen_at=to_utc_iso(v_raw_last) or "",
                duration_seconds=round(max(0.0, (v_adj_last - v_adj_first).total_seconds()), 2),
                clock_offset_seconds=first_it["offset_seconds"],
                clock_adjusted=first_it["clock_adjusted"],
                uncertainty_seconds=v_u_sec,
                uncertainty_start=to_utc_iso(v_u_start) or "",
                uncertainty_end=to_utc_iso(v_u_end) or "",
                order_uncertain=any(bool(it["order_uncertain"]) for it in grp),
                same_person_overlap=any(bool(it.get("same_person_overlap")) for it in grp),
                camera_relocated=any(bool(it.get("camera_relocated")) for it in grp),
                current_camera_location_path=first_it.get("current_camera_location_path"),
                sighting_count_sum=sum(int(it["row"].sighting_count) for it in grp),
                best_similarity_score=round(max(float(it["row"].similarity_score) for it in grp), 6),
                verified_count=sum(1 for it in grp if it["row"].review_status == "verified"),
                pending_count=sum(1 for it in grp if it["row"].review_status == "pending"),
                rejected_count=sum(1 for it in grp if it["row"].review_status == "rejected"),
                track_conflict=any(bool(getattr(it["row"], "track_conflict", False)) for it in grp),
                is_first_sighting=v_has_first,
                is_last_confirmed_sighting=v_has_last_conf,
                detections=det_outs,
            )
        )
        visit_bounds.append((v_adj_first, v_adj_last, first_it["row"].camera_id, first_it["row"].camera_code_snapshot))

    # Build chronological gaps with real per-camera processing coverage & unknown-clock session counts
    sess_stmt = select(ProcessingSession).order_by(ProcessingSession.started_at.desc())
    if not scope.is_all:
        sess_stmt = scope.filter(sess_stmt, ProcessingSession.camera_id)
    all_sessions = list(db.scalars(sess_stmt).all())
    unknown_clock_sessions_count = sum(1 for ps in all_sessions if bool(ps.recording_time_unknown))
    now_utc = utc_now()

    gaps_out: list[TimelineGapOut] = []
    for i in range(len(visit_bounds) - 1):
        _, g_start, from_cam_id, from_cam_code = visit_bounds[i]
        g_end, _, to_cam_id, to_cam_code = visit_bounds[i + 1]
        gap_s = (g_end - g_start).total_seconds()
        if gap_s <= 0.0:
            continue

        cov_rows: list[TimelineCameraCoverageOut] = []
        low_cov_cnt = 0
        for ps in all_sessions:
            if ps.recording_time_unknown:
                continue
            cam_obj = cam_map.get(ps.camera_id)
            if ps.source_mode == "RECORDED" and ps.recording_started_at is not None:
                ps_start = _as_utc(ps.recording_started_at)
                media_dur = (
                    cam_obj.video_source.upload_media.duration_seconds
                    if (
                        cam_obj is not None
                        and cam_obj.video_source is not None
                        and cam_obj.video_source.upload_media is not None
                        and cam_obj.video_source.upload_media.duration_seconds is not None
                    )
                    else None
                )
                if media_dur is not None and media_dur > 0:
                    dur_s = float(media_dur)
                else:
                    dur_s = max(1.0, float(ps.frames_sampled) / max(0.2, float(ps.sample_fps or 2.0)))
                ps_end = (ps_start + timedelta(seconds=dur_s)) if ps_start is not None else None
            else:
                ps_start = _as_utc(ps.started_at)
                ps_end = _as_utc(ps.ended_at) or now_utc
            if ps_start is None or ps_end is None:
                continue
            # Also apply camera clock offset when checking if RECORDED session overlapped timeline gap
            c_off_s = (
                int(getattr(cam_obj, "clock_offset_seconds", 0) or 0)
                if (cam_obj is not None and ps.source_mode == "RECORDED")
                else 0
            )
            c_off = timedelta(seconds=c_off_s)
            ps_adj_start = ps_start + c_off
            ps_adj_end = ps_end + c_off
            if ps_adj_start <= g_end and ps_adj_end >= g_start:
                cov = round(ps.frames_analyzed / ps.frames_sampled, 4) if ps.frames_sampled > 0 else 0.0
                is_low = bool(ps.analysis_enabled and ps.frames_sampled > 0 and cov < settings.COVERAGE_WARN)
                if is_low:
                    low_cov_cnt += 1
                _, loc_p = cam_loc_paths.get(ps.camera_id, ("Unknown facility", "Unknown location"))
                cov_rows.append(
                    TimelineCameraCoverageOut(
                        camera_id=ps.camera_id,
                        camera_code=cam_obj.camera_code if cam_obj else f"CAM-{ps.camera_id}",
                        camera_name=cam_obj.name if cam_obj else f"Camera {ps.camera_id}",
                        location_path=loc_p,
                        session_id=ps.id,
                        source_mode=ps.source_mode,
                        status=ps.status,
                        frames_sampled=int(ps.frames_sampled),
                        frames_analyzed=int(ps.frames_analyzed),
                        coverage=cov,
                        low_coverage=is_low,
                        clock_offset_seconds=c_off_s,
                    )
                )

        note_parts = [f"Unobserved interval of {round(gap_s, 1)}s; intermediate path unknown."]
        if unknown_clock_sessions_count > 0:
            note_parts.append(
                f"{unknown_clock_sessions_count} recorded session(s) have unknown clock times and may overlap this window."
            )

        gaps_out.append(
            TimelineGapOut(
                gap_id=f"gap-{i + 1}",
                label="Unknown",
                gap_start=to_utc_iso(g_start) or "",
                gap_end=to_utc_iso(g_end) or "",
                duration_seconds=round(gap_s, 2),
                from_camera_id=from_cam_id,
                from_camera_code=from_cam_code,
                to_camera_id=to_cam_id,
                to_camera_code=to_cam_code,
                note=" ".join(note_parts),
                camera_coverage=cov_rows,
                unknown_clock_sessions_count=unknown_clock_sessions_count,
                low_coverage_count=low_cov_cnt,
            )
        )

    unplaced_outs = [_to_timeline_detection_out(it) for it in unplaced]

    # Per-camera grouped breakdown across filtered events
    cam_groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for it in filtered:
        cam_groups[it["row"].camera_id].append(it)

    camera_records: list[TimelineCameraRecordOut] = []
    for cid, grp in cam_groups.items():
        first_row: Detection = grp[0]["row"]
        cam_obj = cam_map.get(cid)
        first_src_type = grp[0].get("source_type") or (cam_obj.source_type if cam_obj else None)
        first_src_mode = grp[0].get("source_mode") or (cam_obj.source_mode if cam_obj else None)
        _, cam_rec_src_label = derive_detection_source(first_src_type, first_src_mode)
        placed_times = [it["adj_ev"] for it in grp if it["adj_ev"] is not None]
        camera_records.append(
            TimelineCameraRecordOut(
                camera_id=cid,
                camera_code=grp[0].get("camera_code_disp") or first_row.camera_code_snapshot,
                camera_name=grp[0].get("camera_name_disp") or first_row.camera_name_snapshot,
                camera_deleted=bool(grp[0].get("camera_deleted", False)),
                facility_name=first_row.facility_snapshot,
                location_path=first_row.location_path_snapshot,
                source_type=first_src_type,
                source_mode=first_src_mode,
                source_label=cam_rec_src_label,
                clock_offset_seconds=int(getattr(cam_obj, "clock_offset_seconds", 0) or 0) if cam_obj else 0,
                clock_note=getattr(cam_obj, "clock_note", None) if cam_obj else None,
                event_count=len(grp),
                verified_count=sum(1 for it in grp if it["row"].review_status == "verified"),
                pending_count=sum(1 for it in grp if it["row"].review_status == "pending"),
                rejected_count=sum(1 for it in grp if it["row"].review_status == "rejected"),
                unplaced_count=sum(1 for it in grp if it["adj_ev"] is None),
                first_seen_at=to_utc_iso(min(placed_times)) if placed_times else None,
                last_seen_at=to_utc_iso(max(placed_times)) if placed_times else None,
                best_similarity_score=round(max(float(it["row"].similarity_score) for it in grp), 6),
            )
        )
    camera_records.sort(key=lambda r: (r.first_seen_at or "", r.camera_code))

    if record_audit:
        _record_throttled_timeline_audit(
            db,
            actor=actor,
            person=person,
            status_filter=status_filter,
            event_count=len(filtered),
            clock=clock,
        )

    from app.services.analysis.settings_store import get_effective_review_policy

    eff_review_policy = get_effective_review_policy(db, settings)
    if last_confirmed_out is None and filtered:
        if eff_review_policy == "off":
            last_confirmed_caption = "Off in demo mode; last detected sighting shown from machine matches."
        elif eff_review_policy == "uncertain_only":
            last_confirmed_caption = "Uncertain-match review active; routine hits detected automatically and uncertain matches triaged."
        elif eff_review_policy == "optional":
            last_confirmed_caption = "No human-verified sighting (review is optional in demo mode)"
        else:
            last_confirmed_caption = "No human-verified sighting yet."
    else:
        last_confirmed_caption = None

    return PersonTimelineResponse(
        person=person_summary,
        disclaimer=TIMELINE_DISCLAIMER,
        status_filter=status_filter,
        total_matching_events=len(filtered),
        confirmed_count=sum(1 for it in filtered if it["row"].review_status == "verified"),
        pending_count=sum(1 for it in filtered if it["row"].review_status == "pending"),
        rejected_count=sum(1 for it in filtered if it["row"].review_status == "rejected"),
        unplaced_count=len(unplaced_outs),
        track_conflict_count=sum(
            1 for it in filtered if bool(getattr(it["row"], "track_conflict", False))
        ),
        has_order_uncertainty=has_order_uncertainty,
        has_same_person_overlap=has_same_person_overlap,
        truncated=truncated,
        truncation_message=truncation_message,
        camera_scope_notice=CAMERA_SCOPE_NOTICE if not scope.is_all else None,
        first_sighting=first_sighting_out,
        last_confirmed_sighting=last_confirmed_out,
        last_machine_matched_event=last_machine_matched_out,
        review_policy=eff_review_policy,
        last_confirmed_caption=last_confirmed_caption,
        visits=visits_out,
        gaps=gaps_out,
        unplaced_events=unplaced_outs,
        camera_records=camera_records,
    )


def list_timeline_cameras_sync(db: Session, *, scope: Any = None) -> TimelineCamerasResponse:
    cam_stmt = (
        select(Camera)
        .options(joinedload(Camera.location))
        .where(Camera.deleted_at.is_(None))
        .order_by(Camera.id.asc())
    )
    det_stmt = select(Detection)
    sess_stmt = select(ProcessingSession)
    if scope is not None and not scope.is_all:
        cam_stmt = scope.filter(cam_stmt, Camera.id)
        det_stmt = scope.filter(det_stmt, Detection.camera_id)
        sess_stmt = scope.filter(sess_stmt, ProcessingSession.camera_id)
    cams = list(db.scalars(cam_stmt).all())
    facs = {f.id: f for f in db.scalars(select(Facility)).all()}
    all_locs = list(db.scalars(select(Location)).all())
    locs_by_fac: dict[int, dict[int, Location]] = defaultdict(dict)
    for loc in all_locs:
        locs_by_fac[loc.facility_id][loc.id] = loc

    dets = list(db.scalars(det_stmt).all())
    sessions = list(db.scalars(sess_stmt).all())

    dets_by_cam: dict[int, list[Detection]] = defaultdict(list)
    for d in dets:
        dets_by_cam[d.camera_id].append(d)
    sess_count_by_cam: dict[int, int] = defaultdict(int)
    for ps in sessions:
        sess_count_by_cam[ps.camera_id] += 1

    items: list[TimelineCameraSummaryItemOut] = []
    for c in cams:
        if c.location is not None:
            f_row = facs.get(c.location.facility_id)
            f_name = f_row.name if f_row else "Unknown facility"
            l_path = build_location_path(c.location, locs_by_fac[c.location.facility_id], f_name)
        else:
            f_name = "Unknown facility"
            l_path = "Unknown location"
        c_dets = dets_by_cam.get(c.id, [])
        offset_delta = timedelta(seconds=int(getattr(c, "clock_offset_seconds", 0) or 0))
        adj_times = [
            (_as_utc(d.event_time) + offset_delta) if _is_clock_offset_eligible(d.timestamp_source) else _as_utc(d.event_time)
            for d in c_dets
            if d.event_time is not None
        ]
        _, cam_src_label = derive_detection_source(c.source_type, c.source_mode)
        items.append(
            TimelineCameraSummaryItemOut(
                camera_id=c.id,
                camera_code=c.camera_code,
                camera_name=c.name,
                source_type=c.source_type,
                source_mode=c.source_mode,
                source_label=cam_src_label,
                status=c.status,
                location_path=l_path,
                facility_name=f_name,
                clock_offset_seconds=int(getattr(c, "clock_offset_seconds", 0) or 0),
                clock_note=getattr(c, "clock_note", None),
                total_detections=len(c_dets),
                verified_detections=sum(1 for d in c_dets if d.review_status == "verified"),
                pending_detections=sum(1 for d in c_dets if d.review_status == "pending"),
                rejected_detections=sum(1 for d in c_dets if d.review_status == "rejected"),
                sessions_count=sess_count_by_cam.get(c.id, 0),
                last_detection_at=to_utc_iso(max(adj_times)) if adj_times else None,
            )
        )

    return TimelineCamerasResponse(items=items, total=len(items))
