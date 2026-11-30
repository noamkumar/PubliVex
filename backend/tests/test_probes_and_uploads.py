from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import socket
import subprocess
import threading
from types import SimpleNamespace

from sqlalchemy import select

from app.models.audit import AuditLog
from app.models.camera import MediaObject
from app.services import camera_service
from camera_engine.cctv import probe as probe_mod
from camera_engine.common import ProbeResult, find_executable
from tests.conftest import auth_header


def test_probe_classification_unit_tests(monkeypatch):
    monkeypatch.setattr(probe_mod, "find_executable", lambda _name: "ffprobe")

    # 1. Success -> online
    def ok_run(*_args, **_kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout='{"streams":[{"codec_name":"h264","width":1920,"height":1080,"avg_frame_rate":"30/1"}]}',
            stderr="",
        )

    monkeypatch.setattr(probe_mod.subprocess, "run", ok_run)
    res_ok = probe_mod.probe_rtsp_stream("rtsp://192.168.1.20:554/live", "admin", "Secret123", timeout_seconds=5)
    assert res_ok.status == "online"
    assert res_ok.details == {"codec": "h264", "width": 1920, "height": 1080, "fps": 30.0}

    # 2. Subprocess TimeoutExpired -> offline
    def timeout_run(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd="ffprobe", timeout=8)

    monkeypatch.setattr(probe_mod.subprocess, "run", timeout_run)
    res_timeout = probe_mod.probe_rtsp_stream("rtsp://192.168.1.20:554/live", timeout_seconds=5)
    assert res_timeout.status == "offline"

    # 3. Connection refused -> offline
    def refused_run(*_args, **_kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="Connection refused: rtsp://user:Secret123@127.0.0.1:554")

    monkeypatch.setattr(probe_mod.subprocess, "run", refused_run)
    res_refused = probe_mod.probe_rtsp_stream("rtsp://127.0.0.1:554/live", "user", "Secret123", timeout_seconds=5)
    assert res_refused.status == "offline"
    assert "Secret123" not in res_refused.message

    # 4. 401 -> error "Authentication failed"
    def auth_fail_run(*_args, **_kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="Server returned 401 Unauthorized (Secret123)")

    monkeypatch.setattr(probe_mod.subprocess, "run", auth_fail_run)
    res_auth = probe_mod.probe_rtsp_stream("rtsp://192.168.1.20:554/live", "user", "Secret123", timeout_seconds=5)
    assert res_auth.status == "error"
    assert res_auth.message == "Authentication failed"
    assert "Secret123" not in res_auth.message

    # 5. Garbage / invalid data -> error without leaking password
    def garbage_run(*_args, **_kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="rtsp://user:Secret123@host: Invalid data found")

    monkeypatch.setattr(probe_mod.subprocess, "run", garbage_run)
    res_err = probe_mod.probe_rtsp_stream("rtsp://host/live", "user", "Secret123", timeout_seconds=5)
    assert res_err.status == "error"
    assert "Secret123" not in res_err.message


def test_onvif_probe_resolves_rtsp_uri_and_classifies_failures(monkeypatch):
    import onvif

    class FakeMedia:
        def GetProfiles(self):
            return [SimpleNamespace(token="prof-1")]

        def GetStreamUri(self, _req):
            return SimpleNamespace(Uri="rtsp://192.168.1.44:554/onvif_stream")

    class FakeOnvifCamera:
        def __init__(self, host, port, user, pwd, **_kwargs):
            self.host = host
            self.port = port

        def create_media_service(self):
            return FakeMedia()

    monkeypatch.setattr(onvif, "ONVIFCamera", FakeOnvifCamera)
    monkeypatch.setattr(
        probe_mod,
        "probe_rtsp_stream",
        lambda url, username=None, password=None, timeout_seconds=10: ProbeResult(
            status="online",
            message=f"Probed {url}",
            latency_ms=12,
            details={"codec": "h264", "width": 1280, "height": 720, "fps": 25.0},
        ),
    )

    res = probe_mod.probe_onvif_camera("192.168.1.44", 80, "admin", "SecretOnvif", timeout_seconds=5)
    assert res.status == "online"
    assert "onvif_stream" in res.message

    class AuthFailOnvif:
        def __init__(self, *_args, **_kwargs):
            raise RuntimeError("401 Unauthorized for SecretOnvif")

    monkeypatch.setattr(onvif, "ONVIFCamera", AuthFailOnvif)
    res_auth = probe_mod.probe_onvif_camera("192.168.1.44", 80, "admin", "SecretOnvif", timeout_seconds=5)
    assert res_auth.status == "error"
    assert res_auth.message == "Authentication failed"
    assert "SecretOnvif" not in res_auth.message


def test_real_rtsp_probe_to_closed_local_port_returns_offline():
    if not find_executable("ffprobe"):
        import pytest

        pytest.skip("ffprobe not installed; skipping real RTSP closed-port probe test")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        unused_port = s.getsockname()[1]

    res = probe_mod.probe_rtsp_stream(f"rtsp://127.0.0.1:{unused_port}/test", timeout_seconds=3)
    assert res.status == "offline"


def test_concurrent_camera_test_returns_409_for_second_caller(app_ctx, monkeypatch):
    client = app_ctx["client"]
    hdr = auth_header(client, "admin", "admin123")
    facs = client.get("/api/facilities", headers=hdr).json()
    fac_id = facs[0]["id"]
    loc_id = facs[0]["locations"][0]["id"]

    created = client.post(
        "/api/cameras",
        headers=hdr,
        json={
            "camera_code": "CAM-CONC",
            "name": "Concurrent Test Cam",
            "source_type": "CCTV",
            "source_mode": "LIVE",
            "facility_id": fac_id,
            "location_id": loc_id,
            "protocol": "RTSP",
            "stream_url": "rtsp://127.0.0.1:8554/test",
        },
    )
    assert created.status_code == 201
    cam_id = created.json()["id"]

    entered = threading.Event()
    release = threading.Event()

    def slow_probe(**_kwargs):
        entered.set()
        release.wait(timeout=5)
        return ProbeResult(status="offline", message="Simulated offline", latency_ms=15, details=None)

    monkeypatch.setattr(camera_service, "run_probe_blocking", slow_probe)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(lambda: client.post(f"/api/cameras/{cam_id}/test", headers=hdr))
        assert entered.wait(timeout=3)
        f2 = pool.submit(lambda: client.post(f"/api/cameras/{cam_id}/test", headers=hdr))
        r2 = f2.result()
        release.set()
        r1 = f1.result()

    assert r1.status_code == 200
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "TEST_IN_PROGRESS"


def test_mobile_live_and_recorded_upload_lifecycle(app_ctx, sample_mp4_bytes):
    client = app_ctx["client"]
    SessionLocal = app_ctx["SessionLocal"]
    hdr = auth_header(client, "admin", "admin123")
    facs = client.get("/api/facilities", headers=hdr).json()
    fac_id = facs[0]["id"]
    loc_id = facs[0]["locations"][0]["id"]

    # Mobile LIVE test when idle -> offline (Phase 3 real connection state)
    mob = client.post(
        "/api/cameras",
        headers=hdr,
        json={
            "camera_code": "CAM-MOB1",
            "name": "Patrol Phone",
            "source_type": "MOBILE",
            "source_mode": "LIVE",
            "facility_id": fac_id,
            "location_id": loc_id,
        },
    )
    assert mob.status_code == 201
    mob_id = mob.json()["id"]
    mob_test = client.post(f"/api/cameras/{mob_id}/test", headers=hdr)
    assert mob_test.status_code == 200
    assert mob_test.json()["status"] == "offline"
    assert "No operator" in mob_test.json()["message"]

    # Upload to LIVE camera rejected
    bad_mode = client.post(
        f"/api/cameras/{mob_id}/source-upload",
        headers=hdr,
        files={"file": ("clip.mp4", sample_mp4_bytes, "video/mp4")},
    )
    assert bad_mode.status_code == 422

    # Create RECORDED camera without file -> configured, "No video uploaded"
    rec = client.post(
        "/api/cameras",
        headers=hdr,
        json={
            "camera_code": "CAM-REC1",
            "name": "Recorded Gate",
            "source_type": "CCTV",
            "source_mode": "RECORDED",
            "facility_id": fac_id,
            "location_id": loc_id,
        },
    )
    assert rec.status_code == 201
    assert rec.json()["status"] == "configured"
    assert rec.json()["last_test_message"] == "No video uploaded"
    rec_id = rec.json()["id"]

    # Disallowed extension -> 422
    bad_ext = client.post(
        f"/api/cameras/{rec_id}/source-upload",
        headers=hdr,
        files={"file": ("malware.exe", b"MZ12345", "application/octet-stream")},
    )
    assert bad_ext.status_code == 422

    # Text file renamed .mp4 -> 422 (ffprobe rejects)
    fake_mp4 = client.post(
        f"/api/cameras/{rec_id}/source-upload",
        headers=hdr,
        files={"file": ("fake.mp4", b"this is plain text not an mp4", "video/mp4")},
    )
    assert fake_mp4.status_code == 422

    # Oversize upload -> 413 when MAX_UPLOAD_MB=1
    app_ctx["settings"].MAX_UPLOAD_MB = 1
    try:
        too_big = b"\x00" * (1024 * 1024 + 512)
        over = client.post(
            f"/api/cameras/{rec_id}/source-upload",
            headers=hdr,
            files={"file": ("huge.mp4", too_big, "video/mp4")},
        )
        assert over.status_code in {413, 422}
    finally:
        app_ctx["settings"].MAX_UPLOAD_MB = 500

    # Path traversal filename -> stored safely inside storage/videos with UUID storage_key
    up1 = client.post(
        f"/api/cameras/{rec_id}/source-upload",
        headers=hdr,
        files={"file": ("../../evil.mp4", sample_mp4_bytes, "video/mp4")},
    )
    assert up1.status_code == 200, up1.text
    assert up1.json()["source"]["media"]["original_filename"] == "evil.mp4"
    assert up1.json()["source"]["media"]["duration_seconds"] > 0

    stored_files = list(app_ctx["storage_dir"].iterdir())
    assert len(stored_files) == 1
    assert stored_files[0].parent == app_ctx["storage_dir"]
    assert "evil" not in stored_files[0].name

    # Test recorded camera -> online with codec/resolution details
    test_rec = client.post(f"/api/cameras/{rec_id}/test", headers=hdr)
    assert test_rec.status_code == 200
    assert test_rec.json()["status"] == "online"
    assert test_rec.json()["details"]["codec"] == "h264"
    assert test_rec.json()["details"]["width"] == 160

    # Replace file -> previous media_object marked is_active=False, status reset to configured
    up2 = client.post(
        f"/api/cameras/{rec_id}/source-upload",
        headers=hdr,
        files={"file": ("second.mp4", sample_mp4_bytes, "video/mp4")},
    )
    assert up2.status_code == 200
    assert up2.json()["status"] == "configured"
    assert up2.json()["source"]["media"]["original_filename"] == "second.mp4"

    with SessionLocal() as db:
        medias = list(db.scalars(select(MediaObject).order_by(MediaObject.id.asc())).all())
        assert len(medias) == 2
        assert medias[0].is_active is False
        assert medias[1].is_active is True

        actions = {row.action for row in db.scalars(select(AuditLog)).all()}
        assert {"CAMERA_TESTED", "CAMERA_SOURCE_UPLOADED"}.issubset(actions)
