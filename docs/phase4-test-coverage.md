# Phase 4 Test Coverage Map

Generated directly from this session's Phase 4 prompt requirements and verified test runs (`pytest -v`, `pytest -v -m model`, and `npm run test -- --run`).
Overall Phase 4 verdict: **BLOCKED** (two required fixture files, `person_a_front_2.jpg` and `person_b_front.jpg`, are missing from `backend/tests/fixtures/faces/`).

---

## 1. Backend Tests with `FakeFaceEngine` / Engine Client / Config (`backend/tests/`)

| Requirement | Test File :: Test Name | Status |
| --- | --- | --- |
| Renamed text file rejected (`INVALID_IMAGE` 422) | `test_face_api_and_biometrics.py::test_image_intake_guards_exif_orientation_strip_and_modes` | PASSED |
| GIF and WebP rejected (`UNSUPPORTED_IMAGE_TYPE` 422) | `test_face_api_and_biometrics.py::test_image_intake_guards_exif_orientation_strip_and_modes` | PASSED |
| Truncated JPEG rejected (`INVALID_IMAGE` 422) | `test_face_api_and_biometrics.py::test_image_intake_guards_exif_orientation_strip_and_modes` | PASSED |
| Oversize streamed upload -> 413 (`IMAGE_TOO_LARGE`) even with small HTTP upload | `test_face_api_and_biometrics.py::test_image_intake_guards_exif_orientation_strip_and_modes` | PASSED |
| Oversize streamed upload -> 413 even when `Content-Length` falsely claims `100` bytes | `test_face_api_and_biometrics.py::test_false_content_length_streaming_cap` | PASSED |
| Pixel bomb (> `FACE_MAX_PIXELS`) rejected (`IMAGE_DIMENSIONS_TOO_LARGE` 422) | `test_face_api_and_biometrics.py::test_image_intake_guards_exif_orientation_strip_and_modes` | PASSED |
| EXIF orientation 6 swaps dimensions (`400x260` -> `260x400`) | `test_face_api_and_biometrics.py::test_image_intake_guards_exif_orientation_strip_and_modes` | PASSED |
| Stored encrypted JPEG has all EXIF/GPS metadata stripped | `test_face_api_and_biometrics.py::test_image_intake_guards_exif_orientation_strip_and_modes` | PASSED |
| PNG with alpha (composited white), grayscale PNG, and CMYK JPEG accepted | `test_face_api_and_biometrics.py::test_image_intake_guards_exif_orientation_strip_and_modes` | PASSED |
| `rgb_to_bgr` converts pure-red RGB `[255,0,0]` to BGR `[0,0,255]` | `test_face_engine_and_similarity.py::test_rgb_to_bgr_color_conversion_and_validation` | PASSED |
| 0 faces -> `NO_FACE_DETECTED` (hard fail, nothing persisted) | `test_face_api_and_biometrics.py::test_quality_rules_and_warning_acknowledgement` | PASSED |
| Two comparable prominent faces -> `MULTIPLE_FACES` | `test_face_api_and_biometrics.py::test_quality_rules_and_warning_acknowledgement` | PASSED |
| Main face + tiny background face (< `FACE_MULTI_FACE_RATIO`) -> warning + enrolls when acked | `test_face_api_and_biometrics.py::test_quality_rules_and_warning_acknowledgement` | PASSED |
| Small face (< `FACE_MIN_FACE_PX`) -> `FACE_TOO_SMALL` | `test_face_api_and_biometrics.py::test_quality_rules_and_warning_acknowledgement` | PASSED |
| Low score (< `FACE_MIN_DET_SCORE`) -> `LOW_DETECTION_CONFIDENCE` | `test_face_api_and_biometrics.py::test_quality_rules_and_warning_acknowledgement` | PASSED |
| Blur warning (`LOW_SHARPNESS`) requires `acknowledge_warnings=true` | `test_face_api_and_biometrics.py::test_quality_rules_and_warning_acknowledgement` | PASSED |
| Dark/bright warnings (`BRIGHTNESS_OUT_OF_RANGE`) require `acknowledge_warnings=true` | `test_face_api_and_biometrics.py::test_quality_rules_and_warning_acknowledgement` | PASSED |
| Pose yaw / border warnings (`HIGH_YAW_HEURISTIC` / `FACE_NEAR_BORDER`) require ack | `test_face_api_and_biometrics.py::test_quality_rules_and_warning_acknowledgement` | PASSED |
| Invalid embedding (norm 0.5, `NaN`, wrong dimension `128`) -> `INVALID_EMBEDDING`, 0 DB rows & 0 files | `test_face_api_and_biometrics.py::test_quality_rules_and_warning_acknowledgement` | PASSED |
| No JWT token -> `401` on all person/face/image/warmup endpoints | `test_face_api_and_biometrics.py::test_pagination_filters_app_restart_file_write_rollback_and_full_leakage_scan` | PASSED |
| `authorization_confirmed=false` -> `AUTHORIZATION_REQUIRED` | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Inactive person -> `PERSON_INACTIVE` (blocks enroll/re-enroll) | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Duplicate `case_ref` (case-insensitive) -> `409 DUPLICATE_CASE_REF` | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| `case_ref` immutable / `PATCH` cannot modify it (`422 IMMUTABLE_CASE_REF`) | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Search escapes SQL LIKE wildcards `%` and `_` | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Pagination (`page`, `page_size`) and filters (`status`, `enrollment_status`, `case_type`) | `test_face_api_and_biometrics.py::test_pagination_filters_app_restart_file_write_rollback_and_full_leakage_scan` | PASSED |
| Stored file is encrypted (not JPEG/PNG magic) and decrypts only with `BIOMETRIC_ENCRYPTION_KEY` | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| DB `vector_data` is encrypted (not plaintext float32) and decrypts to exact vector | `test_face_api_and_similarity.py::test_biometric_key_validation_and_roundtrip`, `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Two active embeddings for one person blocked by partial unique index | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Records survive a new session/app instance (restart) | `test_face_api_and_biometrics.py::test_pagination_filters_app_restart_file_write_rollback_and_full_leakage_scan` | PASSED |
| File-write failure (`OSError`) leaves 0 DB rows (`BIOMETRIC_STORAGE_ERROR`) | `test_face_api_and_biometrics.py::test_pagination_filters_app_restart_file_write_rollback_and_full_leakage_scan` | PASSED |
| DB failure after temp file write removes the file cleanly | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Re-enroll without `replace=true` -> `409 ALREADY_ENROLLED` | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Re-enroll with `replace=true` & short/missing reason -> `422 REPLACE_REASON_REQUIRED` | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Re-enroll with `replace=true` & reason -> old embedding inactive, new active, old media inactive, files kept | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Re-enroll with same image as current active -> `409 SAME_IMAGE_AS_CURRENT` | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Same image or similar embedding under another person -> warning requiring ack with `case_ref` + score | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Recursive scan across every API response (`list`, `detail`, `register`, `enroll`, `analysis`, `health`, `update`, `deactivate`, `reactivate`, errors) finds no vectors/keys/paths/filenames | `test_face_api_and_biometrics.py::test_pagination_filters_app_restart_file_write_rollback_and_full_leakage_scan` | PASSED |
| Logs and `AuditLog` rows contain no display names, notes, filenames, vectors, or keys | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| `/storage/...` is not routable (returns `404`) | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| Image endpoints: `401` without token, `404` when absent, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `reference_image_viewed` audited, `/thumbnail` <= 128px & not audited per row | `test_face_api_and_biometrics.py::test_image_intake_guards_exif_orientation_strip_and_modes`, `...::test_rbac_...`, `...::test_pagination_...` | PASSED |
| Model change (`model_version`) derives `enrollment_status = needs_reenrollment` | `test_face_api_and_biometrics.py::test_rbac_encryption_search_reenrollment_rollback_and_leakage` | PASSED |
| `check_compatible` and `cosine_similarity` refuse mismatched model/version/dimension/alignment/norm | `test_face_engine_and_similarity.py::test_cosine_similarity_and_compatibility_guards` | PASSED |
| `cosine_similarity`: identical `1.0`, orthogonal `0.0`, opposite `-1.0`, non-normalized rejected | `test_face_engine_and_similarity.py::test_cosine_similarity_and_compatibility_guards` | PASSED |
| Worker timeout kills/recycles subprocess (`ENGINE_TIMEOUT` 504) | `test_face_engine_and_similarity.py::test_spawned_worker_timeout_kill_and_crash_recovery` | PASSED |
| Worker crash recreates once & retries, then `ENGINE_UNAVAILABLE` (503) | `test_face_engine_and_similarity.py::test_spawned_worker_timeout_kill_and_crash_recovery` | PASSED |
| Pending queue limit -> `ENGINE_BUSY` (503) | `test_face_engine_and_similarity.py::test_engine_busy_pending_limit_and_missing_model_unavailable` | PASSED |
| Missing model dir -> `ENGINE_UNAVAILABLE` (503) with no fallback vector & no path leak | `test_face_engine_and_similarity.py::test_engine_busy_pending_limit_and_missing_model_unavailable` | PASSED |
| `onnxruntime` unavailable -> `ENGINE_UNAVAILABLE` (503) | `test_face_engine_and_similarity.py::test_onnxruntime_unavailable_and_health_when_model_absent` | PASSED |
| API starts and `/api/system/health` returns `state: not_loaded` & `unknown (engine not loaded)` when model absent | `test_face_engine_and_similarity.py::test_onnxruntime_unavailable_and_health_when_model_absent` | PASSED |
| `FakeFaceEngine` refuses to load without `TESTING=1` | `test_face_engine_and_similarity.py::test_fake_face_engine_refuses_without_testing_env` | PASSED |
| App refuses startup when `BIOMETRIC_ENCRYPTION_KEY` missing, placeholder, invalid, or equal to `SECRETS_ENCRYPTION_KEY` | `test_face_engine_and_similarity.py::test_biometric_key_validation_and_roundtrip` | PASSED |
| Enrollment/analysis rate limit returns `429 RATE_LIMITED` | `test_face_api_and_biometrics.py::test_face_enrollment_rate_limit` | PASSED |
| Alembic `upgrade head` / `downgrade base` verified (SQLite) | `test_alembic_migrations.py::test_alembic_upgrade_head_and_downgrade_base` | PASSED |
| `check-biometric-storage` detects missing file and orphan file | `test_face_engine_and_similarity.py::test_provider_selection_and_biometric_storage_integrity` | PASSED |

---

## 2. Real Model Integration Tests (`@pytest.mark.model`, `backend/tests/test_face_model_integration.py`)

| Requirement | Test File :: Test Name | Status |
| --- | --- | --- |
| Engine loads real `buffalo_l`; record dimension, providers, cold/warm timings, `model_version` | `test_face_model_integration.py::test_real_model_load_and_synthetic_non_faces` | PASSED |
| Generated solid-color, uniform noise, and line-drawing synthetic images -> `NO_FACE_DETECTED` | `test_face_model_integration.py::test_real_model_load_and_synthetic_non_faces` | PASSED |
| `person_a_front.jpg`: 1 face, float32, finite, norm ~1, len == engine dimension; 2x determinism max abs diff `< 1e-5` | `test_face_model_integration.py::test_real_fixture_person_a_front_determinism_and_perturbations` | PASSED |
| EXIF-rotated copy detected after `exif_transpose`; blurred copy lower Laplacian; darkened copy lower brightness; 90° and 15° rotation observations | `test_face_model_integration.py::test_real_fixture_person_a_front_determinism_and_perturbations` | PASSED |
| `two_people.jpg` result (`MULTIPLE_FACES`) & `no_face.jpg` (`NO_FACE_DETECTED`) + extra local fixtures (`person_a_front_enroll.jpg`, `person_a_side.jpg`) observed | `test_face_model_integration.py::test_real_fixtures_multi_no_face_and_extra_observations` | PASSED |
| `similarity(person_a_front, person_a_front_2)` and `similarity(person_a_front, resized person_a_front)` > `similarity(person_a_front, person_b_front)` | `test_face_model_integration.py::test_real_similarity_ordering_across_persons` | **SKIPPED (`Missing consenting-adult fixture file(s): person_a_front_2.jpg, person_b_front.jpg`)** |
| Real API + real spawned `buffalo_l` worker: register (`person_a_front_enroll.jpg`) -> restart app -> still `enrolled` with same `model_version` -> re-enroll with reason (`person_a_side.jpg`) -> old embedding inactive | `test_face_model_integration.py::test_real_engine_api_register_restart_and_reenroll` | PASSED |

---

## 3. Frontend Tests (`frontend/src/test/`, Vitest + RTL)

| Requirement | Test File :: Test Name | Status |
| --- | --- | --- |
| Save disabled until CURRENT file analyzed OK; changing file resets analysis; wrong type, oversize, missing ID blur, missing auth errors; warnings require ack | `faceRegistration.test.jsx::validates fields/files, resets analysis when file changes, renders normalized overlay, maps server errors, and forbids match/vector wording` | PASSED |
| Server error mapping (`DUPLICATE_CASE_REF` field error; `ENGINE_UNAVAILABLE`, `ENGINE_BUSY`, `ENGINE_TIMEOUT`, `RATE_LIMITED` banners); normalized bbox & 5-landmark SVG overlay; no vector or `"match"` wording | `faceRegistration.test.jsx::validates fields/files, resets analysis when file changes, renders normalized overlay, maps server errors, and forbids match/vector wording` | PASSED |
| Registered Faces renders API data (not demo), debounced server search, status/enrollment/case_type filters, pagination, `needs_reenrollment` badge, View/Edit (`case_ref` read-only)/Re-enroll/Deactivate (`does not erase` text), no Delete button, object URLs revoked on unmount | `faceRegistration.test.jsx::lists real profiles with authenticated thumbnails, search/filters/pagination, View/Edit/Re-enroll/Deactivate, and Needs re-enrollment badge` | PASSED |
| Authorized image fetch sends `Authorization: Bearer` header and never puts token in URL | `faceRegistration.test.jsx::sends Authorization Bearer header on fetchPersonImageBlob without putting token in the request URL` | PASSED |
| Settings model card renders API engine status (`not_loaded` -> warmup -> `ready`), CPU vs CUDA GPU providers, license notice; `DemoBanner` updated text | `routesAndAuth.test.jsx::shows Phase 4 DemoBanner...`, `...Settings displays real Face Engine Model Status card` | PASSED |
| Dashboard Registered Faces card shows real API count without `DEMO DATA` badge; History/Tracking/Reports keep `DEMO-PERSON-` IDs cleanly separated | `historyTrackingReports.test.jsx::renders Alerts tabs, Reports with disabled Phase 9 PDF button, and Dashboard real camera status without DEMO badge` | PASSED |
