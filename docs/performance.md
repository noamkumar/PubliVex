# PubliVex Performance, Benchmarks & Architecture Guide (Update Pass U4)

Measured on an idle Windows 10 host (`Windows-10-10.0.26300-SP0`, `Intel64 Family 6 Model 186 Stepping 2`, 12 logical CPUs, 15.71 GB RAM, `Python 3.11.9`, `onnxruntime 1.32.0`, `OpenCV 5.1.0`) using temporary isolated SQLite databases and storage roots (`backend/publivex.db` untouched).

---

## 1. Before vs. After Optimization Summary (CPU Host)

| Area | Metric | Baseline (U3 / F1) | After U4 (F2–F5) | Change |
| --- | --- | --- | --- | --- |
| **Frontend Entry Bundle** | Initial `index-*.js` size | `1,297.76 kB` (`348.08 kB` gzip) | `210.25 kB` (`59.69 kB` gzip) | **-82.8% gzip initial JS** (`23` split chunks) |
| **100k SQLite DB** | `GET /api/dashboard/summary` (cold) | `629.24 ms` | `125.33 ms` | **5.02x faster** |
| **100k SQLite DB** | `list_detections_sync` p50 / p95 | `265.50 ms` / `351.01 ms` | `11.61 ms` / `23.74 ms` | **22.9x faster p50** (zero `TEMP B-TREE` two-slice index) |
| **100k SQLite DB** | `list_detections_sync(person=...)` p50 | `162.96 ms` | `98.15 ms` | **1.66x faster** (`Person.case_ref` indexed lookup) |
| **100k SQLite DB** | `list_alerts_sync` p50 & plan | `6.49 ms` (`SCAN alerts` + `TEMP B-TREE`) | `2.92 ms` (`INDEX ix_alerts_created_id`, zero `TEMP B-TREE`) | **2.22x faster**, full index sort |
| **Dashboard Load** | Initial API calls on `/` | 6 sequential/parallel calls | Single `GET /api/dashboard/bootstrap` (`43.91 ms` p50 under 4 streams; `34.39 ms` idle warm) | Single HTTP round-trip + `ETag` `304` (`35.43 ms`) |
| **Evidence Thumbnails** | `GET /api/detections/{id}/evidence` | `14.17 ms` p50 (`138.24 ms` cold max, sync decrypt) | `10.48 ms` p50 (`?max_side=160`), `9.69 ms` (`ETag 304`) | Off-event-loop decrypt/resize + `64 MB` `ThumbCache` LRU |
| **Multi-Camera Scheduler (F2)** | 4-cam active face (`2 workers + Re-ID`) vs (`1 worker, no Re-ID`) | `8` engine calls, `1,411.45 ms`, `24` busy skips | `18` engine calls (`14` Re-ID cache hits, `4` embeds), `797.12 ms` | **2.25x throughput**, **43.5% faster** |
| **Multi-Camera Scheduler (F2)** | 4-cam static/idle (`Motion Gate`) | `14` engine calls, `860.03 ms` | `8` engine calls, `23` gated skips, `681.09 ms` | Skips static frames cleanly while preserving active tracks |
| **Live E2E Overlay Latency** | 4 concurrent H.264 cameras (`face -> WS box`) | `[1716.91, 1931.57, 2284.09, 2649.39] ms` | `[1699.19, 1850.13, 2262.02, 2419.91] ms` | Lower worst-stream latency across 4 streams |
| **Playwright Chromium UI** | Post-login `/` + `/login` load | `/login`: `199.88 ms`, `/`: `1,794.40 ms` | `/login`: `328.50 ms`, `/`: `1,702.45 ms`, SPA routes `31–55 ms` | Faster `/` render despite expanded Part G UX controls |

*(Note: Frontend entry chunk dropped from `348.08 kB` gzip (`1` chunk) to `59.69 kB` gzip across route/vendor chunks: `react-vendor` `75.60 kB`, `query-vendor` `9.77 kB`, `charts-vendor` `120.38 kB` lazy-loaded, `icons-vendor` `8.85 kB` gzip.)*

---

## 2. InsightFace Model & Input Resolution Benchmarks (CPU)

Measured across the fixture photo suite (`person_a_front_enroll.jpg`, `person_a_front.jpg`, `person_a_front_2.jpg`, `person_a_side.jpg`, `person_b_front.JPG`, `two_people.jpg`):

| Model Pack | `det_size` | Recognizer / Detector | Load (ms) | Detect p50 (ms) | Embed p50 (ms) | Total p50 (ms) | Same-Person Front (`sim`) | Same-Person Side (`sim`) | Impostor (`sim`) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **`buffalo_l`** *(Default)* | `640` | `w600k_r50` / `det_10g` | `3,944.0` | `394.54` | `272.49` | `679.49` | `0.9981` | `0.6938` | `0.4145` |
| **`buffalo_l`** | `480` | `w600k_r50` / `det_10g` | `2,118.2` | `186.68` | `287.62` | `458.59` | `0.9990` | `0.7124` | `0.4451` |
| **`buffalo_l`** | `320` | `w600k_r50` / `det_10g` | `2,229.2` | `66.93` | `258.13` | `339.37` | `0.9987` | `0.6984` | `0.4274` |
| **`buffalo_m`** | `640` | `w600k_r50` / `det_2.5g` | `2,116.2` | `92.61` | `262.38` | `340.92` | `0.9980` | `0.7087` | `0.4031` |
| **`antelopev2`** | `640` | `glintr100` / `scrfd_10g_bnkps` | `2,570.8` | `252.69` | `960.29` | `1,231.91` | `0.9980` | `0.7390` | `0.4535` |

### Key Takeaways & SHA-256 Weight Provenance
- `buffalo_l` (`w600k_r50.onnx`: `4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43`, `det_10g.onnx`: `5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91`) remains the default because it balances `det_10g` recall with fast `det_size=480` live inference (`fast` profile).
- `buffalo_m` uses the exact same recognizer (`w600k_r50.onnx`, identical SHA-256 `4c06341c...`) paired with the lighter `det_2.5g.onnx` (`041f73f47371333d1d17a6fee6c8ab4e6aecabefe398ff32cca4e2d5eaee0af9`) — **`4.26x` faster detection (`92.61 ms` vs `394.54 ms`)** at `640x640`.
- `antelopev2` (`glintr100.onnx` `4ab1d6435d639628a6f3e5008dd4f929edf4c4124b1a7169e1048f9fef534cdf`) improves difficult side-profile similarity (`0.7390` vs `0.6938`), at roughly `~3.5x` slower CPU embedding (`960.29 ms` vs `272.49 ms`). Changing `FACE_MODEL_NAME` requires re-extracting enrolled reference embeddings (via Admin Settings UI or `python -m app.cli reextract-embeddings`).
- Note on licensing: pre-trained InsightFace checkpoints (`buffalo_l`, `buffalo_m`, `antelopev2`) carry **non-commercial research-only** terms ([docs/face-model-license.md](face-model-license.md)).

---

## 3. Speed Architecture Implemented (Parts F2–F5)

### F2 — Live Pipeline & Scheduler
- **Parallel Face Workers (`FACE_WORKERS=2`)**: Spawns `2` independent ONNX inference workers (`cpu` splits ORT intra-op threads cleanly `max(2, total_cpus // workers)`; optional `cuda` / `directml` via `FACE_DEVICE=auto|cpu|cuda|directml` and isolated `backend/.venv-gpu` with `onnxruntime-directml 1.24.4`).
- **OpenCV Motion Gate (`FRAME_GATE_ENABLED=true`, `GATE_MAX_IDLE_SECONDS=1.0`)**: Skips redundant detector runs when resized grayscale frames show negligible pixel delta — automatically bypassed whenever a camera has active tracked faces, periodic `1.0 s` heartbeats, or `RECORDED` batch frames so no track stalls or misses exits.
- **Track-Level Re-ID Cache (`REID_CACHE_ENABLED=true`, `REID_INTERVAL_SECONDS=2.0`)**: Inside `detector-only` / tracking cycles, verified confident tracks (`iou >= iou_thresh`) reuse recent match metadata instead of running full `w600k_r50` embedding on every frame — automatically bypassed whenever two face tracks cross or come into close proximity so identity swaps never happen.
- **Per-Stream Resolution & Profile**: `DETECTOR_PROFILE` (`fast` uses `480` on live streams, `balanced` uses `640`, `accurate` uses `960`), tunable per request (`max_frame_side`, `det_size`) without modifying threshold defaults.

### F3 — Backend Caching, HTTP `304`, & 100k SQLite Indexes
- **One-Shot Bootstrap (`/api/dashboard/bootstrap`)**: Combines user summary, health, KPIs, series, Top-10 latest detections, cameras, and demo status into one payload with `ETag` / `If-None-Match` (`304 Not Modified`, preserving `Cache-Control: no-store`).
- **LRU Thumbnail & Evidence Cache (`THUMB_CACHE_MB=64`, `?max_side=160`)**: Decrypts and downscales thumbnails off the event loop (`asyncio.to_thread`), supports `ETag`/`304`, and immediately evicts entries on person delete, camera erase, photo removal, retention purge, or re-extraction.
- **100k SQLite Query Plan Indexes (`0015_phase10u4_u4_updates`)**:
  - `ix_detections_created_id` (`created_at, id`), `ix_detections_event_created_id` (`event_time, created_at, id`), and `ix_alerts_created_id` (`created_at, id`).
  - Replaced full-table `COALESCE` scans in `analytics_service` and `CASE` sorts in `detection_service` with two-slice indexed queries (`event_time IS NOT NULL` ordered first, `event_time IS NULL` ordered strictly last — zero `TEMP B-TREE`).
- **Observability & Auth Rate Limits**: Logs SQL queries and HTTP requests exceeding `300 ms` (`slow_sql_query_ms`, `slow_request`, never logging query parameters/PII), and raises authenticated UI rate headroom while keeping strict login/enroll limits.

### F4 & F5 — Frontend Bundling, Request Management & Concurrency
- **Vite Code Splitting**: Route-level `React.lazy` + `<Suspense>` (keeping `/login` & `/` eager) and function-form `manualChunks` (`react-vendor`, `query-vendor`, `charts-vendor`, `icons-vendor`).
- **`@tanstack/react-query` & `AbortController`**: Deduplicates requests, cancels stale fetches on unmount/filter changes (`withRequestSignal`), debounces search inputs (`250–280 ms`), and gates duplicate `MainLayout` calibration fetches on `/`.
- **Transparent WebSocket Multiplexing**: Shares underlying authenticated WS connections across `notifications` & `status` channels cleanly (`src/services/ws.js`).
- **Virtualization & Memoization**: `DataTable` slices large tables (`virtualizeThreshold=40`), `LivePanel` uses `React.memo` + double-click lock refs (`procLockRef`), and thumbnails use `loading="lazy"` + `decoding="async"`.
