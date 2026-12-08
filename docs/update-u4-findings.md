# Update Pass U4 — Empirical Findings & Optimization Summary

Sections 1–3 record pre-change reproduction findings against U3 (`0014_phase10u3_camera_delete_drop_floorplans`); Section 4 summarizes verified post-change outcomes on `0015_phase10u4_u4_updates` (`backend/publivex.db` untouched).

---

## 1. Part C Findings — Why Review Still Appears in Demo Mode

### 1.1 Why a Stored `optional` from Phase 10B Overrides U2's `off` Default
In `backend/app/services/analysis/settings_store.py` (`get_effective_review_policy`):
```python
def get_effective_review_policy(db: Session, settings: Settings) -> Literal["off", "required", "optional"]:
    """Return 'required' in operational mode; in demo mode return stored value or 'off'."""
    if settings.is_operational:
        return "required"
    stored = get_raw_stored_review_policy(db)
    return stored if stored is not None else "off"
```
When Update Pass U2 changed the fallback default from `'optional'` to `'off'`, it only changed the `stored is None` branch. Any database initialized or configured during Phase 10B (including carried-over local databases where Settings saved `review_policy = {"policy": "optional", "value": "optional"}` in `system_settings`) already has a non-null `'optional'` row in `system_settings`. As a result, `get_effective_review_policy()` reads `stored == 'optional'` and overrides the U2 default `'off'`, causing alerts, review prompts, `"Optional review"` badges, and review modals to remain active unless an admin manually toggles Settings or a one-time migration normalizes `'optional'` -> `'off'`.

### 1.2 Backend Grep & Leak Audit (`review_policy == 'off'`)
Even when `review_policy == 'off'` IS active in demo mode, backend responses and exports still leak review concepts:

| Location | Exposed Field / Behavior When `review_policy == 'off'` |
| --- | --- |
| `backend/app/services/detection_service.py` | `list_detections_sync`, `get_detection_detail_sync`, `get_review_stats_sync`, `review_detection_sync`: always serializes `review_status="pending"`; exposes `/api/detections/review-stats` with pending/verified/rejected buckets; `POST /api/detections/{id}/review` only blocks if explicitly gated or needs explicit `409 REVIEW_DISABLED`. |
| `backend/app/services/analytics_service.py` | `get_dashboard_summary_sync` returns `"pending_reviews"`, `"verified_total"`, `"rejected_total"`, `"verified_today"`, `"pending_today"`, `"rejected_today"`; `get_dashboard_series_sync` defaults `group="review_status"`; `get_person_report`, `get_camera_report`, `get_date_report`, `get_first_last_report` emit `review_policy_note = "Human review is optional..."`, `"last_confirmed_sighting"`, and `verified`/`pending`/`rejected` breakdowns. |
| `backend/app/services/timeline_service.py` | `list_timeline_persons_sync` & `get_person_timeline_sync`: emits `verified_count`, `pending_count`, `rejected_count`, `last_confirmed_sighting`, `is_last_confirmed_sighting`, `last_confirmed_caption = "Review is off in demo mode; records are machine matches only."`. |
| `backend/app/services/report_service.py` | CSV & PDF exporters emit `"last_confirmed_*"` / `"Last Confirmed"` headers, `Verified` / `Pending` / `Rejected` columns, `V: P: R:` summary lines, and `"No human-verified sighting (review is optional in demo mode)"`. |
| `backend/app/services/alert_service.py` | Serializes `detection_review_status` (`"pending"`), alert payload review fields. |
| `backend/app/services/audit_service.py` | Catalog strings for `detection_review` / `alert_review_overturned` (historical operational audit definitions; must remain gated in operational mode). |

### 1.3 Frontend Grep & Rendered-Page Check (`reviewPolicy === 'off'`)
Grep over `frontend/src/` (excluding `src/test/`) + rendering inspection shows review wording still leaks across pages even when `reviewPolicy === 'off'`:

| Component / Page | Leaked Review Text / Controls in `'off'` Mode |
| --- | --- |
| `MainLayout.jsx` (`75-77`) | Banner text `"Names shown are machine matches; human review is off."` |
| `PrototypeNotice.jsx` (`8-9`) | `"Every candidate needs human review."` |
| `FaceOverlay.jsx` / `LivePanel.jsx` (`1586`) | Footer line `"Names are machine matches from enrolled faces, not human-verified."` shown in demo mode instead of operational-only; LivePanel `Machine match • sim` badge vs clean Detected style. |
| `DashboardPage.jsx` (`447-577, 687`) | `"Stacked by Review Status"` selector option, `"Verified"`/`"Pending"`/`"Rejected"` Bar stacks; footer text `"Review is off in demo mode..."`. |
| `DetectionHistoryPage.jsx` (`318-432`) | `"Review Status"` column & filter (`Pending` / `Verified` / `Rejected` options, `"Needs review"` / `"Human-verified"` / `"Rejected by reviewer"`), footer text `"Review is off in demo mode..."`. |
| `DetectionDetailModal.jsx` (`246-586`) | `"Candidate - needs review"`, `"Machine match (review off in demo)"`, `"Review State:"`, `"Review History"`, `"Human Review Reason"`, `"Verify Candidate"`, `"Reject"`. |
| `TrackingPage.jsx` (`221-644`) & `Timeline.jsx` (`178-445`) | `"Review Policy Filter"` (`Confirmed + Pending`, `Confirmed Only (Verified)`, `All (incl. Rejected)`), `"Last Confirmed Sighting"`, `"Review Breakdown"`, `Verified`/`Pending`/`Rejected` badges, `"Inspect / Review"`, clock-overlap warning `"Verify camera clock calibration and review..."`, summary `"require human review verification"`. |
| `AlertsPage.jsx` (`226-490`) | `alerts-review-off-notice` (`"Review is turned off in demo mode..."`), `"(review off in demo)"`, `"Inspect & Review"`. |
| `ReportsPage.jsx` (`320-734`) | Policy select (`Confirmed + Pending`, `Confirmed Only (Verified)`, `Include Rejected`), `StatCard title="Verified"`/`"Pending"`/`"With Confirmed Sighting"`/`"Pending Events"`, table headers `Verified`/`Pending`/`Rejected`/`Last Confirmed Sighting`, `Bar` stacks `Verified`/`Pending`/`Rejected`, `"Review is off in demo mode..."`. |
| `SettingsPage.jsx` (`556-801`) | `review-stats-section` (`Pending`, `Verified`, `Rejected`) and `Review Policy` description (`"Off hides review queues..."`) remain visible in `'off'` mode. |
| `RegisteredFacesPage.jsx`, `FaceRegistrationPage.jsx`, `ProcessingPage.jsx`, `MobileCamera.jsx`, `VideoBatchSlotCard.jsx`, `DataStoragePanel.jsx` | Helper notices referencing `"require human review"`, `"review history"`, `"verified erasure request"`, `"Clock Verified"`, `"Verified/Rejected Crop (days)"`, `"pending"` status strings. |

---

## 2. Part D Findings — Face Delete Reproduction Table

Reproduced on isolated temporary SQLite databases (`CASE-REPRO-1` with **3 active reference photos**, detections across multiple sources (`CCTV LIVE`, `MOBILE LIVE`, `CCTV RECORDED`), `DetectionSample` rows, `Alert` rows, `Track`/`TrackEvent` rows, `DetectionReview` rows, and `ReportExport` rows) plus live `/ws/frames` WebSocket streaming and a 1,000-detection scale check:

| Delete Path & Actor | API Status & Response | DB Rows & Disk Files Left | Gallery / Running Session / UI State | Bug / Issue Found |
| --- | --- | --- | --- | --- |
| **Op without `enroll`**: Remove photo (`DELETE /embeddings/{id}`), Deactivate, Reactivate | `403 PERMISSION_DENIED` (`"Missing required permission 'enroll'."`) | Unchanged | **UI Bug**: `RegisteredFacesPage.jsx:624, 832` renders `Deactivate`/`Reactivate` button unconditionally without checking `canEnroll`, so operators without `enroll` click it and hit a server `403` error. | **UI shows unauthorized action** instead of hiding/disabling it cleanly. |
| **Op without `enroll`**: `GET /erase/preview`, `POST /erase` | `403 FORBIDDEN` (`"Administrator privileges are required..."`) | Unchanged | Button hidden (`isAdmin` guard). | Expected in operational mode. |
| **Op with `enroll` (Demo mode)**: Delete / Erase person (`GET /erase/preview`, `POST /erase`) | `403 FORBIDDEN` (`"Administrator privileges are required for this action."`) | Unchanged | **UX & Access Bug**: In demo mode, `RegisteredFacesPage.jsx:643, 846, 1487` hides delete completely (`isAdmin` only). Operators with `enroll` can create/edit/remove photos but **cannot delete a person profile** at all. | **Operators with `enroll` blocked from deleting faces in demo mode**; no demo delete flow exists. |
| **Admin (Demo mode)**: Erase person UI/API | `POST /erase` requires exact typed `confirm_case_ref`, `reason_category`, and `reason >= 10 chars` (`422 CONFIRMATION_MISMATCH` / `VALIDATION_ERROR` otherwise) | When valid: Person, 4 embeddings, detections, samples, alerts, tracks deleted; `ReportExport` preserved; `ErasureRecord` created (`69–87 ms` at 1k dets, `128 ms` with 5k audits). | **Missing Demo Option**: No `"Delete face"` dialog with default `"Delete this person and all their detections, snapshots and samples"` vs `"Remove from recognition only (keep history)"`. Typing exact `case_ref` + >=10-char reason required even for casual demo cleanup. | **Overly restrictive demo UX & missing remove-from-recognition option.** |
| **Admin / Op+enroll**: Remove 1 of 3 reference photos (`DELETE /persons/{id}/embeddings/{emb_id}`) | `200 OK`, `active_embs_left=2`, `enrollment_status="enrolled"` | Gallery shrinks cleanly (`matrix_rows: 3 -> 2`). **Storage Bug**: `files_before=6`, `files_after=6`, `ref_media_active=0`, `media_marked_pending_delete=0`. | `MediaObject` only gets `is_active=False`; `delete_state` stays `"active"`, so encrypted reference `.bin` files stay on disk indefinitely and retention never purges them. UI sends hardcoded `'Operator removed photo'` and updates only `RegisteredFacesPage`. | **Orphaned reference-image files left on disk (`delete_state` never set to `pending` / purged).** |
| **Admin / Op+enroll**: Remove last reference photo (down to 0) | `200 OK`, `enrollment_status="not_enrolled"` | `gallery_size=0`, **`files_left=6`**. | Person status stays `"active"` while `"not_enrolled"`, all 3 old reference files remain on disk unpurged. | **Encrypted reference photos remain on disk after removing all photos.** |
| **Admin**: Deactivate (`POST /deactivate`) then Reactivate (`POST /reactivate`) | `200 OK` | Gallery excludes person during inactive (`size=0`), restores (`size=1`). DB rows preserved. | Runs cleanly; UI needs explicit reason >= 3 chars. **Race risk**: running session `Tracker`/`AnalysisScheduler` track state relies on periodic reconcile (`30s`) only if cache invalidated; `Deactivate` missing `canEnroll` UI gate. | **Missing `canEnroll` guard in UI; no cross-page live refresh.** |
| **Admin**: Erase person **during active live session** (`WS /ws/frames`) | `200 OK` (`76 ms`), DB counts zeroed, `dets_before=4 -> dets_after=0` | DB clean (`db_verified_clean=true`, `raw_bytes_verified_clean=true`). **Memory Leak Bug**: `leaked_in_recorded_overlays=true` (`3` frames in `FramePreviewHub._recorded_overlays` and `GET /api/videos/{id}/overlay`). | `FramePreviewHub._recorded_overlays` keeps raw `_candidate_display_name` (`"Leaked Name Test"`) and `person_ref` (`"WS-CASE-1"`) in memory after erasure, exposing the erased name on replay! UI also does not refresh Dashboard feed, History, Tracking, or Alerts views when a person is deleted, and `ThumbnailCache` (planned in F3) must evict erased person's crops/refs. | **Erased person's name/ref leaks in `FramePreviewHub._recorded_overlays` on replay; open Dashboard/History/Tracking/Alerts UIs go stale; in-flight `EventWriter`/track state needs explicit person eviction.** |
| **Scale check**: Erase with `1,000` detections + `1,000` samples | `200 OK` in `86.89 ms` (temp DB) | With `5,000` `AuditLog` rows: `128.53 ms` (note `erasure_service.py:398` loads `select(AuditLog).all()` into Python memory — O(total audit logs), slows down on large audit logs!). | Should preserve `< 2s` for `1,000` detections even under larger audit logs and keep raw SQLite byte scan clean. | **O(N) full `AuditLog` scan in Python inside write TX; UI lacks `"Deleting..."` busy feedback for large deletions.** |

---

## 3. Part F1 Idle Baseline Summary (Before U4 Edits)

Captured on idle Windows 10 host (`Windows-10-10.0.26300-SP0`, `Intel64 Family 6 Model 186 Stepping 2`, `12` logical CPUs, `15.71 GB` RAM, `Python 3.11.9`, `onnxruntime 1.32.0`, `OpenCV 5.1.0`, CPU provider only):

- **Per-stage (`buffalo_l` CPU, `det_size=640`, `640x480` frames)**:
  - `decode`: p50 `0.34 ms` (mean `0.40 ms`)
  - `detect` (`det_10g`): p50 `194.47 ms` (mean `180.38 ms`, p95 `246.27 ms`)
  - `embed` (`w600k_r50`): p50 `224.89 ms` (mean `225.37 ms`, p95 `277.53 ms`)
  - `match` (500-person gallery): p50 `0.45 ms` (p95 `0.51 ms`)
  - `write` (JPEG + Fernet + SQLite): p50 `87.55 ms` (p95 `137.91 ms`)
- **End-to-end `"face appears -> box visible"` (`/ws/frames`)**:
  - 1 source: `[1504.72 ms, 1557.82 ms]`
  - 4 simultaneous sources: `[1716.91 ms, 1931.57 ms, 2284.09 ms, 2649.39 ms]`
- **API p50/p95 under 4 running sessions**: `5.61 - 15.11 ms` p50, `6.77 - 28.36 ms` p95 (with `GET /api/detections/{id}/evidence` peaking at `138.24 ms` due to synchronous decrypt on the event loop).
- **100k synthetic SQLite rows**:
  - `dashboard_summary_cold`: `629.24 ms` (warm cache `0.05 ms`), `dashboard_series`: `1.09 ms`
  - `list_detections`: p50 `265.50 ms`, p95 **`351.01 ms`** (**exceeds 200 ms target**; `SCAN detections USING INDEX ix_detections_event_time`)
  - `person_timeline`: p50 `27.80 ms`, p95 `43.00 ms`
  - `list_alerts`: p50 `6.49 ms`, p95 `7.76 ms` (`SCAN alerts` + `USE TEMP B-TREE FOR ORDER BY`)
- **Frontend bundle**: `dist/assets/index-C6b9mLRg.js` = **`1,297.76 kB`** (`348.08 kB` gzip), 1 chunk. Playwright SPA navigation: `32–75 ms`; hard loads: `579–927 ms`; initial `/login`: `200 ms`, post-login `/`: `1,794 ms`.

*(Full before/after comparison tables and inference/GPU benchmarks are recorded in [docs/performance.md](performance.md).)*

---

## 4. After U4 Verification Summary

- **Frontend Initial JS Entry**: Down from `1,297.76 kB` (`348.08 kB` gzip, 1 chunk) to **`210.25 kB` (`59.69 kB` gzip)** across `23` split route/vendor chunks.
- **100k SQLite Query Latency**: `list_detections_sync` dropped from `265.50 ms` p50 (`351.01 ms` p95) to **`11.61 ms` p50 (`23.74 ms` p95)** via two-slice indexed queries (`ix_detections_event_created_id`); `dashboard_summary_cold` dropped from `629.24 ms` to **`125.33 ms`**; `list_alerts_sync` eliminated `USE TEMP B-TREE` using `ix_alerts_created_id` (`2.92 ms` p50).
- **Dashboard Bootstrap & Thumbnail LRU**: `GET /api/dashboard/bootstrap` replaces 6 initial requests in `43.91 ms` p50 (with `ETag` `304`), and `ThumbCache` (`64 MB` LRU) + `?max_side=160` serves cached evidence at `10.48 ms` p50 (`9.69 ms` on `304`) with immediate eviction on delete/erasure/retention.
- **F2 Scheduler**: `FACE_WORKERS=2` + track-level Re-ID cache increased 4-cam active batch throughput by **2.25x** (`8 -> 18` engine calls, `1,411.45 ms -> 797.12 ms`) while bypassing Re-ID safely on track crossings.
