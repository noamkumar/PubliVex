# PubliVex Phase 9 — Floor Plans & Camera Placements

---

## 1. Architecture & Data Model (`backend/app/models/floor_plan.py`, `backend/app/services/floorplan_service.py`)

- **Floor Plans (`floor_plans`)**:
  - Belongs to a registered `Facility` (`facility_id`, `RESTRICT`) and `Location` (`location_id`, `RESTRICT`).
  - Partial unique index `uq_floor_plans_one_active_per_location` ensures at most **one** `is_active = 1` plan per `location_id`.
  - Uploaded PNG/JPEG schematics are validated in `backend/app/services/image_intake.py`:
    - Extension & PIL magic check (`JPEG` / `PNG` only; SVG and HTML rejected for security).
    - `FLOORPLAN_MAX_MB` (default `10` MiB), `FLOORPLAN_MAX_PIXELS` (`25_000_000` decompression-bomb guard -> HTTP `422`), and automatic proportional downscaling when either dimension exceeds `FLOORPLAN_MAX_SIDE` (`4096` px).
    - Stored atomically via `MediaStore` under kind `'floor_plan'` (`<STORAGE_ROOT>/floor_plans/<32hex>.jpg|png`). Floor-plan assets are site topology diagrams (unencrypted local files served exclusively through authenticated endpoint `GET /api/floor-plans/{id}/image`, with zero token-in-URL).

- **Camera Placements (`camera_placements`)**:
  - One placement row per `Camera` (`camera_id` unique, `ON DELETE CASCADE`), storing normalized coordinates `x_norm`, `y_norm` in `[0.0, 1.0]` checked by SQLite constraints, plus optional `note` (`<= 100` chars).
  - **Scope Validation**: Placing a camera (`PUT /api/cameras/{camera_id}/placement`) requires an `is_active = True` floor plan whose facility matches and whose `location_id` is an ancestor or exact match of the camera's assigned `location_id` (`is_location_same_or_descendant`).
  - **Stale & Inactive Evaluation**: If an admin later moves a camera's assigned `location_id` outside the floor plan's location subtree, `evaluate_placement_status` flags the placement as `"stale"` (`Needs re-placement` on `/cameras` and `/floor-plans`). If a floor plan is deactivated, linked placements evaluate as `"plan_inactive"`.

---

## 2. Admin Floor-Plan Editor (`FloorPlansPage.jsx` — `/floor-plans`)

- Admin-only route (`ProtectedRoute allowedRoles={['admin']}`).
- Upload new floor plans (`POST /api/floor-plans`, optional `replace_active`), edit name/sort order, toggle active/inactive, reorder `sort_order`, or replace the schematic image (`PUT /api/floor-plans/{id}/image`).
- **Placement Canvas**:
  - Aspect-ratio locked strictly to `width_px / height_px`.
  - Supports pointer click/drag placement AND keyboard accessibility (`Tab` onto canvas -> Arrow keys move by `0.02`, `Shift + Arrow` nudges by `0.002`, `Enter` saves).
  - Displays operational camera markers colored by real status (`online`, `connecting`, `offline`/`error`, `configured`/`disabled`), alongside `Unplaced Cameras` and `Stale Placements` panels.

---

## 3. Sighting Map on Tracking (`TrackingPage.jsx`, `GET /api/persons/{person_id}/timeline/map`)

- Replaces the Phase 7 placeholder cleanly without altering timeline truth rules.
- Markers on active plans render chronological visit order badges (`#1, #3`), highlight First Sighting and Last Confirmed Sighting, and open an interactive visit drawer with authorized `<EvidenceThumbnail />` + inline `<DetectionDetailModal />` human review.
- **No Route Drawing Policy**: Zero lines, polylines, SVG paths, arrows, heatmaps, or unobserved location interpolation. Every Sighting Map displays the verbatim legend:
  > `Numbers show the order of sightings, not a route. Gaps are unknown.`
- Unplaced cameras, stale placements, and time-unknown detections are displayed in separate explicit panels so unobserved cameras or missing clocks are never hidden.
