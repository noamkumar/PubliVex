from __future__ import annotations

from sqlalchemy import select

from app.models.audit import AuditLog
from tests.conftest import auth_header


def test_location_hierarchy_cycles_cross_facility_depth_delete_and_deactivate(app_ctx):
    client = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    hdr = auth_header(client, "admin", "admin123")

    facs = client.get("/api/facilities", headers=hdr).json()
    station_a = facs[0]
    mall_b = facs[1]
    assert station_a["name"] == "Station A"
    assert mall_b["name"] == "Mall B"

    # Cross-facility parent blocked
    station_root_id = station_a["locations"][0]["id"]
    mall_root_id = mall_b["locations"][0]["id"]
    cross = client.post(
        f"/api/facilities/{mall_b['id']}/locations",
        headers=hdr,
        json={"name": "Bad Child", "location_type": "zone", "parent_id": station_root_id},
    )
    assert cross.status_code == 422

    # Build depth up to 5 (mall_root is depth 1) -> depth 2, 3, 4, 5 ok; depth 6 rejected
    parent_id = mall_root_id
    created_ids = []
    for lvl in range(2, 6):
        res = client.post(
            f"/api/facilities/{mall_b['id']}/locations",
            headers=hdr,
            json={"name": f"Level-{lvl}", "location_type": "area", "parent_id": parent_id},
        )
        assert res.status_code == 201, res.text
        parent_id = res.json()["id"]
        created_ids.append(parent_id)

    too_deep = client.post(
        f"/api/facilities/{mall_b['id']}/locations",
        headers=hdr,
        json={"name": "Level-6", "location_type": "room", "parent_id": parent_id},
    )
    assert too_deep.status_code == 422
    assert too_deep.json()["error"]["code"] == "MAX_DEPTH_EXCEEDED"

    # Cycle blocked (self-parent and descendant-parent)
    self_cycle = client.patch(f"/api/locations/{created_ids[0]}", headers=hdr, json={"parent_id": created_ids[0]})
    assert self_cycle.status_code == 422
    desc_cycle = client.patch(f"/api/locations/{created_ids[0]}", headers=hdr, json={"parent_id": created_ids[-1]})
    assert desc_cycle.status_code == 422
    assert desc_cycle.json()["error"]["code"] == "LOCATION_CYCLE"

    # Delete blocked when children exist
    del_parent = client.delete(f"/api/locations/{created_ids[0]}", headers=hdr)
    assert del_parent.status_code == 409

    # Register an enabled camera at leaf node -> delete blocked AND deactivate blocked
    leaf_id = created_ids[-1]
    cam_res = client.post(
        "/api/cameras",
        headers=hdr,
        json={
            "camera_code": "CAM-LOC1",
            "name": "Leaf Zone Cam",
            "source_type": "MOBILE",
            "source_mode": "LIVE",
            "facility_id": mall_b["id"],
            "location_id": leaf_id,
            "is_enabled": True,
        },
    )
    assert cam_res.status_code == 201

    assert client.delete(f"/api/locations/{leaf_id}", headers=hdr).status_code == 409
    deact_res = client.patch(f"/api/locations/{leaf_id}", headers=hdr, json={"is_active": False})
    assert deact_res.status_code == 409

    # Create unused location, update it, then delete it cleanly
    spare = client.post(
        f"/api/facilities/{station_a['id']}/locations",
        headers=hdr,
        json={"name": "Temp Kiosk", "location_type": "area"},
    )
    assert spare.status_code == 201
    spare_id = spare.json()["id"]
    assert client.patch(f"/api/locations/{spare_id}", headers=hdr, json={"name": "Temp Kiosk 2"}).status_code == 200
    assert client.delete(f"/api/locations/{spare_id}", headers=hdr).status_code == 204

    with SessionLocal() as db:
        actions = {row.action for row in db.scalars(select(AuditLog)).all()}
        assert {"LOCATION_CREATED", "LOCATION_UPDATED", "LOCATION_DELETED"}.issubset(actions)
