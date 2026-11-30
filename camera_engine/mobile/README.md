# Mobile Live Source Engine (Phase 3)

Pure Python / `asyncio` / `aiortc` media engine managing phone WebRTC publishers and desktop Monitoring viewers without any FastAPI or database dependencies.

## Modules

- `gateway.py` — `MobileStreamManager`: manages `idle -> connecting -> connected -> reconnecting -> ended` sessions, single active publisher per camera, `connect_timeout` / `frame_stall` / `reconnect_grace` watchdogs, always-on publisher track consumer, `MediaRelay(..., buffered=False)` viewer fan-out, and injectable clock/peer-connection factory for deterministic tests.
- `sdp_validation.py` — validates SDP offers: enforces `type == "offer"`, size bounds (`MAX_SDP_BYTES`), single `video` m-section, rejects `m=audio` (`AUDIO_NOT_ALLOWED`) and `m=application`/data channels (`INVALID_SDP`), and verifies publisher vs `recvonly` viewer directions without exposing SDP payloads.
- `frame_slot.py` — `LatestFrameSlot`: bounded size-1 frame snapshot slot per active stream (for upcoming Phase 5 inference workers).
- `stats.py` — `SlidingWindowStats`: cumulative frame counter, resolution, and 5-second sliding-window FPS calculation.
