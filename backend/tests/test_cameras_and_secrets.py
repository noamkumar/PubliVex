from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import sqlite3

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models.audit import AuditLog
from tests.conftest import auth_header, make_client_for_settings


def _get_first_two_locations(client, hdr):
    facs = client.get("/api/facilities", headers=hdr).json()
    fac1 = facs[0]
    fac2 = facs[1]
    loc1 = fac1["locations"][0]["children"][0]["children"][0]  # Station A / Station Building / Ground Floor / Entrance
    loc2 = fac2["locations"][0]["children"][0]  # Mall B / Ground Floor / Food Court
    return fac1["id"], loc1["id"], fac2["id"], loc2["id"]


def test_create_camera_persists_across_app_restart_and_masks_secrets(app_ctx):
    client = app_ctx["client"]
    hdr = auth_header(client, "admin", "admin123")
    fac1_id, loc1_id, _fac2_id, _loc2_id = _get_first_two_locations(client, hdr)

    secret_pass = "SuperSecretPass99!"
    res = client.post(
        "/api/cameras",
        headers=hdr,
        json={
            "camera_code": "cam-101",
            "name": "Station Main Gate",
            "source_type": "CCTV",
            "source_mode": "LIVE",
            "facility_id": fac1_id,
            "location_id": loc1_id,
            "protocol": "RTSP",
            "stream_url": f"rtsp://camadmin:{secret_pass}@192.168.10.50:554/Streaming/Channels/101",
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["camera_id"] == "CAM-101"
    assert body["status"] == "configured"
    assert body["source"]["protocol"] == "RTSP"
    assert body["source"]["masked_url"] == "rtsp://192.168.10.50:554/Streaming/Channels/101"
    assert body["source"]["has_credentials"] is True
    assert secret_pass not in str(body)
    assert "camadmin" not in str(body)

    # Raw SQLite DB scan across every table: plaintext password & embedded user must NOT exist anywhere
    conn = sqlite3.connect(app_ctx["db_file"])
    try:
        tables = [
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        ]
        for tbl in tables:
            rows = conn.execute(f'SELECT * FROM "{tbl}"').fetchall()
            for r in rows:
                joined = " ".join(str(col) for col in r)
                assert secret_pass not in joined, f"Plaintext password leaked in table {tbl}"
                if tbl != "users":
                    assert "camadmin" not in joined, f"Credential username leaked in table {tbl}"
    finally:
        conn.close()

    # Re-create fresh app/session on the SAME DB file -> data survives!
    app2, engine2, _ = make_client_for_settings(app_ctx["settings"])
    try:
        with TestClient(app2) as client2:
            hdr2 = auth_header(client2, "admin", "admin123")
            listed = client2.get("/api/cameras", headers=hdr2)
            assert listed.status_code == 200
            cams = listed.json()
            assert len(cams) == 1
            assert cams[0]["camera_id"] == "CAM-101"
            assert cams[0]["location"]["path"] == "Station A / Station Building / Ground Floor / Entrance"
    finally:
        engine2.dispose()


def test_camera_validation_duplicates_urls_immutability_and_locations(app_ctx):
    client = app_ctx["client"]
    hdr = auth_header(client, "admin", "admin123")
    fac1_id, loc1_id, fac2_id, loc2_id = _get_first_two_locations(client, hdr)

    # Create first camera
    ok = client.post(
        "/api/cameras",
        headers=hdr,
        json={
            "camera_code": "CAM-201",
            "name": "Gate One",
            "source_type": "CCTV",
            "source_mode": "LIVE",
            "facility_id": fac1_id,
            "location_id": loc1_id,
            "protocol": "RTSP",
            "stream_url": "rtsp://127.0.0.1:8554/stream1",
            "password": "OldSecretPassword",
        },
    )
    assert ok.status_code == 201
    cam_db_id = ok.json()["id"]

    # Duplicate camera code (different case) -> 409
    dup = client.post(
        "/api/cameras",
        headers=hdr,
        json={
            "camera_code": "cam-201",
            "name": "Duplicate",
            "source_type": "MOBILE",
            "source_mode": "LIVE",
            "facility_id": fac1_id,
            "location_id": loc1_id,
        },
    )
    assert dup.status_code == 409

    # Camera ID immutable on PATCH -> 422
    imm = client.patch(
        f"/api/cameras/{cam_db_id}",
        headers=hdr,
        json={"camera_code": "CAM-999", "name": "Renamed"},
    )
    assert imm.status_code == 422

    # Missing/nonexistent location and cross-facility location rejected -> 422
    assert (
        client.post(
            "/api/cameras",
            headers=hdr,
            json={
                "camera_code": "CAM-202",
                "name": "Bad Loc",
                "source_type": "MOBILE",
                "source_mode": "LIVE",
                "facility_id": fac1_id,
                "location_id": 99999,
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/cameras",
            headers=hdr,
            json={
                "camera_code": "CAM-203",
                "name": "Wrong Fac",
                "source_type": "MOBILE",
                "source_mode": "LIVE",
                "facility_id": fac1_id,
                "location_id": loc2_id,
            },
        ).status_code
        == 422
    )

    # Inactive location rejected
    unused_loc = client.post(
        f"/api/facilities/{fac2_id}/locations",
        headers=hdr,
        json={"name": "Closed Wing", "location_type": "area"},
    ).json()
    client.patch(f"/api/locations/{unused_loc['id']}", headers=hdr, json={"is_active": False})
    assert (
        client.post(
            "/api/cameras",
            headers=hdr,
            json={
                "camera_code": "CAM-204",
                "name": "Inactive Loc",
                "source_type": "MOBILE",
                "source_mode": "LIVE",
                "facility_id": fac2_id,
                "location_id": unused_loc["id"],
            },
        ).status_code
        == 422
    )

    # Invalid URLs rejected
    bad_urls = [
        "http://192.168.1.10/video",
        "file:///C:/sample.mp4",
        "rtsp:///no-host",
        "rtsp://192.168.1.10/with space",
        "rtsp://192.168.1.10:99999/badport",
        "rtsp://169.254.169.254/latest/meta-data",
        "rtsp://0.0.0.0:554/stream",
        "rtsp://192.168.1.10/" + ("a" * 2040),
    ]
    for idx, bad_url in enumerate(bad_urls):
        r = client.post(
            "/api/cameras",
            headers=hdr,
            json={
                "camera_code": f"CAM-BAD{idx}",
                "name": "Bad URL",
                "source_type": "CCTV",
                "source_mode": "LIVE",
                "facility_id": fac1_id,
                "location_id": loc1_id,
                "protocol": "RTSP",
                "stream_url": bad_url,
            },
        )
        assert r.status_code == 422, f"Expected 422 for {bad_url}, got {r.status_code}: {r.text}"

    # PATCH without password keeps existing credentials and resets status to configured
    patch_ok = client.patch(
        f"/api/cameras/{cam_db_id}",
        headers=hdr,
        json={"stream_url": "rtsp://127.0.0.1:8554/stream2"},
    )
    assert patch_ok.status_code == 200
    assert patch_ok.json()["source"]["has_credentials"] is True
    assert patch_ok.json()["status"] == "configured"


def test_concurrency_limit_disable_enable_and_race_protection(app_ctx):
    client = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    hdr = auth_header(client, "admin", "admin123")
    fac1_id, loc1_id, _fac2_id, _loc2_id = _get_first_two_locations(client, hdr)

    # Create 3 enabled cameras, then race 2 simultaneous requests for the 4th slot
    for i in range(1, 4):
        r = client.post(
            "/api/cameras",
            headers=hdr,
            json={
                "camera_code": f"CAM-LIM{i}",
                "name": f"Cam {i}",
                "source_type": "MOBILE",
                "source_mode": "LIVE",
                "facility_id": fac1_id,
                "location_id": loc1_id,
                "is_enabled": True,
            },
        )
        assert r.status_code == 201

    def create_racer(code: str):
        return client.post(
            "/api/cameras",
            headers=hdr,
            json={
                "camera_code": code,
                "name": f"Racer {code}",
                "source_type": "MOBILE",
                "source_mode": "LIVE",
                "facility_id": fac1_id,
                "location_id": loc1_id,
                "is_enabled": True,
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(create_racer, "CAM-RACE1")
        f2 = pool.submit(create_racer, "CAM-RACE2")
        r1, r2 = f1.result(), f2.result()

    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [201, 409], f"Unexpected race results: {r1.status_code} / {r2.status_code}"
    failed_resp = r1 if r1.status_code == 409 else r2
    assert failed_resp.json()["error"]["code"] == "ACTIVE_SOURCE_LIMIT"

    # Create a 5th camera as disabled -> 201, status disabled
    cam5 = client.post(
        "/api/cameras",
        headers=hdr,
        json={
            "camera_code": "CAM-LIM5",
            "name": "Cam 5",
            "source_type": "MOBILE",
            "source_mode": "LIVE",
            "facility_id": fac1_id,
            "location_id": loc1_id,
            "is_enabled": False,
        },
    )
    assert cam5.status_code == 201
    assert cam5.json()["status"] == "disabled"
    cam5_id = cam5.json()["id"]

    # Testing a disabled camera -> 409
    test_disabled = client.post(f"/api/cameras/{cam5_id}/test", headers=hdr)
    assert test_disabled.status_code == 409

    # Enabling 5th -> 409 ACTIVE_SOURCE_LIMIT
    en5 = client.post(f"/api/cameras/{cam5_id}/enable", headers=hdr)
    assert en5.status_code == 409
    assert en5.json()["error"]["code"] == "ACTIVE_SOURCE_LIMIT"

    # Disable camera 1, then enable camera 5 -> succeeds with status configured
    cams = client.get("/api/cameras", headers=hdr).json()
    first_enabled_id = next(c["id"] for c in cams if c["is_enabled"])
    dis1 = client.post(f"/api/cameras/{first_enabled_id}/disable", headers=hdr)
    assert dis1.status_code == 200
    assert dis1.json()["status"] == "disabled"

    en5_ok = client.post(f"/api/cameras/{cam5_id}/enable", headers=hdr)
    assert en5_ok.status_code == 200
    assert en5_ok.json()["is_enabled"] is True
    assert en5_ok.json()["status"] == "configured"

    with SessionLocal() as db:
        actions = {row.action for row in db.scalars(select(AuditLog)).all()}
        assert {"CAMERA_CREATED", "CAMERA_DISABLED", "CAMERA_ENABLED"}.issubset(actions)
