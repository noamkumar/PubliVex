from __future__ import annotations

from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.access import CameraScope
from app.database.backend import write_with_retry
from app.database.base import to_utc_iso
from app.errors import AppError
from app.models.camera import Camera
from app.models.facility import Facility, Location
from app.models.user import User
from app.schemas.facility import FacilityCreate, FacilityOut, FacilityUpdate, LocationCreate, LocationNode, LocationUpdate
from app.services.audit_service import record_audit_log

MAX_LOCATION_DEPTH = 5


def build_location_path(location: Location, locations_by_id: dict[int, Location], facility_name: str) -> str:
    parts: list[str] = []
    seen: set[int] = set()
    curr: Location | None = location
    while curr is not None and curr.id not in seen:
        seen.add(curr.id)
        parts.append(curr.name)
        curr = locations_by_id.get(curr.parent_id) if curr.parent_id is not None else None
    parts.reverse()
    return " / ".join([facility_name, *parts])


def is_location_same_or_descendant(
    location_id: int | None,
    ancestor_id: int | None,
    locations_by_id: dict[int, Location],
) -> bool:
    """Return True iff location_id equals ancestor_id or has ancestor_id in its parent chain."""
    if location_id is None or ancestor_id is None:
        return False
    seen: set[int] = set()
    curr_id: int | None = int(location_id)
    target_id = int(ancestor_id)
    while curr_id is not None and curr_id not in seen:
        if curr_id == target_id:
            return True
        seen.add(curr_id)
        node = locations_by_id.get(curr_id)
        curr_id = node.parent_id if node is not None else None
    return False


def _get_node_depth(parent_id: int | None, locations_by_id: dict[int, Location]) -> int:
    depth = 1
    seen: set[int] = set()
    curr_id = parent_id
    while curr_id is not None:
        if curr_id in seen:
            break
        seen.add(curr_id)
        depth += 1
        parent = locations_by_id.get(curr_id)
        curr_id = parent.parent_id if parent else None
    return depth


def _max_subtree_height(node_id: int, children_map: dict[int | None, list[Location]]) -> int:
    children = children_map.get(node_id, [])
    if not children:
        return 1
    return 1 + max(_max_subtree_height(child.id, children_map) for child in children)


def _collect_descendant_ids(root_id: int, children_map: dict[int | None, list[Location]]) -> set[int]:
    result: set[int] = {root_id}
    stack = [root_id]
    while stack:
        curr = stack.pop()
        for child in children_map.get(curr, []):
            if child.id not in result:
                result.add(child.id)
                stack.append(child.id)
    return result


def serialize_facility_tree(db: Session, facility: Facility) -> FacilityOut:
    locs = list(
        db.scalars(
            select(Location).where(Location.facility_id == facility.id).order_by(Location.id.asc())
        ).all()
    )
    by_id = {loc.id: loc for loc in locs}
    children_map: dict[int | None, list[Location]] = defaultdict(list)
    for loc in locs:
        children_map[loc.parent_id].append(loc)

    def build_node(loc: Location) -> LocationNode:
        return LocationNode(
            id=loc.id,
            facility_id=loc.facility_id,
            parent_id=loc.parent_id,
            name=loc.name,
            location_type=loc.location_type,
            map_x=loc.map_x,
            map_y=loc.map_y,
            is_active=loc.is_active,
            path=build_location_path(loc, by_id, facility.name),
            created_at=to_utc_iso(loc.created_at) or "",
            children=[build_node(child) for child in children_map.get(loc.id, [])],
        )

    roots = [build_node(loc) for loc in children_map.get(None, [])]
    return FacilityOut(
        id=facility.id,
        name=facility.name,
        facility_type=facility.facility_type,
        address_label=facility.address_label,
        created_at=to_utc_iso(facility.created_at) or "",
        locations=roots,
    )


def list_facilities(db: Session, *, scope: CameraScope | None = None) -> list[FacilityOut]:
    facilities = list(db.scalars(select(Facility).order_by(Facility.id.asc())).all())
    if scope is not None and not scope.is_all:
        if not scope.allowed_camera_ids:
            return []
        allowed_fac_ids = set(
            int(fid)
            for fid in db.scalars(
                select(func.distinct(Location.facility_id))
                .join(Camera, Camera.location_id == Location.id)
                .where(Camera.id.in_(sorted(scope.allowed_camera_ids)))
            ).all()
        )
        facilities = [f for f in facilities if f.id in allowed_fac_ids]
    return [serialize_facility_tree(db, fac) for fac in facilities]


def create_facility(db: Session, payload: FacilityCreate, actor: User) -> FacilityOut:
    actor_id = actor.id

    def _tx(session: Session) -> FacilityOut:
        dup = session.scalar(select(Facility).where(func.lower(Facility.name) == payload.name.lower()))
        if dup:
            raise AppError(
                409,
                "DUPLICATE_FACILITY",
                f'Facility "{payload.name}" already exists.',
                {"name": f'Facility "{payload.name}" already exists.'},
            )

        fac = Facility(
            name=payload.name,
            facility_type=payload.facility_type,
            address_label=payload.address_label.strip() if payload.address_label else None,
        )
        session.add(fac)
        session.flush()
        session.refresh(fac)
        record_audit_log(
            session,
            user_id=actor_id,
            action="FACILITY_CREATED",
            entity_type="facility",
            entity_id=fac.id,
            details={"name": fac.name, "facility_type": fac.facility_type},
        )
        return serialize_facility_tree(session, fac)

    return write_with_retry(db, _tx, immediate=True)


def update_facility(db: Session, facility_id: int, payload: FacilityUpdate, actor: User) -> FacilityOut:
    actor_id = actor.id

    def _tx(session: Session) -> FacilityOut:
        fac = session.scalar(select(Facility).where(Facility.id == facility_id))
        if not fac:
            raise AppError(404, "FACILITY_NOT_FOUND", "Facility not found.")

        if payload.name is not None:
            dup = session.scalar(
                select(Facility).where(func.lower(Facility.name) == payload.name.lower(), Facility.id != facility_id)
            )
            if dup:
                raise AppError(
                    409,
                    "DUPLICATE_FACILITY",
                    f'Facility "{payload.name}" already exists.',
                    {"name": f'Facility "{payload.name}" already exists.'},
                )
            fac.name = payload.name

        if payload.facility_type is not None:
            fac.facility_type = payload.facility_type
        if payload.address_label is not None:
            fac.address_label = payload.address_label.strip() or None

        session.flush()
        session.refresh(fac)
        record_audit_log(
            session,
            user_id=actor_id,
            action="FACILITY_UPDATED",
            entity_type="facility",
            entity_id=fac.id,
            details={"name": fac.name, "facility_type": fac.facility_type},
        )
        return serialize_facility_tree(session, fac)

    return write_with_retry(db, _tx, immediate=True)


def create_location(db: Session, facility_id: int, payload: LocationCreate, actor: User) -> LocationNode:
    actor_id = actor.id

    def _tx(session: Session) -> LocationNode:
        fac = session.scalar(select(Facility).where(Facility.id == facility_id))
        if not fac:
            raise AppError(404, "FACILITY_NOT_FOUND", "Facility not found.")

        locs = list(session.scalars(select(Location).where(Location.facility_id == facility_id)).all())
        by_id = {loc.id: loc for loc in locs}

        if payload.parent_id is not None:
            parent = session.scalar(select(Location).where(Location.id == payload.parent_id))
            if not parent:
                raise AppError(
                    422,
                    "INVALID_PARENT_LOCATION",
                    "Parent location does not exist.",
                    {"parent_id": "Parent location does not exist."},
                )
            if parent.facility_id != facility_id:
                raise AppError(
                    422,
                    "CROSS_FACILITY_PARENT",
                    "Parent location must belong to the same facility.",
                    {"parent_id": "Parent location belongs to a different facility."},
                )
            depth = _get_node_depth(parent.id, by_id)
            if depth > MAX_LOCATION_DEPTH:
                raise AppError(
                    422,
                    "MAX_DEPTH_EXCEEDED",
                    f"Location hierarchy cannot exceed depth {MAX_LOCATION_DEPTH}.",
                    {"parent_id": f"Maximum hierarchy depth is {MAX_LOCATION_DEPTH}."},
                )

        loc = Location(
            facility_id=facility_id,
            parent_id=payload.parent_id,
            name=payload.name,
            location_type=payload.location_type,
            map_x=payload.map_x,
            map_y=payload.map_y,
            is_active=True,
        )
        session.add(loc)
        session.flush()
        session.refresh(loc)
        by_id[loc.id] = loc

        record_audit_log(
            session,
            user_id=actor_id,
            action="LOCATION_CREATED",
            entity_type="location",
            entity_id=loc.id,
            details={"facility_id": facility_id, "name": loc.name, "location_type": loc.location_type},
        )

        return LocationNode(
            id=loc.id,
            facility_id=loc.facility_id,
            parent_id=loc.parent_id,
            name=loc.name,
            location_type=loc.location_type,
            map_x=loc.map_x,
            map_y=loc.map_y,
            is_active=loc.is_active,
            path=build_location_path(loc, by_id, fac.name),
            created_at=to_utc_iso(loc.created_at) or "",
            children=[],
        )

    return write_with_retry(db, _tx, immediate=True)


def update_location(db: Session, location_id: int, payload: LocationUpdate, actor: User) -> LocationNode:
    actor_id = actor.id

    def _tx(session: Session) -> LocationNode:
        loc = session.scalar(select(Location).where(Location.id == location_id))
        if not loc:
            raise AppError(404, "LOCATION_NOT_FOUND", "Location not found.")

        fac = session.scalar(select(Facility).where(Facility.id == loc.facility_id))
        assert fac is not None

        locs = list(session.scalars(select(Location).where(Location.facility_id == loc.facility_id)).all())
        by_id = {item.id: item for item in locs}
        children_map: dict[int | None, list[Location]] = defaultdict(list)
        for item in locs:
            children_map[item.parent_id].append(item)

        if payload.clear_parent:
            loc.parent_id = None
        elif payload.parent_id is not None and payload.parent_id != loc.parent_id:
            if payload.parent_id == loc.id:
                raise AppError(
                    422,
                    "LOCATION_CYCLE",
                    "A location cannot be its own parent.",
                    {"parent_id": "Cycle detected: location cannot be its own parent."},
                )
            parent = session.scalar(select(Location).where(Location.id == payload.parent_id))
            if not parent:
                raise AppError(
                    422,
                    "INVALID_PARENT_LOCATION",
                    "Parent location does not exist.",
                    {"parent_id": "Parent location does not exist."},
                )
            if parent.facility_id != loc.facility_id:
                raise AppError(
                    422,
                    "CROSS_FACILITY_PARENT",
                    "Parent location must belong to the same facility.",
                    {"parent_id": "Parent location belongs to a different facility."},
                )
            descendants = _collect_descendant_ids(loc.id, children_map)
            if parent.id in descendants:
                raise AppError(
                    422,
                    "LOCATION_CYCLE",
                    "Cannot move a location under one of its descendants.",
                    {"parent_id": "Cycle detected in location hierarchy."},
                )
            new_base_depth = _get_node_depth(parent.id, by_id) - 1
            subtree_height = _max_subtree_height(loc.id, children_map)
            if new_base_depth + subtree_height > MAX_LOCATION_DEPTH:
                raise AppError(
                    422,
                    "MAX_DEPTH_EXCEEDED",
                    f"Moving this subtree would exceed maximum hierarchy depth {MAX_LOCATION_DEPTH}.",
                    {"parent_id": f"Maximum hierarchy depth is {MAX_LOCATION_DEPTH}."},
                )
            loc.parent_id = parent.id

        if payload.name is not None:
            loc.name = payload.name
        if payload.location_type is not None:
            loc.location_type = payload.location_type
        if payload.map_x is not None:
            loc.map_x = payload.map_x
        if payload.map_y is not None:
            loc.map_y = payload.map_y

        if payload.is_active is not None:
            if not payload.is_active:
                subtree_ids = _collect_descendant_ids(loc.id, children_map)
                enabled_cam_count = session.scalar(
                    select(func.count(Camera.id)).where(Camera.location_id.in_(subtree_ids), Camera.is_enabled.is_(True))
                )
                if enabled_cam_count and enabled_cam_count > 0:
                    raise AppError(
                        409,
                        "LOCATION_HAS_ENABLED_CAMERAS",
                        "Cannot deactivate a location that has enabled cameras.",
                        {"is_active": "Disable cameras under this location before deactivating it."},
                    )
            loc.is_active = payload.is_active

        session.flush()
        session.refresh(loc)
        record_audit_log(
            session,
            user_id=actor_id,
            action="LOCATION_UPDATED",
            entity_type="location",
            entity_id=loc.id,
            details={"name": loc.name, "is_active": loc.is_active, "parent_id": loc.parent_id},
        )

        return LocationNode(
            id=loc.id,
            facility_id=loc.facility_id,
            parent_id=loc.parent_id,
            name=loc.name,
            location_type=loc.location_type,
            map_x=loc.map_x,
            map_y=loc.map_y,
            is_active=loc.is_active,
            path=build_location_path(loc, by_id, fac.name),
            created_at=to_utc_iso(loc.created_at) or "",
            children=[],
        )

    return write_with_retry(db, _tx, immediate=True)


def delete_location(db: Session, location_id: int, actor: User) -> None:
    actor_id = actor.id

    def _tx(session: Session) -> None:
        loc = session.scalar(select(Location).where(Location.id == location_id))
        if not loc:
            raise AppError(404, "LOCATION_NOT_FOUND", "Location not found.")

        child_count = session.scalar(select(func.count(Location.id)).where(Location.parent_id == location_id))
        if child_count and child_count > 0:
            raise AppError(
                409,
                "LOCATION_HAS_CHILDREN",
                "Cannot delete a location that still has child locations.",
            )

        cam_count = session.scalar(select(func.count(Camera.id)).where(Camera.location_id == location_id))
        if cam_count and cam_count > 0:
            raise AppError(
                409,
                "LOCATION_HAS_CAMERAS",
                "Cannot delete a location that has registered cameras.",
            )

        loc_name = loc.name
        facility_id = loc.facility_id
        session.delete(loc)
        record_audit_log(
            session,
            user_id=actor_id,
            action="LOCATION_DELETED",
            entity_type="location",
            entity_id=location_id,
            details={"facility_id": facility_id, "name": loc_name},
        )

    write_with_retry(db, _tx, immediate=True)
