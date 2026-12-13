# PubliVex — U5 Benchmark Results (Before vs. After)

> All measurements were executed sequentially on the same Windows 10 host (`Intel64 Family 6 Model 186 Stepping 2`, 12 logical CPU cores, `ONNX Runtime 1.32.0 CPUExecutionProvider`, Python `3.11.9`, `buffalo_l`) using an isolated temporary SQLite database and temporary storage. [`backend/publivex.db`](file:///c:/Users/mahal/Desktop/PubliVex/backend/publivex.db) was not modified (`SHA-256: 75f691216f398d6231aff591ea88bee5a06e6657a0683117b9bc3e9a565cd019`).
>
> **Environment Caveats**:
> - **GPU Benchmarks (`CUDA` / `DirectML`)**: **NOT VERIFIED** (CPU-only machine).
> - **Real Mobile Device over Wi-Fi/Cellular**: **NOT VERIFIED** (measured with headless Chromium `.y4m` WebRTC + `aiortc` loopback).

---

## 1. CPU Inference & Multi-Face Scaling Microbenchmarks

### 1.1 Single-Face Pipeline (`det_size=480`)

| Configuration | Before U5 (`p50 / p95 ms`) | After U5 (`p50 / p95 ms`) | Speedup (`p50`) |
|---|---:|---:|---:|
| `workers=1`, `det_size=480` | `417.26 / 455.89` (`intra=0`) | **`143.81 / 195.47`** (`auto intra=4, inter=1`) | **2.90x** |
| `workers=2`, `det_size=480` | `186.49 / 215.96` (`intra=3`) | **`142.02 / 154.86`** (`auto intra=3, inter=1`) | **1.31x** |

### 1.2 Multi-Face Scaling (Full IPC `FaceEngineClient workers=2` After vs. Unmodified U4 Pipeline)

Measured across `1, 2, 4, 8, 12` human portraits at `960x540` (After U5 includes full `multiprocessing` IPC + batched ArcFace + `workers=2` sharding when `N >= 4`):

| `det_size` | Faces | Before U5 AI p50 (ms) | After U5 IPC p50 / p95 (ms) | After U5 `embed` p50 (ms) | After U5 ms/Face (`embed`) | Net Speedup (`p50`) |
|---:|---:|---:|---:|---:|---:|---:|
| 480 | 1 | 192.8 | **162.6 / 248.9** | 103.0 | 103.0 ms | 1.19x |
| 480 | 2 | 301.8 | **279.7 / 340.7** | 215.4 | 107.7 ms | 1.08x |
| 480 | 4 | 571.5 | **337.0 / 419.7** | 268.9 | 67.2 ms | **1.70x** |
| 480 | 8 | 1,122.8 | **553.4 / 561.3** | 494.8 | 61.8 ms | **2.03x** |
| 480 | 12 | 1,637.5 | **784.2 / 809.2** | 717.8 | **59.8 ms** | **2.09x** |
| 640 | 1 | 251.7 | **280.1 / 298.2** | 144.4 | 144.4 ms | 0.90x *(IPC overhead at N=1)* |
| 640 | 2 | 351.2 | **361.5 / 399.5** | 243.9 | 121.9 ms | 0.97x *(IPC overhead at N=2)* |
| 640 | 4 | 572.5 | **450.6 / 458.6** | 317.3 | 79.3 ms | **1.27x** |
| 640 | 8 | 1,118.3 | **731.4 / 748.3** | 597.1 | 74.6 ms | **1.53x** |
| 640 | 12 | 1,624.8 | **1,011.1 / 1,027.7** | 862.0 | **71.8 ms** | **1.61x** |

---

## 2. Side-Angle Recognition & Unknown-Rejection Quality

Evaluated with `match_threshold=0.55`, comparing **Front-only Gallery (`A_front_enroll`)** vs. **Multi-Angle Gallery (`A_front_enroll + A_side`) + Symmetric Flip Augmentation (`flip_probe_vec`)**:

| Probe Fixture | `yaw_ratio` | `det_score` | Front-Only Result & Score | Multi-Angle + Symmetric Flip Result & Score |
|---|---:|---:|---|---|
| `person_a_front` | 0.006 | 0.867 | `(candidate, A, 0.9626)` | **`(candidate, A, 0.9626)`** |
| `person_a_side` | 0.708 | 0.808 | `(candidate, A, 0.7003)` *(vs U4 `0.6770`)* | **`(candidate, A, 0.9566)`** |
| `person_a_side_opposite_mirror` | 0.698 | 0.809 | `(candidate, A, 0.6991)` | **`(candidate, A, 0.9329)`** |
| `person_a_yaw35R` | 0.013 | 0.821 | `(candidate, A, 0.8763)` | **`(candidate, A, 0.8763)`** |
| `person_a_yaw35L` | 0.029 | 0.837 | `(candidate, A, 0.8737)` | **`(candidate, A, 0.8737)`** |
| `person_a_side_small59px` | 0.673 | 0.798 | `(candidate, A, 0.7081)` | **`(candidate, A, 0.9270)`** |
| `person_b_front` | 0.020 | 0.847 | `(candidate, B, 1.0000)` | **`(candidate, B, 1.0000)`** |
| `two_people` (face 0 / face 1) | 0.014 / 0.024 | 0.814 / 0.858 | `(A, 0.7829)` / `(B, 0.8336)` | **`(A, 0.7829)` / `(B, 0.8336)`** |
| `no_face` | — | — | `faces=0` | **`faces=0`** |
| `phone_portrait.mp4` (54 real unknown face evaluations, E2E) | — | — | `no_match=54, candidates_created=0` | **`no_match=54, candidates_created=0`** |

---

## 3. End-to-End Video, RTSP & WebRTC Pipeline Benchmarks

Measured against live `uvicorn` (`FACE_WORKERS=2`, `engine_errors=0` across every After U5 scenario):

### 3.1 Recorded & RTSP Pipeline Metrics

| Scenario | Metric | Before U5 | After U5 | Improvement |
|---|---|---:|---:|---|
| **Recorded Batch** (`u5_multi_face`, 12s@2fps, 54 faces) | Wall Time | `24.77 s` | **`10.62 s`** | **2.33x faster** |
| **Recorded Batch** | WS `lag_ms` p50 / p95 / max | `5,517.1 / 18,351.4 / 19,670.0` | **`3,191.98 / 7,315.05 / 7,586.14`** | **42% / 60% / 61% lower lag** |
| **Recorded Batch + OCR** (`u5_multi_face`, 12s@1fps) | Wall Time | `47.91 s` | **`30.51 s`** | **36% faster** (single OCR per frame) |
| **Recorded Batch + OCR** | Analyzed Coverage / Faces | `10 / 12` (`17` faces) | **`12 / 12` (100%, `27` faces)** | **Full coverage** |
| **Recorded `live_paced`** (`phone_portrait`, 9s@3fps, `?frames=0`) | Analyzed / Sampled (`Ratio`) | `20 / 26` (`0.77`, `6` skipped busy) | **`27 / 27` (`1.00`, `0` skipped busy)** | **Zero busy drops** |
| **Recorded `live_paced`** | Effective AI FPS & `lag_ms` p50 / p95 | `2.22 fps`, `549.7 / 1,215.0 ms` | **`3.00 fps`, `248.33 / 399.01 ms`** | **100% target FPS, 3.0x lower p95 lag** |
| **Recorded `live_paced`** | Unknown Rejection / WS JPEGs | — | **`no_match=54`, `candidates=0`, `0 B`** | **0 false matches, 0 wasted JPEGs** |
| **CCTV Live RTSP** (`1280x720@25fps`, `req=2.0fps`, 9s) | Analyzed / Sampled (`Ratio`) | `11 / 16` (`0.69`, `3` skipped busy) | **`15 / 16` (`0.9375`, `0` skipped busy)** | **Zero busy drops, `reid_cache_hits=7`** |
| **CCTV Live RTSP** | Engine p50 / E2E p95 / WS `lag_ms` p95 | `222.24 ms` / `1,153.5 ms` / `1,196.0 ms` | **`53.94 ms` / `373.24 ms` / `452.72 ms`** | **4.1x faster p50, 2.6x–3.1x lower p95** |
| **CCTV Live RTSP** | Reported `analysis_fps` / Faces Found | `—` | **`2.0 fps`, `29/29 candidates`** | — |

### 3.2 Mobile Live WebRTC Benchmarks (`aiortc` & Headless Chromium Playwright)

| Metric | Before U5 | After U5 | Notes |
|---|---|---|---|
| **Chromium Camera Capture** | `640x480 @ 15.0 fps` (`crop-and-scale`) | **`1280x720 @ 30.0 fps`** (`resizeMode: 'none'`) | Measured on `mobile-preview-video` |
| **Chromium Offer Negotiation Overhead** | `8,751 ms` connect wall | **`6,983.4 ms`** wall (`6,415.8 ms` server `/mobile/offer` w/ Windows mDNS; **`53.1 ms`** direct `aiortc`) | ICE gather timeout `5.0s -> 1.5s` |
| **Server Received (`aiortc` loopback, 9s)** | `640x480 @ 15.0 fps`, `2` skipped busy | **`1280x720 @ 30.0 fps`** (`443` rx frames, **`0` skipped busy**) | `engine_p50=55.20 ms`, `lag_ms p95=339.23 ms`, `analysis_fps=1.99` |
| **MobileCamera UI Telemetry (`t=1..10s`)** | `Server FPS` stuck at **`0.0`** | **Server `29.6–33.0 fps`, `1280x720`, Outbound WebRTC `1280x720 @ 27.0–30.0 encoded fps`** | Live `/ws/mobile/{session_id}` `stream_stats` + `getStats()` |
| **Dashboard `<video>` & Pill (`t=2..10s`)** | `640x480` `<video>`, raw JPEGs sent | **`1280x720` `<video>`, `Rx 29.6–33.0 fps`, `Viewer 27.0–30.0 fps`, `AI 2.6 fps`, `Lag 57–176 ms`** | Real `Person A` box + label + Reference thumb rendered |
| **Dashboard `/ws/frames` JPEG Overhead** | `19` JPEGs (`620,291 B` in 9s) | **`0 JPEGs` (`0 B`)** | Subscribed via `/ws/frames/1?frames=0` |

### 3.3 Memory Footprint (RSS)

- **Multi-Session E2E Snapshot** (`parent + 2 AI workers + OCR slot + ingest subprocess`):
  - Before U5: `parent = 257.4 MB`, `children = 1,997.6 MB`, `total = 2,255.0 MB`
  - After U5: `parent = 261.5 MB`, `children = 2,059.2 MB`, `total = 2,320.7 MB` (`+2.9%` with `720p@30` buffers active)
