from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import io

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.models.detection import Detection
from app.models.floor_plan import CameraPlacement, FloorPlan
from app.models.processing import ProcessingSession
from app.models.user import User
from app.services import floorplan_service
from tests.conftest import auth_header
from tests.test_phase6_api_review_and_privacy import _assert_no_forbidden_fields, _setup_site_and_camera
from tests.test_phase6_matching_and_gallery import _seed_person_with_embedding
from tests.test_phase7_timeline_and_api import FORBIDDEN_TIMELINE_WORDS_RE, _seed_detection


def _png_bytes(width: int = 800, height: int = 600, color=(240, 244, 248)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def _exif_rotated_jpeg_bytes() -> bytes:
    # 600x400 image tagged Orientation=6 (Rotate 90 CW) -> UPRIGHT MUST BE 400x600!
    im = Image.new("RGB", (600, 400), (200, 210, 220))
    exif = im.getexif()
    exif[274] = 6  # Orientation = Rotate 90 CW
    exif[305] = "SecretCameraTool"
    buf = io.BytesIO()
    im.save(buf, format="JPEG", exif=exif.tobytes(), quality=90)
    return buf.getvalue()


def test_floor_plan_upload_validation_exif_rbac_stale_and_concurrency(app_ctx) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    fac = client.post("/api/facilities", headers=admin_hdr, json={"name": "TechPark", "facility_type": "custom"}).json()
    loc_a = client.post(f"/api/facilities/{fac['id']}/locations", headers=admin_hdr, json={"name": "Floor 1", "location_type": "floor"}).json()
    loc_b = client.post(f"/api/facilities/{fac['id']}/locations", headers=admin_hdr, json={"name": "Floor 2", "location_type": "floor"}).json()
    cam1 = client.post("/api/cameras", headers=admin_hdr, json={"camera_code": "FP-CAM-1", "name": "Cam F1", "source_type": "CCTV", "source_mode": "RECORDED", "facility_id": fac["id"], "location_id": loc_a["id"], "is_enabled": True, "protocol": "UPLOAD"}).json()
    cam2 = client.post("/api/cameras", headers=admin_hdr, json={"camera_code": "FP-CAM-2", "name": "Cam F1 B", "source_type": "CCTV", "source_mode": "RECORDED", "facility_id": fac["id"], "location_id": loc_a["id"], "is_enabled": True, "protocol": "UPLOAD"}).json()

    # SVG rejected, corrupt rejected, pixel bomb / oversized rejected, operator forbidden
    r_svg = client.post(
        "/api/floor-plans",
        headers=admin_hdr,
        data={"facility_id": str(fac["id"]), "location_id": str(loc_a["id"]), "name": "Bad SVG"},
        files={"file": ("plan.svg", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "image/svg+xml")},
    )
    assert r_svg.status_code in (415, 422)

    r_corrupt = client.post(
        "/api/floor-plans",
        headers=admin_hdr,
        data={"facility_id": str(fac["id"]), "location_id": str(loc_a["id"]), "name": "Bad Bytes"},
        files={"file": ("plan.png", b"not-a-real-png-at-all", "image/png")},
    )
    assert r_corrupt.status_code == 422

    # Pixel bomb > FLOORPLAN_MAX_PIXELS (25,000,000) rejected cleanly as 422
    bomb_png = _png_bytes(6000, 5000)
    r_bomb = client.post(
        "/api/floor-plans",
        headers=admin_hdr,
        data={"facility_id": str(fac["id"]), "location_id": str(loc_a["id"]), "name": "Pixel Bomb"},
        files={"file": ("bomb.png", bomb_png, "image/png")},
    )
    assert r_bomb.status_code == 422

    # Oversized length within pixel cap safely downscales to FLOORPLAN_MAX_SIDE (4096)
    wide_png = _png_bytes(5000, 100)
    r_wide = client.post(
        "/api/floor-plans",
        headers=admin_hdr,
        data={"facility_id": str(fac["id"]), "location_id": str(loc_a["id"]), "name": "Wide Plan"},
        files={"file": ("wide.png", wide_png, "image/png")},
    )
    assert r_wide.status_code == 201 and r_wide.json()["width_px"] == 4096
    # Replace/deactivate it next via replace_active=true on EXIF upload below
    client.patch(f"/api/floor-plans/{r_wide.json()['id']}", headers=admin_hdr, json={"is_active": False})

    # Operator gets 403 on floor-plan upload
    r_op = client.post(
        "/api/floor-plans",
        headers=op_hdr,
        data={"facility_id": str(fac["id"]), "location_id": str(loc_a["id"]), "name": "Op Plan"},
        files={"file": ("plan.png", _png_bytes(), "image/png")},
    )
    assert r_op.status_code == 403

    # Upload EXIF-rotated plan -> upright width=400, height=600, EXIF stripped!
    r_up = client.post(
        "/api/floor-plans",
        headers=admin_hdr,
        data={"facility_id": str(fac["id"]), "location_id": str(loc_a["id"]), "name": "Floor 1 Main"},
        files={"file": ("f1.jpg", _exif_rotated_jpeg_bytes(), "image/jpeg")},
    )
    assert r_up.status_code == 201, r_up.text
    plan1 = r_up.json()
    assert plan1["width_px"] == 400 and plan1["height_px"] == 600
    assert plan1["is_active"] is True
    _assert_no_forbidden_fields(plan1, storage_dir_name="floor_plans")

    # Authenticated no-store image download (401 unauth, 200 operator)
    assert client.get(f"/api/floor-plans/{plan1['id']}/image").status_code == 401
    r_img = client.get(f"/api/floor-plans/{plan1['id']}/image", headers=op_hdr)
    assert r_img.status_code == 200
    assert "no-store" in r_img.headers.get("cache-control", "")
    assert r_img.headers.get("x-content-type-options") == "nosniff"
    with Image.open(io.BytesIO(r_img.content)) as im_chk:
        assert im_chk.size == (400, 600)
        assert not im_chk.getexif()

    # Uploading a second active plan for same location requires replace_active=true & deactivates old plan
    r_dup = client.post(
        "/api/floor-plans",
        headers=admin_hdr,
        data={"facility_id": str(fac["id"]), "location_id": str(loc_a["id"]), "name": "Floor 1 V2", "replace_active": "false"},
        files={"file": ("v2.png", _png_bytes(1000, 700), "image/png")},
    )
    assert r_dup.status_code == 409

    r_rep = client.post(
        "/api/floor-plans",
        headers=admin_hdr,
        data={"facility_id": str(fac["id"]), "location_id": str(loc_a["id"]), "name": "Floor 1 V2", "replace_active": "true"},
        files={"file": ("v2.png", _png_bytes(1000, 700), "image/png")},
    )
    assert r_rep.status_code == 201
    plan2 = r_rep.json()
    ov = client.get("/api/floor-plans?include_inactive=true", headers=op_hdr).json()
    by_id = {p["id"]: p for p in ov["plans"]}
    assert by_id[plan1["id"]]["is_active"] is False
    assert by_id[plan2["id"]]["is_active"] is True

    # Placement validation: range 0..1, operator 403, location mismatch rejected
    r_plan_b = client.post(
        "/api/floor-plans",
        headers=admin_hdr,
        data={"facility_id": str(fac["id"]), "location_id": str(loc_b["id"]), "name": "Floor 2 Plan"},
        files={"file": ("f2.png", _png_bytes(900, 600), "image/png")},
    ).json()
    assert client.put(f"/api/cameras/{cam1['id']}/placement", headers=op_hdr, json={"floor_plan_id": plan2["id"], "x_norm": 0.5, "y_norm": 0.5}).status_code == 403
    assert client.put(f"/api/cameras/{cam1['id']}/placement", headers=admin_hdr, json={"floor_plan_id": plan2["id"], "x_norm": 1.2, "y_norm": 0.5}).status_code == 422
    # Placing cam1 (under loc_a) onto Floor 2 (loc_b) rejected!
    assert client.put(f"/api/cameras/{cam1['id']}/placement", headers=admin_hdr, json={"floor_plan_id": r_plan_b["id"], "x_norm": 0.5, "y_norm": 0.5}).status_code == 422

    # Place cam1 cleanly then re-place
    assert client.put(f"/api/cameras/{cam1['id']}/placement", headers=admin_hdr, json={"floor_plan_id": plan2["id"], "x_norm": 0.25, "y_norm": 0.40}).status_code == 200
    assert client.put(f"/api/cameras/{cam1['id']}/placement", headers=admin_hdr, json={"floor_plan_id": plan2["id"], "x_norm": 0.30, "y_norm": 0.45, "note": "Moved right"}).status_code == 200

    # Concurrent placement race for cam2 serializes cleanly without SQLite errors
    def _place_cam2(x_val: float):
        with SessionLocal() as db_t:
            adm = db_t.scalar(select(User).where(User.username == "admin"))
            return floorplan_service.place_camera_sync(
                db_t,
                camera_id=cam2["id"],
                floor_plan_id=plan2["id"],
                x_norm=x_val,
                y_norm=0.60,
                actor=adm,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        res1 = pool.submit(_place_cam2, 0.70)
        res2 = pool.submit(_place_cam2, 0.75)
        assert res1.result()["x_norm"] in (0.70, 0.75)
        assert res2.result()["x_norm"] in (0.70, 0.75)

    # Moving cam1 to loc_b makes placement stale
    assert client.patch(f"/api/cameras/{cam1['id']}", headers=admin_hdr, json={"location_id": loc_b["id"]}).status_code == 200
    ov_after = client.get("/api/floor-plans", headers=op_hdr).json()
    assert any(st["camera_id"] == cam1["id"] and st["reason"] for st in ov_after["stale_placements"])

    # Deactivating plan2 hides active markers; deleting cam2 placement puts cam2 in unplaced list
    assert client.delete(f"/api/cameras/{cam2['id']}/placement", headers=admin_hdr).status_code == 200
    assert client.patch(f"/api/floor-plans/{plan2['id']}", headers=admin_hdr, json={"is_active": False}).status_code == 200
    ov_deact = client.get("/api/floor-plans?include_inactive=false", headers=op_hdr).json()
    assert plan2["id"] not in [p["id"] for p in ov_deact["plans"]]
    unplaced_ids = {c["camera_id"] for c in ov_deact["unplaced_cameras"]}
    assert cam2["id"] in unplaced_ids


def test_tracking_map_matches_timeline_visits_unplaced_stale_clock_offset_and_no_route_fields(app_ctx) -> None:
    client: TestClient = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    settings = app_ctx["settings"]
    admin_hdr = auth_header(client, "admin", "admin123")
    op_hdr = auth_header(client, "operator", "operator123")

    fac = client.post("/api/facilities", headers=admin_hdr, json={"name": "RailHub", "facility_type": "railway_station"}).json()
    loc_ent = client.post(f"/api/facilities/{fac['id']}/locations", headers=admin_hdr, json={"name": "Entrance", "location_type": "zone"}).json()
    loc_plt = client.post(f"/api/facilities/{fac['id']}/locations", headers=admin_hdr, json={"name": "Platform", "location_type": "platform"}).json()
    loc_unp = client.post(f"/api/facilities/{fac['id']}/locations", headers=admin_hdr, json={"name": "Bridge", "location_type": "zone"}).json()

    cam1 = client.post("/api/cameras", headers=admin_hdr, json={"camera_code": "TM-1", "name": "Entrance C1", "source_type": "CCTV", "source_mode": "RECORDED", "facility_id": fac["id"], "location_id": loc_ent["id"], "is_enabled": True, "protocol": "UPLOAD"}).json()
    cam2 = client.post("/api/cameras", headers=admin_hdr, json={"camera_code": "TM-2", "name": "Platform C2", "source_type": "CCTV", "source_mode": "RECORDED", "facility_id": fac["id"], "location_id": loc_plt["id"], "is_enabled": True, "protocol": "UPLOAD", "clock_offset_seconds": 120}).json()
    cam3 = client.post("/api/cameras", headers=admin_hdr, json={"camera_code": "TM-3", "name": "Bridge Unplaced", "source_type": "CCTV", "source_mode": "RECORDED", "facility_id": fac["id"], "location_id": loc_unp["id"], "is_enabled": True, "protocol": "UPLOAD"}).json()

    p_ent = client.post("/api/floor-plans", headers=admin_hdr, data={"facility_id": str(fac["id"]), "location_id": str(loc_ent["id"]), "name": "Entrance Map"}, files={"file": ("e.png", _png_bytes(), "image/png")}).json()
    p_plt = client.post("/api/floor-plans", headers=admin_hdr, data={"facility_id": str(fac["id"]), "location_id": str(loc_plt["id"]), "name": "Platform Map"}, files={"file": ("p.png", _png_bytes(), "image/png")}).json()

    client.put(f"/api/cameras/{cam1['id']}/placement", headers=admin_hdr, json={"floor_plan_id": p_ent["id"], "x_norm": 0.2, "y_norm": 0.3})
    client.put(f"/api/cameras/{cam2['id']}/placement", headers=admin_hdr, json={"floor_plan_id": p_plt["id"], "x_norm": 0.8, "y_norm": 0.7})

    t0 = datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc)
    with SessionLocal() as db:
        person = _seed_person_with_embedding(db, settings, case_ref="CASE-TM-01", display_name="Map Person")
        pid = person.id
        for sid, cam in (("s-tm1", cam1), ("s-tm2", cam2), ("s-tm3", cam3)):
            db.add(ProcessingSession(id=sid, camera_id=cam["id"], source_type="CCTV", source_mode="RECORDED", status="completed", sample_fps=2.0, max_frame_side=960, started_by=1, started_at=t0, ended_at=t0 + timedelta(minutes=20)))
        # Visit 1: cam1 @ 10:00 (verified)
        _seed_detection(db, person_id=pid, case_ref="CASE-TM-01", cam=cam1, session_id="s-tm1", event_time=t0, review_status="verified", score=0.88)
        # Visit 2: cam2 @ raw 10:02 + offset 120s = 10:04 (pending)
        _seed_detection(db, person_id=pid, case_ref="CASE-TM-01", cam=cam2, session_id="s-tm2", event_time=t0 + timedelta(minutes=2), review_status="pending", score=0.79)
        # Visit 3: cam1 again @ 10:15 (verified, >300s gap -> visit #3 on SAME marker as #1!)
        _seed_detection(db, person_id=pid, case_ref="CASE-TM-01", cam=cam1, session_id="s-tm1", event_time=t0 + timedelta(minutes=15), review_status="verified", score=0.85)
        # Visit 4: cam3 (unplaced) @ 10:20 (rejected)
        _seed_detection(db, person_id=pid, case_ref="CASE-TM-01", cam=cam3, session_id="s-tm3", event_time=t0 + timedelta(minutes=20), review_status="rejected", score=0.58)
        db.commit()

    # Check map vs timeline with policy=all (includes rejected cam3)
    tl_all = client.get(f"/api/persons/{pid}/timeline?status_filter=all", headers=op_hdr).json()
    mp_all = client.get(f"/api/persons/{pid}/timeline/map?status_filter=all&tz=Asia/Kolkata", headers=op_hdr).json()

    _assert_no_forbidden_fields(mp_all, storage_dir_name="floor_plans")
    import json
    assert mp_all["legend"] == "Numbers show the order of sightings, not a route. Gaps are unknown."
    mp_no_legend = {k: v for k, v in mp_all.items() if k != "legend"}
    assert not FORBIDDEN_TIMELINE_WORDS_RE.search(json.dumps(mp_no_legend))
    for banned in ("route", "polyline", "arrow", "next_camera", "predicted", "probability"):
        assert banned not in json.dumps(mp_no_legend).lower()

    assert len(tl_all["visits"]) == 4
    # Placed markers: cam1 has visits [1, 3]; cam2 has visit [2]; unplaced_cameras has cam3 visit [4]
    ent_plan = next(fp for fp in mp_all["plans"] if fp["plan"]["id"] == p_ent["id"])
    plt_plan = next(fp for fp in mp_all["plans"] if fp["plan"]["id"] == p_plt["id"])
    assert len(ent_plan["markers"]) == 1
    assert [v["order"] for v in ent_plan["markers"][0]["visits"]] == [1, 3]
    assert len(plt_plan["markers"]) == 1
    assert [v["order"] for v in plt_plan["markers"][0]["visits"]] == [2]
    assert "Asia/Kolkata" in plt_plan["markers"][0]["visits"][0]["first_time_local"]
    assert len(mp_all["unplaced_cameras"]) == 1
    assert mp_all["unplaced_cameras"][0]["visits"][0]["order"] == 4

    # Check confirmed_only omits cam2 (pending) and cam3 (rejected)
    mp_conf = client.get(f"/api/persons/{pid}/timeline/map?status_filter=confirmed_only", headers=op_hdr).json()
    ent_conf = next(fp for fp in mp_conf["plans"] if fp["plan"]["id"] == p_ent["id"])
    plt_conf = next(fp for fp in mp_conf["plans"] if fp["plan"]["id"] == p_plt["id"])
    assert [v["order"] for v in ent_conf["markers"][0]["visits"]] == [1, 2]
    assert plt_conf["markers"] == []
    assert mp_conf["unplaced_cameras"] == []
