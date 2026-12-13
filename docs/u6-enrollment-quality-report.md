# PubliVex — U6 Multi-Angle Enrollment Quality Report (Stage 2 Verified)

> **Stage 2 & 3 Status**: Quality-tiered enrollment (`HIGH`/`MEDIUM`/`LOW`), single-photo support, primary reference preservation, and structured UI diagnostics implemented and verified cleanly (zero synthetic images/embeddings created).

---

## 1. Exact Reproduction of User-Reported `56.9 px` Rejection

Reproduced using [`run_face_pipeline`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py#L50-L387) and defaults in [`config.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/config.py#L57-L63):
- `FACE_MIN_DET_SCORE = 0.70`, `FACE_MIN_FACE_PX = 80`, `FACE_MAX_YAW_RATIO = 0.35`, `FACE_BLUR_WARN_LAPLACIAN = 40.0`.
- **Stage 1 Reproduction (`56.8 px` real `person_a_side.jpg` scaled crop)**:
  - `SINGLE_FACE`: `pass` (`1`)
  - `DETECTION_CONFIDENCE_OK`: `pass` (`0.787` >= `0.70`)
  - **`FACE_TOO_SMALL`: `fail` (`56.8` < `80`) -> `hard_failures` blocks `can_enroll = False`, skips embedding (`skip_embedding=True`)!**
  - `HIGH_YAW_HEURISTIC`: `warn` (`0.705` > `0.35`; `"frontal pose recommended"`)
  - `SHARPNESS_OK`: `pass` (`213.36` >= `40.0`)
  - `BRIGHTNESS_OK`: `pass` (`136.45` in `[50, 205]`)

Meanwhile, evaluating that same `~57 px` sharp side crop inside a 720p probe scene (`det=0.8710, px=57.1, yaw=0.574, blur=99.92`) gave:
- Similarity vs Frontal `A_front`: `0.7057` (`0.7043` raw)
- Similarity vs Same-Side `A_side`: **`0.9569`** (`+0.251` boost!)
- Max Impostor similarity (`B_front`): **`0.4390`**

---

## 2. Empirical Quality & Resolution Band Study (`person_a_side` + `person_a_front` vs `person_b`)

| Face Size Band | Genuine Frontal Cosine | Genuine Side vs Front | Genuine Side vs Side | Impostor Max (`person_b`) | Safe Margin Above `0.55` | Viability Assessment |
|---|---:|---:|---:|---:|---:|---|
| **`36–45 px`** (`tgt=36 / 45`) | `0.908–0.952` | `0.648–0.712` | `0.900–0.947` | `0.388–0.445` | Tight on blurred frames | Too low-detail for trusted **primary** enrollment |
| **`50–60 px`** (`tgt=57`) | `0.947–0.970` | `0.696–0.706` | `0.957–0.960` | `0.407–0.442` | `+0.25` (side), `+0.15` (front) | Viable as **MEDIUM / Supplementary** ONLY when sharp (`>= 60` Laplacian), high det (`>= 0.70`), clear contrast |
| **`60–80 px`** (`tgt=70`) | `0.960–0.968` | `0.701–0.712` | `0.966–0.976` | `0.407–0.447` | `+0.26` | **MEDIUM / Supplementary** (or conditional primary with warning) when sharp |
| **`80–120 px+`** (`tgt=95/140`) | `0.959–0.979` | `0.696–0.716` | `0.971–0.983` | `0.410–0.448` | `+0.26–0.43` | **HIGH QUALITY** (primary when near-frontal & sharp; side-angle primary-eligible only with pose notice if no frontal exists, or supplementary alongside frontal) |

---

## 3. Architectural Gaps Found in Current Enrollment & Registry

1. **Primary Display Image Replaced by Lower-Quality Additions**: [`_get_active_embeddings`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/person_service.py#L105-L115) sorts strictly by `id DESC`. Adding a `57 px` side or dark angle after a crisp `260 px` frontal enrollment makes the newest photo `active_embs[0]`, silently replacing the person's primary avatar thumbnail ([`get_cached_reference_image_sync:1171`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/person_service.py#L1170-L1171)) and top UI metadata!
2. **Rigid Single `80 px` Cutoff & Missing Tier Model**:
   - No `HIGH` / `MEDIUM` / `LOW` quality tier exists in [`pipeline.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py), [`person_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/person_service.py), [`FaceEmbedding.quality_json`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/person_service.py#L738-L742), or UI.
   - A clean `56.9 px` sharp face is hard-rejected identically to a corrupted `20 px` unreadable blob, instead of allowing sharp `55–79 px` supplementary references with quality warnings while blocking low-quality (`< 50 px` or blurry `< 40` Laplacian) from becoming trusted primary references.
3. **Unrotated Pose Message Calls Frontal Tilts & Valid Side Photos Bad**:
   - [`HIGH_YAW_HEURISTIC`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py#L235-L240) says `"frontal pose recommended"` uniformly during multi-angle enrollment ([`FaceRegistrationPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/FaceRegistrationPage.jsx), [`RegisteredFacesPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/RegisteredFacesPage.jsx)), AND misclassifies rolled frontal faces (`yaw=0.605` at `45°` roll).
4. **`quality_json` & UI Omit Pose / Sharpness / Tier Metrics**:
   - [`serialize_person_embedding`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/person_service.py#L118-L136) returns `face_px` and raw `checks[]`/`warnings[]` strings, without structured `pose_category`, `yaw_ratio`, `blur_laplacian`, `brightness`, `quality_tier`, or `is_primary_reference`.
   - Frontend [`FaceRegistrationPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/FaceRegistrationPage.jsx#L414-L470) does not show structured summaries (`pose`, `quality category`, `primary vs supplementary eligibility`).
5. **Upgrading 112x112 Alignment vs Resolution Safety**:
   - `ArcFaceRecognizerWrapper.align_face` always outputs `112x112`. Downscaling a blurry `36 px` image up to `112x112` does not invent detail; keeping strict rejection `< 48–50 px` (or low Laplacian sharpness `< 45` for `< 80 px` faces) is mandatory to prevent low-res false matches.

---

## 4. Stage 2 Quality-Tier Policy Implemented & Verified

1. **Tiered Quality Rules ([`pipeline.py`](file:///c:/Users/mahal/Desktop/PubliVex/ai_engine/feature_extraction/pipeline.py), [`biometric.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/schemas/biometric.py))**:
   - **`HIGH QUALITY` (`>= 80 px`, `det_score >= 0.70`, near-frontal, sharp `>= 40` Laplacian)**: Eligible as primary reference.
   - **`MEDIUM QUALITY` (`52–79 px` sharp `>= 50.0`, OR sharp `>= 80 px` side/3/4 angle)**: Accepted as `provisional` (single-photo `52–79 px`) or `supplementary` reference with an explicit quality warning, never overwriting a higher-quality primary reference. Verified on the scaled real `person_a_side` reproducer (`55.3 px`, `det=0.8321`, `Left profile` -> `MEDIUM` / `can_enroll=True`).
   - **`LOW QUALITY` (`< 52 px` e.g. `50.0 px` / `41.7 px`, blurry, or `det < 0.70`)**: Rejected with clear code (`FACE_TOO_SMALL` / `LOW_SHARPNESS`) and diagnostic explanation.
2. **Primary Reference Preservation ([`person_service.py`](file:///c:/Users/mahal/Desktop/PubliVex/backend/app/services/person_service.py))**: `_embedding_priority_key` orders active embeddings by `(quality_tier == 'high', is_frontal, det_score * face_px, id)`, ensuring later side or lower-res photos enhance gallery recall without displacing the clearest frontal primary avatar.
3. **Structured Diagnostics UI ([`FaceRegistrationPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/FaceRegistrationPage.jsx), [`RegisteredFacesPage.jsx`](file:///c:/Users/mahal/Desktop/PubliVex/frontend/src/pages/RegisteredFacesPage.jsx))**: Displays Tier pill, recommended role, pose label & yaw ratio, pixel size, Laplacian sharpness, confidence score, non-frontal-biased pose message, optional multi-angle capture guidance, and per-photo `Primary` / tier / pose badges. Single-photo registration remains 100% mandatory and supported.
