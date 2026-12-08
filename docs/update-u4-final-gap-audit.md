# PubliVex — Update Pass U4 Final Gap Audit

**Audit Scope & Constraints:** Read-only verification against Update Pass U4 (`HEAD`, migration `0015_phase10u4_u4_updates`). No U5 features started, no code edits, no dev DB modification (`backend/publivex.db` untouched at `0015`), no password resets, no data deletions, and no relaxed/skipped test inflation.

---

## Summary Verdicts

| Audit Section | Overall Verdict | Critical Gaps Identified |
| --- | --- | --- |
| **1. Reference Photo Overlay Verification** | **NOT IMPLEMENTED (`FAIL`)** | Enrolled reference photograph is never displayed alongside detected faces in CCTV live, CCTV recorded playback, Mobile live, or Dashboard offline/live panels (only inside `DetectionDetailModal` after clicking a stored detection). |
| **2. Face Deletion and Storage** | **PARTIAL (`FAIL` on live eviction)** | Physical delete, startup/tick retry, DB erasure (<2 s for 1k rows), and `ThumbCache` eviction work on full delete/photo removal, **but** `scheduler.py` omits `person_id` from `ws_faces` so `FramePreviewHub.evict_person()` is a silent no-op on real active streams (masked by synthetic `person_id` injection in unit test); `remove_person_embedding_sync` ignores purge failure; `set_person_status_sync` does not evict `ThumbCache` directly. |
| **3. Recognition Accuracy** | **NOT VERIFIED** | Zero real multi-person eval dataset (`4` `@pytest.mark.model` accuracy/video/multicam tests are `SKIPPED`/`BLOCKED`); `person_a_front_2.jpg` is a near-duplicate (`0.996858 > 0.99`); `cctv_like_1080p.mp4` contains `0` faces; zero FAR/FRR/precision/recall/unknown-rejection rates or CPU-vs-GPU accuracy parity exist. |
| **4. Migration `0015` & Dev DB State** | **PASS (with downgrade caveat)** | Adds 3 covering/sorting indexes (`ix_detections_created_id`, `ix_detections_event_created_id`, `ix_alerts_created_id`) and converts legacy demo `review_policy='optional'` -> `'off'` cleanly (`downgrade()` drops indexes only; does not restore `'optional'`). Dev DB already upgraded (`07:06:25`, pre-migration backup `premigration_20261207T013625Z.db`) and untouched. |
| **5. Test Suites & Coverage Honesty** | **PARTIAL** | Unfiltered runs: `243 passed, 5 skipped, 62 warnings in 1011.41s`; Frontend `oxlint` `0/0`, `vitest` `94/94`, `vite build` `215.29 kB / 61.81 kB` gzip. `5` skipped `@model` tests are `BLOCKED`, not passes, and unit tests missed real live overlay & `(0,0,0,0)` sample persistence bugs documented in [docs/live-detection-diagnostic.md](file:///c:/Users/mahal/Desktop/PubliVex/docs/live-detection-diagnostic.md). |
| **6. Speed, Model Profiles & Hardware** | **PARTIAL (`FAIL` on `DETECTOR_PROFILE` docs parity)** | JS entry bundle `-82.8%` gzip and 100k SQLite `list_detections` p50 `265.50 -> 11.61 ms` verified, **but** `DETECTOR_PROFILE` only branches for `"balanced"` (`fast`/`accurate` absent vs `docs/performance.md`), F2 2.25x throughput benchmark used `_TimedStubEngine`, OCR causes real CPU `QueuePool` & busy-skip starvation, and DirectML GPU parity was not tested on this CPU host. |

---

## 1. Reference Photo Overlay Verification

### 1.1 Requirement Scope & Source Criteria
Verify that the actual enrolled reference photograph (not a context snapshot or detected face crop) is displayed alongside the detected registered person's face in: (a) CCTV live streams, (b) CCTV recorded video playback, (c) Mobile live camera streams, and (d) Dashboard live/video panels.

### 1.2 Code & Configuration Inspection
- [FaceOverlayFrame.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlayFrame.jsx#L14-L100): Renders only `<img src={frame.dataUrl}>` and an SVG bounding-box/label overlay; contains zero `<img src=".../reference-image">` or reference thumbnail elements.
- [FaceOverlay.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/FaceOverlay.jsx#L14-L240): Renders only `face-box-*` borders, `face-label-*` text bars, and optional landmark dots; never fetches or renders enrolled reference photos.
- [SyncedVideoPlayer.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/SyncedVideoPlayer.jsx#L160-L220), [VideoProcessingPage.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/VideoProcessingPage.jsx#L1093-L1105), and [LivePanel.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/LivePanel.jsx#L1650-L1665): All stream/playback surfaces delegate solely to `FaceOverlay` or `FaceOverlayFrame`.
- [DetectionDetailModal.jsx](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/components/DetectionDetailModal.jsx#L196-L239): Defines `ReferenceComparisonPhoto` (`useAuthedImage(personId, 'reference')`), which is only shown inside the inspection modal after clicking a saved detection row — not in any live or video stream overlay.
- Backend `/ws/frames/{id}` payloads (`scheduler.py:1051-1065`, `frame_hub.py:371-409`) include `_candidate_display_name`, `_candidate_person_ref`, `_candidate_case_type`, and `score`, without reference photo URLs or `person_id` for stream cards.

### 1.3 Runtime / Test Evidence Observed
- Playwright inspection across CCTV Live (`ProcessingPage` Preview & Dashboard `LivePanel`), Mobile Live (`DEMO-PHONE` & `DIAG-MOB-1`), and Recorded/Offline Video (`SyncedVideoPlayer` & `LivePanel`) confirmed zero reference photo DOM elements (`<img>` for `/reference-image`) rendered alongside detected faces on any stream or player.

### 1.4 Edge Cases, Failure Modes & Interactions
- Without rendering the enrolled reference photograph in-overlay, operators watching live panels or recorded video cannot visually compare the machine match against the enrolled reference photo without leaving/opening a stored detection modal.
- Even if a frontend card attempted to fetch `/api/persons/{id}/reference-image`, `ws_faces` does not include `person_id`.

### 1.5 Security, Privacy, Retention & Operational Implications
- Any future reference photo overlay must enforce `biometric_view` permission gating (as done in `ReferenceComparisonPhoto` at `DetectionDetailModal.jsx:197-213`), authenticated image fetching (no unauthenticated URLs or PII in logs), and immediate eviction when a person is deleted/deactivated.

### 1.6 Gaps, Missing Coverage & Ambiguities
- Missing completely from CCTV live streams (`FaceOverlayFrame`), CCTV recorded video playback (`SyncedVideoPlayer`), Mobile live streams (`LivePanel` `FaceOverlay`), Dashboard live/offline panels (`LivePanel`), and `/ws/frames` overlay contracts.

### 1.7 Verdict & Remediation Needed
- **Verdict:** **NOT IMPLEMENTED (`FAIL`)**.
- **Required Fix (when approved):** Emit `person_id` + permission-checked reference thumbnail support in U5/follow-up work and render an authorized enrolled-photo badge alongside matched face boxes on `FaceOverlay` / `FaceOverlayFrame` (gated by `biometric_view`).

---

## 2. Face Deletion and Storage

### 2.1 Requirement Scope & Source Criteria
Verify physical deletion of pending encrypted reference files, retry behavior when deletion fails, embedding and thumbnail cache eviction, `FramePreviewHub` and tracker cleanup, application restart behavior, detection/evidence retention behavior, and backup/recovery implications.

### 2.2 Code & Configuration Inspection
- **Physical deletion**: `remove_person_embedding_sync()` ([person_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/person_service.py#L1036-L1067)), `remove_person_recognition_sync()` ([person_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/person_service.py#L1079-L1122)), and `erase_person_sync()` ([erasure_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/erasure_service.py#L443-L508)) mark reference `MediaObject.delete_state = 'pending'`, commit metadata/row deletes, and invoke two-phase `purge_pending_media_sync()` ([retention_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/retention_service.py#L464-L615)), which unlinks ciphertext files outside DB locks before deleting unreferenced `MediaObject` rows.
- **Retry on deletion failure**: `purge_pending_media_sync` catches `(MediaStorageError, OSError)` ([retention_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/retention_service.py#L542-L575)), marks rows `delete_state = 'failed'`, and re-queries `delete_state IN ('pending', 'failed')` on subsequent calls (`RetentionBackgroundWorker.reconcile_on_startup_async` and `_tick_sync` at [retention_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/retention_service.py#L989-L1055)).
- **Thumbnail cache eviction**: `get_thumb_cache().evict_person(person_id)` is called in `person_service.py` on update (`981`), photo removal (`1066`), and recognition removal (`1121`); `retention_service.py:903` and `erasure_service.py:798` clear `ThumbCache`.
- **Tracker & Gallery eviction**: `WithinCameraTracker.evict_person(pid)` ([tracker.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/tracker.py#L484-L496)) clears Re-ID `cached_outcome`, `cached_emb_bytes`, and `cached_gallery_seq` where `best_person_id == pid`; `GalleryCache.invalidate()` forces matrix reload; `AnalysisScheduler._evicted_person_versions` guards late DB writes.
- **`FramePreviewHub` & `AnalysisScheduler` `person_id` bug**:
  - `AnalysisScheduler` ([scheduler.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py#L1051-L1065)) constructs `ws_faces` with `_candidate_display_name`, `_candidate_person_ref`, `_candidate_case_type` and **omits `"person_id"` and `"candidate"`**.
  - Yet `FramePreviewHub.evict_person()` ([frame_hub.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/frame_hub.py#L78-L98)) ONLY matches `face.get("person_id") == pid or cand.get("person_id") == pid`, and `scheduler.py:1213-1219` ALSO checks `f_item.get("person_id")`.

### 2.3 Runtime / Test Evidence Observed
- Automated tests ([test_update_u4_review_off_and_delete.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_update_u4_review_off_and_delete.py#L327-L685)) passed on temp storage/DB: `1,000` detections + `1,000` encrypted `.bin` snapshots + `1,000` `DetectionSample` rows erased `< 2.0 s` (`0` orphan/missing files via `check_biometric_storage_integrity`, DB clean), and `mode=recognition_only` (`p2`) removed all reference `.bin` files while retaining detection history.
- Unit test `test_part_d_mid_session_delete_evicts_caches_stops_naming_fast_and_notifies_ws` ([test_update_u4_review_off_and_delete.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_update_u4_review_off_and_delete.py#L464-L520)) passed ONLY because it manually inserted `"person_id": pid` (line `478`) into `frame_hub._recorded_overlays`, masking the omission of `"person_id"` by `scheduler.py:1051-1065`.

### 2.4 Edge Cases, Failure Modes & Interactions
1. **Real-stream `FramePreviewHub` leak after deletion**: Because `scheduler.py` never writes `person_id` onto `ws_faces`, calling `DELETE /api/persons/{id}` or `/erase` mid-session leaves `_candidate_display_name`, `_candidate_person_ref`, and `kind='candidate'` in `FramePreviewHub._recorded_overlays` until buffer rotation, app restart, or `/api/cameras/{id}/recorded-overlays` expiry.
2. **Ignored physical unlink failure on single-photo delete**: `person_service.py:1063` discards `purge_pending_media_sync`'s result dict, so `failed > 0` returns HTTP 200 without warning the admin (relying solely on background worker retry).
3. **Deactivation missing direct cache eviction**: `person_service.set_person_status_sync()` ([person_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/person_service.py#L985-L1012)) does not call `get_thumb_cache().evict_person(person_id)`.

### 2.5 Security, Privacy, Retention & Operational Implications
- **Application restart**: `reconcile_on_startup_async` resumes purging `pending`/`failed` encrypted files; all in-memory caches (`GalleryCache`, `ThumbCache`, `FramePreviewHub._recorded_overlays`, `WithinCameraTracker`) reset cleanly.
- **Detection & evidence retention**: Full deletion purges person, embeddings, detections, encrypted evidence, and `DetectionSample` rows; evidence-only purge removes evidence files (`delete_state='purged'`) while keeping detections and `DetectionSample` while parent video exists.
- **Backup & recovery** ([backup-restore.md](file:///c:/Users/mahal/Desktop/PubliVex/docs/backup-restore.md)): Encrypted backups (`payload.enc`) contain hot SQLite + encrypted media snapshots as of backup creation; restoring a backup taken before an erasure will **reintroduce erased profiles and biometrics** unless re-erased post-restore or old keys are retired. Also, `erasure_service.py:425-441` queries `AuditLog` in Python during erasure.

### 2.6 Gaps, Missing Coverage & Ambiguities
- Missing real-scheduler integration test verifying `FramePreviewHub.evict_person()` clears `scheduler.py`-produced overlay items (not hand-injected fixtures with `person_id`).
- No retry failure surface when single-photo deletion encounters `OSError` / locked file handle.

### 2.7 Verdict & Remediation Needed
- **Verdict:** **PARTIAL (`FAIL` on live `FramePreviewHub` overlay eviction)**.
- **Required Fix:** Include `person_id` (and clean `_candidate_*` strip via track/person metadata before personalizing/storing in `_recorded_overlays`) inside `scheduler.py:1051-1065` without exposing `person_id` to unauthorized WS subscribers, plus direct `ThumbCache.evict_person` in `set_person_status_sync` / `erase_person_sync`.

---

## 3. Recognition Accuracy

### 3.1 Requirement Scope & Source Criteria
Inspect available evaluation results for FAR, FRR, precision, recall, unknown-person rejection, multiple faces in a frame, varying lighting/angles, and CPU-vs-GPU consistency — reporting gaps honestly without fabricating numbers.

### 3.2 Code & Configuration Inspection
- Evaluation harness exists in [evaluator.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/evaluator.py#L111-L200), computing genuine/impostor similarity distributions from a multi-person directory structure (`<person>/enroll`, `<person>/probe`, `unknown/`).
- Active defaults: `buffalo_l` (`det_10g` detector + `w600k_r50` 512-d L2 recognizer), `MATCH_THRESHOLD=0.55` (`0.45` in `cctv_relaxed` default on demo DB), `PROBE_MIN_DET_SCORE=0.6`, `PROBE_MIN_FACE_PX=50`.
- `backend/.venv` installs `onnxruntime 1.32.0` (`['AzureExecutionProvider', 'CPUExecutionProvider']`), forcing `CPUExecutionProvider`.

### 3.3 Runtime / Test Evidence Observed
- **Benchmark numbers verified** ([model_bench.json](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/scratch/model_bench.json#L101-L214), [docs/performance.md](file:///c:/Users/mahal/Desktop/PubliVex/docs/performance.md#L31-L37)): only `6` fixture images (`2` distinct people: `person_a` and `person_b`):
  - `buffalo_l` (`det_size=640`): `sim_a_enroll_vs_front = 0.9981`, `sim_a_enroll_vs_front2 = 0.9984`, `sim_a_enroll_vs_side = 0.6938`, `sim_a_vs_b_impostor = 0.4145`, `two_people.jpg` detection count = `2`.
  - `buffalo_m` (`det_size=640`): `0.9980 / 0.9982 / 0.7087 / 0.4031`.
  - `antelopev2` (`det_size=640`): `0.9980 / 0.9983 / 0.7390 / 0.4535`.
- **Skipped `@pytest.mark.model` tests in unfiltered `pytest -v -rs`** ([task-18649.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-18649.log#L299-L303), [test_phase6_model_eval.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_phase6_model_eval.py#L220-L247)):
  - `person_a_front_2.jpg` is a near-duplicate of `person_a_front.jpg` (`cosine = 0.996858 > 0.99`) -> genuine pair test **SKIPPED (`BLOCKED`)**.
  - `backend/tests/fixtures/eval/` does not exist -> multi-person FAR/FRR/unknown-person eval test **SKIPPED (`BLOCKED`)**.
  - `known_person_a_walk.mp4` and `unknown_people.mp4` are missing -> real video known/unknown eval **SKIPPED (`BLOCKED`)**.
  - `backend/tests/fixtures/video/multicam` does not exist -> multi-camera eval **SKIPPED (`BLOCKED`)**.
- **Video fixtures verified** ([task-19161.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19161.log#L9-L30)):
  - `phone_portrait.mp4`: `2` faces detected per frame (`det_score=0.81–0.91`, unknown vs Person A `sim=0.06–0.26`).
  - `cctv_like_1080p.mp4`: **`0` faces** (`faces=[]` at every sampled frame).

### 3.4 Edge Cases, Failure Modes & Interactions
- Calibration endpoint stats (`DIAG` / `DEFAULT_MATCHING` observed in [task-19216.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19216.log#L63)): `calibrated: False, genuine_comparisons: 0, impostor_comparisons: 0`, confirming no calibrated operating point exists on the shipped defaults.

### 3.5 Security, Privacy, Retention & Operational Implications
- `antelopev2` and `buffalo_l` impostor pair (`0.4535` on `person_a` vs `person_b`) sits right at demo `cctv_relaxed` (`0.45`) threshold — high false-positive risk without empirical multi-person FAR measurement, justifying strict operational defaults and review-required policy in non-demo deployments.

### 3.6 Gaps, Missing Coverage & Ambiguities
- **Zero empirical measurements** for: FAR, FRR, Precision, Recall, unknown-person rejection rate over diverse distractors, multi-face real video tracking accuracy, varied lighting/occlusion/off-angle video clips, and CPU vs DirectML/CUDA numerical/decision parity.

### 3.7 Verdict & Remediation Needed
- **Verdict:** **NOT VERIFIED** (`N=1` impostor still-pair check is insufficient for accuracy claims; `4` accuracy suites are `BLOCKED`).
- **Required Fix / Action:** Populate a consenting real evaluation dataset (`fixtures/eval/` + `known/unknown/multicam` clips) and run `evaluator.py` + `test_phase6_model_eval.py` across CPU and GPU providers before claiming production accuracy.

---

## 4. Migration `0015_phase10u4_u4_updates` & Database State

### 4.1 Requirement Scope & Source Criteria
Verify schema migration `0015_phase10u4_u4_updates`, its upgrade/downgrade paths, demo `review_policy` normalization, and confirm the dev database was not modified by audit activities.

### 4.2 Code & Configuration Inspection
- [0015_phase10u4_u4_updates.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/database/alembic/versions/0015_phase10u4_u4_updates.py#L80-L141):
  - `upgrade()`: creates `ix_detections_created_id`, `ix_detections_event_created_id`, and `ix_alerts_created_id`; in non-operational environments (`not _is_operational_env()`), normalizes stored `system_settings['review_policy'] == 'optional'` to `{"policy": "off", "value": "off"}` and logs counts-only `review_policy_migrated` audit row (`{"old": "optional", "new": "off", "converted_count": 1}`); preserves expression indexes via `_ensure_common_preserved_indexes()`.
  - `downgrade()`: drops the three new indexes (`ix_alerts_created_id`, `ix_detections_event_created_id`, `ix_detections_created_id`); intentionally leaves normalized `'off'` policy intact (no snapshot of prior `'optional'` string stored).

### 4.3 Runtime / Test Evidence Observed
- `test_part_c_review_off_end_to_end_migration_apis_and_exports` ([test_update_u4_review_off_and_delete.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_update_u4_review_off_and_delete.py#L53-L99)) and `test_alembic_migrations.py` ([task-18649.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-18649.log#L245), [line 263](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-18649.log#L263)) passed in isolated temp SQLite DBs.
- All isolated diagnostic scripts (`diag_ui_verify.py`, `diag_three_sources.py`) upgraded clean temp DBs `0001 -> 0015`.
- `backend/publivex.db` was previously upgraded by the user (`2026-12-07 07:06:25`, pre-migration backup `premigration_20261207T013625Z.db`) and was only inspected read-only during this audit (`alembic_version = 0015_phase10u4_u4_updates`).

### 4.4 Edge Cases, Failure Modes & Interactions
- Downgrade is schema-only for `system_settings['review_policy']`: downgrading `0015 -> 0014` leaves `review_policy = 'off'` in SQLite rather than reverting `'optional'`.
- SQLite reflection emits `SAWarning: Skipped unsupported reflection of expression-based index` for `uq_persons_case_ref_lower` and `ix_detections_sort_time_id`, handled explicitly by `_ensure_common_preserved_indexes()`.

### 4.5 Security, Privacy, Retention & Operational Implications
- Operational deployments (`DEPLOYMENT_MODE=operational`) skip the `'optional' -> 'off'` rewrite cleanly via `_is_operational_env()`.
- `review_policy_migrated` audit row stores zero PII.

### 4.6 Gaps, Missing Coverage & Ambiguities
- None on schema indexes; only the documented one-way `'optional' -> 'off'` data normalization behavior.

### 4.7 Verdict & Remediation Needed
- **Verdict:** **PASS** (migration `0015` verified in automated tests and untouched dev DB; document one-way data rewrite on downgrade).

---

## 5. Verification Suites & Coverage Honesty

### 5.1 Requirement Scope & Source Criteria
Audit actual unfiltered test execution results, skipped tests, and test adjustments reported in `docs/update-u4-test-coverage.md`.

### 5.2 Code & Configuration Inspection
- Reviewed [docs/update-u4-test-coverage.md](file:///c:/Users/mahal/Desktop/PubliVex/docs/update-u4-test-coverage.md#L1-L41) and [docs/update-u4-findings.md](file:///c:/Users/mahal/Desktop/PubliVex/docs/update-u4-findings.md#L1-L100).

### 5.3 Runtime / Test Evidence Observed
- **Backend unfiltered `pytest -v -rs`** ([task-18649.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-18649.log#L298-L304)):
  - Result: **`243 passed, 5 skipped, 62 warnings in 1011.41s (0:16:51)`**.
  - Skipped tests (all `BLOCKED` by missing fixtures/near-duplicate image — **do NOT count as passes**): `test_face_model_integration.py:282`, `test_phase6_model_eval.py:221`, `test_phase6_model_eval.py:228`, `test_phase6_model_eval.py:239`, `test_phase7_model_multicam.py:216`.
- **Frontend unfiltered checks** ([task-18622.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-18622.log#L1-L163)):
  - `oxlint`: **`0 warnings, 0 errors`** (`100` files).
  - `vitest --run`: **`26 passed (26)` files, `94 passed (94)` tests** (`21.48s`).
  - `vite build`: clean build (`dist/assets/index-CM_9WXJ5.js` **`215.29 kB` / `61.81 kB` gzip**, `920 ms`).

### 5.4 Edge Cases, Failure Modes & Interactions
- Despite `243` backend + `94` frontend passes, end-to-end tests missed:
  1. Dashboard `LivePanel` dropping all live CCTV overlays (`cameras[]` `ProcessingSummaryOut` strips `analysis`, `DashboardPage.jsx:314` overwrite, `LivePanel.jsx:157`).
  2. `EventWriter._extract_bbox_coords` writing `(0.0, 0.0, 0.0, 0.0)` into `342/342` `DetectionSample` rows (`{x,y,w,h}` vs `{x1,y1,x2,y2}`).
  3. `FramePreviewHub.evict_person()` no-op against real `scheduler.py` overlays lacking `person_id`.
  4. Missing Section 1 Reference Photo Overlay across all streams.

### 5.5 Security, Privacy, Retention & Operational Implications
- Labeling Parts A–H as `DONE` in `docs/update-u4-test-coverage.md` overstated readiness where model/accuracy tests were skipped (`BLOCKED`) and live E2E browser overlays had broken production wiring.

### 5.6 Gaps, Missing Coverage & Ambiguities
- Missing real Chromium E2E test verifying: (a) Dashboard `LivePanel` renders `<svg data-testid="face-overlay-svg">` during CCTV Live RTSP ingestion, (b) `DetectionSample` coordinates stored non-zero from `AnalysisScheduler` -> `EventWriter` -> `/api/videos/{id}/overlay` -> `SyncedVideoPlayer`, and (c) `MobileCamera` auto-processing / UI controls.

### 5.7 Verdict & Remediation Needed
- **Verdict:** **PARTIAL** (all non-blocked unit/API checks ran cleanly, but `5` model tests remain `BLOCKED` and live E2E pipeline gaps escaped prior tests).

---

## 6. Speed, Model Profiles & Hardware Claims (`DETECTOR_PROFILE`, F2–F5, GPU DirectML)

### 6.1 Requirement Scope & Source Criteria
Audit speed optimization claims (`F1–F5`), `DETECTOR_PROFILE`, `u4_f2_bench`, 100k SQLite query plans, and DirectML GPU support against actual code and measured output.

### 6.2 Code & Configuration Inspection
- **`DETECTOR_PROFILE` discrepancy**:
  - [docs/performance.md](file:///c:/Users/mahal/Desktop/PubliVex/docs/performance.md#L53) states: `"DETECTOR_PROFILE (fast uses 480 on live streams, balanced uses 640, accurate uses 960)"`.
  - Actual implementation in [processing_service.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/processing_service.py#L283-L286) and [scheduler.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/analysis/scheduler.py#L722-L723) ONLY checks `DETECTOR_PROFILE.lower() == "balanced"` (capping `live_paced` to `max_frame_side <= 640` and `det_size <= 480`), with **no `"fast"` or `"accurate"` branch**.
- **F2 stub benchmark**:
  - [u4_f2_bench.py](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/scratch/u4_f2_bench.py#L105-L190) uses `_TimedStubEngine` (`detect_sleep_s=0.055`, `embed_sleep_s=0.110`), NOT real ONNX InsightFace inference.
- **SQLAlchemy Engine Pool**:
  - [session.py](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/database/session.py#L24) creates `create_engine(...)` with default `QueuePool(pool_size=5, max_overflow=10, timeout=30.0)`. Under real concurrent OCR (`17–98 s`) + UI thumbnail requests, `QueuePool` exhausted in production logs ([publivex.log](file:///c:/Users/mahal/Desktop/PubliVex/backend/logs/publivex.log#L9362), [lines 10066-10100](file:///c:/Users/mahal/Desktop/PubliVex/backend/logs/publivex.log#L10066-L10100)).

### 6.3 Runtime / Test Evidence Observed
- Verified real improvements in [f1_baseline.json](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/scratch/f1_baseline.json#L18-L260) vs [u4_after_bench.json](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/scratch/u4_after_bench.json#L18-L258):
  - JS entry bundle: `1,297.76 kB` (`348.08 kB` gzip) -> `210.25 kB` (`59.69 kB` gzip, later `215.29 kB / 61.81 kB` gzip in final build).
  - 100k SQLite: `list_detections` p50 `265.50 ms -> 11.61 ms` (p95 `351.01 -> 23.74 ms`); `dashboard_summary_cold` `629.24 -> 125.33 ms`; `list_alerts` `6.49 -> 2.92 ms` (zero `TEMP B-TREE`).
  - Live API under 4 sessions: `GET /api/dashboard/bootstrap` `43.91 ms` p50, `GET /api/detections/6/evidence?max_side=160` `10.48 ms` p50 (`9.69 ms` on `304`).
  - Synthetic stub F2 ([f2_bench_results.json](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/scratch/f2_bench_results.json#L34-L61)): `8 -> 18` engine calls, `1,411.45 -> 797.12 ms` using `_TimedStubEngine`.
- Real CPU isolated diagnostic ([task-19216.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19216.log#L86), [task-19433.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19433.log#L61), [task-19161.log](file:///C:/Users/mahal/.gemini/antigravity/brain/344faeff-9ac7-4d8f-9794-40c1d2e7a382/.system_generated/tasks/task-19161.log#L5-L32)):
  - Real `buffalo_l` CPU warmup `6.373 s`; `analyze_frame` `258.8–381.6 ms/frame`; `ocr_detect` `17.4–25.6 s` isolated (`81.6–98.0 s` in `publivex.log`) causing `10/18`–`14/24` (`55–58%`) `frames_skipped_busy` on `3 fps` offline clips (`44/47` in `publivex.db`).

### 6.4 Edge Cases, Failure Modes & Interactions
- Under CPU-only execution, `RapidOCR` + `buffalo_l` inference + SQLite default `QueuePool` contention produces heavy `frames_skipped_busy` drops and `30s` connection timeouts (`QueuePool`) when viewing offline clips + loading evidence thumbnails concurrently.
- Only `CUDAExecutionProvider` has unit test coverage ([test_face_engine_and_similarity.py:317-328](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_face_engine_and_similarity.py#L317-L328)); DirectML runtime is unverified in the active `pytest` environment.

### 6.5 Security, Privacy, Retention & Operational Implications
- Slow-request and slow-SQL logs do not record biometric data or query parameters, preserving log privacy while still flagging `QueuePool` and OCR stalls.

### 6.6 Gaps, Missing Coverage & Ambiguities
- Implement `"fast"` and `"accurate"` branches for `DETECTOR_PROFILE` or align documentation with actual `"balanced"` cap behavior.
- Replace/supplement stubbed F2 benchmark with real multi-camera ONNX load benchmark and isolated DirectML GPU suite verification.
- Address `detect_video_time_overlay` DB connection lifecycle + `FACE_WORKERS` starvation ([docs/live-detection-diagnostic.md](file:///c:/Users/mahal/Desktop/PubliVex/docs/live-detection-diagnostic.md)).

### 6.7 Verdict & Remediation Needed
- **Verdict:** **PARTIAL** (SQLite indexes, bundle splitting, bootstrap, and `ThumbCache` verified; `DETECTOR_PROFILE` incomplete, F2 benchmark stubbed, GPU DirectML unverified in test suite, and real OCR/`QueuePool` contention verified in production logs).
