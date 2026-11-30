# Mobile WebRTC Test Matrix (Physical Devices)

> Status values must reflect actual physical-device test execution. As required by Phase 3 Hard Rule 8 (no physical phone/browser verification has been executed in this automated build environment), every row below starts as `NOT TESTED`. Update a row only after executing that exact test case on the listed device and browser.

| ID | Category | Test Scenario | Target Device / Browser | Expected Outcome | Status | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| MTM-01 | HTTPS & Permissions | Open `https://<LAN-IP>:5173/mobile-camera` and accept dev TLS cert | Android Chrome (latest) | Page loads cleanly; `navigator.mediaDevices.getUserMedia` is available | NOT TESTED | |
| MTM-02 | HTTPS & Permissions | Open plain `http://<LAN-IP>:5173/mobile-camera` | Android Chrome / iOS Safari | UI shows clear HTTPS required warning; Start button disabled | NOT TESTED | |
| MTM-03 | Video-Only Capture | Start stream on assigned `MOBILE + LIVE` camera | Android Chrome (latest) | Camera prompt asks video only (no microphone indicator); preview renders | NOT TESTED | |
| MTM-04 | Video-Only Capture | Start stream on assigned `MOBILE + LIVE` camera | iOS Safari (iOS 17+) | Camera prompt asks video only; stream reaches server (`LIVE TO SERVER`) | NOT TESTED | |
| MTM-05 | Desktop Monitoring | Watch active phone stream on desktop `/monitoring` panel | Windows Chrome (latest) | Video renders, frames advance, green `LIVE` badge + real FPS appear | NOT TESTED | |
| MTM-06 | Desktop Monitoring | Watch active phone stream concurrently from 2+ desktop panels | Windows Edge / Firefox | All panels relay smoothly without server backlog or sample fallback | NOT TESTED | |
| MTM-07 | Lens Toggle | Toggle Back (`environment`) / Front (`user`) camera cleanly | Android Chrome / iOS Safari | Active camera stops cleanly without leaked LED, restarts on selected lens | NOT TESTED | |
| MTM-08 | Single Publisher | Second operator or second phone tab clicks Start on same camera | 2 phones or phone + laptop | Second caller receives `409 CAMERA_IN_USE`; first stream stays intact | NOT TESTED | |
| MTM-09 | RBAC Assignment | Unassigned operator checks `/mobile-camera` and POST offer | Android Chrome | Camera hidden from assigned list; direct API returns `403 NOT_ASSIGNED` | NOT TESTED | |
| MTM-10 | Admin Release | Admin clicks **Release** in `/cameras` during active phone stream | Desktop + Android Chrome | Phone receives `session_ended` (`admin_release`), stops tracks & wake lock | NOT TESTED | |
| MTM-11 | Assignment Revoke | Admin unassigns streaming operator via **Operators** dialog | Desktop + Phone | Active session terminates (`assignment_revoked`) and camera goes `offline` | NOT TESTED | |
| MTM-12 | Disable While Live | Admin clicks **Disable** on actively streaming camera | Desktop + Phone | Session ends (`camera_disabled`), desktop panel drops `LIVE` immediately | NOT TESTED | |
| MTM-13 | Network Drop / Resume | Disable phone Wi-Fi for ~8s, then re-enable within 30s grace | Android Chrome / iOS Safari | Server transitions `reconnecting` (desktop loses `LIVE`), phone resumes same `session_id` | NOT TESTED | |
| MTM-14 | Timeout Cleanup | Turn off phone Wi-Fi and leave offline > 35s | Desktop + Phone | Session closes (`reconnect_timeout`), viewers detached, camera `offline` | NOT TESTED | |
| MTM-15 | Background / Sleep | Screen lock / background browser tab for 15 minutes during patrol | iOS Safari / Android Chrome | Screen Wake Lock prevents sleep when foregrounded; OS kill cleanly times out server session | NOT TESTED | |
| MTM-16 | Explicit Stop & Teardown | Tap **Stop Streaming** then close browser tab | Android Chrome / iOS Safari | Camera hardware indicator turns off immediately; `stream_sessions` row ends | NOT TESTED | |
| MTM-17 | Server Restart | Kill Uvicorn while phone active, restart Uvicorn (`--workers 1`) | Windows Backend + Phone | Startup reconcile closes stale `stream_sessions` (`server_restart`), status `offline` | NOT TESTED | |
