# Update Pass U2 — Requirement-to-Test Coverage & Benchmark Summary

This document maps Update Pass U2 (Parts A–F) requirements to automated tests, reports observed standalone CPU/OCR/concurrency benchmark numbers, lists all 5 deliberate overrides and all modified pre-U2 tests, and notes remaining limitations.

---

## 1. Deliberate U2 Overrides (Explicitly Authorized Over Prior Phase Rules)

1. **Demo Overlay Borderline Names & Default Simplicity (`Part A`)**: In `DEPLOYMENT_MODE = demo`, `show_names = true`, `uncertain_shows_name = true` (uncertain/ambiguous candidates render amber with `Name?`), `show_score = false`, and `show_no_match_label = false`. Operational mode locks `uncertain_shows_name = false` and `show_names = false`.
2. **Demo Review Off by Default (`Part B`)**: Demo mode defaults to `review_policy = 'off'` (hiding review KPIs, chart review bars, review actions, and alert review tabs, while suppressing `potential_match` DB alerts). Operational mode forces `review_policy = 'required'` and refuses startup if DB stores `'off'` or `'optional'`.
3. **Padded Context Snapshot Crops (`Part A`)**: Saved face snapshots use `EVIDENCE_CONTEXT_MARGIN = 1.0` padded scene crops capped at `640px` long side (`bbox_json.crop_bbox_norm`) rendered with green/amber boxes across UI cards, detail modals, and PDF exports.
4. **Unified Uploaded-Video Source Label (`Part A`)**: Uploaded/offline video detections carry `"Offline video (uploaded file)"` across Dashboard, History, Alerts, Tracking, CSV, and PDF exports.
5. **Enabled-Camera Registration Cap Removed (`Part E`)**: `MAX_ACTIVE_SOURCES` enforcement is removed (`max_active_sources = null`) so admins can enable unlimited cameras; runtime session caps remain (`MAX_LIVE_PANEL_SESSIONS = 4` -> `409 PANEL_LIMIT_REACHED`, `MAX_BATCH_VIDEO_SESSIONS = 4` -> `409 BATCH_LIMIT_REACHED`, `MAX_CONCURRENT_PROCESSING = 8`).

---

## 2. Part A–F Requirement Coverage Matrix

| Part / Requirement | Automated Tests | What Is Proven |
| --- | --- | --- |
| **Part A: 1.0x Padded Context Snapshot Crops, `crop_bbox_norm`, PDF Annotations & Name Gating** | `backend/tests/test_update_u2_core.py::test_u2_context_crop_geometry_and_pdf_snapshot_boxes`<br>`frontend/src/test/updateU2.test.jsx`<br>`backend/tests/test_update_u2_model_and_browser.py::test_u2_real_model_and_ocr_multiphoto_context_crops_and_profiles` | Verifies margin `1.0`, corner clamping, `max_side <= 640`, `crop_bbox_norm` accuracy, UI crop box alignment, and PDF embedded image + Noto font name/no-name gating. |
| **Part A: Dashboard Top-10 `created_at DESC` Ordering, History `NULLS LAST` Sort, Demo Today KPI & `"Offline video (uploaded file)"`** | `backend/tests/test_update_u2_core.py::test_u2_detection_ordering_today_counters_and_source_label`<br>`frontend/src/test/updateU2.test.jsx` | Newer-created archival detections sort ahead of older-created rows on Dashboard; History puts unknown timestamps last in both `newest` and `oldest`; demo `candidate_events_today` counts today's `unknown_clock` events; source label matches `"Offline video (uploaded file)"`. |
| **Part B & E: Uncapped Cameras, Lazy Virtual `OFFLINE-VIDEO-*`, Removed Quick-Video, `review_policy='off'`, Operational Lock, Isolated Stop** | `backend/tests/test_update_u2_core.py::test_u2_removed_camera_cap_lazy_virtual_cameras_and_scope`<br>`backend/tests/test_update_u2_core.py::test_u2_review_policy_off_demo_default_operational_guard_and_isolated_stop`<br>`frontend/src/test/updateU2.test.jsx` | Enables 6+ cameras cleanly; confirms `/api/demo/quick-video` removal; allocates hidden `OFFLINE-VIDEO-*` virtual camera rejecting direct edit/upload/start with `403 SYSTEM_CAMERA_READONLY`; checks `CameraScope`; verifies demo `'off'` hides review UI & suppresses alerts while operational refuses `'off'`; stops 1 of 2 concurrent sessions on same camera via `session_id`. |
| **Part C: On-Screen Clock Reading (OCR) Parser, 5 Verdicts, Ambiguity, Timezone, Offset & Unavailable Fallback** | `backend/tests/test_update_u2_ocr_and_concurrency.py::test_u2_ocr_timestamp_parser_formats_ambiguity_and_repair`<br>`backend/tests/test_update_u2_ocr_and_concurrency.py::test_u2_ocr_video_verdicts_api_detection_and_audit`<br>`backend/tests/test_update_u2_ocr_and_concurrency.py::test_u2_ocr_enabled_session_writes_detection_timestamp_and_offset` | Parses 2-line AM/PM, ISO, DMY slash/dot, repairs `O/I/S` OCR digit swaps, flags MDY/DMY ambiguity & converts timezones (`Asia/Kolkata`), verifies `verified`, `not_advancing`, `inconsistent`, `ambiguous_date_format`, `not_found`, and `ocr_available=false`, persists `timestamp_source='video_overlay_ocr'` + `clock_offset_seconds` + `time_meta_json`, and logs `video_time_overlay_detected`. |
| **Part D: 4 Simultaneous Dashboard Panels, Offline Video Smooth Playback, `"Analysis behind"`, Codec Fallback & 4-Slot Batch Workspace** | `backend/tests/test_update_u2_ocr_and_concurrency.py::test_u2_dual_concurrency_caps_4_panels_4_batch_and_weighted_round_robin`<br>`frontend/src/test/updateU2.test.jsx`<br>`backend/tests/test_update_u2_model_and_browser.py::test_u2_real_browser_chromium_workflows` | Enforces 4 `live_paced` (`PANEL_LIMIT_REACHED`) + 4 `batch` (`BATCH_LIMIT_REACHED`, total 8 concurrent); verifies `3:1` Smooth Weighted Round-Robin + `maxsize=1` `frames_skipped_busy`; proves Dashboard 4-panel offline playback, lag warning, fallback image viewer, and `/video-processing` 4-slot OCR/ROI/Batch UI in real Chromium. |
| **Part F: Sensitivity Profiles, Track Embedding Aggregation + Identity-Jump Guard, Multi-Photo Biometrics (`<= 5`), Erasure & Backup** | `backend/tests/test_update_u2_core.py::test_u2_match_profiles_persistence_and_track_embedding_aggregation`<br>`backend/tests/test_update_u2_core.py::test_u2_multi_photo_enrollment_gallery_matching_and_retention`<br>`backend/tests/test_update_u2_model_and_browser.py::test_u2_real_model_and_ocr_multiphoto_context_crops_and_profiles`<br>`backend/tests/test_alembic_migrations.py` | Verifies `strict`/`balanced`/`cctv_relaxed` specs & DB persistence, L2-mean track aggregation (`>= 3..8` noisy frames boost cosine sim), identity-switch consistency guard (`cos < 0.42` resets buffer / splits overlapping track), up to 5 reference photos + duplicate guard + deletion + RBAC + retention/erasure/backup, and Migration `0013` upgrade/downgrade. |

---

## 3. Observed Standalone Measurements (Zero Competing Workloads)

Recorded with standalone benchmark script against InsightFace `buffalo_l` (ONNX CPU, 4 intra-op threads) and RapidOCR `1.4.4`:

### 3.1 Sensitivity Profiles (640x480 Synthetic & Real Video Fixtures)

| Profile | `det_size` / Threshold / `min_px` / `min_det` | 640x480 Mean (p95) | `cctv_like_1080p.mp4` Mean | `phone_portrait.mp4` Mean (Qual Faces) | Clear Subject A (`sim`) | Degraded ~47px Clip | Imposter B (`sim`) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `strict` | `640` / `0.55` / `50` / `0.60` | `182.3 ms` (`203.3 ms`) | `604.6 ms` (`0`) | `255.1 ms` (`8`) | Matched (`0.921`) | **Rejected** (`46.9px < 50px`) | Rejected (`0.398`) |
| `balanced` | `800` / `0.50` / `40` / `0.50` | `248.5 ms` (`278.0 ms`) | `1122.7 ms` (`0`) | `319.3 ms` (`8`) | Matched (`0.924`) | **Matched** (`0.677`) | Rejected (`0.400`) |
| `cctv_relaxed` | `960` / `0.45` / `32` / `0.40` | `287.4 ms` (`330.8 ms`) | `675.3 ms` (`0`) | `396.9 ms` (`8`) | Matched (`0.920`) | **Matched** (`0.681`) | Rejected (`0.403`) |

*(Additionally verified on real MP4-compressed degraded clip in `test_u2_real_model_and_ocr_multiphoto_context_crops_and_profiles`: `strict` produced `0` detections while `cctv_relaxed` recovered `>= 1` candidate.)*

### 3.2 RapidOCR On-Screen Clock Timings

- Cold first corner crop (`roi_norm={0, 0, 0.55, 0.25}` on `640x360`): **`1553.5 ms`** (`found = true`)
- Warm corner crop mean (`5` frames): **`704.5 ms`** (`p95 = 752.5 ms`)
- Full video auto-discovery (`detect_video_time_overlay`, 4 corner ROIs):
  - Advancing clock clip: **`3602.3 ms`** (`verdict = "verified"`)
  - No-clock blank clip (bounded 2-frame early exit): **`3711.5 ms`** (`verdict = "not_found"`)

### 3.3 Dual Concurrency Benchmark (`4 live_paced + 4 batch`, `2.01 s`, `20 ms`/frame budget)

- Total analyzed across 8 simultaneous streams: **`90` frames (`44.7 frames/s`)**
- `4 live_paced` panels (weight `3`, `maxsize=1`): **`66` analyzed**, **`87` stale frames dropped** via `frames_skipped_busy`
- `4 batch` jobs (weight `1`): **`24` analyzed**, **`0` dropped**
- Observed live-to-batch scheduling ratio: **`2.75 : 1`** (tracking `3 : 1` Smooth Weighted Round-Robin target).

---

## 4. Pre-U2 Tests Modified During Update Pass U2 (With Reasons)

### Backend (`15` test files + `conftest.py`)
1. `backend/tests/conftest.py` — Explicitly passes `MAX_CONCURRENT_PROCESSING=8`, `MAX_LIVE_PANEL_SESSIONS=4`, `MAX_BATCH_VIDEO_SESSIONS=4` for isolated test settings.
2. `backend/tests/test_alembic_migrations.py` — Updates schema/index expectations and adds Migration `0013` upgrade/downgrade coverage (`cameras.is_system`, `face_embeddings` non-unique active index, split active session indexes, `time_meta_json`, OCR/profile columns).
3. `backend/tests/test_cameras_and_secrets.py` — Removes stale `MAX_ACTIVE_SOURCES=4` `CAMERA_CAP_REACHED` assertion (Override #5).
4. `backend/tests/test_phase6_api_review_and_privacy.py` — Updates snapshot assertions for padded context crops and `crop_bbox_norm` (Override #3).
5. `backend/tests/test_phase8_sqlite_and_transactions.py` — Updates multi-photo unique index / concurrency cap expectations (`0013`).
6. `backend/tests/test_processing_api_and_security.py` — Adapts concurrency limit checks for split live panel / batch caps (`4 + 4 = 8`) and `session_id` stop semantics.
7. `backend/tests/test_phase9_alerts_and_notifications.py` — Explicitly sets `review_policy = 'required'` when testing demo-mode alert generation (Override #2).
8. `backend/tests/test_phase9_model_e2e.py` — Sets `review_policy = 'required'` for alert verification and checks updated U2 overlay/source expectations.
9. `backend/tests/test_phase10b_policy_and_overlay.py` — Updates demo defaults to `review_policy = 'off'`, `uncertain_shows_name = true`, `show_score = false`, `show_no_match_label = false` (Overrides #1–2).
10. `backend/tests/test_phase10b_quick_start.py` — Replaces removed `POST/DELETE /api/demo/quick-video` flow with Offline Video upload + `/api/videos/{id}/process` + virtual `OFFLINE-VIDEO-*` checks.
11. `backend/tests/test_phase10b_model_e2e.py` — Updates Quick Start offline video flow and U2 concise overlay name assertions (Overrides #1, #2, #4).
12. `backend/tests/test_phase10b_browser_playwright.py` — Verifies removed Quick Start video card, Dashboard Panel 1 `__OFFLINE_VIDEO__` playback, and `review_policy = 'off'` UI defaults.
13. `backend/tests/test_update_u1_part3.py` — Updates recorded-video source label expectations to `"Offline video (uploaded file)"` and `uncertain_shows_name` demo behavior (Overrides #1, #4).
14. `backend/tests/test_update_u1_part5.py` — Updates source label expectations to `"Offline video (uploaded file)"` (Override #4).
15. `backend/tests/test_update_u1_model_multisource.py` — Updates Quick Start video path to offline `/api/videos/{id}/process` (`camera_id=null`), checks `"Offline video (uploaded file)"`, and sets `review_policy = 'required'` for alert assertions.
16. `backend/tests/test_update_u1_browser_playwright.py` — Updates source-label / Dashboard offline panel expectations.

### Frontend (`11` test files)
1. `frontend/src/test/faceOverlayGeometry.test.js` — Updated concise `Name` / `Name?` overlay defaults (`showScore=false`, `showNoMatchLabel=false`, `uncertainShowsName=true`).
2. `frontend/src/test/phase10aUi.test.jsx` — Added U2 overlay/review-policy mock defaults where Dashboard/Settings render.
3. `frontend/src/test/phase10bUi.test.jsx` — Updated Quick Start (no Quick Start Video section), `review_policy='off'` UI hiding, and `LiveOverlay` checkbox defaults.
4. `frontend/src/test/phase6Ui.test.jsx` — Updated panel overlay assertions and `review_policy='required'` explicit mock when testing pending review badges.
5. `frontend/src/test/phase7Ui.test.jsx` — Updated Detection History mock & review-column visibility rules.
6. `frontend/src/test/phase9Ui.test.jsx` — Updated Dashboard / Alerts / Reports mocks for U2 `review_policy='off'` hiding and `"Offline video (uploaded file)"` labels.
7. `frontend/src/test/historyTrackingReports.test.jsx` — Updated Alerts/History/Reports review visibility and source label assertions.
8. `frontend/src/test/faceRegistration.test.jsx` — Updated Registered Faces mocks for `active_photo_count` / multi-photo reference list fields.
9. `frontend/src/test/updateU1Part2.test.jsx` — Added video library API mocks required by Dashboard 4-panel `__OFFLINE_VIDEO__` integration.
10. `frontend/src/test/updateU1Part3.test.jsx` — Updated source label `"Offline video (uploaded file)"` and demo `Name?` uncertain overlay assertions.
11. `frontend/src/test/updateU1Part5.test.jsx` — Updated `VideoProcessingPage` mocks for batch slots / OCR detect / profile options.

---

## 5. Known Limitations & Notes

- **Container Timestamp Reliability**: Clips without an advancing burned-in overlay clock (`not_found`, `not_advancing`, or `inconsistent`) fall back safely to `unknown_clock` (`event_time = NULL`) unless an operator supplies an explicit recording start time.
- **CPU Budget Under 8 Concurrent Streams**: On CPU-only hosts running 4 high-resolution streams alongside 4 batch jobs, InsightFace throughput (~3.5–5.5 fps single-worker) causes `live_paced` panels to drop queued intermediate frames cleanly (`"Analysis behind"`) while continuing smooth `1.0x` video playback and preserving full `batch` accuracy at reduced batch share (`~1:3`).
- **Provisional Sensitivity Estimates**: `balanced` (`0.50`) and `cctv_relaxed` (`0.45`) threshold presets remain provisional uncalibrated estimates pending site-specific `face-eval --record-calibration`.
