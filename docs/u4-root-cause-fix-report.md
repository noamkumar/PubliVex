# PubliVex — U4 Root-Cause Fix Pass Report

Date: 2026-12-07  
Scope: Targeted U4 Root-Cause Bug-Fix Pass (NOT U5). Existing architecture, `buffalo_l` / `w600k_r50` models, and recognition thresholds preserved unchanged. Development database (`backend/publivex.db`) and stored enrollment data preserved untouched.

---

## 1. Executive Summary

All confirmed live and recorded face-detection, recognition, overlay, OCR isolation, and cache-eviction failures diagnosed in `docs/live-detection-diagnostic.md` and `docs/update-u4-final-gap-audit.md` have been resolved and verified across unit tests, integration tests, real `buffalo_l` Playwright end-to-end runs, and the full unfiltered backend and frontend test suites:

1. **CCTV Live Dashboard**: Preserved `processing.analysis` end-to-end across `/api/cameras`, `/api/mobile/cameras`, `/api/dashboard/bootstrap`, `DashboardPage.jsx` (`useStreamStatus(true)` + numeric ID merge), `useFramePreview.js` (unpaired-frame promotion when `analysis_result` / `processing_status` arrives), and `LivePanel.jsx`.
2. **Mobile Live WebRTC**: Added auto-start of `ProcessingSession` (`analysis_enabled=True`, falling back cleanly on `ANALYSIS_UNAVAILABLE`, with reconnect deduplication and first-start adoption), exposed Mobile Live processing controls/badges/counters in `LivePanel.jsx`, suppressed pre-online `waiting_for_source` status spam on `/ws/status`, deduplicated single-camera teardown counts in `SessionGuard.check_once()`, and added privacy-safe IPv4/IPv6 ICE candidate family diagnostics for IPv6/loopback failure diagnosis (`WinError 10049` / `aioice.ice` `FAILED` observed in `backend/logs/publivex.log`).
3. **Recorded & Offline Video Overlays**: Fixed `event_writer._extract_bbox_coords()` so detector `{x, y, w, h}`, `{x1, y1, x2, y2}`, and `[x1, y1, x2, y2]` normalize cleanly to `[0, 1]` `(x1, y1, x2, y2)` while rejecting pixel-scale or zero-area `(0, 0, 0, 0)` boxes; updated `faceOverlayGeometry.normalizeBboxNorm()` to return `null` on zero-area/invalid boxes instead of rendering `2x2 px` dots. Inspected `backend/publivex.db` read-only and confirmed historical `342/342` `detection_samples` rows are `(0,0,0,0)` (documented safest repair: re-process source media rather than synthesizing moving-track boxes).
4. **OCR Isolation & DB Pool Starvation Fix**: Isolated RapidOCR into a dedicated lazy `self._ocr_slot` outside FaceEngine inference slots, configured single-thread ONNX sessions (`use_cls=False`, `intra_op_num_threads=1`, `inter_op_num_threads=1`) and bounded two-band `_AUTO_ROIS` with `timeout_seconds=12.0`, released read-only FastAPI `Depends(get_db)` sessions using `rollback()` + `close()` prior to blocking threadpool work (preventing both `QueuePool` exhaustion and false SQLAlchemy `after_commit` dashboard cache invalidations), added asyncio singleflight dedup for `detect_video_time_overlay_service`, and replaced `Promise.race` OCR timeout with `AbortController` via `withRequestSignal`.
5. **Enrolled Reference Photo Overlay (`data-testid="face-ref-photo"`)**: Attached `person_id` only for confirmed `candidate` faces when the caller has `biometric_view` (and never for `uncertain`, `no_match`, or unauthorized viewers), built LRU ObjectURL cache (`personRefPhotoCache.js`) + `PersonRefThumb.jsx`, and rendered actual enrolled portraits alongside matched names in `FaceOverlay.jsx` (CCTV SVG) and `FaceOverlayFrame.jsx` (Mobile Live + Offline/Recorded video).
6. **Mid-Session Eviction & Delete Retry**: Evicted `thumb_cache`, `FramePreviewHub` (`_candidate_*` keys), `AnalysisScheduler` session state/tracks/ReID caches, and browser `personRefPhotoCache` immediately on deactivate/delete (`person_deleted` / `person_updated` over `/ws/notifications`), and logged warning counts when pending physical media unlinks fail (`delete_state='failed'` preserved for retry).

---

## 2. Root Causes & Code Fixes by Area

### Part 1 — CCTV Live Dashboard
- **Files Modified**:
  - [`backend/app/schemas/processing.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/schemas/processing.py): Added `analysis: dict[str, Any] | None = None` to `ProcessingSummaryOut`.
  - [`backend/app/services/camera_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/camera_service.py), [`backend/app/api/cameras.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/cameras.py), [`backend/app/api/mobile.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/mobile.py), [`backend/app/api/dashboard.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/dashboard.py): Passed `analysis_scheduler` through `serialize_camera`, `list_cameras`, and `get_camera` so `/api/cameras`, `/api/mobile/cameras`, and `/api/dashboard/bootstrap` return live `processing.analysis` metadata instead of stripping it.
  - [`frontend/src/pages/DashboardPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/DashboardPage.jsx): Subscribed to `useStreamStatus(true)` and merged `streamStates`, `rich`, and `camera_strip` by numeric camera ID so incomplete camera entries never overwrite active `processing.analysis` state.
  - [`frontend/src/hooks/useFramePreview.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/hooks/useFramePreview.js): Tracked `wsAnalysisEnabledRef` and promoted `latestUnpairedRef` when `processing_status` or `analysis_result` turns analysis on mid-stream, ensuring `/ws/frames` frame+analysis pairing starts immediately.
  - [`frontend/src/components/LivePanel.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx): Derived `liveProc`, `liveAnalysis`, `effectiveProcState`, and `isAnalysisEnabled` cleanly after `useFramePreview`, wiring `FaceOverlay` / `FaceOverlayFrame` cleanly without temporal dead zone issues.

### Part 2 — Mobile Camera Live, Auto-Start, Controls & ICE Diagnostics
- **Files Modified**:
  - [`backend/app/services/runtime.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/runtime.py), [`backend/app/schemas/mobile.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/schemas/mobile.py), [`backend/app/api/mobile.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/mobile.py), [`backend/app/services/processing_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/processing_service.py): Auto-starts `ProcessingSession(analysis_enabled=True, allow_waiting_for_mobile=True)` on authorized `/mobile/offer` when not already active (falling back to `analysis_enabled=False` on `ANALYSIS_UNAVAILABLE`), tracks `auto_started_mobile_sessions[camera_id]`, adopts an auto-started session once on explicit `/processing/start` while still enforcing `409 ALREADY_PROCESSING` and `403 NOT_ASSIGNED`, and guards partial `live_stats` reads in `serialize_processing_session`. Suppressed duplicate pre-online `"connecting"` / `waiting_for_source` broadcasts on `/ws/status` (forwarding them to `/ws/frames` until frames go `"online"`).
  - [`backend/app/services/session_guard.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/session_guard.py): Stopped both revoked WebRTC stream sessions and companion auto-started `ProcessingSession`s while counting a single logical camera revocation per camera swept in `check_once()`.
  - [`camera_engine/mobile/sdp_validation.py`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/mobile/sdp_validation.py), [`camera_engine/mobile/gateway.py`](file:///c:/Users/mahal/Desktop/PubliVex/camera_engine/mobile/gateway.py): Added `count_ice_candidate_families()` (counts IPv4/IPv6 candidates without logging IP addresses) and clearer warning logging when `ice_failed`. Confirmed from `backend/logs/publivex.log` (lines 9885–10025) that prior local ICE failures stemmed from OS `WinError 10049` on `169.254.*` link-local interfaces and `aioice.ice` `FAILED` on unreachable carrier/SLAAC `2409:...` IPv6 pairs.
  - [`frontend/src/components/LivePanel.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx): Added `isMobileProcessingActive` and `isAnyProcessingActive`, rendered Start Processing (enabled when WebRTC `connected` / `reconnecting`), Stop Processing, `FACE ANALYSIS` / `INGEST ONLY` badge, and live `Sampled` / `Analysed` / `Candidates` counters for Mobile Live, while allowing immediate dropdown switching away from a prepared (`waiting_for_source` & non-connected) mobile camera.

### Part 3 — Recorded & Offline Video Bounding Boxes & Historical DB Check
- **Files Modified**:
  - [`backend/app/services/analysis/event_writer.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/event_writer.py): Fixed `_extract_bbox_coords()` to convert normalized `{x, y, w, h}`, `{x1, y1, x2, y2}`, and `[x1, y1, x2, y2]` accurately to `(x1, y1, x2, y2)`, clamp float edge overshoot (`[-0.05, 1.05]` -> `[0, 1]`), reject non-finite / pixel-scale / inverted / zero-area boxes (`None`), and skip invalid `FrameSampleItem` persistence in `_write_frame_samples_sync`.
  - [`frontend/src/utils/faceOverlayGeometry.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/utils/faceOverlayGeometry.js): Updated `normalizeBboxNorm()` to validate finite coordinates and return `null` on zero-area `(0,0,0,0)` / invalid boxes instead of clamping tiny `2x2 px` artifacts.
- **Dev Database Read-Only Inspection (`backend/publivex.db`)**:
  - Verified read-only (`?mode=ro`, hash prefix `4bcfafb45ae8c5f3`, size `1,474,560` bytes, rev `0015_phase10u4_u4_updates`): all `342/342` existing `detection_samples` rows have `(bbox_x1, bbox_y1, bbox_x2, bbox_y2) == (0.0, 0.0, 0.0, 0.0)`, whereas all `17` `detections` rows store static/representative `{x, y, w, h}` bboxes across multi-frame tracks (`video_pts_ms_first..last`). Historical `no_match`/`low_quality` and intermediate track-frame boxes were never persisted; safely repairing historical sample replays requires re-processing source media rather than fabricating moving-track boxes.

### Part 4 — OCR Isolation, DB Pool Starvation & Abort Handling
- **Files Modified**:
  - [`ai_engine/worker.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py): Added dedicated lazy `self._ocr_slot` spawned with `ocr_only=True` and single-thread ONNX Runtime config (`ort_intra_op_threads=1`) outside `self._slots` and `self._pending_jobs`, properly closed during `close()`.
  - [`ai_engine/ocr/clock_reader.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/ocr/clock_reader.py): Configured `RapidOCR(use_cls=False, intra_op_num_threads=1, inter_op_num_threads=1)`, constrained `_AUTO_ROIS` to top and bottom 25% bands `(0,0,1,0.25)` and `(0,0.75,1,0.25)`, avoided 2x upscaling large bands, skipped redundant full-frame pass when `0` text lines are returned, and added `timeout_seconds=12.0` budget.
  - [`backend/app/api/detections.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/detections.py), [`backend/app/api/persons.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/persons.py), [`backend/app/services/video_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/video_service.py), [`backend/app/api/dashboard.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/api/dashboard.py): Released `Depends(get_db)` connections (`rollback()` + `close()` on read-only `GET` endpoints so `after_commit` does not prematurely invalidate `_dashboard_cache`; `commit()` + `close()` before OCR work) prior to `asyncio.to_thread` calls, and added per-event-loop singleflight dedup in `detect_video_time_overlay_service`.
  - [`frontend/src/components/LivePanel.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx), [`frontend/src/services/api.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/services/api.js): Replaced leaked `Promise.race` OCR timeout with `AbortController` + `withRequestSignal` and unmount abort cleanup.

### Part 5 & Part 6 — Reference Photo Overlay, Mid-Session Eviction & Delete Retry
- **Files Created**:
  - [`frontend/src/utils/personRefPhotoCache.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/utils/personRefPhotoCache.js): LRU ObjectURL cache keyed by `personId` using `fetchPersonImageBlob`, evicting/aborting on `publivex:logout` and `publivex:person-biometric-removed`.
  - [`frontend/src/components/PersonRefThumb.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/PersonRefThumb.jsx): Renders `data-testid="face-ref-photo"` (`data-person-id`, `alt`, ObjectURL image) strictly when caller possesses `biometric_view` and valid `person_id`.
- **Files Modified**:
  - [`backend/app/services/analysis/scheduler.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py), [`backend/app/services/frame_hub.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/frame_hub.py), [`backend/app/services/video_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/video_service.py): Propagated `person_id` exclusively for confirmed `candidate` matches when caller has `biometric_view` (and active reference embedding + active status for `/overlay`; stripped for `uncertain`/`no_match`/unauthorized); fixed `FramePreviewHub.evict_person()` and scheduler cleanup for `_candidate_*` track keys.
  - [`backend/app/services/person_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/person_service.py), [`backend/app/services/erasure_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/erasure_service.py), [`backend/app/services/runtime.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/runtime.py): Wired `get_thumb_cache().evict_person()` into deactivate and erase flows, warned when `purge_pending_media_sync` leaves `delete_state='failed'` for retry, and broadcast `person_deleted` / `person_updated` WS events via `handle_person_biometric_removed_sync`.
  - [`frontend/src/components/FaceOverlay.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlay.jsx), [`frontend/src/components/FaceOverlayFrame.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlayFrame.jsx), [`frontend/src/hooks/useNotifications.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/hooks/useNotifications.js), [`frontend/src/services/api.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/services/api.js): Integrated `PersonRefThumb` across CCTV SVG and Mobile/Offline overlays and handled live WS cache invalidation.

---

## 3. New Regression Tests Added

- Backend: [`backend/tests/test_u4_root_cause_fixes.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u4_root_cause_fixes.py) (`5` tests):
  1. `test_part1_cameras_and_bootstrap_preserve_processing_analysis`
  2. `test_part2_mobile_offer_auto_starts_processing_respects_auth_and_reconnect_dedup`
  3. `test_part3_event_writer_bbox_conversion_and_validation`
  4. `test_part4_ocr_isolation_and_concurrent_db_pool_safety`
  5. `test_part5_and_part6_real_active_session_ref_photo_permissions_eviction_and_retry`
- Frontend: [`frontend/src/test/u4RootCauseFixes.test.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/test/u4RootCauseFixes.test.jsx) (`4` tests):
  - `Part 3: faceOverlayGeometry rejects zero-area (0,0,0,0) and invalid boxes instead of drawing 2x2 dots`
  - `Part 1 + Part 5: DashboardPage preserves analysis metadata + useStreamStatus and renders CCTV SVG boxes and enrolled reference photo`
  - `Part 2: LivePanel renders Start/Stop Processing and counters for Mobile Live cameras` (including dropdown switching from `waiting_for_source` vs connected active mobile streams)
  - `Part 5 + Part 6: FaceOverlay shows ref photo only for confirmed matches with biometric_view and evicts on delete/deactivate`

---

## 4. End-to-End 3-Source Verification Results (Real `app.serve` + `buffalo_l` + Chromium Playwright)

Executed against isolated temporary database & storage (zero modification to `backend/publivex.db`) using consenting enrolled fixture `tests/fixtures/faces/person_a_front_enroll.jpg` ("Consenting Person A"):

| Check | Setup | Observed UI & Overlay Result | Observed Backend / DB / Timing Telemetry |
|---|---|---|---|
| **CCTV Live (RTSP)** | MediaMTX + `ffmpeg` streaming H.264 clip (`E2E-CCTV-1`), started via `panel-start-processing-1` | `hasSvg=true`, `svgRects=1`, `candLabels=["Consenting Person A"]`, `face-ref-photo` `complete=true`, `naturalWidth=96`, `naturalHeight=128`, badge `"LIVE INGEST • FACE ANALYSIS"`, zero refresh | `frames_decoded=26`, `frames_sampled=2`, `frames_analyzed=1`, `faces_detected=1`, `candidates_created=1`, `engine_p50_ms=307.42`, `end_to_end_p50_ms=335.9`, `actual_fps=2.29` |
| **Mobile Live (WebRTC)** | Real `aiortc` publisher -> `/mobile/offer` on `E2E-MOB-1` (**NO reload**, **NO manual Start click**) | `hasPhoneOverlay=true`, `vidW=640`, `vidCurT=0.26`, `boxes=1`, `candLabels=["Consenting Person A"]`, `face-ref-photo` `naturalWidth=96`, badge `"FACE ANALYSIS"` | `processing_session_id` auto-created (`b96dac09dc304e2a9c94047123882996`), `frames_sent=212`, `frames_decoded=36`, `frames_sampled=5`, `frames_analyzed=5`, `reid_cache_hits=1`, `candidates_created=4`, `engine_p50_ms=228.29`, `analysis_fps=2.0` |
| **Recorded / Offline Video + OCR** | Uploaded `person_a_clip.mp4` via `panel-offline-upload-1` + concurrent `/thumbnail` & `/bootstrap` + batch processing | `hasOfflineOverlay=true`, `vidW=1280`, `vidCurT=0.98`, `boxes=1`, `candLabels=["Consenting Person A"]`, `face-ref-photo` `naturalWidth=96`, badge `"OFFLINE LIVE PACED"` | Concurrent OCR elapsed `0.133s` (`/thumbnail` & `/bootstrap` both `200 OK`); batch `frames_sampled=16`, `frames_analyzed=16`, `overlay_frames=16`, **`db_samples_total=16`**, **`db_samples_valid_bbox=16`**, **`db_samples_zero_bbox=0`** |
| **Mid-Session Delete & Eviction** | Panel 2 live `E2E-CCTV-1` with active `face-ref-photo`, then `DELETE /api/persons/1?mode=all` | Active panel cleared reference photo (`ref_imgs_in_dom_after=0`); DB `persons` remaining `0` | Response: `person_deleted=true`, `embeddings_deleted=1`, `media_purged=5`, `detections_deleted=4`, `samples_deleted=19`; `enc_files_after=0` |
| **E2E Runtime Hygiene** | Server logs & Chromium telemetry | `page_errs=[]`, `http_500s=[]`, `CONSOLE_ERRORS_COUNT=1` (`Failed to load resource: net::ERR_FILE_NOT_FOUND`) | `LOG_ERRORS[publivex.log]=0`, `LOG_ERRORS[srv_stderr.log]=0` (excluding standard Windows asyncio shutdown `_ProactorBasePipeTransport`) |

---

## 5. Full Test Suite Results (Post-Final-Edit)

### Backend Unfiltered Suite
- Command: `.venv\Scripts\python.exe -m pytest -v -rs` (run in `backend/` after final code edit)
- Result: **`248 passed, 5 skipped, 62 warnings in 1140.05s (0:19:00)`** (`0` failed, exit code `0`).
- Skipped tests (`5`, all pre-existing blocked external evaluation assets):
  1. `tests/test_face_model_integration.py:282` — `person_a_front_2.jpg` near-duplicate of `person_a_front.jpg` (`cosine=0.996858 > 0.99`).
  2. `tests/test_phase6_model_eval.py:221` — `person_a_front_2.jpg` near-duplicate (`cosine=0.996858 > 0.99`).
  3. `tests/test_phase6_model_eval.py:228` — `backend/tests/fixtures/eval/` directory not present.
  4. `tests/test_phase6_model_eval.py:239` — `known_person_a_walk.mp4` and `unknown_people.mp4` missing.
  5. `tests/test_phase7_model_multicam.py:216` — `backend/tests/fixtures/video/multicam` directory not present.

### Frontend Test, Lint & Build
- Commands (run in `frontend/` after final frontend edit):
  - `npm run test -- --run`: **`27 test files passed (27), 98 tests passed (98)`** (`21.46s`).
  - `npm run lint` (`oxlint`): **`Found 0 warnings and 0 errors`** (`103` files, `104` rules).
  - `npm run build` (`vite build`): **`2920 modules transformed`, `built in 1.15s`**.

---

## 6. Constraints & Data Preservation Check

- `backend/publivex.db` checked read-only before and after all runs: untouched (`1,474,560` bytes, `sha256` prefix `4bcfafb45ae8c5f3`, Alembic revision `0015_phase10u4_u4_updates`, `persons=4`, `face_embeddings=4`, `cameras=13`, `detections=17`, `detection_samples=342`, `processing_sessions=25`).
- Recognition models (`buffalo_l` / `w600k_r50`) and matching thresholds remain unchanged.
- Stopped at U4 Root-Cause Fix verification completion; U5 was not started.
