from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.config import Settings
from app.database.backend import begin_write as immediate_transaction
from app.database.base import to_utc_iso, utc_now
from app.errors import AppError
from app.models.camera import Camera, MediaObject
from app.models.facility import Facility, Location
from app.models.floor_plan import CameraPlacement, FloorPlan
from app.models.user import User
from app.services.audit_service import record_audit_log
from app.services.facility_service import build_location_path, is_location_same_or_descendant
from app.services.image_intake import ProcessedFloorPlanImage
from app.services.retention_service import purge_pending_media_sync
from app.storage import InvalidStorageKeyError, MediaStorageError, MediaStore, build_media_store

logger = logging.getLogger(__name__)

SAMPLE_MALL_SPEC: dict[str, Any] = {
    "facility_name": "Metro Grand Mall (Sample)",
    "facility_type": "mall",
    "address_label": "Sample Facility Topology",
    "floors": [
        {
            "filename": "mall_ground_floor.png",
            "location_name": "Ground Floor",
            "location_type": "floor",
            "plan_name": "Mall — Ground Floor",
            "boxes": [("Main Atrium", 80, 140, 500, 620), ("West Entrance", 520, 140, 920, 380), ("Security Desk", 520, 400, 920, 620)],
        },
        {
            "filename": "mall_first_floor.png",
            "location_name": "First Floor",
            "location_type": "floor",
            "plan_name": "Mall — First Floor",
            "boxes": [("Escalator Lobby", 80, 140, 450, 620), ("North Gallery", 470, 140, 920, 620)],
        },
        {
            "filename": "mall_second_floor.png",
            "location_name": "Second Floor",
            "location_type": "floor",
            "plan_name": "Mall — Second Floor",
            "boxes": [("Food Court", 80, 140, 600, 620), ("Cinema Concourse", 620, 140, 920, 620)],
        },
        {
            "filename": "mall_parking_area.png",
            "location_name": "Parking Area",
            "location_type": "area",
            "plan_name": "Mall — Parking Area",
            "boxes": [("Entry Ramp", 80, 140, 380, 620), ("Bay P1-P4", 400, 140, 920, 620)],
        },
    ],
}

SAMPLE_STATION_SPEC: dict[str, Any] = {
    "facility_name": "Central Railway Station (Sample)",
    "facility_type": "station",
    "address_label": "Sample Facility Topology",
    "floors": [
        {
            "filename": "station_entrance.png",
            "location_name": "Entrance",
            "location_type": "zone",
            "plan_name": "Station — Entrance",
            "boxes": [("Forecourt Gate", 80, 140, 480, 620), ("Bag Scan Checkpoint", 500, 140, 920, 620)],
        },
        {
            "filename": "station_ticket_counter.png",
            "location_name": "Ticket Counter",
            "location_type": "hall",
            "plan_name": "Station — Ticket Counter",
            "boxes": [("Booking Windows 1-8", 80, 140, 600, 620), ("Concourse Passage", 620, 140, 920, 620)],
        },
        {
            "filename": "station_waiting_hall.png",
            "location_name": "Waiting Hall",
            "location_type": "hall",
            "plan_name": "Station — Waiting Hall",
            "boxes": [("General Seating", 80, 140, 560, 620), ("Footbridge Access", 580, 140, 920, 620)],
        },
        {
            "filename": "station_platform_1.png",
            "location_name": "Platform 1",
            "location_type": "platform",
            "plan_name": "Station — Platform 1",
            "boxes": [("North Boarding Zone", 80, 180, 480, 560), ("South Boarding Zone", 500, 180, 920, 560)],
        },
        {
            "filename": "station_platform_2.png",
            "location_name": "Platform 2",
            "location_type": "platform",
            "plan_name": "Station — Platform 2",
            "boxes": [("North Boarding Zone", 80, 180, 480, 560), ("South Boarding Zone", 500, 180, 920, 560)],
        },
        {
            "filename": "station_platform_3.png",
            "location_name": "Platform 3",
            "location_type": "platform",
            "plan_name": "Station — Platform 3",
            "boxes": [("North Boarding Zone", 80, 180, 480, 560), ("South Boarding Zone", 500, 180, 920, 560)],
        },
    ],
}


def draw_sample_floorplan_png(title: str, boxes: list[tuple[str, int, int, int, int]], *, width: int = 1000, height: int = 700) -> bytes:
    """Render a clearly labelled 'SAMPLE SCHEMATIC - NOT A REAL FACILITY' floor-plan PNG."""
    import io

    img = Image.new("RGB", (width, height), (248, 250, 252))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()

    # Grid lines
    for gx in range(50, width, 50):
        draw.line([(gx, 80), (gx, height - 30)], fill=(226, 232, 240), width=1)
    for gy in range(80, height - 20, 50):
        draw.line([(40, gy), (width - 40, gy)], fill=(226, 232, 240), width=1)

    # Top caution header banner
    draw.rectangle([(0, 0), (width, 64)], fill=(254, 243, 199))
    draw.line([(0, 64), (width, 64)], fill=(217, 119, 6), width=2)
    draw.text((24, 16), f"SAMPLE SCHEMATIC - NOT A REAL FACILITY  |  {title}", fill=(120, 53, 15), font=font)
    draw.text((24, 38), "Admin-placed camera markers only. Coordinates are normalized (0..1).", fill=(146, 64, 14), font=font)

    # Outer floor border & schematic zone boxes
    draw.rectangle([(40, 84), (width - 40, height - 30)], outline=(71, 85, 105), width=3)
    for label, x0, y0, x1, y1 in boxes:
        draw.rectangle([(x0, y0), (x1, y1)], fill=(255, 255, 255), outline=(100, 116, 139), width=2)
        draw.text((x0 + 16, y0 + 16), label, fill=(30, 41, 59), font=font)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def create_sample_floorplans(
    *,
    out_dir: Path,
    db: Session | None = None,
    create_locations: bool = False,
    actor_user_id: int | None = None,
) -> dict[str, Any]:
    """Generate sample floor-plan PNGs into `out_dir` and optionally seed missing facility/location nodes."""
    target_dir = Path(out_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    files_written: list[str] = []
    locations_created: list[dict[str, Any]] = []

    for spec in (SAMPLE_MALL_SPEC, SAMPLE_STATION_SPEC):
        for floor in spec["floors"]:
            png_bytes = draw_sample_floorplan_png(floor["plan_name"], floor["boxes"])
            out_path = target_dir / floor["filename"]
            out_path.write_bytes(png_bytes)
            files_written.append(str(out_path))

    if create_locations:
        if db is None:
            raise ValueError("db session is required when create_locations=True")

        def _seed_tx(session: Session) -> list[dict[str, Any]]:
            created: list[dict[str, Any]] = []
            now = utc_now()
            for spec in (SAMPLE_MALL_SPEC, SAMPLE_STATION_SPEC):
                fac = session.scalar(select(Facility).where(Facility.name == spec["facility_name"]))
                if fac is None:
                    fac = Facility(
                        name=spec["facility_name"],
                        facility_type=spec["facility_type"],
                        address_label=spec["address_label"],
                        created_at=now,
                    )
                    session.add(fac)
                    session.flush()
                    created.append({"type": "facility", "id": fac.id, "name": fac.name})

                existing_locs = {
                    loc.name: loc
                    for loc in session.scalars(
                        select(Location).where(Location.facility_id == fac.id, Location.parent_id.is_(None))
                    ).all()
                }
                for floor in spec["floors"]:
                    if floor["location_name"] not in existing_locs:
                        loc = Location(
                            facility_id=fac.id,
                            parent_id=None,
                            name=floor["location_name"],
                            location_type=floor["location_type"],
                            is_active=True,
                            created_at=now,
                        )
                        session.add(loc)
                        session.flush()
                        created.append(
                            {"type": "location", "id": loc.id, "facility_id": fac.id, "name": loc.name}
                        )
            if created:
                record_audit_log(
                    session,
                    user_id=actor_user_id,
                    action="sample_locations_created",
                    entity_type="facility",
                    entity_id=None,
                    details={"created_count": len(created), "ids": [c["id"] for c in created]},
                )
            session.flush()
            return created

        locations_created = _seed_tx(db)
        db.commit()

    return {
        "output_dir": str(target_dir),
        "files_written": files_written,
        "locations_created": locations_created,
    }


def evaluate_placement_status(
    cam: Camera,
    placement: CameraPlacement | None,
    plan: FloorPlan | None,
    loc_map: dict[int, Location],
) -> dict[str, Any]:
    """Determine authoritative placement validity ('placed', 'unplaced', 'stale', 'plan_inactive')."""
    if placement is None or plan is None:
        return {
            "status": "unplaced",
            "floor_plan_id": None,
            "floor_plan_name": None,
            "x_norm": None,
            "y_norm": None,
            "note": None,
            "reason": None,
        }

    if not plan.is_active:
        return {
            "status": "plan_inactive",
            "floor_plan_id": plan.id,
            "floor_plan_name": plan.name,
            "x_norm": float(placement.x_norm),
            "y_norm": float(placement.y_norm),
            "note": placement.note,
            "reason": "Floor plan deactivated",
        }

    cam_loc = loc_map.get(cam.location_id)
    cam_fac_id = cam_loc.facility_id if cam_loc is not None else None
    if cam_fac_id != plan.facility_id or not is_location_same_or_descendant(
        cam.location_id, plan.location_id, loc_map
    ):
        return {
            "status": "stale",
            "floor_plan_id": plan.id,
            "floor_plan_name": plan.name,
            "x_norm": float(placement.x_norm),
            "y_norm": float(placement.y_norm),
            "note": placement.note,
            "reason": "camera location changed",
        }

    return {
        "status": "placed",
        "floor_plan_id": plan.id,
        "floor_plan_name": plan.name,
        "x_norm": float(placement.x_norm),
        "y_norm": float(placement.y_norm),
        "note": placement.note,
        "reason": None,
    }


def _load_location_tree_maps(db: Session) -> tuple[dict[int, Facility], dict[int, Location]]:
    fac_map = {f.id: f for f in db.scalars(select(Facility)).all()}
    loc_map = {loc.id: loc for loc in db.scalars(select(Location)).all()}
    return fac_map, loc_map


def _serialize_plan(
    plan: FloorPlan,
    *,
    fac_map: dict[int, Facility],
    loc_map: dict[int, Location],
) -> dict[str, Any]:
    fac = fac_map.get(plan.facility_id)
    loc = loc_map.get(plan.location_id)
    loc_path = (
        build_location_path(loc, loc_map, fac.name)
        if (loc is not None and fac is not None)
        else (loc.name if loc else f"Location #{plan.location_id}")
    )
    return {
        "id": plan.id,
        "facility_id": plan.facility_id,
        "facility_name": fac.name if fac else "",
        "location_id": plan.location_id,
        "location_name": loc.name if loc else "",
        "location_path": loc_path,
        "name": plan.name,
        "width_px": int(plan.width_px),
        "height_px": int(plan.height_px),
        "aspect_ratio": round(float(plan.width_px) / max(1.0, float(plan.height_px)), 6),
        "sort_order": int(plan.sort_order),
        "is_active": bool(plan.is_active),
        "image_url": f"/api/floor-plans/{plan.id}/image",
        "created_at": to_utc_iso(plan.created_at),
        "updated_at": to_utc_iso(plan.updated_at),
    }


def _effective_camera_status(cam: Camera, runtime: Any = None) -> str:
    if not cam.is_enabled:
        return "disabled"
    status = cam.status
    if runtime is not None and cam.source_type == "MOBILE" and cam.source_mode == "LIVE":
        summary = runtime.gateway.get_camera_summary(cam.id)
        st = (summary or {}).get("state")
        if st == "connected":
            return "online"
        if st == "connecting":
            return "connecting"
        if st == "reconnecting":
            return "offline"
    return status


def list_floor_plans_overview_sync(
    db: Session,
    *,
    facility_id: int | None = None,
    include_inactive: bool = True,
    runtime: Any = None,
    scope: Any = None,
) -> dict[str, Any]:
    fac_map, loc_map = _load_location_tree_maps(db)
    plan_stmt = select(FloorPlan).order_by(FloorPlan.sort_order.asc(), FloorPlan.id.asc())
    if facility_id is not None:
        plan_stmt = plan_stmt.where(FloorPlan.facility_id == facility_id)
    if not include_inactive:
        plan_stmt = plan_stmt.where(FloorPlan.is_active.is_(True))

    plans = list(db.scalars(plan_stmt).all())
    all_plans_by_id = {p.id: p for p in db.scalars(select(FloorPlan)).all()}
    placements = list(db.scalars(select(CameraPlacement).order_by(CameraPlacement.camera_id.asc())).all())
    placement_by_cam = {pl.camera_id: pl for pl in placements}
    cameras = list(
        db.scalars(select(Camera).options(joinedload(Camera.location)).order_by(Camera.id.asc())).all()
    )
    if scope is not None and not scope.is_all:
        cameras = [c for c in cameras if scope.allows(c.id)]
        allowed_fac_ids = {
            loc_map[c.location_id].facility_id
            for c in cameras
            if c.location_id in loc_map
        }
        plans = [p for p in plans if p.facility_id in allowed_fac_ids]

    markers_by_plan: dict[int, list[dict[str, Any]]] = {p.id: [] for p in plans}
    unplaced_cameras: list[dict[str, Any]] = []
    stale_placements: list[dict[str, Any]] = []

    for cam in cameras:
        cam_loc = loc_map.get(cam.location_id)
        if facility_id is not None and (cam_loc is None or cam_loc.facility_id != facility_id):
            continue
        fac = fac_map.get(cam_loc.facility_id) if cam_loc else None
        cam_loc_path = (
            build_location_path(cam_loc, loc_map, fac.name) if (cam_loc and fac) else ""
        )
        eff_status = _effective_camera_status(cam, runtime)
        pl = placement_by_cam.get(cam.id)
        plan = all_plans_by_id.get(pl.floor_plan_id) if pl is not None else None
        eval_info = evaluate_placement_status(cam, pl, plan, loc_map)

        cam_brief = {
            "camera_id": cam.id,
            "camera_code": cam.camera_code,
            "name": cam.name,
            "source_type": cam.source_type,
            "source_mode": cam.source_mode,
            "is_enabled": bool(cam.is_enabled),
            "status": eff_status,
            "facility_id": cam_loc.facility_id if cam_loc else None,
            "location_id": cam.location_id,
            "location_path": cam_loc_path,
        }

        if eval_info["status"] == "placed" and plan is not None and pl is not None:
            if plan.id in markers_by_plan:
                markers_by_plan[plan.id].append(
                    {
                        **cam_brief,
                        "placement_id": pl.id,
                        "floor_plan_id": plan.id,
                        "x_norm": float(pl.x_norm),
                        "y_norm": float(pl.y_norm),
                        "note": pl.note,
                        "placed_at": to_utc_iso(pl.placed_at),
                    }
                )
        elif eval_info["status"] == "stale" and pl is not None and plan is not None:
            stale_placements.append(
                {
                    **cam_brief,
                    "placement_id": pl.id,
                    "floor_plan_id": plan.id,
                    "floor_plan_name": plan.name,
                    "floor_plan_location_id": plan.location_id,
                    "x_norm": float(pl.x_norm),
                    "y_norm": float(pl.y_norm),
                    "note": pl.note,
                    "reason": eval_info["reason"],
                }
            )
        else:
            eligible_plan_ids = [
                p.id
                for p in plans
                if p.is_active
                and cam_loc is not None
                and cam_loc.facility_id == p.facility_id
                and is_location_same_or_descendant(cam.location_id, p.location_id, loc_map)
            ]
            unplaced_cameras.append(
                {
                    **cam_brief,
                    "placement_status": eval_info["status"],
                    "reason": eval_info["reason"],
                    "eligible_floor_plan_ids": eligible_plan_ids,
                }
            )

    serialized_plans = []
    for plan in plans:
        p_dict = _serialize_plan(plan, fac_map=fac_map, loc_map=loc_map)
        p_dict["markers"] = markers_by_plan.get(plan.id, []) if plan.is_active else []
        p_dict["marker_count"] = len(p_dict["markers"])
        serialized_plans.append(p_dict)

    return {
        "plans": serialized_plans,
        "unplaced_cameras": unplaced_cameras,
        "stale_placements": stale_placements,
    }


def upload_floor_plan_sync(
    db: Session,
    *,
    facility_id: int,
    location_id: int,
    name: str,
    image: ProcessedFloorPlanImage,
    sort_order: int = 0,
    replace_active: bool = False,
    actor: User,
    settings: Settings,
    store: MediaStore | None = None,
) -> dict[str, Any]:
    if actor.role != "admin":
        raise AppError(403, "FORBIDDEN", "Only administrators can upload floor plans.")
    clean_name = (name or "").strip()
    if len(clean_name) < 2 or len(clean_name) > 120:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Floor plan name must be between 2 and 120 characters.",
            {"name": "Must be between 2 and 120 characters."},
        )

    loc = db.get(Location, location_id)
    fac = db.get(Facility, facility_id)
    if fac is None:
        raise AppError(404, "FACILITY_NOT_FOUND", "Facility not found.")
    if loc is None or loc.facility_id != fac.id:
        raise AppError(
            422,
            "INVALID_LOCATION",
            "Selected location does not belong to the chosen facility.",
            {"location_id": "Location must belong to the selected facility."},
        )
    if not loc.is_active:
        raise AppError(422, "INACTIVE_LOCATION", "Cannot create a floor plan on an inactive location.")

    media_store = store or build_media_store(settings)
    stored = media_store.put_bytes("floor_plan", image.image_bytes, ext=image.ext)

    def _tx(session: Session) -> FloorPlan:
        now = utc_now()
        existing_active = session.scalar(
            select(FloorPlan).where(FloorPlan.location_id == location_id, FloorPlan.is_active.is_(True))
        )
        if existing_active is not None:
            if not replace_active:
                raise AppError(
                    409,
                    "FLOOR_PLAN_EXISTS",
                    "An active floor plan already exists for this location. Replace or deactivate it first.",
                    {"location_id": "An active floor plan already exists for this location."},
                )
            existing_active.is_active = False
            existing_active.updated_at = now
            session.flush()

        mo = MediaObject(
            storage_key=stored.storage_key,
            media_type="floor_plan",
            mime_type=image.mime_type,
            size_bytes=stored.size_bytes,
            checksum=image.sha256,
            original_filename=None,
            duration_seconds=None,
            is_encrypted=False,
            is_active=True,
            delete_state="active",
            created_at=now,
        )
        session.add(mo)
        session.flush()

        fp = FloorPlan(
            facility_id=facility_id,
            location_id=location_id,
            name=clean_name,
            media_id=mo.id,
            width_px=int(image.width),
            height_px=int(image.height),
            sort_order=int(sort_order),
            is_active=True,
            created_by=actor.id,
            created_at=now,
            updated_at=now,
        )
        session.add(fp)
        session.flush()

        record_audit_log(
            session,
            user_id=actor.id,
            action="floor_plan_created",
            entity_type="floor_plan",
            entity_id=fp.id,
            details={
                "facility_id": facility_id,
                "location_id": location_id,
                "width_px": fp.width_px,
                "height_px": fp.height_px,
                "replaced": bool(existing_active is not None),
            },
        )
        session.flush()
        return fp

    try:
        fp = immediate_transaction_write(db, _tx)
    except Exception:
        try:
            media_store.delete("floor_plan", stored.storage_key)
        except OSError:
            pass
        raise

    fac_map, loc_map = _load_location_tree_maps(db)
    return {**_serialize_plan(fp, fac_map=fac_map, loc_map=loc_map), "markers": [], "marker_count": 0}


def immediate_transaction_write(db: Session, fn: Any) -> Any:
    from app.database.backend import write_with_retry

    return write_with_retry(db, fn, immediate=True)


def replace_floor_plan_image_sync(
    db: Session,
    *,
    plan_id: int,
    image: ProcessedFloorPlanImage,
    actor: User,
    settings: Settings,
    store: MediaStore | None = None,
) -> dict[str, Any]:
    if actor.role != "admin":
        raise AppError(403, "FORBIDDEN", "Only administrators can replace floor plan images.")

    media_store = store or build_media_store(settings)
    stored = media_store.put_bytes("floor_plan", image.image_bytes, ext=image.ext)
    old_media_id: int | None = None

    def _tx(session: Session) -> FloorPlan:
        nonlocal old_media_id
        fp = session.get(FloorPlan, plan_id)
        if fp is None:
            raise AppError(404, "FLOOR_PLAN_NOT_FOUND", "Floor plan not found.")

        now = utc_now()
        old_media_id = fp.media_id
        new_mo = MediaObject(
            storage_key=stored.storage_key,
            media_type="floor_plan",
            mime_type=image.mime_type,
            size_bytes=stored.size_bytes,
            checksum=image.sha256,
            original_filename=None,
            duration_seconds=None,
            is_encrypted=False,
            is_active=True,
            delete_state="active",
            created_at=now,
        )
        session.add(new_mo)
        session.flush()

        fp.media_id = new_mo.id
        fp.width_px = int(image.width)
        fp.height_px = int(image.height)
        fp.updated_at = now
        session.flush()

        if old_media_id is not None:
            old_mo = session.get(MediaObject, old_media_id)
            if old_mo is not None:
                old_mo.delete_state = "pending"
                old_mo.is_active = False
                old_mo.deleted_at = now
                old_mo.purge_reason = "floor_plan_replaced"

        record_audit_log(
            session,
            user_id=actor.id,
            action="floor_plan_image_replaced",
            entity_type="floor_plan",
            entity_id=fp.id,
            details={"width_px": fp.width_px, "height_px": fp.height_px},
        )
        session.flush()
        return fp

    try:
        fp = immediate_transaction_write(db, _tx)
    except Exception:
        try:
            media_store.delete("floor_plan", stored.storage_key)
        except OSError:
            pass
        raise

    if old_media_id is not None:
        try:
            purge_pending_media_sync(db, media_store, media_ids=[old_media_id])
        except Exception:
            logger.warning("Pending cleanup for old floor_plan media_id=%s deferred", old_media_id)

    fac_map, loc_map = _load_location_tree_maps(db)
    return _serialize_plan(fp, fac_map=fac_map, loc_map=loc_map)


def update_floor_plan_sync(
    db: Session,
    *,
    plan_id: int,
    name: str | None = None,
    sort_order: int | None = None,
    is_active: bool | None = None,
    actor: User,
) -> dict[str, Any]:
    if actor.role != "admin":
        raise AppError(403, "FORBIDDEN", "Only administrators can modify floor plans.")

    def _tx(session: Session) -> FloorPlan:
        fp = session.get(FloorPlan, plan_id)
        if fp is None:
            raise AppError(404, "FLOOR_PLAN_NOT_FOUND", "Floor plan not found.")

        now = utc_now()
        if name is not None:
            clean = name.strip()
            if len(clean) < 2 or len(clean) > 120:
                raise AppError(422, "VALIDATION_ERROR", "Name must be 2-120 characters.", {"name": "Invalid length."})
            fp.name = clean
        if sort_order is not None:
            fp.sort_order = int(sort_order)
        if is_active is not None:
            target_active = bool(is_active)
            if target_active and not fp.is_active:
                other = session.scalar(
                    select(FloorPlan).where(
                        FloorPlan.location_id == fp.location_id,
                        FloorPlan.is_active.is_(True),
                        FloorPlan.id != fp.id,
                    )
                )
                if other is not None:
                    raise AppError(
                        409,
                        "FLOOR_PLAN_EXISTS",
                        "Another floor plan is already active for this location. Deactivate it first.",
                    )
            fp.is_active = target_active

        fp.updated_at = now
        record_audit_log(
            session,
            user_id=actor.id,
            action="floor_plan_updated",
            entity_type="floor_plan",
            entity_id=fp.id,
            details={"is_active": fp.is_active, "sort_order": fp.sort_order},
        )
        session.flush()
        return fp

    fp = immediate_transaction_write(db, _tx)
    fac_map, loc_map = _load_location_tree_maps(db)
    return _serialize_plan(fp, fac_map=fac_map, loc_map=loc_map)


def place_camera_sync(
    db: Session,
    *,
    camera_id: int,
    floor_plan_id: int,
    x_norm: float,
    y_norm: float,
    note: str | None = None,
    actor: User,
) -> dict[str, Any]:
    if actor.role != "admin":
        raise AppError(403, "FORBIDDEN", "Only administrators can place or move camera markers.")
    if not (0.0 <= float(x_norm) <= 1.0) or not (0.0 <= float(y_norm) <= 1.0):
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Coordinates must be normalized between 0.0 and 1.0.",
            {"x_norm": "0.0..1.0 required", "y_norm": "0.0..1.0 required"},
        )
    cleaned_note = (note or "").strip() or None
    if cleaned_note is not None and len(cleaned_note) > 100:
        raise AppError(
            422,
            "VALIDATION_ERROR",
            "Placement note must be at most 100 characters.",
            {"note": "Maximum 100 characters."},
        )

    def _tx(session: Session) -> tuple[CameraPlacement, FloorPlan, Camera]:
        plan = session.get(FloorPlan, floor_plan_id)
        if plan is None:
            raise AppError(404, "FLOOR_PLAN_NOT_FOUND", "Floor plan not found.")
        if not plan.is_active:
            raise AppError(409, "FLOOR_PLAN_INACTIVE", "Cannot place a camera on an inactive floor plan.")

        cam = session.get(Camera, camera_id)
        if cam is None:
            raise AppError(404, "CAMERA_NOT_FOUND", "Camera not found.")

        locs = {loc.id: loc for loc in session.scalars(select(Location)).all()}
        cam_loc = locs.get(cam.location_id)
        if cam_loc is None or cam_loc.facility_id != plan.facility_id:
            raise AppError(
                422,
                "INVALID_PLACEMENT_LOCATION",
                "Camera belongs to a different facility than this floor plan.",
                {"camera_id": "Facility mismatch between camera and floor plan."},
            )
        if not is_location_same_or_descendant(cam.location_id, plan.location_id, locs):
            raise AppError(
                422,
                "INVALID_PLACEMENT_LOCATION",
                "Camera's registered location is outside this floor plan's location subtree.",
                {"camera_id": "Camera must be in the floor plan location or one of its child areas."},
            )

        now = utc_now()
        pl = session.scalar(select(CameraPlacement).where(CameraPlacement.camera_id == camera_id))
        if pl is None:
            pl = CameraPlacement(
                camera_id=camera_id,
                floor_plan_id=floor_plan_id,
                x_norm=round(float(x_norm), 6),
                y_norm=round(float(y_norm), 6),
                note=cleaned_note,
                placed_by=actor.id,
                placed_at=now,
            )
            session.add(pl)
        else:
            pl.floor_plan_id = floor_plan_id
            pl.x_norm = round(float(x_norm), 6)
            pl.y_norm = round(float(y_norm), 6)
            pl.note = cleaned_note
            pl.placed_by = actor.id
            pl.placed_at = now

        session.flush()
        record_audit_log(
            session,
            user_id=actor.id,
            action="camera_placed",
            entity_type="camera",
            entity_id=camera_id,
            details={
                "floor_plan_id": floor_plan_id,
                "x_norm": pl.x_norm,
                "y_norm": pl.y_norm,
            },
        )
        session.flush()
        return pl, plan, cam

    pl, plan, cam = immediate_transaction_write(db, _tx)
    return {
        "placement_id": pl.id,
        "camera_id": cam.id,
        "camera_code": cam.camera_code,
        "floor_plan_id": plan.id,
        "floor_plan_name": plan.name,
        "x_norm": float(pl.x_norm),
        "y_norm": float(pl.y_norm),
        "note": pl.note,
        "status": "placed",
        "placed_at": to_utc_iso(pl.placed_at),
    }


def remove_camera_placement_sync(
    db: Session,
    *,
    camera_id: int,
    actor: User,
) -> dict[str, Any]:
    if actor.role != "admin":
        raise AppError(403, "FORBIDDEN", "Only administrators can remove camera placements.")

    def _tx(session: Session) -> bool:
        cam = session.get(Camera, camera_id)
        if cam is None:
            raise AppError(404, "CAMERA_NOT_FOUND", "Camera not found.")
        res = session.execute(delete(CameraPlacement).where(CameraPlacement.camera_id == camera_id))
        removed = int(res.rowcount or 0) > 0
        if removed:
            record_audit_log(
                session,
                user_id=actor.id,
                action="camera_placement_removed",
                entity_type="camera",
                entity_id=camera_id,
                details={"camera_id": camera_id},
            )
        session.flush()
        return removed

    removed = immediate_transaction_write(db, _tx)
    return {"camera_id": camera_id, "removed": removed}


def get_floor_plan_image_bytes_sync(
    db: Session,
    *,
    plan_id: int,
    settings: Settings,
    store: MediaStore | None = None,
    scope: Any = None,
) -> tuple[bytes, str]:
    fp = db.scalar(select(FloorPlan).options(joinedload(FloorPlan.media)).where(FloorPlan.id == plan_id))
    if fp is None:
        raise AppError(404, "FLOOR_PLAN_NOT_FOUND", "Floor plan not found.")
    if scope is not None and not scope.is_all:
        fac_cam_ids = list(
            db.scalars(
                select(Camera.id)
                .join(Location, Camera.location_id == Location.id)
                .where(Location.facility_id == fp.facility_id)
            ).all()
        )
        if not any(scope.allows(cid) for cid in fac_cam_ids):
            raise AppError(404, "FLOOR_PLAN_NOT_FOUND", "Floor plan not found.")
    mo = fp.media
    if mo is None or mo.delete_state != "active" or not mo.is_active:
        raise AppError(404, "MEDIA_MISSING", "Floor plan image is missing or inactive.")
    media_store = store or build_media_store(settings)
    try:
        raw = media_store.get_bytes("floor_plan", mo.storage_key)
    except (FileNotFoundError, InvalidStorageKeyError, MediaStorageError) as exc:
        raise AppError(404, "MEDIA_MISSING", "Floor plan image file is missing from storage.") from exc
    return raw, mo.mime_type or "image/png"
