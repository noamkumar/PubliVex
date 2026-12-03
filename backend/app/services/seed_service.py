from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.security import hash_password
from app.config import Settings
from app.models.facility import Facility, Location
from app.models.user import ALL_USER_PERMISSIONS, User, UserPermission


def seed_initial_data(db: Session, settings: Settings) -> None:
    """Seed initial demo/bootstrap users and optional example facilities on an empty database."""
    user_count = db.scalar(select(func.count(User.id))) or 0
    if user_count == 0:
        admin_user = User(
            username="admin",
            display_name="Administrator",
            password_hash=hash_password(settings.SEED_ADMIN_PASSWORD),
            role="admin",
            is_active=True,
            must_change_password=True,
            camera_scope="all",
        )
        op_user = User(
            username="operator",
            display_name="Operator",
            password_hash=hash_password(settings.SEED_OPERATOR_PASSWORD),
            role="operator",
            is_active=True,
            must_change_password=True,
            camera_scope="all",
        )
        db.add_all([admin_user, op_user])
        db.flush()
        for perm in ALL_USER_PERMISSIONS:
            db.add(UserPermission(user_id=op_user.id, permission=perm))
        db.flush()

    if settings.SEED_EXAMPLE_FACILITIES:
        fac_count = db.scalar(select(func.count(Facility.id))) or 0
        if fac_count == 0:
            # Station A
            station_a = Facility(
                name="Station A",
                facility_type="railway_station",
                address_label="Central Rail Concourse",
            )
            db.add(station_a)
            db.flush()

            station_bldg = Location(
                facility_id=station_a.id,
                parent_id=None,
                name="Station Building",
                location_type="building",
            )
            db.add(station_bldg)
            db.flush()

            ground_floor_a = Location(
                facility_id=station_a.id,
                parent_id=station_bldg.id,
                name="Ground Floor",
                location_type="floor",
            )
            first_floor_a = Location(
                facility_id=station_a.id,
                parent_id=station_bldg.id,
                name="First Floor",
                location_type="floor",
            )
            platform_1 = Location(
                facility_id=station_a.id,
                parent_id=None,
                name="Platform 1",
                location_type="platform",
            )
            parking_area = Location(
                facility_id=station_a.id,
                parent_id=None,
                name="Parking Area",
                location_type="area",
            )
            db.add_all([ground_floor_a, first_floor_a, platform_1, parking_area])
            db.flush()

            db.add_all(
                [
                    Location(
                        facility_id=station_a.id,
                        parent_id=ground_floor_a.id,
                        name="Entrance",
                        location_type="zone",
                    ),
                    Location(
                        facility_id=station_a.id,
                        parent_id=first_floor_a.id,
                        name="Waiting Hall",
                        location_type="zone",
                    ),
                ]
            )

            # Mall B
            mall_b = Facility(
                name="Mall B",
                facility_type="mall",
                address_label="Metro Commercial Plaza",
            )
            db.add(mall_b)
            db.flush()

            ground_floor_b = Location(
                facility_id=mall_b.id,
                parent_id=None,
                name="Ground Floor",
                location_type="floor",
            )
            first_floor_b = Location(
                facility_id=mall_b.id,
                parent_id=None,
                name="First Floor",
                location_type="floor",
            )
            db.add_all([ground_floor_b, first_floor_b])
            db.flush()

            db.add_all(
                [
                    Location(
                        facility_id=mall_b.id,
                        parent_id=ground_floor_b.id,
                        name="Food Court",
                        location_type="zone",
                    ),
                    Location(
                        facility_id=mall_b.id,
                        parent_id=first_floor_b.id,
                        name="Main Atrium",
                        location_type="zone",
                    ),
                ]
            )

    db.commit()
