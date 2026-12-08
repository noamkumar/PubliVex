# Phase 4 — Face Registration & CNN Feature Extraction

## Architecture & Pipeline

Phase 4 replaces the Phase 1 demo person registry with real person/case profile management and ArcFace-family CNN feature extraction running inside an isolated spawned inference worker process.

```
Upload Photo (JPG/PNG <= 5 MB)
  -> Streaming intake (byte cap without trusting Content-Length, pixel bomb & animation checks)
  -> Pillow EXIF auto-orient -> RGB normalization (alpha flattened onto white, CMYK/grayscale converted)
  -> Resize long side <= FACE_STORE_MAX_SIDE (2048 px) -> Strip EXIF/GPS -> JPEG quality 95
  -> Re-open stored JPEG bytes in memory (analyzed pixels match stored pixels 100%)
  -> Spawned Worker Process (multiprocessing "spawn" + Pipe, serialized queue, hard kill on timeout)
     -> RetinaFace / SCRFD detection (det_10g, 5 facial landmarks)
     -> Quality & anti-garbage checks (single face, min det_score, min_face_px, border, yaw, blur, brightness)
     -> 5-point similarity transform alignment -> 112x112 BGR crop
     -> ArcFace CNN (w600k_r50) -> float32 L2-normalized embedding (dimension read dynamically from model)
  -> Duplicate / high-similarity warning scan (other active profiles with compatible embeddings)
  -> Fernet encryption with BIOMETRIC_ENCRYPTION_KEY (separate from SECRETS_ENCRYPTION_KEY)
  -> Atomic write: .tmp -> DB transaction -> atomic rename & commit (clean rollback on any failure)
```

> **Note:** Phase 4 does **not** implement live CCTV video ingestion (Phase 5) or frame-by-profile face matching / alerts (Phase 6). Similarity scores are candidate signals only, never identity probabilities, and always require human review.

---

## Endpoints

- `POST /api/face-analysis` — Authenticated operator/admin stateless photo check: returns detected bounding box, 5 normalized landmarks, 112x112 aligned crop preview, dynamic quality check results, and whether an embedding was extracted (never returns embedding vector values).
- `POST /api/persons` — Create a profile without a photo yet (`enrollment_status = "not_enrolled"`).
- `POST /api/persons/register` — Atomic single-transaction person creation + photo intake + worker feature extraction + encrypted asset/embedding persistence. Requires `authorization_confirmed=true` and `acknowledge_warnings=true` when quality or duplicate-profile warnings are present.
- `POST /api/persons/{id}/enroll` — Initial enrollment for a `not_enrolled` profile or controlled re-enrollment (`replace=true` + `replace_reason` >= 5 chars, previous active embeddings marked inactive).
- `POST /api/persons/{id}/embeddings` & `GET /api/persons/{id}/embeddings` — Multi-photo enrollment and listing (Update Pass U2): adds up to `MAX_REFERENCE_PHOTOS = 5` active reference photos/angles/lighting conditions per person without overwriting existing photos (`409 REFERENCE_PHOTO_LIMIT` at cap; `409 SAME_IMAGE_AS_CURRENT` duplicate check against active reference media hashes; `person_photo_added` audit event).
- `DELETE /api/persons/{id}/embeddings/{embedding_id}?reason=...` — Removes an individual reference photo/embedding (`person_photo_removed` audit event) and queues the unreferenced encrypted `.bin` `MediaObject` (`delete_state = 'pending'`) for retention purge so files do not orphan on disk. Removing the last photo transitions the person cleanly to `enrollment_status = "not_enrolled"`.
- `DELETE /api/persons/{id}?mode=all|recognition_only` — **Demo-mode simplified Delete face** (available to `admin` and `enroll`-permitted operators): defaults to `mode=all` (removes the person, embeddings, detections, snapshots, samples, and alerts atomically with cache/WS eviction); `mode=recognition_only` strips biometric identity/embeddings and stops future recognition while keeping historical anonymized detection events. Operational mode keeps `DELETE /api/persons/{id}` blocked (`403`), requiring Admin typed `case_ref` + `>= 10`-char reason via `POST /api/persons/{id}/erase`.
- `POST /api/settings/reextract-embeddings` & CLI `python -m app.cli reextract-embeddings` — Atomically decrypts stored reference photos and re-extracts vectors using the active model pack (`buffalo_l` / `buffalo_m` / `antelopev2`), keeping the previous vector intact if any photo file fails and writing counts-only `models_reextracted` audits (`thumb_cache` and `gallery_cache` invalidated).
- `GET /api/persons` — Paginated listing (`q` with LIKE wildcard escaping, `status`, `enrollment_status`, `case_type`). Dynamically derives `needs_reenrollment` if stored model name/version/dimension differs from the active engine.
- `GET /api/persons/{id}` — Profile metadata, `active_photo_count` / `max_reference_photos`, and active `embeddings` metadata (never returns raw vector bytes or decrypted filesystem paths).
- `PATCH /api/persons/{id}` — Edit `display_name`, `case_type`, or `notes`; `case_ref` is immutable (`422 IMMUTABLE_CASE_REF` if changed).
- `POST /api/persons/{id}/deactivate` / `POST /api/persons/{id}/reactivate` — Soft deactivation (`reason` required >= 3 chars) hides profiles from future Phase 6 matching while retaining stored biometric assets until erasure/retention policy. Permanent removal uses Admin `POST /api/persons/{id}/erase`.
- `GET /api/persons/{id}/reference-image`, `GET /api/persons/{id}/thumbnail`, `GET /api/persons/{id}/embeddings/{embedding_id}/image`, & `GET /api/persons/{id}/embeddings/{embedding_id}/thumbnail` — Authenticated binary image endpoints (`Authorization: Bearer`, `biometric_view` RBAC, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`). Reference views are audit-logged (`reference_image_viewed`).
- `POST /api/face-engine/warmup` — Admin-only manual model warmup (`Load model now` in Settings).

---

## Encryption, Key Backup, What Is NOT Stored & Storage Layout

- **Encrypted on disk:** Normalized EXIF-stripped reference photos (JPEG quality 95, long side <= 2048 px) are Fernet-encrypted with `BIOMETRIC_ENCRYPTION_KEY` under `backend/storage/reference_faces/<uuid>.bin` (the `storage/` directory is never mounted or served statically).
- **Encrypted in DB:** `FaceEmbedding.vector_data` stores Fernet-encrypted little-endian float32 vector bytes (`dimension * 4` before encryption).
- **Key backup warning:** `BIOMETRIC_ENCRYPTION_KEY` must be kept separate from `SECRETS_ENCRYPTION_KEY` and backed up securely in your secrets manager. **Losing `BIOMETRIC_ENCRYPTION_KEY` makes all stored encrypted reference photos and embeddings unrecoverable.**
- **What is NOT stored or returned:** Raw client filenames (EXIF/GPS stripped, `original_filename` stored as `NULL`), unencrypted raw embeddings or plaintext JPEGs, human match decisions (Phase 4 performs enrollment/extraction only; human identity confirmation & matching belong to Phase 6). Audit rows, API JSON responses, and logs never record raw image bytes, embedding vectors, original uploaded filenames, display names, case notes, encryption keys, or filesystem paths.
- **No hard delete (until Phase 8):** Profile deactivation is soft-only (`status = "inactive"`); deactivating hides a profile from future matching without erasing stored encrypted photos or embeddings (retention & erasure policy arrives in Phase 8).
- **Controlled re-enrollment (`replace=true`) vs multi-photo gallery matching:** Multi-photo enrollment allows up to `MAX_REFERENCE_PHOTOS = 5` concurrent active embeddings per person (`GalleryCache` scores all active embeddings and aggregates `max_by_person` similarity + margin against distinct second-best person). Choosing `replace=true` (with explicit `replace_reason >= 5` chars) marks existing active embeddings inactive (`deactivated_reason = "replaced"`) for rollback auditability while keeping historical `.bin` files intact until person erasure/retention.

---

## Model Management & Offline Installation

By default PubliVex uses InsightFace `buffalo_l` (`det_10g` + `w600k_r50`) configured via `FACE_MODEL_NAME` and `FACE_MODEL_DIR` (`./models` under `backend/`).

1. Download or place `buffalo_l.zip` contents (`det_10g.onnx`, `w600k_r50.onnx`, etc.) under `backend/models/models/buffalo_l/`.
2. Verify installation offline via CLI:
   ```powershell
   cd backend
   .\.venv\Scripts\python.exe -m app.cli face-engine-check
   .\.venv\Scripts\python.exe -m app.cli check-biometric-storage
   ```
3. The backend never downloads weights inside FastAPI web workers; if the configured model directory is empty or corrupted, enrollment returns `503 ENGINE_UNAVAILABLE`.

---

## Model & Dimension Migration Behavior

Each stored `FaceEmbedding` records `model_name`, `model_version` (SHA-256 fingerprint of weights), `dimension`, `detector_name`, `detector_version`, `alignment_spec`, and `embedding_normalization`. Cosine similarity (`ai_engine/face_matching/similarity.py`) refuses incompatible vectors before dot product. Switching `FACE_MODEL_NAME` or upgrading model files causes affected active profiles to report `enrollment_status = "needs_reenrollment"` automatically until re-enrolled.
