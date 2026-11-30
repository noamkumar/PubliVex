# Face Quality & Enrollment Thresholds

> **CRITICAL NOTICE:** All numeric threshold values listed below are **initial engineering defaults (UNCALIBRATED)** on PubliVex's target CCTV and reference photograph datasets. Do not treat them as forensic or validated clinical cutoffs. Adjust values in `backend/.env` only after empirical calibration against site-representative photographs.

---

## Threshold Configuration & Mapped Fixture Observations

| Env Variable | Default (UNCALIBRATED) | Rule Code | Condition & Effect | Observed Values on Real Fixtures (`buffalo_l`, CPU) |
| --- | --- | --- | --- | --- |
| — | `>= 1` | `NO_FACE_DETECTED` | Hard-fail when detector finds 0 faces. | `no_face.jpg` -> `0`; synthetic solid/noise/line-drawing -> `0` (all hard-failed `NO_FACE_DETECTED`). `person_a_front.jpg`, `person_a_front_enroll.jpg`, `person_a_side.jpg` -> `1`. |
| `FACE_MULTI_FACE_RATIO` | `0.25` (**UNCALIBRATED**) | `MULTIPLE_FACES` / `BACKGROUND_FACES_IGNORED` | Hard-fail if secondary bbox area >= 25% of primary face; warn if smaller background face ignored. | `two_people.jpg` -> `faces_found=2`, hard-failed `MULTIPLE_FACES` (`can_enroll=False`). |
| `FACE_MIN_DET_SCORE` | `0.70` (**UNCALIBRATED**) | `LOW_DETECTION_CONFIDENCE` | Hard-fail if primary `det_score < 0.70` (`det_10g`, `FACE_DET_SIZE=640`, smaller `FACE_DET_SIZE` trades speed for missed small faces). | Frontals `0.8677–0.8678`, side `0.8101`, `two_people.jpg` primary `0.8161`, rot90 `0.8478`, rot15 `0.7937`, blur `0.8453`, dark `0.8703`. |
| `FACE_MIN_FACE_PX` | `80 px` (**UNCALIBRATED**) | `FACE_TOO_SMALL` / `FACE_BELOW_112PX` | Hard-fail if `min(bbox_w, bbox_h) < 80 px`; warn if `< 112 px` template size. | Real fixtures measured `344.3 px` (`two_people.jpg`) to `557.1 px` (`person_a_front_enroll.jpg`). |
| — | touches edge (`<= 1 px`) | `FACE_NEAR_BORDER` | Warn if face box touches normalized image boundary. | `False` on `person_a_front.jpg` (passes cleanly). |
| `FACE_MAX_YAW_RATIO` | `0.35` (**UNCALIBRATED heuristic**) | `HIGH_YAW_HEURISTIC` | Rough 5-keypoint eye-midpoint-to-nose horizontal ratio heuristic (not 3D pose estimation). | `person_a_front.jpg` yaw `0.005` (`pass`); `person_a_side.jpg` triggered `HIGH_YAW_HEURISTIC` warning (`can_enroll=True`). |
| `FACE_BLUR_WARN_LAPLACIAN` | `40.0` (**UNCALIBRATED**) | `LOW_SHARPNESS` | Warn if variance of Laplacian on 112x112 grayscale crop `< 40.0`. | Originals: `1679.87` (`person_a_front.jpg`), `1693.81` (`person_a_front_enroll.jpg`), `1392.70` (`person_a_side.jpg`), `1356.94` (`two_people.jpg`). Radius-8 blurred copy dropped to `61.33`. |
| `FACE_BRIGHTNESS_MIN` / `FACE_BRIGHTNESS_MAX` | `50` / `205` (**UNCALIBRATED**) | `BRIGHTNESS_OUT_OF_RANGE` | Warn if 112x112 grayscale mean is `< 50` or `> 205`. | Originals: `115.77` (`person_a_front.jpg`), `115.81` (`person_a_front_enroll.jpg`), `135.95` (`person_a_side.jpg`), `99.30` (`two_people.jpg`). Darkened copy (`0.35x`) measured `40.08` (warned). |
| `DUPLICATE_PROFILE_SIMILARITY` | `0.60` (**UNCALIBRATED**) | `SIMILAR_PROFILE_WARNING` | Warn when compatible active embedding of another person scores `>= 0.60` ("similarity score, not a probability; human review required"). Phase 6 calibrates matching thresholds. | Verified in `FakeFaceEngine` integration tests; **real cross-person fixture ordering blocked** (`person_a_front_2.jpg` & `person_b_front.jpg` missing). Resized copy of `person_a_front.jpg` (50% dimensions) scored `0.9808`. |
| — | exact SHA-256 / unit norm `1.0 ± 1e-3` | `SAME_IMAGE_OTHER_PERSON` / `INVALID_EMBEDDING` | Warn if normalized JPEG checksum matches another active profile; hard-fail non-unit/NaN/wrong-dim embeddings. | `person_a_front.jpg` determinism max abs diff `0.00000000` (`norm = 1.0`, `dim = 512`). |

---

## Per-Fixture Measured Table (`pytest -v -s -m model` on CPU `CPUExecutionProvider`)

Model: `buffalo_l/w600k_r50` (`model_version = buffalo_l-4c06341c33c2`, `dimension = 512`, `detector = buffalo_l/det_10g`).
Engine cold worker load times observed: `4539.46 ms` (pytest model suite) and `6510.82 ms` (standalone CLI `face-engine-check`).

| Fixture / Generated Variant | `faces_found` | `det_score` | `face_px` | `Laplacian` | `Brightness` | `detect_ms` | `embed_ms` | Outcome / Observations |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `person_a_front.jpg` (real) | `1` | `0.8678` | `556.5` | `1679.87` | `115.77` | `331.02` | `346.81` | `can_enroll=True`, `yaw=0.005`, max abs determinism diff `0.00000000` (CLI warm total `732.23 ms`) |
| `person_a_front_enroll.jpg` (real, <=5 MB) | `1` | `0.8677` | `557.1` | `1693.81` | `115.81` | `96.43` | `297.56` | `can_enroll=True`, `warnings=[]`, `hard_failures=[]` |
| `person_a_side.jpg` (real, extra) | `1` | `0.8101` | `508.0` | `1392.70` | `135.95` | `279.93` | `373.89` | `can_enroll=True`, `warnings=['HIGH_YAW_HEURISTIC']` |
| `two_people.jpg` (real) | `2` | `0.8161` | `344.3` | `1356.94` | `99.30` | `348.80` | `291.62` | `can_enroll=False`, `hard_failures=['MULTIPLE_FACES']` |
| `no_face.jpg` (real) | `0` | `N/A` | `N/A` | `N/A` | `N/A` | `240.68` | `0.00` | `can_enroll=False`, `hard_failures=['NO_FACE_DETECTED']` |
| `person_a_front_2.jpg` (required) | **MISSING** | — | — | — | — | — | — | Required for cross-photo same-person similarity ordering check |
| `person_b_front.jpg` (required) | **MISSING** | — | — | — | — | — | — | Required for cross-person dissimilarity baseline check |
| `person_a_front` + EXIF Orient 6 (code-gen) | `1` | `0.8678` | `555.9` | `1741.83` | `115.69` | `546.00` | `646.56` | `can_enroll=True` after `exif_transpose` |
| `person_a_front` blurred r=8 (code-gen) | `1` | `0.8453` | `560.3` | `61.33` | `116.09` | `566.60` | `572.14` | Laplacian dropped cleanly (`61.33 < 1679.87`) |
| `person_a_front` darkened 0.35x (code-gen) | `1` | `0.8703` | `553.2` | `206.79` | `40.08` | `711.24` | `612.40` | Mean brightness dropped cleanly (`40.08 < 115.77`), triggered `BRIGHTNESS_OUT_OF_RANGE` |
| `person_a_front` rotated 90° no EXIF (obs) | `1` | `0.8478` | `508.7` | `1975.39` | `133.26` | `706.93` | `396.63` | Observation only: `det_10g` still detected portrait at 90° |
| `person_a_front` rotated 15° (obs) | `1` | `0.7937` | `593.2` | `1683.45` | `116.77` | `538.83` | `378.59` | Observation only: `det_score` dropped to `0.7937` at 15° |
| `person_a_front` resized 50% (sim check) | `1` | — | — | — | — | — | — | `cosine_similarity(orig, resized_50pct) = 0.9808` |
