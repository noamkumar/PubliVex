from __future__ import annotations

import asyncio
from fractions import Fraction
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet
import httpx
import numpy as np
import pytest
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine, get_db
from app.main import create_app
from app.services.seed_service import seed_initial_data


def _require_webrtc_imports() -> tuple[Any, Any, Any, Any]:
    from camera_engine.mobile.gateway import check_webrtc_available

    ok, err = check_webrtc_available()
    if not ok:
        pytest.skip(f"av/aiortc not importable ({err})")
    from aiortc import RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
    from av import VideoFrame

    return RTCPeerConnection, RTCSessionDescription, VideoStreamTrack, VideoFrame


def _make_synthetic_track(
    video_track_cls: type[Any],
    video_frame_cls: type[Any],
    *,
    width: int = 320,
    height: int = 240,
    fps: int = 10,
) -> Any:
    """Create a synthetic animated RGB->YUV VideoStreamTrack without top-level av/aiortc imports."""

    class _SyntheticVideoTrack(video_track_cls):
        kind = "video"

        def __init__(self) -> None:
            super().__init__()
            self.width = width
            self.height = height
            self.fps = fps
            self._frame_interval = 1.0 / fps
            self._counter = 0
            self._start_time: float | None = None

        async def recv(self) -> Any:
            loop = asyncio.get_running_loop()
            if self._start_time is None:
                self._start_time = loop.time()
            target = self._start_time + self._counter * self._frame_interval
            delay = target - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)

            img = np.zeros((self.height, self.width, 3), dtype=np.uint8)
            stripe = (self._counter * 16) % self.width
            img[:, stripe : min(stripe + 24, self.width), 1] = 220
            img[20:60, 20:80, 0] = 200

            frame = video_frame_cls.from_ndarray(img, format="rgb24")
            frame.pts = self._counter * int(90000 / self.fps)
            frame.time_base = Fraction(1, 90000)
            self._counter += 1
            return frame

    return _SyntheticVideoTrack()


async def _gather_complete(pc: Any, timeout: float = 5.0) -> None:
    if pc.iceGatheringState == "complete":
        return
    done = asyncio.Event()

    @pc.on("icegatheringstatechange")
    def _on_gather() -> None:
        if pc.iceGatheringState == "complete":
            done.set()

    if pc.iceGatheringState == "complete":
        return
    try:
        await asyncio.wait_for(done.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        pass


@pytest.mark.webrtc
def test_real_aiortc_publisher_relay_viewer_and_stop(tmp_path: Path) -> None:
    RTCPeerConnection, RTCSessionDescription, VideoStreamTrack, VideoFrame = _require_webrtc_imports()

    async def scenario() -> None:
        db_file = tmp_path / "webrtc_int.db"
        storage_dir = tmp_path / "storage"
        storage_dir.mkdir(parents=True, exist_ok=True)
        settings = Settings(
            DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
            JWT_SECRET="pytest-webrtc-jwt-secret-key-at-least-32-chars",
            SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
            BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
            STORAGE_DIR=str(storage_dir),
            MOBILE_VIDEO_MAX_WIDTH=320,
            MOBILE_VIDEO_MAX_HEIGHT=240,
            MOBILE_VIDEO_MAX_FPS=10,
        )
        engine = build_engine(settings.DATABASE_URL)
        Base.metadata.create_all(bind=engine)
        SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        with SessionLocal() as seed_db:
            from tests.conftest import clear_test_must_change_password

            seed_initial_data(seed_db, settings)
            clear_test_must_change_password(seed_db)

        app = create_app(custom_settings=settings)

        def override_get_db():
            s = SessionLocal()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = override_get_db
        runtime = app.state.mobile_runtime

        pub_pc = RTCPeerConnection()
        pub_track = _make_synthetic_track(VideoStreamTrack, VideoFrame, width=320, height=240, fps=10)
        viewer_pc = RTCPeerConnection()
        viewer_frames: list[tuple[int, int]] = []
        viewer_done = asyncio.Event()
        viewer_task: asyncio.Task[Any] | None = None

        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                admin_tok = (
                    await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
                ).json()["access_token"]
                op_tok = (
                    await client.post("/api/auth/login", json={"username": "operator", "password": "operator123"})
                ).json()["access_token"]
                admin_hdr = {"Authorization": f"Bearer {admin_tok}"}
                op_hdr = {"Authorization": f"Bearer {op_tok}"}

                fac_id = (
                    await client.post(
                        "/api/facilities",
                        headers=admin_hdr,
                        json={"name": "WebRTC Test Site", "facility_type": "custom"},
                    )
                ).json()["id"]
                loc_id = (
                    await client.post(
                        f"/api/facilities/{fac_id}/locations",
                        headers=admin_hdr,
                        json={"name": "Entryway", "location_type": "zone"},
                    )
                ).json()["id"]
                cam_id = (
                    await client.post(
                        "/api/cameras",
                        headers=admin_hdr,
                        json={
                            "camera_code": "CAM-RTC1",
                            "name": "WebRTC Real Test",
                            "source_type": "MOBILE",
                            "source_mode": "LIVE",
                            "facility_id": fac_id,
                            "location_id": loc_id,
                        },
                    )
                ).json()["id"]

                users = (await client.get("/api/users", headers=admin_hdr)).json()
                op_id = next(u["id"] for u in users if u["username"] == "operator")
                await client.put(
                    f"/api/cameras/{cam_id}/operators",
                    headers=admin_hdr,
                    json={"user_ids": [op_id]},
                )

                # Publisher connects sendonly video-only peer connection
                pub_pc.addTransceiver(pub_track, direction="sendonly")
                pub_offer = await pub_pc.createOffer()
                await pub_pc.setLocalDescription(pub_offer)
                await _gather_complete(pub_pc)

                pub_resp = await client.post(
                    f"/api/cameras/{cam_id}/mobile/offer",
                    headers=op_hdr,
                    json={
                        "sdp": pub_pc.localDescription.sdp,
                        "type": pub_pc.localDescription.type,
                        "facing_mode": "environment",
                    },
                )
                assert pub_resp.status_code == 200, pub_resp.text
                pub_answer = pub_resp.json()
                session_id = pub_answer["session_id"]

                await pub_pc.setRemoteDescription(
                    RTCSessionDescription(sdp=pub_answer["sdp"], type=pub_answer["type"])
                )

                # Wait until server observes connected + real frames in LatestFrameSlot
                for _ in range(80):
                    summary = runtime.gateway.get_camera_summary(cam_id)
                    if summary["state"] == "connected" and summary["frames_received"] >= 5:
                        break
                    await asyncio.sleep(0.1)

                summary = runtime.gateway.get_camera_summary(cam_id)
                assert summary["state"] == "connected"
                assert summary["frames_received"] >= 5
                slot = runtime.gateway.get_frame_slot(cam_id)
                assert slot is not None and slot.get_latest() is not None
                assert slot.get_latest().width == 320
                assert slot.get_latest().height == 240

                # Viewer attaches recvonly over MediaRelay(buffered=False)
                viewer_pc.addTransceiver("video", direction="recvonly")

                @viewer_pc.on("track")
                def _on_viewer_track(vtrack: Any) -> None:
                    async def _drain() -> None:
                        try:
                            while len(viewer_frames) < 5:
                                frm = await vtrack.recv()
                                viewer_frames.append((frm.width, frm.height))
                        finally:
                            viewer_done.set()

                    nonlocal viewer_task
                    viewer_task = asyncio.create_task(_drain())

                v_offer = await viewer_pc.createOffer()
                await viewer_pc.setLocalDescription(v_offer)
                await _gather_complete(viewer_pc)

                v_resp = await client.post(
                    f"/api/cameras/{cam_id}/viewer/offer",
                    headers=admin_hdr,
                    json={"sdp": viewer_pc.localDescription.sdp, "type": viewer_pc.localDescription.type},
                )
                assert v_resp.status_code == 200, v_resp.text
                v_ans = v_resp.json()
                await viewer_pc.setRemoteDescription(
                    RTCSessionDescription(sdp=v_ans["sdp"], type=v_ans["type"])
                )

                await asyncio.wait_for(viewer_done.wait(), timeout=12.0)
                assert len(viewer_frames) >= 5
                assert viewer_frames[0] == (320, 240)

                # Explicit stop releases session and tears down viewer
                stop_resp = await client.post(
                    f"/api/cameras/{cam_id}/mobile/stop",
                    headers=op_hdr,
                    json={"session_id": session_id},
                )
                assert stop_resp.status_code == 200
                assert stop_resp.json()["stopped"] is True
                assert runtime.gateway.get_camera_summary(cam_id)["state"] == "idle"
                assert runtime.gateway.total_viewers() == 0

        if viewer_task is not None:
            viewer_task.cancel()
        pub_track.stop()
        await pub_pc.close()
        await viewer_pc.close()
        engine.dispose()

    asyncio.run(scenario())


@pytest.mark.webrtc
def test_real_aiortc_publisher_feeds_processing_stop_waiting_and_resume_same_session(tmp_path: Path) -> None:
    RTCPeerConnection, RTCSessionDescription, VideoStreamTrack, VideoFrame = _require_webrtc_imports()
    from camera_engine.frame_bus import BackpressurePolicy, FrameConsumer
    from camera_engine.frame_packet import FramePacket

    async def scenario() -> None:
        db_file = tmp_path / "webrtc_proc.db"
        storage_dir = tmp_path / "storage"
        storage_dir.mkdir(parents=True, exist_ok=True)
        settings = Settings(
            DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
            JWT_SECRET="pytest-webrtc-proc-secret-at-least-32-chars",
            SECRETS_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
            BIOMETRIC_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
            STORAGE_DIR=str(storage_dir),
            MOBILE_VIDEO_MAX_WIDTH=320,
            MOBILE_VIDEO_MAX_HEIGHT=240,
            MOBILE_VIDEO_MAX_FPS=10,
        )
        engine = build_engine(settings.DATABASE_URL)
        Base.metadata.create_all(bind=engine)
        SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        with SessionLocal() as seed_db:
            from tests.conftest import clear_test_must_change_password

            seed_initial_data(seed_db, settings)
            clear_test_must_change_password(seed_db)

        app = create_app(custom_settings=settings)

        def override_get_db():
            s = SessionLocal()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = override_get_db
        runtime = app.state.mobile_runtime

        packets: list[FramePacket] = []

        class _ProcCollector(FrameConsumer):
            name = "webrtc_proc_collector"
            policy: BackpressurePolicy = "drop_oldest"
            queue_maxsize = 32

            async def on_frame(self, packet: FramePacket) -> None:
                packets.append(packet)

        runtime.frame_bus.register_consumer(_ProcCollector())

        pub_pc_1 = RTCPeerConnection()
        pub_track_1 = _make_synthetic_track(VideoStreamTrack, VideoFrame, width=320, height=240, fps=10)
        pub_pc_2 = RTCPeerConnection()
        pub_track_2 = _make_synthetic_track(VideoStreamTrack, VideoFrame, width=320, height=240, fps=10)

        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                admin_tok = (
                    await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
                ).json()["access_token"]
                op_tok = (
                    await client.post("/api/auth/login", json={"username": "operator", "password": "operator123"})
                ).json()["access_token"]
                admin_hdr = {"Authorization": f"Bearer {admin_tok}"}
                op_hdr = {"Authorization": f"Bearer {op_tok}"}

                fac_id = (
                    await client.post(
                        "/api/facilities",
                        headers=admin_hdr,
                        json={"name": "Mobile Proc Site", "facility_type": "custom"},
                    )
                ).json()["id"]
                loc_id = (
                    await client.post(
                        f"/api/facilities/{fac_id}/locations",
                        headers=admin_hdr,
                        json={"name": "Patrol", "location_type": "zone"},
                    )
                ).json()["id"]
                cam_id = (
                    await client.post(
                        "/api/cameras",
                        headers=admin_hdr,
                        json={
                            "camera_code": "CAM-MRTC",
                            "name": "Mobile Proc WebRTC",
                            "source_type": "MOBILE",
                            "source_mode": "LIVE",
                            "facility_id": fac_id,
                            "location_id": loc_id,
                            "sample_fps": 4.0,
                            "max_frame_side": 320,
                        },
                    )
                ).json()["id"]
                users = (await client.get("/api/users", headers=admin_hdr)).json()
                op_id = next(u["id"] for u in users if u["username"] == "operator")
                await client.put(f"/api/cameras/{cam_id}/operators", headers=admin_hdr, json={"user_ids": [op_id]})

                # 1) Publisher #1 connects via real WebRTC signaling
                pub_pc_1.addTransceiver(pub_track_1, direction="sendonly")
                await pub_pc_1.setLocalDescription(await pub_pc_1.createOffer())
                await _gather_complete(pub_pc_1)
                pub1_resp = await client.post(
                    f"/api/cameras/{cam_id}/mobile/offer",
                    headers=op_hdr,
                    json={"sdp": pub_pc_1.localDescription.sdp, "type": pub_pc_1.localDescription.type},
                )
                assert pub1_resp.status_code == 200, pub1_resp.text
                pub1_ans = pub1_resp.json()
                mob_sess_1 = pub1_ans["session_id"]
                await pub_pc_1.setRemoteDescription(RTCSessionDescription(sdp=pub1_ans["sdp"], type=pub1_ans["type"]))

                for _ in range(80):
                    if runtime.gateway.get_camera_summary(cam_id)["frames_received"] >= 3:
                        break
                    await asyncio.sleep(0.1)

                # Start Phase 5 processing session
                st_resp = await client.post(f"/api/cameras/{cam_id}/processing/start", headers=op_hdr, json={})
                assert st_resp.status_code == 200, st_resp.text
                proc_session_id = st_resp.json()["id"]

                for _ in range(60):
                    if len(packets) >= 3:
                        break
                    await asyncio.sleep(0.1)
                assert len(packets) >= 3
                assert all(p.session_id == proc_session_id for p in packets)
                assert all(p.timestamp_source == "server_receive" for p in packets)
                assert all(p.timestamp_known is True for p in packets)
                assert [p.seq for p in packets] == list(range(1, len(packets) + 1))

                # 2) Publisher #1 stops -> processing enters waiting_for_source with SAME session_id
                await client.post(
                    f"/api/cameras/{cam_id}/mobile/stop",
                    headers=op_hdr,
                    json={"session_id": mob_sess_1},
                )
                pub_track_1.stop()
                await pub_pc_1.close()

                waiting_seen = False
                for _ in range(40):
                    st_wait = (await client.get(f"/api/cameras/{cam_id}/processing/status", headers=op_hdr)).json()
                    if st_wait["processing"]["state"] == "waiting_for_source":
                        waiting_seen = True
                        assert st_wait["processing"]["session_id"] == proc_session_id
                        break
                    await asyncio.sleep(0.1)
                assert waiting_seen

                count_before_resume = len(packets)
                # Confirm no duplicate frames produced while idle
                await asyncio.sleep(0.35)
                assert len(packets) == count_before_resume

                # 3) Publisher #2 resumes via real signaling -> SAME processing session_id returns to running & continues incrementing seq
                pub_pc_2.addTransceiver(pub_track_2, direction="sendonly")
                await pub_pc_2.setLocalDescription(await pub_pc_2.createOffer())
                await _gather_complete(pub_pc_2)
                pub2_resp = await client.post(
                    f"/api/cameras/{cam_id}/mobile/offer",
                    headers=op_hdr,
                    json={"sdp": pub_pc_2.localDescription.sdp, "type": pub_pc_2.localDescription.type},
                )
                assert pub2_resp.status_code == 200, pub2_resp.text
                pub2_ans = pub2_resp.json()
                mob_sess_2 = pub2_ans["session_id"]
                await pub_pc_2.setRemoteDescription(RTCSessionDescription(sdp=pub2_ans["sdp"], type=pub2_ans["type"]))

                resumed_running = False
                for _ in range(80):
                    st_res = (await client.get(f"/api/cameras/{cam_id}/processing/status", headers=op_hdr)).json()
                    if st_res["processing"]["state"] == "running" and len(packets) >= count_before_resume + 2:
                        resumed_running = True
                        assert st_res["processing"]["session_id"] == proc_session_id
                        break
                    await asyncio.sleep(0.1)
                assert resumed_running
                assert [p.seq for p in packets] == list(range(1, len(packets) + 1))

                # Cleanly stop processing and second mobile stream
                stop_proc = await client.post(f"/api/cameras/{cam_id}/processing/stop", headers=op_hdr)
                assert stop_proc.status_code == 200
                await client.post(
                    f"/api/cameras/{cam_id}/mobile/stop",
                    headers=op_hdr,
                    json={"session_id": mob_sess_2},
                )

        pub_track_1.stop()
        pub_track_2.stop()
        await pub_pc_1.close()
        await pub_pc_2.close()
        engine.dispose()

    asyncio.run(scenario())
