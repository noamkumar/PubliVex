# Matching Thresholds, Empirical Sensitivity & Load Calibration (Phase 6)

> **CRITICAL NOTICE:** All numeric threshold values below are **PROVISIONAL / UNCALIBRATED** engineering defaults. Cosine similarity scores (`0.00–1.00`, clipped `[-1.0, 1.0]`) are vector inner products on L2-normalized ArcFace embeddings (`buffalo_l/w600k_r50`, 512-D)—they are **NOT** calibrated probabilities or posterior match certainties.

---

## Configured Phase 6 Defaults (`backend/app/config.py`)

| Setting (`SystemSetting` / `.env`) | Default (**PROVISIONAL / UNCALIBRATED**) | Valid API Range (`PATCH /api/settings/matching`) | Role & Behavior |
| --- | --- | --- | --- |
| `MATCH_THRESHOLD` (`match_threshold`) | `0.55` | `0.20 – 0.95` | Minimum cosine similarity required to emit a human-review `candidate` (below creates zero DB/file records). |
| `AMBIGUITY_MARGIN` (`ambiguity_margin`) | `0.05` | `0.00 – 0.30` | Flags `ambiguous=true` (and `uncertain=true`) when `(best_score - second_best_score) <= ambiguity_margin`. |
| `UNCERTAIN_MARGIN` (`uncertain_margin`) | `0.05` | `0.00 – 0.30` | Flags `uncertain=true` when `best_score < (match_threshold + uncertain_margin)` (or if `ambiguous=true`). |
| `PROBE_MIN_DET_SCORE` (`probe_min_det_score`) | `0.60` | `0.30 – 0.95` | Minimum SCRFD detector confidence for video probes (lower scores labeled `low_quality` and skipped). |
| `PROBE_MIN_FACE_PX` (`probe_min_face_px`) | `50` px | `20 – 300` px | Minimum `min(bbox_w, bbox_h)` for video probes (smaller boxes labeled `low_quality` and skipped). |
| `DEDUP_WINDOW_SECONDS` (`dedup_window_seconds`) | `30.0` s | `0.0 – 600.0` s | Window per `(camera_id, person_id)` for collapsing repeated sightings of a pending candidate. |
| `ANALYSIS_ENABLED_DEFAULT` | `true` | — | Default `Analyse faces` checkbox state for `POST /api/cameras/{id}/processing/start`. |
| `ANALYSIS_DET_SIZE` | `640` | — | SCRFD detector square input resolution during stream frame analysis. |
| `MAX_FACES_PER_FRAME` | `20` | — | Largest-area faces kept per frame (`faces_skipped_cap` records overflow). |
| `FACE_WORKERS` | `1` | — | Spawned inference worker processes serving `AnalysisScheduler`. |
| `EVIDENCE_REPLACE_MIN_GAIN` | `0.03` | — | Minimum similarity gain within dedup window before replacing encrypted evidence crop (`MAX_EVIDENCE_REPLACEMENTS=5`). |

---

## Real ONNX Face-Size Sensitivity (`buffalo_l`, `1280x720` Canvas, `det_size=640`, CPU)

Measured in `tests/test_phase6_model_eval.py::test_real_face_size_sensitivity_curve` by placing portrait crops from `person_a_front.jpg` onto a `1280x720` canvas across scaled sizes (`min_det_score=0.40`):

| Target Crop Scale | Detected Faces | Observed `det_score` | Observed `face_px` (min side) | Cosine Similarity vs `person_a_front.jpg` | Above Default Gate (`0.60` / `50 px`)? |
| --- | --- | --- | --- | --- | --- |
| `160` px | `1` | `0.8743` | `182.6` px | `0.9395` | Yes |
| `120` px | `1` | `0.9034` | `137.7` px | `0.9354` | Yes |
| `90` px | `1` | `0.9236` | `105.2` px | `0.9428` | Yes |
| `70` px | `1` | `0.8460` | `82.3` px | `0.9370` | Yes |
| `50` px | `1` | `0.9025` | `57.4` px | `0.9333` | Yes |
| `40` px | `1` | `0.8830` | `46.4` px | `0.9172` | Excluded by `PROBE_MIN_FACE_PX = 50` |

### `PROBE_MIN_FACE_PX` Recommendation

Based on these controlled canvas measurements:
- **Keep `PROBE_MIN_FACE_PX = 50` (`46.4`–`57.4` px transition):** In controlled `1280x720` framing, `w600k_r50` retains high self-similarity (`0.9333`) down to `57.4 px`, while beginning a steeper decline (`0.9333 -> 0.9172`) below `50 px` (`46.4 px`). However, real surveillance footage involves motion blur, off-angle pose, and compression not present in a crisp static crop, so keeping `PROBE_MIN_FACE_PX = 50` (and treating `50 px` as provisional until real camera clips are evaluated) balances recall against blurry sub-`50 px` false candidates better than lowering to `30–40 px`.

---

## Real ONNX Perturbation & Occlusion Curve (`person_a_front.jpg`, `buffalo_l`, CPU)

Measured in `tests/test_phase6_model_eval.py::test_real_perturbation_and_occlusion_curve`:

| Condition | Detected | `det_score` | `face_px` | Cosine Similarity vs Reference |
| --- | --- | --- | --- | --- |
| `identical_baseline` | `1` | `0.8678` | `556.5` px | `1.0000` |
| `brightness_dark_0.4x` | `1` | `0.8706` | `553.8` px | `0.9558` |
| `brightness_bright_1.6x` | `1` | `0.8686` | `551.8` px | `0.9361` |
| `blur_gaussian_21x21` | `1` | `0.8598` | `558.9` px | `0.9617` |
| `jpeg_quality_20` | `1` | `0.8660` | `553.6` px | `0.9727` |
| `rotate_plus15_deg` | `1` | `0.8701` | `599.2` px | `0.9523` |
| `rotate_minus15_deg` | `1` | `0.8711` | `574.0` px | `0.9752` |
| `horizontal_flip` | `1` | `0.8599` | `555.7` px | `0.9281` |
| `downscale_0.25x_upscale` | `1` | `0.8703` | `558.5` px | `0.9764` |
| `occlusion_sunglasses_eyes` | `1` | `0.8504` | `542.3` px | `0.7288` |
| `occlusion_mask_lower_face` | `1` | `0.7686` | `530.0` px | `0.6799` |

---

## Real Fixture Gap & Why Small-Sample Calibration Cannot Validate Operational Thresholds

1. **Blocked Genuine-Pair Calibration:** During fixture auditing (`person_a_front.jpg` SHA-256 `989c3277...`, `person_a_front_2.jpg` SHA-256 `0df800c4...`), `person_a_front_2.jpg` measured cosine **`0.996858`** against `person_a_front.jpg` (`> 0.99`, near-duplicate derivative of the same underlying capture rather than an independent session/lighting photo). Both `test_real_similarity_ordering_across_persons` and `test_real_genuine_pair_separation` therefore flag and skip as **BLOCKED** rather than claiming genuine separation.
2. **Missing Evaluation Tree & Video Fixtures:** `backend/tests/fixtures/eval/` (`face-eval`) and `backend/tests/fixtures/video/{known_person_a_walk.mp4, unknown_people.mp4}` do not exist in the workspace, so multi-person genuine/impostor distributions and real-clip false-accept / recall sweeps are **BLOCKED** pending authentic fixture collection.
3. **Impostor Sample (`N = 1`):** The single available cross-person comparison (`person_a_front.jpg` vs `person_b_front.JPG`) measured cosine **`0.416989`**. One comparison establishes nothing statistically: at `N = 10` impostors, a zero-false-accept threshold still has a binomial ~95% upper-bound false-accept rate of roughly `3 / N` (`30%`); even `N = 1,000` only bounds per-comparison FAR near `0.3%` before multiplying across dozens of video frames per minute.
4. **Score != Probability:** A raw score such as `0.62` means the query embedding sits near an angle of `~51.7 deg` from the gallery template in 512-D ArcFace space—it does **not** mean a 62% probability of identity match, and thresholds remain **PROVISIONAL** until calibrated cleanly via `python -m app.cli face-eval --eval-dir <dir> --record-calibration`.

---

## 60-Second CPU Analysis Load Benchmark (`analysis_load_test.py --cctv-only`)

Executed cleanly for **60s per tier** using **CCTV/RECORDED sources only (zero mobile/WebRTC sources)**:
- Source 1 (`BN-RTSP-1`): `CCTV/LIVE` `1920x1080@15fps` over loopback `MediaMTX v1.21.2` TCP (`person_a_front.jpg` 320px portrait overlay on `cctv_like_1080p.mp4`)
- Sources 2–4 (`BN-REC-2..4`): `CCTV/RECORDED` `1920x1080@15fps` H.264 file playback (`playback_speed=1.0`, credit-backed)
- Inference config: `FACE_WORKERS=1`, `device=cpu`, `providers=['CPUExecutionProvider']`, `gallery_size=25`, `max_frame_side=960`, `ANALYSIS_DET_SIZE=640`.

| Scenario (60s) | Target FPS | Source | Type | Ingest FPS | Analysis FPS | Analyzed / Sampled | Coverage | Ingest Drops | SkipBusy | Candidates | Eng p50 / p95 (ms) | E2E p50 / p95 (ms) | CPU avg / peak (Tree) | RSS avg / peak (MB) | Loop Lag p50 / p95 (ms) | Leftover PIDs |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **1 source** | `2.0` | `BN-RTSP-1` | `CCTV/LIVE` | `2.00` | `2.00` | `121/121` | `1.00` | `0` | `0` | `121` | `465.1 / 582.7` | `582.3 / 802.9` | `1030.9% / 1087.5%` | `827.0 / 835.2` | `16.74 / 27.61` | `[]` |
| **2 sources** | `2.0` | `BN-RTSP-1` | `CCTV/LIVE` | `2.01` | `0.95` | `58/59` | `0.98` | `59` | `2` | `58` | `491.4 / 635.9` | `2811.9 / 3141.1` | `1013.7% / 1092.2%` | `1044.1 / 1054.5` | `16.67 / 27.59` | `[]` |
| **2 sources** | `2.0` | `BN-REC-2` | `CCTV/RECORDED` | `1.05` | `0.95` | `58/59` | `0.98` | `0` | `0` | `65` | `502.1 / 667.9` | `9556.8 / 11494.0` | ↑ | ↑ | ↑ | ↑ |
| **4 sources** | `2.0` | `BN-RTSP-1` | `CCTV/LIVE` | `2.01` | `0.41` | `25/26` | `0.96` | `93` | `0` | `25` | `594.4 / 733.6` | `4142.6 / 4490.1` | `970.9% / 1079.8%` | `1450.2 / 1482.4` | `18.32 / 30.94` | `[]` |
| **4 sources** | `2.0` | `BN-REC-2..4` | `CCTV/RECORDED` | `0.44–0.46` | `0.43–0.44` | `26–27/26` | `1.00–1.04` | `0` | `0` | `28` each | `539.0–553.6 / 647.2–736.9` | `17332–19863 / 18663–23039` | ↑ | ↑ | ↑ | ↑ |
| **1 source** | `4.0` | `BN-RTSP-1` | `CCTV/LIVE` | `3.99` | `1.85` | `112/242` | `0.46` | `0` | `129` | `112` | `518.0 / 662.7` | `707.2 / 873.7` | `1005.5% / 1107.2%` | `827.5 / 838.1` | `13.26 / 29.82` | `[]` |
| **2 sources** | `4.0` | `BN-RTSP-1` | `CCTV/LIVE` | `3.89` | `1.09` | `66/67` | `0.99` | `167` | `0` | `66` | `423.1 / 586.8` | `1799.5 / 2264.3` | `1068.9% / 1159.6%` | `1046.2 / 1057.8` | `8.92 / 19.85` | `[]` |
| **2 sources** | `4.0` | `BN-REC-2` | `CCTV/RECORDED` | `1.14` | `1.12` | `68/68` | `1.00` | `0` | `0` | `75` | `439.9 / 621.9` | `9030.5 / 11112.5` | ↑ | ↑ | ↑ | ↑ |
| **4 sources** | `4.0` | `BN-RTSP-1` | `CCTV/LIVE` | `4.00` | `0.58` | `35/36` | `0.97` | `203` | `0` | `35` | `400.9 / 481.4` | `2604.5 / 2793.4` | `1104.1% / 1157.6%` | `1464.6 / 1474.5` | `8.41 / 18.13` | `[]` |
| **4 sources** | `4.0` | `BN-REC-2..4` | `CCTV/RECORDED` | `0.60` | `0.58–0.60` | `35–36/36` | `0.97–1.00` | `0` | `0` | `38` each | `409.5–435.9 / 453.1–501.4` | `13205–15342 / 13903–17077` | ↑ | ↑ | ↑ | ↑ |

### Saturation Point & Operational Interpretation

- **Measured Saturation Point (`workers=1`, CPU):** With CPU `Eng p50 = 400.9–594.4 ms/frame`, single-worker throughput saturates at **`~1.7–2.4` analyzed frames/sec total** across all active sources (`~830–1480 MB` RSS across parent + ingestion + inference children).
- **Backpressure & Fairness Verified:**
  - `1 x 2.0 fps` runs at **100% coverage (`2.00 fps`, `E2E p95 = 802.9 ms`)**.
  - Once total sampled input exceeds `~2.0 fps` (`1 x 4.0`, `2 x 2.0`, `4 x 2.0`, `2 x 4.0`, `4 x 4.0`), `LIVE` drops excess frames (`Drop` + `SkipB`) to keep `LIVE E2E p95 <= 4.49 s`, while `RECORDED` engages credit backpressure (`Ingest Drops = 0` on every recorded camera) and `AnalysisScheduler` apportions CPU inference time evenly (`0.95/0.95`, `0.41/0.43–0.44`, `0.58/0.58–0.60 fps/source`) without UI/asyncio starvation (`Loop lag p95 <= 30.94 ms`).
- **Note on Mobile Exclusion in This Run:** Executed with `--cctv-only` (`CCTV/LIVE` + `CCTV/RECORDED` only; no mobile/WebRTC source) per verification-pass specification.
