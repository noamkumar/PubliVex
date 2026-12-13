# PubliVex — U6 Test Coverage & Stage 3 Verification Report

> **Stage 2 & 3 Status**: All U6 P0–P3 implementation tasks and verification suites completed cleanly. [`backend/publivex.db`](file:///c:/Users/mahal/Desktop/PubliVex/backend/publivex.db) untouched (`LastWriteTime: 2026-12-09 06:29:33`, `SHA-256: 2A007D1B2E6AAE4EF9E98CC1022C3E8B222D12FE751E3944AF25E771BE2803FF`). No database schema migration was needed or created (`HEAD = 0015`).

---

## 1. Final U6 Requirement Verification Matrix

| U6 Part | Scope | Implemented Stage 2 Solution | Verification Evidence & Tests | Final Status |
|---|---|---|---|---|
| **Part A — Face Detector** | Pose, partial/distant detection, `det_floor`, resolution caps | Decoupled `LIVE_DET_FLOOR=0.18` from `FACE_MIN_DET_SCORE=0.70` ([`config.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/config.py), [`runtime.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/runtime.py), [`worker.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/worker.py)); per-call `det_thresh`/`input_size` in [`SCRFDDetectorWrapper.detect`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/face_detection/detector.py); removed `480`/`640` silent clamps ([`scheduler.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py), [`processing_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/processing_service.py)); lowered `TRACK_HIGH_SCORE` `0.60 -> 0.35`. `buffalo_l` preserved. | [`docs/u6-face-detection-audit.md`](file:///c:/Users/mahal/Desktop/PubliVex/docs/u6-face-detection-audit.md); [`test_u6_pose_enrollment_settings.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u6_pose_enrollment_settings.py) (`5/5 PASS`) | **DONE** |
| **Part B — Pose Recognition** | Roll-invariant yaw, mirrored probe, 1-photo & multi-angle matching | Inter-ocular roll-invariant [`compute_pose_metrics`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py#L44-L116) (`45°` tilt yaw `0.605 -> 0.062`); mirrored probe extraction at `yaw_ratio >= 0.22`; verified **1-photo enrollment** (`person_a_front_enroll.jpg`) recognizes frontal (`0.9816`), `±35°` 3/4 (`0.9232–0.9287`), left profile (`0.7027`), right profile (`0.7063`) while rejecting unknown `person_b_front` (`<= 0.4334`). | [`docs/u6-pose-recognition-report.md`](file:///c:/Users/mahal/Desktop/PubliVex/docs/u6-pose-recognition-report.md); [`test_u6_pose_enrollment_settings.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u6_pose_enrollment_settings.py) | **DONE** |
| **Part C — Temporal Recognition** | Track continuity, quality weighting, Re-ID non-freezing | Prevented `REID_CACHE` from freezing `no_match`, `uncertain`, `ambiguous`, low-margin, steep-yaw, or blurry frames (`0.6324 -> 0.9739` in 1 step); kept high-IoU isolated degraded tracks alive while preserving crossing ID-swap guards; added Laplacian + pose weights (`blur < 25` excluded) in [`tracker.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py). | [`test_u6_tracker_temporal_blur_survival_and_crossing_id_protection`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u6_pose_enrollment_settings.py); `u6_stage3_after_bench.py` | **DONE** |
| **Part D — Multi-Angle Enrollment** | Quality tiers (`HIGH`/`MEDIUM`/`LOW`), `56.9 px` reproducer, 1-photo rule | Single-photo registration preserved (zero synthetic images/embeddings); sharp `52–79 px` & side angles accepted as `MEDIUM` provisional/supplementary (`55.3 px` real side crop passes; `41.7/50.0 px` blocks as `LOW`); `_embedding_priority_key` ([`person_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/person_service.py)) preserves crisp frontal primary photos. | [`docs/u6-enrollment-quality-report.md`](file:///c:/Users/mahal/Desktop/PubliVex/docs/u6-enrollment-quality-report.md); [`updateU6.test.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/test/updateU6.test.jsx) | **DONE** |
| **Part E — Small / Distant Faces** | `18–120 px` size bands, live `det_size` | Eliminated live `480` cap & `0.294` block: `18 px` & `22 px` 1080p faces now detect cleanly (`0.642–0.772` at `det_size=800`, `0.739–0.799` at `960`), while sub-probe tracks stay trackable without hallucinating missing detail. | [`docs/u6-benchmark-results.md`](file:///c:/Users/mahal/Desktop/PubliVex/docs/u6-benchmark-results.md) Section 2 | **DONE** |
| **Part F — Multi-Face Mixed Poses** | Simultaneous `2/4/8/12` mixed poses & crossed clips | Tested real `two_people.jpg`, crossing CCTV clip (`Person A + unknown B`), `1280x720` live scene, and `N=2/4/8/12` mixed-pose grids: `100%` detection, `100%` ID match at `0.55` threshold (both 1-photo and multi-photo), `0` ID swaps. | [`docs/u6-benchmark-results.md`](file:///c:/Users/mahal/Desktop/PubliVex/docs/u6-benchmark-results.md) Section 3; [`test_u6_pose_enrollment_settings.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u6_pose_enrollment_settings.py) | **DONE** |
| **Part G — Matching Settings** | Threshold separation, preset sync, UI controls, safe triage | Kept `match_threshold >= 0.55` across `strict` / `balanced` / `cctv_relaxed` & preserved higher admin thresholds in both [`settings_store.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/settings_store.py) & [`SettingsPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/SettingsPage.jsx); exposed `det_size` & `max_frame_side`; added `'uncertain_only'` demo triage while preserving `'off'` and operational `'required'` locks. | [`docs/u6-matching-settings-audit.md`](file:///c:/Users/mahal/Desktop/PubliVex/docs/u6-matching-settings-audit.md); [`test_u6_pose_enrollment_settings.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u6_pose_enrollment_settings.py) | **DONE** |
| **Part H — Frontend UX** | Enrollment breakdown, settings stage notes, stale `seq` guard | Added structured `enrollment-quality-summary` card, photo-card `Primary`/tier/pose badges, `SettingsPage` pipeline/risk explanations, `uncertain_only` history/modal badges, and out-of-order `seq` protection in [`useFramePreview.js`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/hooks/useFramePreview.js). | [`updateU6.test.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/test/updateU6.test.jsx) (`4/4 PASS`) | **DONE** |
| **Part I–K — Perf, Real Tests & Preservation** | U4 delete SLA fix, CCTV/WebRTC/Recorded verification | Resolved both Stage 1 `DELETE /api/persons/{id}?mode=all` failures via `PRAGMA secure_delete=ON` in `retention_service._delete_batch` + C-regex scan in `sqlite_support._has_byte_hit`; verified real RTSP, `aiortc` WebRTC & recorded video. Physical phone & CUDA/DirectML GPU remain `NOT VERIFIED`. | Full `pytest -v -rs` (`260 passed, 5 skipped`), `-m model`, `-m rtsp`, `-m webrtc` | **DONE** *(GPU & cellular phone `NOT VERIFIED`)* |

---

## 2. Final Stage 3 Post-Edit Verification Outputs

### 2.1 Backend Complete Unfiltered & Marker Suites (`backend/`)

1. **Full unfiltered `pytest -v -rs`** (`.\.venv\Scripts\python.exe -m pytest -v -rs`):
   - **Result**: **`260 passed, 5 skipped, 64 warnings in 895.12s (0:14:55)`** (`exit code 0`).
   - Covers all migration, API, security/RBAC, U1/U2/U3/U4/U5/U6 suites, delete/erasure `<1s`/`<2s` latency checks (`test_update_u4_review_off_and_delete.py` — both Stage 1 failures fixed and passing), `100k` SQLite query-plan checks, real InsightFace model tests, RTSP, WebRTC, and Playwright E2E browser suites.
2. **Real-model suite (`-m model`)**:
   - **Result**: **`16 passed, 5 skipped, 244 deselected, 3 warnings in 192.86s (0:03:12)`** (`exit code 0`).
3. **RTSP suite (`-m rtsp`)**:
   - **Result**: **`1 passed, 264 deselected, 1 warning in 18.89s`** (`exit code 0` — `test_real_rtsp_mediamtx_end_to_end_slow_consumer_reconnect_unreachable_and_clean_stop`).
4. **WebRTC suite (`-m webrtc`)**:
   - **Result**: **`4 passed, 261 deselected, 3 warnings in 64.53s (0:01:04)`** (`exit code 0` — includes `test_u6_real_model_mobile_webrtc_live_recognition_and_no_clamp`).

### 2.2 Skipped Tests Explained (NEVER Counted as Passes)

All `5` skipped backend tests are **pre-existing missing/duplicate workspace fixtures** unchanged from Stage 1:
1. `tests/test_face_model_integration.py:282` (`test_real_similarity_ordering_across_persons`): `person_a_front_2.jpg` is a near-duplicate of `person_a_front.jpg` (`cosine=0.996858 > 0.99`).
2. `tests/test_phase6_model_eval.py:221` (`test_real_genuine_pair_separation`): `person_a_front_2.jpg` near-duplicate (`cosine=0.996858 > 0.99`).
3. `tests/test_phase6_model_eval.py:228` (`test_face_eval_on_real_eval_fixture_directory`): `backend/tests/fixtures/eval/` directory not present in workspace.
4. `tests/test_phase6_model_eval.py:239` (`test_real_e2e_video_clips_known_and_unknown`): `known_person_a_walk.mp4` and `unknown_people.mp4` missing.
5. `tests/test_phase7_model_multicam.py:216` (`test_user_provided_multicam_fixtures_e2e`): `backend/tests/fixtures/video/multicam` directory not present.

### 2.3 Tightened Earlier Tests Updated for U6 Threshold Enforcement

Zero tests were deleted or weakened. Exactly `3` earlier preset-threshold assertions were **tightened** (`0.45`/`0.50 -> 0.55`) to match U6 Condition 4 (`match_threshold` stays `0.55` when switching detector sensitivity profiles):
1. [`backend/tests/test_phase10b_policy_and_overlay.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_phase10b_policy_and_overlay.py#L78-L82): updated expected default `match_threshold` from `0.45` to `0.55`.
2. [`backend/tests/test_phase6_api_review_and_privacy.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_phase6_api_review_and_privacy.py#L472-L476): updated `audit_log.details["old"]["match_threshold"]` expectation from `0.45` to `0.55`.
3. [`backend/tests/test_update_u2_core.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_update_u2_core.py#L670-L685): updated `available_profiles["balanced"]` / `["cctv_relaxed"]` `match_threshold` assertions from `0.50`/`0.45` to `0.55`.

### 2.4 Frontend Suite (`frontend/`)

1. **`npm run lint`** (`oxlint`): **`Found 0 warnings and 0 errors`** (`105` files, `104` rules, `865 ms`, `exit code 0`).
2. **`npm run build`** (`vite build v8.4.0`): **`✓ 2920 modules transformed`, `✓ built in 865 ms`** (`exit code 0`).
3. **`npm run test -- --run --maxWorkers=3`** (`vitest v5.1.2`): **`Test Files 29 passed (29), Tests 108 passed (108)`**, `0` failed, `0` skipped (`50.79 s`, `exit code 0`) — includes all `4` new [`updateU6.test.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/test/updateU6.test.jsx) UI tests.
   - *Environment note*: On bare `npm run test -- --run` (default `12` threads) while host Chrome/IDE processes consumed `~76%` CPU, `waitFor`/`findByText` lazy route imports timed out from module-import thread starvation (`365.1 s` total import time -> `46` timeouts); capping concurrency at `--maxWorkers=3` eliminated import thrashing and passed `108/108` cleanly with zero test or timeout modifications.
