# PubliVex Demo Tips & Troubleshooting

Practical recommendations to get reliable "names in boxes" on local videos and phone cameras in Demonstration Mode.

## 1. Camera Setup & Lighting

- **Front/three-quarter lighting works best.** Avoid strong backlighting (window or bright doorway right behind the subject).
- **Minimum face size:** Keep subjects close enough that their face is at least `60–80 px` tall on the sampled frame (engine minimum `PROBE_MIN_FACE_PX` defaults to `50`).
- **Look naturally toward the lens during registration:** Upload a sharp, well-lit portrait on `/register` with neutral/slight smile before running Quick Start videos or phone streams.

## 2. Smooth Local Video Playback

- Use `.mp4` (H.264 video) for widest browser hardware/software `<video>` support and accurate millisecond seeking + **Replay**.
- Other supported containers (`.mov`, `.avi`, `.mkv`) are automatically processed server-side cleanly; if your browser cannot decode a legacy `.avi` codec directly, PubliVex automatically falls back to displaying analyzed frames over `/ws/frames`.
- Default demo sampling rate is `DEMO_VIDEO_SAMPLE_FPS=3` (`3` frames/sec). If analysis runs slower than video playback, the player pauses automatically with **`Analysing...`** until the analysis buffer leads playback by `0.1s` again.

## 3. Phone Camera Over Wi-Fi / LAN

- Mobile Safari (iOS) and Chrome (Android) **require HTTPS** for `getUserMedia` camera access when opening a LAN IP (`https://<PC_LAN_IP>:8000/mobile-camera?camera=DEMO-PHONE`).
- Launch with TLS generated automatically using:
  ```powershell
  .\deploy\demo.ps1 -Https
  ```
- Accept the local development certificate warning once on the phone browser, sign in with a staff account (admin or unrestricted operator), verify **DEMO-PHONE** is selected, and tap **Start Streaming**.
- Stale overlays on live phone streams fade smoothly from `0.5s` to `1.5s` so old boxes disappear when a person steps out of view.

## 4. Performance Tuning & Cleanup

- `deploy/demo.ps1` sets `FACE_ORT_INTRA_OP_THREADS=4` and `FACE_ORT_INTER_OP_THREADS=1` automatically when unset in the shell.
- Only **up to 4 enabled camera sources** (`MAX_ACTIVE_SOURCES=4`) can be active at once. Click **Delete demo video** (`DELETE /api/demo/quick-video`) in Quick Start when finished to free the slot and immediately purge the uploaded demo video file from disk.
