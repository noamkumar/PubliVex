# Phase 5 Test Coverage Map

Coverage mapping for every test required by Phase 5 (including Completion Pass additions), listing exact files, test names, synthetic fixture disclosures, and statuses.

---

## Backend Pure Unit, FrameBus & Process Model Tests

| Requirement | Test File :: Test Name | Status |
| --- | --- | --- |
| FramePacket UTC tzinfo validation, BGR shape/dtype check, aspect-preserving resize (`normalize_bgr_frame`), no upscaling, JPEG encode, credential scrubbing | `backend/tests/test_processing_units.py::test_frame_packet_and_processor_normalization_and_scrub` | PASSED |
| `FrameBus` live source never blocks slow consumer, uses `drop_oldest`, counts `frames_dropped` cleanly | `backend/tests/test_processing_units.py::test_frame_bus_live_never_blocks_and_drops_oldest` | PASSED |
| `FrameBus` recorded source enforces `block` backpressure with `0` drops and isolates fast `drop_oldest` UI preview consumer | `backend/tests/test_processing_units.py::test_frame_bus_recorded_applies_backpressure_with_zero_drops_and_isolates_preview` | PASSED |
| `StatsConsumer` sliding-window FPS & latency quantiles (`p50`/`p95`) + `PreviewConsumer` skips JPEG encoding without `/ws/frames` subscribers | `backend/tests/test_processing_units.py::test_stats_and_preview_consumers_skip_jpeg_without_subscribers` | PASSED |
| `ingest_worker` process isolation: zero imports of `ai_engine`, `sqlalchemy`, or `fastapi` | `backend/tests/test_processing_mobile_and_child.py::test_ingest_worker_module_has_no_ai_or_db_imports` | PASSED |
| Spawned child worker crash handling (`error` status persisted, zero zombie child PIDs via `psutil`) | `backend/tests/test_processing_mobile_and_child.py::test_child_worker_crash_marks_error_and_leaves_zero_zombies` | PASSED |
| `MOBILE + LIVE` in-process `MobileSlotSampler` reading `LatestFrameSlot`, sequence de-dup, `to_thread` BGR conversion/resize, `server_receive` timestamp, stream end | `backend/tests/test_processing_mobile_and_child.py::test_mobile_slot_sampler_dedupes_resizes_and_handles_stream_end` | PASSED |
| Process model PID verification: distinct child `worker_pid` (`!= parent_pid`, alive) for `CCTV+LIVE`, `CCTV+RECORDED`, `MOBILE+RECORDED`; in-process (`worker_pid=None`) for `MOBILE+LIVE` | `backend/tests/test_processing_mobile_and_child.py::test_process_model_child_pids_for_cctv_and_recorded_and_in_process_for_mobile_live` | PASSED |

## Backend Real OpenCV, Video Fixtures & MediaMTX RTSP Tests

| Requirement | Test File :: Test Name | Status |
| --- | --- | --- |
| Recorded sampling in video time (`CAP_PROP_POS_MSEC`), timezone -> UTC conversion, playback speed invariance (`as_fast_as_possible` / `0.0` vs `4x`) (`SYNTHETIC` ffmpeg `testsrc` clip) | `backend/tests/test_processing_opencv_real.py::test_recorded_ingestion_video_time_sampling_utc_conversion_and_speed_invariance` | PASSED |
| Unknown timestamp (`timestamp_known=false`, `"unknown_clock"`), Display-Matrix rotated portrait `.mp4` (`SYNTHETIC`), and `libx265` `.mov` (`SYNTHETIC`) | `backend/tests/test_processing_opencv_real.py::test_recorded_unknown_timestamp_and_portrait_orientation_and_hevc` | PASSED |
| Non-monotonic PTS anomaly counter (`timestamp_anomalies`) and strictly monotonic `video_pts_ms` enforcement | `backend/tests/test_processing_opencv_real.py::test_recorded_non_monotonic_pts_tracks_anomalies_and_stays_monotonic` | PASSED |
| Credit-based recorded backpressure across spawned child `StreamManager` (`RECORDED_CREDITS=3`, `SlowBlockConsumer`, `0` drops) (`SYNTHETIC` ffmpeg clip) | `backend/tests/test_processing_opencv_real.py::test_recorded_stream_manager_credit_backpressure_zero_drops` | PASSED |
| Dead/unreachable RTSP timeout (`CAP_PROP_OPEN_TIMEOUT_MSEC`/`READ_TIMEOUT_MSEC`), bounded `reconnecting -> error`, credential scrubbing | `backend/tests/test_processing_opencv_real.py::test_live_rtsp_unreachable_times_out_boundedly_and_scrubs_credentials` | PASSED |
| Live reconnect recovery (`running -> reconnecting -> running`, `reconnect_count` incremented) | `backend/tests/test_processing_opencv_real.py::test_live_capture_reconnect_recovery_with_fake_capture` | PASSED |
| Real 1080p fixture (`cctv_like_1080p.mp4`), real portrait fixture (`phone_portrait.mp4`), `SYNTHETIC` explicit Display Matrix (`-display_rotation 90 -c copy` `disp_matrix_90.mp4`), and `2.0x` paced credit backpressure (`0` drops) | `backend/tests/test_processing_opencv_real.py::test_real_video_fixtures_1080p_portrait_rotation_and_paced_backpressure` | PASSED |
| External real-device HEVC `.mov` fixture (`backend/tests/fixtures/video/phone_hevc.mov`) | `backend/tests/fixtures/video/phone_hevc.mov` (not present in workspace) | SKIPPED(External real-device `phone_hevc.mov` fixture not supplied; `libx265` `.mov` with Display Matrix verified as `SYNTHETIC` above) |
| Real MediaMTX v1.21.2 RTSP server + `ffmpeg` publisher: `server_receive` timestamps, fps near `sample_fps`, `online` status, slow consumer drops counted & max lag bounded, kill publisher -> `reconnecting`, restart -> recovered `online` (`reconnect_count >= 1`), clean stop `0` child PIDs, closed port -> `RTSP_UNREACHABLE` + `offline` (`@pytest.mark.rtsp`) | `backend/tests/test_processing_rtsp.py::test_real_rtsp_mediamtx_end_to_end_slow_consumer_reconnect_unreachable_and_clean_stop` | PASSED |

## Backend API, Security, Concurrency & Alembic Tests

| Requirement | Test File :: Test Name | Status |
| --- | --- | --- |
| RBAC (unauthenticated `401`, unassigned operator `403 NOT_ASSIGNED`), disabled `409`, missing media `409`, offline mobile `409`, naive/missing timestamp `422 RECORDING_START_REQUIRED`, per-camera `sample_fps`/`max_frame_side` | `backend/tests/test_processing_api_and_security.py::test_processing_rbac_validation_and_prereqs` | PASSED |
| E2E recorded upload -> `start` -> `ws-ticket` (`purpose="frames"`) -> `/ws/frames/{camera_id}` Origin guard, single-use ticket replay rejection, paired text+binary JPEG frames (zero boxes/scores), `/ws/status` completion, DB session persistence, zero disk writes | `backend/tests/test_processing_api_and_security.py::test_end_to_end_recorded_processing_frames_ws_and_status_ws` | PASSED |
| `MAX_CONCURRENT_PROCESSING=4` (`409 PROCESSING_LIMIT_REACHED`), `409 ALREADY_PROCESSING`, operator revocation stops active session, camera disable stops active session, `SessionGuard.check_once()` user deactivation stops session | `backend/tests/test_processing_api_and_security.py::test_concurrency_limit_of_four_and_stop_disable_revocation_and_reconcile` | PASSED |
| Startup stale `"running"` reconciliation -> `"server_restart"` and RTSP credential scrubbing in HTTP responses/DB | `backend/tests/test_processing_api_and_security.py::test_rtsp_secret_never_leaks_and_startup_reconcile` | PASSED |
| API route conformance (`/api/processing/status`, `/api/processing/sessions`, `/api/processing/sessions/{session_id}`, `/api/cameras/{camera_id}/processing/start|stop|status`, `PATCH /api/cameras/{camera_id}/processing-settings`), operator `403`, and `409 PROCESSING_ACTIVE` settings lock while active | `backend/tests/test_processing_api_and_security.py::test_api_conformance_and_processing_settings_locked_during_session` | PASSED |
| 7-surface RTSP credential isolation check: secret password & username absent from child `psutil.cmdline()`, child `environ`, parent `caplog`, child `stdout`/`stderr`, `audit_logs`, `processing_sessions`, and all API JSON responses | `backend/tests/test_processing_api_and_security.py::test_rtsp_credential_isolation_across_cmdline_env_logs_stdio_db_and_api` | PASSED |
| Alembic `0004_phase5_ingestion` (`processing_sessions` + `reconnect_count`, `video_sources.sample_fps`, `max_frame_side`) `upgrade head` and `downgrade base` | `backend/tests/test_alembic_migrations.py::test_alembic_upgrade_head_and_downgrade_base` | PASSED |

## Frontend Tests (`frontend/src/test/`)

| Requirement | Test File :: Test Name | Status |
| --- | --- | --- |
| Processing validation (`sample_fps`, `max_frame_side`, recorded start requirement), `playback_speed` defaults to `as_fast_as_possible`, server error mapping (`PROCESSING_LIMIT_REACHED`), `<ConfirmModal>` Cancel vs Confirm Stop, runtime progress stats (`decoded`/`sampled`/`dropped`/`actual_fps`), active card inputs disabled, operator RBAC on unassigned mobile cam, DemoBanner, zero `"detected"`/`"match"` wording | `frontend/src/test/processingPage.test.jsx` (`validates inputs, defaults to as_fast_as_possible, maps errors, requires stop confirmation, enforces operator RBAC, and avoids detected/match wording`) | PASSED |
| Monitoring preview vs idle states, paired WS text JSON (`frame_meta`) + binary JPEG `Blob`, previous `URL.revokeObjectURL` on replacement + latest ObjectURL revocation & WS `.close()` on unmount, overlay content (`CAM-001 • seq # • WxH`), active panel omits `SAMPLE VIDEO` badge while 3 idle panels keep it, zero `"detected"`/`"match"` wording | `frontend/src/test/processingPage.test.jsx` (`pairs WS text+binary frames, revokes previous ObjectURL and closes sockets on unmount, renders overlay without detected/match wording`) | PASSED |
| Camera Management disables `Sample FPS` and `Max Frame Side` while a camera has an active processing session and allows saving when idle | `frontend/src/test/processingPage.test.jsx` (`disables processing settings inputs when editing a camera with an active session and allows saving when idle`) | PASSED |
| Monitoring camera selector lists only enabled cameras, supports local MP4 fallback, shows sample badge and Phase 5 overlay note (`Analytics overlays arrive in Phase 6`) | `frontend/src/test/camerasAndMonitoring.test.jsx` (`Monitoring camera selector lists only enabled real cameras, supports local MP4 fallback, and shows Phase 5 frame preview note`) | PASSED |
| Mobile live WebRTC path preserved: no `SAMPLE VIDEO` badge on `MOBILE+LIVE`, WebRTC viewer offer flow, no false `LIVE` badge before decoded frames advance | `frontend/src/test/monitoringWebRtc.test.jsx` (`never renders SAMPLE VIDEO badge for MOBILE+LIVE cameras and does not show LIVE until frames advance`) | PASSED |
| Phase 5 `DemoBanner` updated text on `/login` + operator vs admin route access (`Access denied` on `/cameras` & `/settings`) | `frontend/src/test/routesAndAuth.test.jsx` (`shows Phase 4 DemoBanner on login...` & `blocks operator from /cameras and /settings...`) | PASSED |
| Phase 1–4 regression suites (camera registry validation, mobile camera capture, face enrollment, detection history/tracking/reports) | `camerasAndMonitoring.test.jsx`, `mobileCamera.test.jsx`, `monitoringWebRtc.test.jsx`, `faceRegistration.test.jsx`, `historyTrackingReports.test.jsx`, `routesAndAuth.test.jsx` | PASSED |
