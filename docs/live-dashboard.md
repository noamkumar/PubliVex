# Live Dashboard (`/`) & 4 Simultaneous Video Panels

PubliVex Update Pass U2 makes the Dashboard (`/`) the primary live situational view with **4 independent live panels** and an **Offline video (uploaded file)** option alongside registered `LIVE` (RTSP CCTV / WebRTC Mobile) and `RECORDED` cameras.

---

## 1. Four Simultaneous Dashboard Panels (`MAX_LIVE_PANEL_SESSIONS = 4`)

- Each of Panels 1–4 (`LivePanel`) can independently bind to:
  - A registered `CCTV` (`LIVE` or `RECORDED`) camera,
  - A registered `MOBILE` WebRTC camera (`DEMO-PHONE` or any mobile source), or
  - **`Offline video (uploaded file)`** (`__OFFLINE_VIDEO__`), which uploads/picks a clip from the Video Library and starts an isolated `session_mode = "live_paced"` stream on a lazily allocated hidden system camera (`OFFLINE-VIDEO-1..8` under the `"Offline videos"` facility).
- **No Camera Registration Cap**: Admin users may register and enable any number of cameras (`max_active_sources = null`). Concurrency limits apply strictly to active analysis sessions: up to **4** simultaneous `live_paced`/LIVE panel sessions (`PANEL_LIMIT_REACHED` `409`) plus up to **4** simultaneous `/video-processing` batch jobs (`BATCH_LIMIT_REACHED` `409`, `MAX_CONCURRENT_PROCESSING = 8`).
- **Isolated Session Stop**: Clicking **Stop** on any panel calls `POST /api/processing/sessions/{session_id}/stop`, stopping only that `session_id` without interrupting concurrent panels or batch runs on the same clip or camera.

---

## 2. Smooth Offline Playback, Lag Warning & Codec Fallback

- **`1.0x` Smooth HTML5 Playback**: In `live_paced` panel mode, clips upload (optionally auto-checking an on-screen OCR clock within bounded sampling), request a short-lived playback ticket (`POST /api/videos/{id}/playback-ticket`), and play continuously at `1.0x` via HTTP `Range` streaming without forced buffer-hold pausing.
- **`"Analysis behind"` Indicator & `drop_oldest` Pacing**: When CPU analysis takes longer than real-time `1.0x` video playback or `low_coverage_warning` triggers, the scheduler preserves real-time overlay freshness using a bounded `maxsize=1` (`drop_oldest`) live-class mailbox (`3:1` Smooth Weighted Round-Robin priority over batch jobs) and the panel displays a non-blocking **`"Analysis behind"`** badge plus **Replay** controls (`source="database"` replay via `GET /api/videos/{id}/overlay?session_id=...`).
- **Unsupported Codec Fallback**: If the browser `<video>` element cannot natively decode a legacy container/codec (e.g. legacy MPEG-4/AVI), `LivePanel` automatically switches to rendering live/buffered sampled JPEG frames with aligned SVG face overlays (showing `"Waiting for sampled frames..."` cleanly until the first sampled frame arrives).

---

## 3. Live Highlight Style, Plain Context Snapshots & Demo `review_policy = 'off'`

- **Reference-Style Live Overlays (U4 Part A)**:
  - Default `overlay_style = 'reference'` draws a crisp **3 px highlight box** (`#ef4444` red reference bar, or `#22c55e` green option in **Settings > Live display**) with a bold white bottom name bar (`min-width: 80px`, overlap-avoidance stacking, Unicode-safe ellipsis + tooltip).
  - Borderline/ambiguous candidates render amber boxes with **`Name?`**; unregistered/no-match faces are hidden by default in demo mode (`show_unregistered_boxes = false`).
  - Smooth visual continuity interpolates linearly between neighbouring detection results per `(track_id, person)` on synced playback and holds/extrapolates (`<= 0.4 s`, clears at `1.5 s` staleness) cleanly on live streams via a single `requestAnimationFrame` SVG overlay layer.
- **Plain Face-Centered Snapshots (U4 Part B)**:
  - Evidence crops store encrypted **`0.4` margin** padded face context (`EVIDENCE_CONTEXT_MARGIN = 0.4`, longest side `<= 480 px`, crop-relative box metadata in `bbox_json.crop_bbox_norm`) and render **without any drawn bounding box** by default (`snapshot_draw_box = false`). Clicking **Inspect** or a feed thumbnail opens the detail modal + expandable **Snapshot Lightbox** with Prev/Next keyboard (`←` / `→`) navigation and camera/time/source metadata.
- **Interactive Panel Controls, Theme & Shortcuts (U4 Part G)**:
  - **Dark Theme Default & Persisted Light Toggle**: Navbar sun/moon toggle switches between dark (`#0b1220` canvas) and light themes (`localStorage.publivex_theme`), honoring `prefers-reduced-motion` and `:focus-visible` accessibility outlines.
  - **`2x2` / `1+3` Layout & Double-Click Focus**: Switch between balanced 2x2 grid or `1+3` spotlight layout; double-click any panel (or press `F`) to enlarge/restore without interrupting video streams.
  - **Drag-and-Drop Video & Guided `"Try it"` Tour**: Drop `.mp4`/`.mov`/`.avi`/`.mkv` directly onto Panels 1–4 to upload and play immediately in offline mode, or press **`?`** for the interactive Guided `"Try it"` Tour & shortcut cheat sheet (`1–4` select panel, `Space` play/pause/toggle, `Esc` close/restore).
- **Streamlined Demo Review (`review_policy = 'off'`, U4 Part C)**:
  - Demonstration mode runs purely with `review_policy = 'off'` (converting legacy `'optional'` configs in `0015_phase10u4_u4_updates`), hiding all review buttons/filters/queues/alerts and displaying `"Detected"` / `"Machine match"` language across Dashboard, History, Tracking, Alerts, and Reports.
  - `DEPLOYMENT_MODE = operational` enforces `review_policy = 'required'` and `uncertain_shows_name = false`.
- **Single-Shot Bootstrap & Top-10 Live Updates**:
  - Dashboard initial load uses single-shot `GET /api/dashboard/bootstrap` (`ETag` `304`), `@tanstack/react-query` request deduplication, multiplexed WebSockets, and `animate-row-enter` live updates across **Dashboard**, **Detection History**, **Tracking** (`Live` badge), and **Reports** (auto-refresh toggle).

### UI Previews (Synthetic Fixtures)

- Dashboard (Dark Default): [dashboard-dark.png](screenshots/dashboard-dark.png)
- Dashboard (Light Theme): [dashboard-light.png](screenshots/dashboard-light.png)
- History Snapshot Lightbox: [history-lightbox.png](screenshots/history-lightbox.png)
- Tracking Live Timeline: [tracking-live.png](screenshots/tracking-live.png)
- Settings Model Status & Live Display: [settings-models.png](screenshots/settings-models.png), [settings-live-display.png](screenshots/settings-live-display.png)
- Responsive Phone Layout: [mobile-viewport.png](screenshots/mobile-viewport.png)
