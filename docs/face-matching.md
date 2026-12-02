# Face Matching & Candidate Identification (Phase 6)

## Overview

Phase 6 connects normalized `FramePacket` streams from `FrameBus` (`camera_engine/frame_bus.py`) into an isolated SCRFD + ArcFace face-analysis pipeline that identifies potential candidate matches against enrolled reference galleries while enforcing strict privacy, human-in-the-loop verification, and zero automatic decisions.

---

## End-to-End Matching Pipeline

1. **Frame Delivery (`FaceMatchConsumer` -> `AnalysisScheduler`):**
   - `FaceMatchConsumer` (`backend/app/services/analysis/scheduler.py`) subscribes to `FrameBus` with `policy="block"` (`queue_maxsize=4`) and dispatches sampled frames into per-session mailboxes on `AnalysisScheduler`:
     - **`LIVE` sources (`CCTV` / `MOBILE`):** mailbox capacity `1` with **drop-oldest** eviction (`frames_skipped_busy`) so slow CPU inference never backs up ingestion or UI previews.
     - **`RECORDED` sources (`CCTV` / `MOBILE`):** blocking mailbox (`ANALYSIS_MAILBOX_RECORDED=1`) working with Phase 5 credit backpressure so zero sampled frames are silently discarded.
   - `AnalysisScheduler` serves active sessions in **round-robin** order across `FACE_WORKERS` (`default=1`) spawned `FaceEngineClient` worker processes (`ai_engine/worker.py`).

2. **Face Detection, Alignment & Feature Extraction (`ai_engine/worker.py` + `ai_engine/feature_extraction/pipeline.py`):**
   - Uses the exact same model pipeline as Phase 4 enrollment (`buffalo_l`: `det_10g` detector + 5-point similarity alignment `arcface_112_5pt_similarity` + `w600k_r50` 512-D L2-normalized embedding).
   - Caps analyzed faces per frame at `MAX_FACES_PER_FRAME=20` sorted largest-bbox-area first (`faces_skipped_cap`).
   - Enforces the probe quality gate (`classify_probe_quality`): probes with `det_score < probe_min_det_score` (`0.60`) or `min(width, height) < probe_min_face_px` (`50`) are labeled `low_quality` and skipped before embedding comparison.

3. **In-Memory Gallery (`GalleryCache`, `backend/app/services/analysis/gallery_cache.py`):**
   - Decrypts and caches an L2-normalized float32 `(N, D)` matrix of reference embeddings from `face_embeddings` + `persons`.
   - **Strict inclusion rules:**
     - `FaceEmbedding.is_active == True` and `FaceEmbedding.authorization_confirmed == True` (also enforced by SQL check constraint in Alembic `0003_phase4_faces.py`).
     - Parent `Person.status == "active"`.
     - Exact compatibility across `model_name`, `model_version`, `dimension`, `alignment_spec`, and `embedding_normalization`.
     - Vector validation (`finite`, exact dimension, `||v|| ~= 1.0`).
   - Tracks `gallery_size`, `gallery_excluded_incompatible`, and `gallery_excluded_inactive`.
   - Rebuilt immediately on enrollment/re-enrollment/person-lifecycle invalidation (`gallery_cache.invalidate()`) and reconciled every `30s` against the database. Raw float vectors and ciphertexts are never written to application logs.

4. **Cosine Similarity & Candidate Creation (`match_probe_against_gallery`):**
   - Computes vectorized cosine dot products (`gallery.matrix @ probe`, clipped to `[-1.0, 1.0]`), selecting top score per unique `person_id` and tracking `second_best_score`.
   - If `best_score < match_threshold` (`0.55`): outcome is `no_match` (nothing written).
   - If `best_score >= match_threshold`: outcome is `candidate` with explicit uncertainty flags:
     - `ambiguous = True` when `second_best_score is not None` and `(best_score - second_best_score) <= ambiguity_margin` (`0.05`).
     - `uncertain = True` when `ambiguous` OR `best_score < (match_threshold + uncertain_margin)` (`0.55 + 0.05 = 0.60`).

5. **Synchronized WebSocket Overlay (`/ws/frames/{camera_id}`):**
   - `AnalysisScheduler` emits `{ "type": "analysis_result", "seq": <int>, "faces": [...], "lag_ms": ... }` over `FramePreviewHub` (`backend/app/services/frame_hub.py`).
   - Frontend (`CameraPlayer.jsx` + `FaceOverlayFrame.jsx`) strictly synchronizes displayed image and SVG overlay on identical `seq` numbers (`bbox_norm` + all 5 `landmarks_norm`).
   - WebSocket payloads transmit only `kind` (`candidate` / `face` / `low_quality`), `case_ref`, and raw `score`—never `person_display_name`, never `"%"`, and never `"MATCH"`/`"CONFIDENCE"`.

---

## Deduplication, Evidence Crops & Atomic Persistence (`EventWriter`)

- **Queue & Backpressure:** `EventWriter` (`backend/app/services/analysis/event_writer.py`) uses a bounded async queue (`EVENT_WRITE_QUEUE_MAX=100`). When full, `enqueue()` awaits cleanly (`block`) rather than silently discarding candidate events.
- **Deduplication (`dedup_window_seconds=30.0`):**
  - Keyed by `(camera_id, person_id)` comparing `event_time` delta first, then `video_pts_ms` delta, then monotonic clock delta.
  - Incrementally updates `sighting_count += 1`, `last_seen_at`, `video_pts_ms_last`, and recalculates `ambiguous` / `uncertain`.
  - **Evidence Replacement:** Crops EXIF-free JPEGs padded by `EVIDENCE_CROP_MARGIN=0.4` resized `<= EVIDENCE_MAX_SIDE=512` (`EVIDENCE_JPEG_QUALITY=90`), encrypted with Fernet (`BIOMETRIC_ENCRYPTION_KEY`) as `<uuid>.bin` under `storage/detected_faces/`. Within a dedup window, an evidence crop replaces the previous one **only** if `similarity_score >= best_score + EVIDENCE_REPLACE_MIN_GAIN` (`0.03`), capped at `MAX_EVIDENCE_REPLACEMENTS=5` (deactivating old `MediaObject.is_active=False`).
  - **In-Memory Cache Semantics:** `_dedup` is kept in-memory per session/process and cleared per camera on session completion (`clear_dedup_for_camera`), so server restarts start fresh rows cleanly.
  - **No Auto-Suppression on Rejection:** If an existing cached `Detection` has `review_status == "rejected"`, `_try_dedup_update_sync` refuses to merge new sightings into it and instead persists a new `pending` candidate event for human review.
- **Atomic Persistence & Snapshots:** Encrypted evidence bytes are written before DB commit inside `EventWriter`; any DB error unlinks the `.bin` file so no orphan encrypted media remains. Each `Detection` stores immutable point-in-time snapshots (`case_ref_snapshot`, `camera_code_snapshot`, `camera_name_snapshot`, `facility_snapshot`, `location_path_snapshot`) so later renames or case closures never mutate historical candidate context.

---

## Privacy & Security Guarantees

1. **Zero Unknown / Low-Quality Persistence:** Faces classified as `low_quality` or `no_match` never create `detections` rows, `media_objects` rows, or encrypted `.bin` files.
2. **Strict Response Scrubbing:** API and WebSocket responses never return biometric vectors (`embedding`, `vector_data`), filesystem storage keys (`storage_key`, `.bin`, `detected_faces`), or decrypted camera URLs/credentials.
3. **Authenticated Evidence Access:** `GET /api/detections/{id}/evidence` decrypts JPEG evidence on the fly with `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`, writing an `AuditLog` (`action="detection_evidence_viewed"`) on every view.

---

## Human Verification Workflow & Overturning Decisions

- Every created candidate starts as `review_status = "pending"` (no score auto-verifies a match).
- **Review API:** `POST /api/detections/{id}/review` accepts `{ decision: "verified" | "rejected", reason (min 3 chars), expected_review_status }`:
  - Uses optimistic concurrency check (`expected_review_status`) under `_review_lock`; stale submissions receive `HTTP 409` (`REVIEW_CONFLICT`) so reviewers reload the latest state first.
  - Both initial verification and later **overturning** (`verified` <-> `rejected`) append an immutable `DetectionReview` history record (`previous_status`, `decision`, `reason`, `reviewer_id`, `created_at`) and write an `AuditLog` (`action="detection_review"`).
- **UI Presentation:** Candidate scores are always displayed as raw similarity decimals (`0.00–1.00`, labeled `Candidate - needs review` or `Matched — Verified`), never `%` probabilities or automated identity assertions.

---

## Coverage Metric Correction, Low-Coverage Warnings & ONNX Thread Benchmarks (C1 / C3 / C4)

1. **Corrected Coverage Metric (`C1`):**
   - Earlier Phase 6 load measurements reported `0.96–1.04` coverage because `frames_sampled_seen` previously miscounted mailbox evictions/pre-bus drops and clipped/compared mismatched denominators. That `0.96–1.04` figure was **incorrect**.
   - Fixed accounting reconciles `frames_sampled` directly from ingestion (`StreamManager.get_session_ingestion_counts` / `FrameBus.get_session_published`) alongside `frames_dropped_before_analysis` (`pre_bus_drops + bus_drops`), `frames_skipped_busy`, and `frames_analyzed`, enforcing the invariant `frames_analyzed + frames_dropped_before_analysis + frames_skipped_busy <= frames_sampled` and `coverage = frames_analyzed / frames_sampled` (`0.0` if `0`, never clipped). Also computes a rolling `60s` window (`rolling_60s_ratio`).
2. **Low-Coverage Warning (`C3`):**
   - Whenever an active running session has sampled frames with rolling `60s` coverage `< COVERAGE_WARN` (`0.50`), `AnalysisScheduler` sets `low_coverage_warning = True` and both `ProcessingPage.jsx` and `CameraPlayer.jsx` (Live Monitoring) display `"Analysis is skipping frames (coverage N%). Faces may be missed."`.
3. **ONNX Runtime Thread Pool Tuning (`C4`):**
   - `ai_engine/worker.py` configures `ort.SessionOptions().intra_op_num_threads` (`FACE_ORT_INTRA_OP_THREADS`, default `0`) and `inter_op_num_threads` (`FACE_ORT_INTER_OP_THREADS`, default `0`).
   - **60s Benchmark (`tools/analysis_load_test.py --fps-list 4.0 --duration 60 --cctv-only`, CPU `buffalo_l` on 12-CPU Windows host):**

| ORT Thread Setting | 1 Stream (`BN-RTSP-1`) AnlFPS / Cov / CPU avg | 4 Streams (`1 RTSP + 3 REC`) Total AnlFPS / RTSP Cov / CPU avg |
| --- | --- | --- |
| **Default (`intra=0, inter=0`)** | `1.92 fps` (`125/244`), `Cov=0.51`, `1060.7%` | `2.20 fps` (`0.43 + 0.52 + 0.57 + 0.68`), `Cov=0.14`, `1104.3%` |
| **Cap (`intra=6, inter=1`)** | `3.50 fps` (`227/242`), `Cov=0.94`, `1010.4%` | `3.69 fps` (`0.77 + 0.89 + 0.96 + 1.07`), `Cov=0.24`, `1054.0%` |
| **Cap (`intra=4, inter=1`)** | `3.74 fps` (`242/242`), `Cov=1.00`, `684.0%` | `4.40 fps` (`0.90 + 1.05 + 1.16 + 1.29`), `Cov=0.29`, `717.1%` |

   - **Recommendation:** Keep `0` in `.env.example` / `config.py` defaults for portability, and set `FACE_ORT_INTRA_OP_THREADS=4` + `FACE_ORT_INTER_OP_THREADS=1` on CPU deployments (`~2x` analysis FPS and `~35%` lower host CPU utilization).

See [docs/tracking-and-timeline.md](tracking-and-timeline.md) for Phase 7 within-camera ByteTrack dedup priority and cross-camera sighting timeline behavior.
