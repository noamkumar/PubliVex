# PubliVex — U5 Test Coverage & Verification Report

> Grounded strictly in observed command outputs run after the final code/test edit. Development DB [`backend/publivex.db`](file:///c:/Users/mahal/Desktop/PubliVex/backend/publivex.db) was verified untouched (`SHA-256: 75f691216f398d6231aff591ea88bee5a06e6657a0683117b9bc3e9a565cd019`).

---

## 1. Requirement Status Matrix

| Requirement / Scope | Status | Evidence & Notes |
|---|---|---|
| **U5.1 Fast real-time face detection & recognition** | **DONE** *(CPU verified; GPU **NOT VERIFIED**)* | Bounded CPU ORT threads (`143.81 ms` vs `417.26 ms` baseline at `det=480`), batched `extract_aligned_batch`, `workers=2` sharding (`784.2 ms` for 12 faces), WS overlay emitted before OCR/DB (`scheduler.py`), single-per-frame OCR (`ocr_calls=1`), Re-ID `embed_face_landmarks`. Covered in [`backend/tests/test_u5_optimizations.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u5_optimizations.py) (`7/7` passed) & E2E benchmarks (`steps/20792/output.txt`). |
| **U5.2 Side-angle face recognition** | **DONE** | Mirrored aligned crop (`flip_embedding_bytes`) when `yaw_ratio >= 0.28`, `match_probe_against_gallery` symmetric `max(raw, flip, fused)`, SCRFD internal floor tuning, and multi-angle gallery UI guidance. Verified on opposite-yaw side fixtures & unknown rejection in [`test_u5_optimizations.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u5_optimizations.py) (`test_u5_real_model_cpu_ort_threads_batched_side_angle_and_multiface`, `test_u5_matcher_symmetric_flip_probe_boosts_side_angles_safely`). |
| **U5.3 Mobile live video quality & received FPS** | **DONE** *(Chromium `.y4m` + `aiortc` verified; physical phone over WAN/cellular **NOT VERIFIED**)* | Config/API defaults raised to `1280x720 @ 30fps`, `max_bitrate_bps = 2_000_000`; `degradationPreference: 'maintain-resolution'`, `OverconstrainedError` fallback, `replaceVideoTrack`, `stream_stats` mobile WS push (`Server FPS` live at `29.6–33.0`), `Outbound WebRTC`, `Rx / Viewer / AI` FPS telemetry, and `15 ms` single-hop `MobileSlotSampler`. Verified in [`frontend/src/test/updateU5.test.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/test/updateU5.test.jsx), [`test_u5_optimizations.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u5_optimizations.py), and headless Chromium E2E (`steps/20856/output.txt`). |
| **U5.4 Reliable multi-face processing & sync** | **DONE** | Parallel `N >= 4` multi-face inference, `?frames=0` (`includeFrames=false`) eliminating WS JPEG overhead for `<video>` modes, revoked-`blob:` FIFO guard, `session_id` cache reset, `interpolateFaceLists` ghost-box fix, `<video>` `onResize` handling, and `FaceOverlayFrame` scaled `avoidLabelOverlaps`. Verified in `updateU5.test.jsx` (`6/6` passed) & `test_u5_optimizations.py`. |
| **U4 Root Causes & Regression Preservation** | **DONE** | Preserved U4 model choices, thresholds, plain snapshots, reference-photo overlays, demo `review_policy='off'`, delete protections, and `waiting_for_source` lifecycle (`test_update_u4_*` + `test_u4_root_cause_fixes.py` passed). Note: updated [`test_update_u1_model_multisource.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_update_u1_model_multisource.py#L335-L338) test setup ordering (`PATCH /api/settings/review-policy` placed before `POST /mobile/offer`, which auto-starts processing) so fast U5 frame 1 does not race policy setup; all assertions unchanged. |
| **GPU / CUDA / Physical Smartphone Hardware** | **NOT VERIFIED** | Hardware unavailable on test host (`CPUExecutionProvider` only; local Chromium `.y4m` WebRTC & `aiortc` loopback used). |

---

## 2. Final Verification Suite Results (Post-Final-Edit)

### 2.1 Frontend (`frontend/`)

- **`npm run test -- --run`** (`vitest --run`):
  - **28 test files passed, 104 tests passed** (`0` failed, `0` skipped, duration `18.92 s`), including all `6/6` tests in [`frontend/src/test/updateU5.test.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/test/updateU5.test.jsx).
- **`npm run lint`** (`oxlint`): **0 warnings, 0 errors** across `104` files (`1.2 s`).
- **`npm run build`** (`vite build`): **Clean production build** (`2,920` modules transformed in `736 ms`).

### 2.2 Backend (`backend/`, Unfiltered Full Suite)

Command executed from `c:\Users\mahal\Desktop\PubliVex\backend`:
```powershell
& 'c:\Users\mahal\Desktop\PubliVex\backend\.venv\Scripts\python.exe' -m pytest -v -rs
```

- **Full Unfiltered Run (`260` items collected, `874.64 s` / `14m 34s`)**:
  - **254 PASSED** (including `7/7` in [`backend/tests/test_u5_optimizations.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u5_optimizations.py) and `2/2` in [`backend/tests/test_update_u1_model_multisource.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_update_u1_model_multisource.py)).
  - **1 FAILED** during the unfiltered batch: [`tests/test_phase10a_browser_playwright.py::test_real_browser_playwright_tls_csp_auth_scope_and_revocation`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_phase10a_browser_playwright.py#L318) hit a transient browser console error `'Failed to load resource: net::ERR_TOO_MANY_RETRIES'` on `https://127.0.0.1:.../assets/index-D6mM044z.css` during TLS test execution. Re-running `pytest tests/test_phase10a_browser_playwright.py -v -rs` standalone immediately afterward **PASSED (`1 passed in 20.23 s`)** (and also passed in the earlier full run).
  - **5 SKIPPED** *(a skipped test is NOT counted as a pass; pre-existing missing fixture blocks)*:
    1. `tests/test_face_model_integration.py:282` — `person_a_front_2.jpg` near-duplicate (`cosine=0.996858 > 0.99`).
    2. `tests/test_phase6_model_eval.py:221` — `person_a_front_2.jpg` near-duplicate (`cosine=0.996858 > 0.99`).
    3. `tests/test_phase6_model_eval.py:228` — missing `backend/tests/fixtures/eval/` multi-person evaluation set.
    4. `tests/test_phase6_model_eval.py:239` — missing `known_person_a_walk.mp4` and `unknown_people.mp4`.
    5. `tests/test_phase7_model_multicam.py:216` — missing `backend/tests/fixtures/video/multicam/` directory.

---

## 3. U5 Automated Test Inventory

- **[`backend/tests/test_u5_optimizations.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/tests/test_u5_optimizations.py)** (`7 passed`):
  - `test_u5_recognizer_extract_aligned_batch_parity_and_fallback`: Verifies 1 batched `get_feat` call across `N=4` crops matching single-crop outputs within `1e-6`, plus per-crop error isolation fallback.
  - `test_u5_pipeline_side_angle_yaw_ratio_mirror_flip_and_split_threshold`: Verifies `yaw_ratio`, `flip_embedding_bytes` generation strictly at `yaw_ratio >= 0.28`, `reid_skip_boxes`, and `split_threshold` sharding.
  - `test_u5_matcher_symmetric_flip_probe_boosts_side_angles_safely`: Verifies `flip_probe_vec` matches high-yaw side probes while orthogonal unknown vectors stay rejected.
  - `test_u5_scheduler_ws_before_db_single_ocr_and_reid_fallback`: Verifies `on_analysis_result` emits before OCR & DB write, single OCR per multi-face frame, and `embed_face_landmarks` Re-ID fallback.
  - `test_u5_frame_hub_include_frames_and_runtime_mobile_stats`: Verifies `include_frames=False` skips JPEG binary sends while delivering `analysis_result`, and `MobileRuntime.on_stats_sample` delivers `stream_stats` to `/ws/mobile/{session_id}`.
  - `test_u5_mobile_config_defaults_and_sampler_single_decode`: Verifies `/api/mobile/config` (`1280x720@30`, `max_bitrate_bps=2_000_000`) and `_decode_and_normalize_av_frame` + `MobileSlotSampler`.
  - `test_u5_real_model_cpu_ort_threads_batched_side_angle_and_multiface`: Real `buffalo_l` verification (`workers=2`, `1 <= ort_intra_op_threads <= 4`, 4-face collage detection/embedding, mirrored side-angle boost vs `person_a_front_enroll` & `person_a_side`, and `< 0.45` unknown rejection against `person_b_front`).
- **[`frontend/src/test/updateU5.test.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/test/updateU5.test.jsx)** (`6 passed`):
  - Query-string preservation in `buildWsUrl('/ws/frames/7?frames=0', ...)`
  - `1280x720@30` `acquireMobileVideoStream` defaults & `OverconstrainedError` fallback
  - `MobilePublisherController` WebRTC `degradationPreference: 'maintain-resolution'`, `contentHint: 'motion'`, `2 Mbps` / `30 fps`, `/ws/mobile` `stream_stats` telemetry, and `replaceVideoTrack`
  - `interpolateFaceLists` zero-detection ghost-box clearing
  - `useFramePreview` `?frames=0` metadata-only subscription and FIFO evicted `blob:` cleanup
  - `FaceOverlayFrame` scaled multi-face label de-overlapping across `0..100%` coordinates
