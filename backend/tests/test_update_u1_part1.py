from __future__ import annotations

from starlette.websockets import WebSocketDisconnect
import pytest

from app.config import Settings
from app.services.demo_service import enumerate_phone_urls, resolve_phone_url_bundle
from app.services.network_info import list_lan_ipv4_interfaces
from tests.conftest import auth_header


def test_mobile_config_endpoint_returns_webrtc_constraints(app_ctx) -> None:
    client = app_ctx["client"]
    unauth = client.get("/api/mobile/config")
    assert unauth.status_code == 401

    op_hdr = auth_header(client, "operator", "operator123")
    resp = client.get("/api/mobile/config", headers=op_hdr)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body["webrtc_available"], bool)
    assert isinstance(body["ice_servers"], list)
    assert body["max_width"] >= 320
    assert body["max_height"] >= 240
    assert body["max_fps"] >= 1
    assert body["video_only"] is True


def test_ws_origin_allows_lan_https_proxy_and_rejects_external_or_unconfigured_port(app_ctx) -> None:
    client = app_ctx["client"]
    op_hdr = auth_header(client, "operator", "operator123")

    # 1. Proxied LAN HTTPS origin with forwarded headers (Vite xfwd: true on port 5173 in CORS_ORIGINS) -> ACCEPTED
    t1 = client.post("/api/ws-ticket", headers=op_hdr, json={"purpose": "status"}).json()["ticket"]
    with client.websocket_connect(
        f"/ws/status?ticket={t1}",
        headers={
            "origin": "https://10.250.27.51:5173",
            "host": "127.0.0.1:8000",
            "x-forwarded-host": "10.250.27.51:5173",
            "x-forwarded-proto": "https",
        },
    ) as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot"

    # 2. If host has an actual non-loopback LAN IPv4 interface, allow its configured port (5173) even without x-forwarded-host
    lan_ifaces = list_lan_ipv4_interfaces(use_cache=False)
    if lan_ifaces:
        host_lan_ip = lan_ifaces[0][1]
        t_lan = client.post("/api/ws-ticket", headers=op_hdr, json={"purpose": "status"}).json()["ticket"]
        with client.websocket_connect(
            f"/ws/status?ticket={t_lan}",
            headers={"origin": f"https://{host_lan_ip}:5173", "host": "127.0.0.1:8000"},
        ) as ws_lan:
            assert ws_lan.receive_json()["type"] == "snapshot"

    # 3. External evil origin MUST remain rejected (even with spoofed x-forwarded-host or matching port 5173)
    t_evil = client.post("/api/ws-ticket", headers=op_hdr, json={"purpose": "status"}).json()["ticket"]
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/ws/status?ticket={t_evil}",
            headers={
                "origin": "https://evil.example:5173",
                "host": "127.0.0.1:8000",
                "x-forwarded-host": "evil.example:5173",
                "x-forwarded-proto": "https",
            },
        ):
            pass

    # 4. Unconfigured port on LAN IP MUST remain rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/ws/status?ticket={t_evil}",
            headers={
                "origin": "https://10.250.27.51:9999",
                "host": "127.0.0.1:8000",
                "x-forwarded-host": "10.250.27.51:9999",
                "x-forwarded-proto": "https",
            },
        ):
            pass


def test_phone_url_bundle_and_demo_endpoints_respect_public_frontend_url_and_forwarded_headers(app_ctx) -> None:
    s_pub = Settings(PUBLIC_FRONTEND_URL="https://demo.lan:5173/", PORT=8443)
    urls, qr_url, https_note, lan_ips, phone_path, pub_front = resolve_phone_url_bundle(
        s_pub,
        request_base_url="http://127.0.0.1:8000/",
        camera_code="DEMO-PHONE",
    )
    assert qr_url == "https://demo.lan:5173/mobile-camera?camera=DEMO-PHONE"
    assert phone_path == "/mobile-camera?camera=DEMO-PHONE"
    assert pub_front == "https://demo.lan:5173"
    assert https_note is None
    assert all("token" not in u.url for u in urls)

    # Legacy alias PUBLIC_BASE_URL still works when PUBLIC_FRONTEND_URL is unset
    s_legacy = Settings(PUBLIC_BASE_URL="https://legacy.lan:8443/", PORT=8443)
    _u2, qr_legacy, _note2 = enumerate_phone_urls(s_legacy, request_base_url="http://127.0.0.1:8000/")
    assert qr_legacy == "https://legacy.lan:8443/mobile-camera?camera=DEMO-PHONE"

    # API test: GET /api/demo/status and POST /api/demo/quick-phone expose lan_ips, phone_path, and forwarded HTTPS port
    client = app_ctx["client"]
    admin_hdr = auth_header(client, "admin", "admin123")
    fwd_headers = {
        **admin_hdr,
        "x-forwarded-host": "10.250.27.51:5173",
        "x-forwarded-proto": "https",
    }
    st = client.get("/api/demo/status", headers=fwd_headers)
    assert st.status_code == 200, st.text
    st_json = st.json()
    assert st_json["phone_path"] == "/mobile-camera?camera=DEMO-PHONE"
    assert st_json["camera_code"] == "DEMO-PHONE"
    assert isinstance(st_json["lan_ips"], list)
    assert ":8000/" not in st_json["phone_qr_url"]

    qp = client.post("/api/demo/quick-phone", headers=fwd_headers, json={})
    assert qp.status_code == 200, qp.text
    qp_json = qp.json()
    assert qp_json["phone_path"] == "/mobile-camera?camera=DEMO-PHONE"
    assert isinstance(qp_json["lan_ips"], list)
    assert ":8000/" not in qp_json["qr_url"]
