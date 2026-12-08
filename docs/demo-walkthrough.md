# PubliVex Demonstration Walkthrough (Phase 10B + Update Pass U1)

Follow these steps to launch PubliVex locally with one command and see live face bounding boxes, machine-matched names, and recorded clip replays in minutes.

---

## 1. Launch with One Command (`Windows PowerShell`)

From the repository root:

```powershell
.\deploy\demo.ps1
```

*(For mobile phone camera streaming over Wi-Fi/LAN, pass `-Https` so mobile browsers allow camera access: `.\deploy\demo.ps1 -Https`.)*

What `deploy/demo.ps1` does automatically:
1. Checks Python (`3.11+`), creates `backend/.venv` and installs `requirements.txt` if needed.
2. Creates `backend/.env` from `.env.example` with fresh secrets and `DEPLOYMENT_MODE=demo` (refusing to run if `.env` is already set to `DEPLOYMENT_MODE=operational`).
3. Sets `FACE_ORT_INTRA_OP_THREADS=4` and `FACE_ORT_INTER_OP_THREADS=1` if unset.
4. Runs `python -m app.cli db-upgrade` and builds `frontend/dist` if missing.
5. Prompts to create an admin user interactively if the database has `0` users, prints local + LAN URLs, opens the browser, and starts the single-worker server.

---

## 2. Register Participating Faces

1. Sign in at `http://localhost:8000` (or `https://localhost:8000` with `-Https`).
2. Complete any initial forced password update if prompted.
3. On the **Dashboard**, notice the **Getting started** prompt when `0` faces are registered. Click **Register First Face** (`/register`).
4. Enter a participant name, unique case reference, check consenting participant confirmation, upload a clear portrait photo, and submit.

---

## 3. Option A — Drop a Local Video Clip (`DEMO-VIDEO`)

1. Return to the **Dashboard** (`/`) and select **Local Video** inside the **Quick Start Demo** card.
2. Drag and drop an `.mp4`, `.mov`, `.avi`, or `.mkv` video clip (or click **Choose video file**).
3. PubliVex automatically creates/reuses `DEMO-VIDEO` under facility `Demo` / `Demo Room`, uploads the file (with **"Unknown (default)"** recording start time unless a start timestamp is provided), starts face analysis in Panel 1 on the **Dashboard** (`/`):
   - **Confident match:** green box labelled `<Name> — machine match - sim 0.XX (not a probability)` plus an **"In view now"** chip and bottom panel notice:
     `Names are machine matches from enrolled faces, not human-verified. Matching has not been validated (demo).`
   - **Uncertain / close-second-best candidate (`uncertain`):** amber box labelled `Uncertain candidate` with **no display name**, so borderline near-ties or thin margins never display a misleading live name.
   - **Unmatched face:** grey box labelled `No match`.
   - **Blurry/tiny/angled face:** dashed grey box labelled `low quality`.
4. To upload and manage multiple recorded clips (CCTV or Mobile video files) with ticketed seeking, recording timestamp controls, and persisted database replay overlays that survive reload, use **Video Processing** (`/video-processing`).
5. Use **Pause / Play / Replay** or seek on the video timeline; boxes track the video timestamp cleanly without falling back to sample videos.
6. Click **Delete demo video** when finished to stop ingestion and remove the uploaded video from storage.

---

## 4. Option B — Connect a Phone Camera (`DEMO-PHONE`)

1. Inside **Quick Start Demo**, switch to **Connect Phone** and click **Prepare Phone Camera**.
2. `DEMO-PHONE` enters `waiting_for_source` and displays a scannable QR code plus clickable LAN URLs (`/mobile-camera?camera=DEMO-PHONE`) using `PUBLIC_FRONTEND_URL` or detected LAN interface addresses.
3. Scan the QR code on a phone connected to the same Wi-Fi network, sign in with a staff account (the login redirect automatically preserves `?camera=DEMO-PHONE`), tap **Enable Camera** to verify your local preview cleanly, confirm `DEMO-PHONE` is selected, and tap **Start Streaming**.
4. Within seconds, live WebRTC video terminates in FastAPI (`aiortc`) and appears on the Dashboard's 4-panel monitoring wall (`/`), alongside live face overlays and **Top 10 Detection Information** showing source label **`Live mobile camera`**.

---

## 5. Review Policy Toggle (`Optional` vs `Required`)

- In `demo` mode, review defaults to **`optional`** so live names show immediately on boxes and unverified detections are clearly labeled **Machine match** / **Optional review** in Detection History, Alerts (**Mark all as seen**), Tracking, and Reports (**No human-verified sighting (review is optional in demo mode)**).
- You can toggle **Review Policy** (`optional` vs `required`) and **Live Video Face Overlay Settings** at **Settings → Matching, Engine & Storage**.
- Switching to `DEPLOYMENT_MODE=operational` automatically locks **Review Policy** to `required` and defaults live box names **off**.

---

## 6. CLI Multi-Camera Sample Walkthrough (Helper)

For headless 4-camera walkthrough staging in demo mode:

```powershell
cd backend
.\.venv\Scripts\python.exe -m app.cli demo-prepare --facility station --clips-from tests\fixtures\faces\person_a_front.jpg
```
