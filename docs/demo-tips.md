# PubliVex Demo Tips & Troubleshooting

Practical recommendations to get reliable "names in boxes" on uploaded videos, 4 Dashboard live panels, batch OCR jobs, and phone cameras in Demonstration Mode.

---

## 1. Camera Setup, Multi-Photo Enrollment & Lighting

- **Enroll up to 5 reference angles/lighting conditions per profile (`MAX_REFERENCE_PHOTOS = 5`):** On `/faces`, open a profile's **View** modal and click **+ Add another photo** to enroll clearer frontal, slight side, or varied lighting photos so the matcher evaluates all active photos (`max` similarity per person).
- **Front/three-quarter lighting works best.** Avoid strong backlighting (window or bright doorway right behind the subject).
- **Sensitivity profiles for unclear CCTV:** For distant, compressed, or low-light clips where faces are ~32–49px, try **`balanced`** (`40px / 0.50 / det_size=800`) or **`cctv_relaxed`** (`32px / 0.40 / det_size=960`), keeping in mind lower thresholds are provisional estimates until calibrated.

---

## 2. Live Dashboard 4 Panels & Batch Video Processing

- **Run offline videos directly on Dashboard (`/`) or in batch on `/video-processing`:**
  - Dashboard Panels 1–4 allow selecting **Offline video (uploaded file)** (`__OFFLINE_VIDEO__`) alongside registered cameras — no camera registration cap applies (`MAX_ACTIVE_SOURCES` removed).
  - Up to **4 live panels** (`live_paced`) and **4 batch jobs** can run simultaneously (`MAX_CONCURRENT_PROCESSING = 8`, with `3:1` scheduler priority for live panels).
- **Drag-and-drop & `1+3` Spotlight on Dashboard (`/`):**
  - Drag any `.mp4`/`.mov`/`.avi`/`.mkv` directly onto Dashboard Panels 1–4 to upload and start offline playback automatically, or use **2x2** / **1+3** layout toggles (`F` or double-click any panel to enlarge, `1–4` to switch focus, `?` for the Guided `"Try it"` tour & shortcuts).
  - Switch between the default Dark UI and Light theme anytime via the topbar Sun/Moon button (`publivex_theme`).
- **Smooth `1.0x` playback & `"Analysis behind"`:** Dashboard offline playback runs smoothly at `1.0x`. If CPU inference falls behind real time, `FACE_WORKERS=2` + motion gating + track re-ID cache preserve high frame responsiveness, an **`"Analysis behind"`** indicator appears if behind, and persisted overlays replay cleanly afterward via **Replay** with smooth track interpolation.
- **On-Screen Clock (OCR) for surveillance clips:** In `/video-processing`, click **Detect on-screen clock** (or draw a **Custom box** around the burned-in timestamp corner), resolve `MM/DD/YYYY` vs `DD/MM/YYYY` and timezone if prompted, or choose **Unknown clock (time unknown)** if no clock exists.
- **Streamlined Demo UI & Plain Snapshots:** Review buttons, Pending queues, and alert review tabs are completely off (`review_policy = 'off'`) in demo mode. Live panels highlight enrolled faces (`Name` in red reference bar or green option, borderline `Name?` in amber), while stored snapshots show plain, box-free `0.4`-margin face crops openable in the high-res **Snapshot Lightbox** (`←`/`→`).
- **Two-Mode Demo Delete Face & Model Re-Extraction:** Demo operators with `enroll` permission (and admins) can click **Delete face** on `/faces` to delete a person + detections/samples cleanly (with immediate cache & WS live-overlay eviction) or remove them from recognition only. After upgrading model weights, run **Settings > Re-extract features for all reference photos** (or `python -m app.cli reextract-embeddings`).

---

## 3. Codec Support & Phone Camera Over Wi-Fi / LAN

- Use `.mp4` (H.264 video) for native HTML5 `<video>` hardware/software decoding and millisecond Replay seek.
- Other supported containers (`.mov`, `.avi`, `.mkv`) still run server-side; if the browser cannot decode a codec natively, panels fall back automatically to sampled JPEG frames with aligned overlays (`Waiting for sampled frames...` until the first frame arrives).
- Mobile Safari (iOS) and Chrome (Android) **require HTTPS** for `getUserMedia` camera access when opening a LAN IP (`https://<PC_LAN_IP>:8000/mobile-camera?camera=DEMO-PHONE`). Launch with `.\deploy\demo.ps1 -Https`, accept the dev cert warning once, sign in, verify `DEMO-PHONE`, and tap **Start Streaming**.
- `deploy/demo.ps1` sets `FACE_ORT_INTRA_OP_THREADS=4` and `FACE_ORT_INTER_OP_THREADS=1` automatically when unset in the shell.
