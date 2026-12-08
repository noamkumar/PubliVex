from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import logging
from typing import Any, Sequence

import numpy as np
from scipy.optimize import linear_sum_assignment

logger = logging.getLogger(__name__)


def _extract_box_xyxy(raw_box: Any) -> np.ndarray | None:
    """Extract normalized [x1, y1, x2, y2] from a 4-item sequence or bbox dict."""
    if raw_box is None:
        return None
    if isinstance(raw_box, dict):
        if all(k in raw_box for k in ("x1", "y1", "x2", "y2")):
            vals = (raw_box["x1"], raw_box["y1"], raw_box["x2"], raw_box["y2"])
        elif all(k in raw_box for k in ("left", "top", "right", "bottom")):
            vals = (raw_box["left"], raw_box["top"], raw_box["right"], raw_box["bottom"])
        elif all(k in raw_box for k in ("x", "y", "w", "h")):
            x = float(raw_box["x"])
            y = float(raw_box["y"])
            vals = (x, y, x + float(raw_box["w"]), y + float(raw_box["h"]))
        elif all(k in raw_box for k in ("x", "y", "width", "height")):
            x = float(raw_box["x"])
            y = float(raw_box["y"])
            vals = (x, y, x + float(raw_box["width"]), y + float(raw_box["height"]))
        else:
            return None
        return _clamp_box_norm(vals)
    if isinstance(raw_box, (list, tuple, np.ndarray)) and len(raw_box) >= 4:
        return _clamp_box_norm(raw_box)
    return None


def _clamp_box_norm(box: Sequence[float]) -> np.ndarray:
    """Clamp [x1, y1, x2, y2] into valid normalized [0, 1] box with non-zero extent."""
    x1, y1, x2, y2 = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1
    x1 = max(0.0, min(1.0, x1))
    y1 = max(0.0, min(1.0, y1))
    x2 = max(x1 + 1e-4, min(1.0, x2))
    y2 = max(y1 + 1e-4, min(1.0, y2))
    return np.array([x1, y1, x2, y2], dtype=np.float64)


def _xyxy_to_z(xyxy: np.ndarray) -> np.ndarray:
    """Convert normalized [x1, y1, x2, y2] -> [cx, cy, aspect, h]."""
    w = max(1e-4, float(xyxy[2] - xyxy[0]))
    h = max(1e-4, float(xyxy[3] - xyxy[1]))
    cx = float(xyxy[0]) + 0.5 * w
    cy = float(xyxy[1]) + 0.5 * h
    return np.array([cx, cy, w / h, h], dtype=np.float64)


def _z_to_xyxy(z: Sequence[float] | np.ndarray) -> np.ndarray:
    """Convert [cx, cy, aspect, h] -> normalized [x1, y1, x2, y2]."""
    cx, cy, a, h = (float(z[0]), float(z[1]), max(1e-4, float(z[2])), max(1e-4, float(z[3])))
    w = a * h
    return np.array([cx - 0.5 * w, cy - 0.5 * h, cx + 0.5 * w, cy + 0.5 * h], dtype=np.float64)


def compute_iou_matrix(boxes_a: np.ndarray, boxes_b: np.ndarray) -> np.ndarray:
    """Compute pairwise IoU matrix of shape (len(boxes_a), len(boxes_b))."""
    n_a = int(boxes_a.shape[0])
    n_b = int(boxes_b.shape[0])
    if n_a == 0 or n_b == 0:
        return np.zeros((n_a, n_b), dtype=np.float64)

    ax1 = boxes_a[:, 0:1]
    ay1 = boxes_a[:, 1:2]
    ax2 = boxes_a[:, 2:3]
    ay2 = boxes_a[:, 3:4]

    bx1 = boxes_b[:, 0:1].T
    by1 = boxes_b[:, 1:2].T
    bx2 = boxes_b[:, 2:3].T
    by2 = boxes_b[:, 3:4].T

    ix1 = np.maximum(ax1, bx1)
    iy1 = np.maximum(ay1, by1)
    ix2 = np.minimum(ax2, bx2)
    iy2 = np.minimum(ay2, by2)

    iw = np.maximum(0.0, ix2 - ix1)
    ih = np.maximum(0.0, iy2 - iy1)
    inter = iw * ih

    area_a = np.maximum(1e-9, (ax2 - ax1) * (ay2 - ay1))
    area_b = np.maximum(1e-9, (bx2 - bx1) * (by2 - by1))
    union = np.maximum(1e-9, area_a + area_b - inter)
    return inter / union


@dataclass(frozen=True, slots=True)
class TrackerConfig:
    enabled: bool = True
    high_score: float = 0.60
    low_score: float = 0.10
    match_iou: float = 0.30
    lost_seconds: float = 3.0
    reset_gap_seconds: float = 10.0
    min_consecutive: int = 1
    max_active_per_camera: int = 64
    track_agg_max_frames: int = 8
    track_agg_min_consistency: float = 0.42


def _extract_unit_embedding(raw: Any) -> np.ndarray | None:
    """Decode raw float32 bytes into an L2-normalized unit vector when present."""
    if not raw or not isinstance(raw, (bytes, bytearray, memoryview)):
        return None
    vec = np.frombuffer(raw, dtype=np.float32)
    if vec.size == 0:
        return None
    norm = float(np.linalg.norm(vec))
    if not np.isfinite(norm) or norm <= 1e-12:
        return None
    return (vec / norm).astype(np.float32, copy=True)


@dataclass(frozen=True, slots=True)
class TrackAssignment:
    local_track_id: int | None
    track_started_at: datetime | None = None
    track_first_pts_ms: float | None = None
    track_frame_count: int = 0


class _KalmanBoxTrack:
    """Constant-velocity dt-aware 8-state Kalman box track for ByteTrack."""

    _H = np.hstack([np.eye(4, dtype=np.float64), np.zeros((4, 4), dtype=np.float64)])
    _STD_POS = 1.0 / 20.0
    _STD_VEL = 1.0 / 160.0

    def __init__(
        self,
        *,
        local_track_id: int,
        bbox_norm: np.ndarray,
        det_score: float,
        t_now_s: float,
        captured_at: datetime | None,
        pts_ms: float | None,
        min_consecutive: int,
        max_emb_frames: int = 8,
    ) -> None:
        self.local_track_id = local_track_id
        self.det_score = float(det_score)
        self.created_s = float(t_now_s)
        self.last_seen_s = float(t_now_s)
        self.started_at = captured_at
        self.last_seen_at = captured_at
        self.first_pts_ms = pts_ms
        self.last_pts_ms = pts_ms
        self.hits = 1
        self.frame_count = 1
        self.state: str = "tracked" if 1 >= min_consecutive else "tentative"
        self.embedding_samples: deque[tuple[float, np.ndarray]] = deque(maxlen=max(1, int(max_emb_frames)))
        self.cached_outcome: Any = None
        self.cached_at_s: float = -1.0
        self.cached_gallery_seq: int = -1
        self.cached_emb_bytes: bytes | None = None
        self.reid_hits: int = 0

        z = _xyxy_to_z(bbox_norm)
        h = max(1e-3, float(z[3]))
        self.x = np.zeros(8, dtype=np.float64)
        self.x[:4] = z

        pos_s = 2.0 * self._STD_POS * h
        vel_s = 10.0 * self._STD_VEL * h
        std = np.array([pos_s, pos_s, 1e-2, pos_s, vel_s, vel_s, 1e-3, vel_s], dtype=np.float64)
        self.P = np.diag(std * std)

    def mean_unit_embedding(self) -> np.ndarray | None:
        """Return weighted L2-normalized mean unit vector of track samples, or None if empty."""
        if not self.embedding_samples:
            return None
        dim = int(self.embedding_samples[0][1].shape[0])
        acc = np.zeros(dim, dtype=np.float64)
        for w, v in self.embedding_samples:
            if v.shape[0] == dim:
                acc += float(w) * v.astype(np.float64, copy=False)
        acc_norm = float(np.linalg.norm(acc))
        if not np.isfinite(acc_norm) or acc_norm <= 1e-12:
            return None
        return np.ascontiguousarray((acc / acc_norm).astype(np.float32))

    def current_xyxy(self) -> np.ndarray:
        return _z_to_xyxy(self.x[:4])

    def predict(self, dt: float) -> np.ndarray:
        eff_dt = max(1e-3, float(dt))
        # Damped linear extrapolation keeps multi-second gap predictions stable at 0.5-4 fps.
        prop_dt = min(eff_dt, 1.5)
        F = np.eye(8, dtype=np.float64)
        F[0, 4] = prop_dt
        F[1, 5] = prop_dt
        F[2, 6] = prop_dt
        F[3, 7] = prop_dt
        if eff_dt > 1.0:
            decay = max(0.35, 0.85 ** (eff_dt - 1.0))
            F[4, 4] = decay
            F[5, 5] = decay
            F[6, 6] = decay
            F[7, 7] = decay

        h = max(1e-3, float(self.x[3]))
        q_pos = self._STD_POS * h * max(0.5, min(eff_dt, 3.0))
        q_vel = self._STD_VEL * h * max(0.5, min(eff_dt, 3.0))
        q_std = np.array([q_pos, q_pos, 1e-2, q_pos, q_vel, q_vel, 1e-3, q_vel], dtype=np.float64)
        Q = np.diag(q_std * q_std)

        self.x = F @ self.x
        if self.x[2] <= 1e-4:
            self.x[2] = 1e-4
        if self.x[3] <= 1e-4:
            self.x[3] = 1e-4
        self.P = F @ self.P @ F.T + Q
        return self.current_xyxy()

    def update(
        self,
        *,
        bbox_norm: np.ndarray,
        det_score: float,
        t_now_s: float,
        captured_at: datetime | None,
        pts_ms: float | None,
        min_consecutive: int,
    ) -> None:
        z = _xyxy_to_z(bbox_norm)
        h = max(1e-3, float(self.x[3]))
        r_std = np.array([self._STD_POS * h, self._STD_POS * h, 1e-1, self._STD_POS * h], dtype=np.float64)
        R = np.diag(r_std * r_std)

        S = self._H @ self.P @ self._H.T + R
        K = self.P @ self._H.T @ np.linalg.inv(S)
        y = z - (self._H @ self.x)
        self.x = self.x + (K @ y)
        if self.x[2] <= 1e-4:
            self.x[2] = 1e-4
        if self.x[3] <= 1e-4:
            self.x[3] = 1e-4
        I_kh = np.eye(8, dtype=np.float64) - (K @ self._H)
        self.P = I_kh @ self.P

        self.det_score = float(det_score)
        self.last_seen_s = float(t_now_s)
        if captured_at is not None:
            if self.started_at is None:
                self.started_at = captured_at
            self.last_seen_at = captured_at
        if pts_ms is not None:
            if self.first_pts_ms is None:
                self.first_pts_ms = pts_ms
            self.last_pts_ms = pts_ms
        self.hits += 1
        self.frame_count += 1
        if self.hits >= min_consecutive:
            self.state = "tracked"


@dataclass(slots=True)
class _SessionTrackPool:
    camera_id: int
    session_id: str
    tracks: list[_KalmanBoxTrack] = field(default_factory=list)
    next_track_id: int = 1
    last_seq: int = 0
    last_t_s: float | None = None
    tracks_created: int = 0
    tracker_resets: int = 0
    out_of_order_frames: int = 0


def _hungarian_match(
    tracks: list[_KalmanBoxTrack],
    det_indices: list[int],
    det_boxes: list[np.ndarray],
    *,
    min_iou: float,
    det_embs: list[np.ndarray | None] | None = None,
    min_emb_cosine: float = 0.42,
) -> tuple[list[tuple[int, int]], list[int], list[int]]:
    """Return (matched (track_pos, det_idx), unmatched_track_positions, unmatched_det_indices)."""
    if not tracks or not det_indices:
        return [], list(range(len(tracks))), list(det_indices)

    tr_boxes = np.stack([t.current_xyxy() for t in tracks], axis=0)
    de_boxes = np.stack([det_boxes[i] for i in det_indices], axis=0)
    iou_mat = compute_iou_matrix(tr_boxes, de_boxes)
    cost_mat = 1.0 - iou_mat
    tr_means = [t.mean_unit_embedding() for t in tracks] if det_embs is not None else None
    blocked = np.zeros_like(iou_mat, dtype=bool)
    if tr_means is not None and det_embs is not None:
        for r, t_mean in enumerate(tr_means):
            if t_mean is None:
                continue
            for c, d_idx in enumerate(det_indices):
                d_emb = det_embs[d_idx]
                if d_emb is not None and d_emb.shape == t_mean.shape:
                    if float(np.dot(t_mean, d_emb)) < float(min_emb_cosine):
                        blocked[r, c] = True
                        cost_mat[r, c] = 10.0

    row_ind, col_ind = linear_sum_assignment(cost_mat)
    matched: list[tuple[int, int]] = []
    matched_rows: set[int] = set()
    matched_cols: set[int] = set()
    for r, c in zip(row_ind.tolist(), col_ind.tolist()):
        if not blocked[r, c] and iou_mat[r, c] >= min_iou:
            matched.append((r, det_indices[c]))
            matched_rows.add(r)
            matched_cols.add(c)

    unmatched_tracks = [i for i in range(len(tracks)) if i not in matched_rows]
    unmatched_dets = [det_indices[c] for c in range(len(det_indices)) if c not in matched_cols]
    return matched, unmatched_tracks, unmatched_dets


class WithinCameraTracker:
    """In-memory ByteTrack tracker strictly scoped per (camera_id, session_id).

    Track IDs exist solely for within-camera short-horizon continuity and are never treated as identity.
    """

    def __init__(self, config: TrackerConfig | None = None) -> None:
        self.config = config or TrackerConfig()
        self._pools: dict[str, _SessionTrackPool] = {}

    def configure(self, config: TrackerConfig) -> None:
        self.config = config

    def register_session(self, *, session_id: str, camera_id: int) -> None:
        self._pools[session_id] = _SessionTrackPool(camera_id=int(camera_id), session_id=str(session_id))

    def get_session_stats(self, session_id: str) -> dict[str, int]:
        pool = self._pools.get(session_id)
        if pool is None:
            return {"tracks_created": 0, "tracker_resets": 0, "out_of_order_frames": 0, "active_tracks": 0}
        return {
            "tracks_created": pool.tracks_created,
            "tracker_resets": pool.tracker_resets,
            "out_of_order_frames": pool.out_of_order_frames,
            "active_tracks": len(pool.tracks),
        }

    def close_session(self, session_id: str) -> dict[str, int]:
        stats = self.get_session_stats(session_id)
        pool = self._pools.pop(session_id, None)
        if pool is not None:
            for tr in pool.tracks:
                tr.embedding_samples.clear()
                tr.cached_outcome = None
                tr.cached_emb_bytes = None
            pool.tracks.clear()
        return stats

    def has_active_tracks(self, session_id: str) -> bool:
        pool = self._pools.get(session_id)
        if pool is None:
            return False
        return any(tr.state in {"tracked", "tentative"} for tr in pool.tracks)

    def collect_reid_skip_candidates(
        self,
        session_id: str,
        *,
        frame_time_s: float,
        gallery_seq: int,
        reid_interval_s: float,
    ) -> list[tuple[float, float, float, float]]:
        """Return well-separated predicted boxes for tracks whose identity cache is still fresh."""
        pool = self._pools.get(session_id)
        if pool is None or len(pool.tracks) == 0 or reid_interval_s <= 0.0:
            return []
        boxes_by_idx: list[tuple[int, np.ndarray, _KalmanBoxTrack]] = []
        for idx, tr in enumerate(pool.tracks):
            if tr.state != "tracked":
                continue
            boxes_by_idx.append((idx, tr.current_xyxy(), tr))
        if not boxes_by_idx:
            return []

        all_boxes = np.stack([item[1] for item in boxes_by_idx], axis=0)
        iou_mat = compute_iou_matrix(all_boxes, all_boxes) if len(boxes_by_idx) >= 2 else None
        out: list[tuple[float, float, float, float]] = []
        for pos, (_idx, box, tr) in enumerate(boxes_by_idx):
            oc = tr.cached_outcome
            if oc is None or tr.cached_gallery_seq != int(gallery_seq):
                continue
            age = float(frame_time_s) - float(tr.cached_at_s)
            if age < 0.0 or age >= float(reid_interval_s):
                continue
            if getattr(oc, "uncertain", False) or getattr(oc, "ambiguous", False):
                continue
            # Safety guard: if ANY other track in pool is close or overlapping, do NOT skip re-ID!
            crossing = False
            if len(boxes_by_idx) >= 2 and iou_mat is not None:
                cxi = (float(box[0]) + float(box[2])) * 0.5
                cyi = (float(box[1]) + float(box[3])) * 0.5
                for other_pos, (_oidx, obox, _otr) in enumerate(boxes_by_idx):
                    if other_pos == pos:
                        continue
                    cxj = (float(obox[0]) + float(obox[2])) * 0.5
                    cyj = (float(obox[1]) + float(obox[3])) * 0.5
                    dist = float(np.hypot(cxi - cxj, cyi - cyj))
                    if float(iou_mat[pos, other_pos]) > 0.10 or dist < 0.22:
                        crossing = True
                        break
            if not crossing:
                out.append((float(box[0]), float(box[1]), float(box[2]), float(box[3])))
        return out

    def get_cached_reid_outcome(
        self,
        session_id: str,
        local_track_id: int | None,
        *,
        gallery_seq: int,
        frame_time_s: float,
        reid_interval_s: float,
    ) -> tuple[Any, bytes | None] | None:
        if not self.config.enabled or local_track_id is None:
            return None
        pool = self._pools.get(session_id)
        if pool is None:
            return None
        tr = next((t for t in pool.tracks if t.local_track_id == int(local_track_id)), None)
        if tr is None or tr.cached_outcome is None or tr.cached_gallery_seq != int(gallery_seq):
            return None
        age = float(frame_time_s) - float(tr.cached_at_s)
        if age < 0.0 or age >= float(reid_interval_s):
            return None
        # Also re-check current track proximity to other tracks post-update
        if len(pool.tracks) >= 2:
            box = tr.current_xyxy()
            cxi = (float(box[0]) + float(box[2])) * 0.5
            cyi = (float(box[1]) + float(box[3])) * 0.5
            for otr in pool.tracks:
                if otr.local_track_id == tr.local_track_id:
                    continue
                obox = otr.current_xyxy()
                cxj = (float(obox[0]) + float(obox[2])) * 0.5
                cyj = (float(obox[1]) + float(obox[3])) * 0.5
                if float(np.hypot(cxi - cxj, cyi - cyj)) < 0.22:
                    return None
        tr.reid_hits += 1
        return tr.cached_outcome, tr.cached_emb_bytes

    def set_cached_reid_outcome(
        self,
        session_id: str,
        local_track_id: int | None,
        *,
        outcome: Any,
        emb_bytes: bytes | None,
        gallery_seq: int,
        frame_time_s: float,
    ) -> None:
        if not self.config.enabled or local_track_id is None:
            return
        pool = self._pools.get(session_id)
        if pool is None:
            return
        tr = next((t for t in pool.tracks if t.local_track_id == int(local_track_id)), None)
        if tr is None:
            return
        tr.cached_outcome = outcome
        tr.cached_emb_bytes = emb_bytes
        tr.cached_gallery_seq = int(gallery_seq)
        tr.cached_at_s = float(frame_time_s)

    def evict_person(self, person_id: int) -> int:
        """Clear any cached identity / embedding aggregation state tied to a person ID."""
        pid = int(person_id)
        cleared = 0
        for pool in self._pools.values():
            for tr in pool.tracks:
                oc = tr.cached_outcome
                if oc is not None and getattr(oc, "best_person_id", None) == pid:
                    tr.cached_outcome = None
                    tr.cached_emb_bytes = None
                    tr.cached_gallery_seq = -1
                    cleared += 1
        return cleared

    def record_track_embedding(
        self,
        session_id: str,
        local_track_id: int | None,
        *,
        emb_bytes: bytes,
        det_score: float,
        face_px: float,
    ) -> tuple[bytes | None, int]:
        """Append normalized embedding in memory for a track and return L2-mean vector once >=3 frames exist."""
        if not self.config.enabled or local_track_id is None:
            return None, 0
        pool = self._pools.get(session_id)
        if pool is None:
            return None, 0
        tr = next((t for t in pool.tracks if t.local_track_id == int(local_track_id)), None)
        if tr is None:
            return None, 0
        unit = _extract_unit_embedding(emb_bytes)
        if unit is None:
            return None, len(tr.embedding_samples)
        weight = max(1e-6, float(det_score) * max(1.0, float(face_px)))
        if tr.embedding_samples and tr.embedding_samples[0][1].shape != unit.shape:
            tr.embedding_samples.clear()
        elif tr.embedding_samples:
            prev_mean = tr.mean_unit_embedding()
            if prev_mean is not None and float(np.dot(prev_mean, unit)) < float(
                self.config.track_agg_min_consistency
            ):
                # Appearance discontinuity (ID switch across overlapping IoU): reset buffer cleanly.
                tr.embedding_samples.clear()
        tr.embedding_samples.append((weight, unit))
        count = len(tr.embedding_samples)
        if count < 3:
            return None, count
        agg = tr.mean_unit_embedding()
        if agg is None:
            return None, count
        return agg.tobytes(), count

    def _evict_oldest_if_capped(self, pool: _SessionTrackPool) -> None:
        cap = max(1, int(self.config.max_active_per_camera))
        while len(pool.tracks) >= cap:
            # Prefer evicting lost tracks first, then oldest last_seen_s
            victim_idx = min(
                range(len(pool.tracks)),
                key=lambda idx: (0 if pool.tracks[idx].state == "lost" else 1, pool.tracks[idx].last_seen_s),
            )
            pool.tracks.pop(victim_idx)

    def update_frame(
        self,
        *,
        session_id: str,
        camera_id: int,
        seq: int,
        frame_time_s: float,
        captured_at: datetime | None,
        pts_ms: float | None,
        faces: Sequence[dict[str, Any]],
    ) -> list[TrackAssignment]:
        """Associate faces on one frame to local track IDs per ByteTrack two-stage matching."""
        if not self.config.enabled:
            return [TrackAssignment(local_track_id=None) for _ in faces]

        pool = self._pools.get(session_id)
        if pool is None:
            pool = _SessionTrackPool(camera_id=int(camera_id), session_id=str(session_id))
            self._pools[session_id] = pool

        seq_i = int(seq)
        t_s = float(frame_time_s)
        if pool.last_seq > 0 and seq_i <= pool.last_seq:
            pool.out_of_order_frames += 1
            logger.warning(
                "Out-of-order frame skipped by tracker camera_id=%s session_id=%s seq=%s last_seq=%s",
                camera_id,
                session_id,
                seq_i,
                pool.last_seq,
            )
            return [TrackAssignment(local_track_id=None) for _ in faces]

        dt = 0.0
        if pool.last_t_s is not None:
            dt = t_s - pool.last_t_s
            if dt > float(self.config.reset_gap_seconds):
                if pool.tracks:
                    pool.tracks.clear()
                pool.tracker_resets += 1
                dt = 0.0
            elif dt < -0.05:
                pool.out_of_order_frames += 1
                pool.tracks.clear()
                pool.tracker_resets += 1
                dt = 0.0
            elif dt <= 0.0:
                dt = 1e-3

        pool.last_seq = seq_i
        pool.last_t_s = t_s

        if dt > 0.0:
            for tr in pool.tracks:
                tr.predict(dt)

        det_boxes: list[np.ndarray] = []
        det_embs: list[np.ndarray | None] = []
        high_indices: list[int] = []
        low_indices: list[int] = []
        for idx, face in enumerate(faces):
            extracted = _extract_box_xyxy(face.get("bbox_norm"))
            if extracted is None:
                det_boxes.append(np.array([0.0, 0.0, 1e-3, 1e-3], dtype=np.float64))
                det_embs.append(None)
                continue
            det_boxes.append(extracted)
            det_embs.append(_extract_unit_embedding(face.get("embedding_bytes")))
            score = float(face.get("det_score") or 0.0)
            if score >= float(self.config.high_score):
                high_indices.append(idx)
            elif score >= float(self.config.low_score):
                low_indices.append(idx)

        assignments: list[TrackAssignment] = [TrackAssignment(local_track_id=None) for _ in faces]

        # Stage 1: High-score detections vs active (tracked/tentative) + lost tracks
        stage1_pool = list(pool.tracks)
        matched1, unm_tracks1_pos, unm_high = _hungarian_match(
            stage1_pool,
            high_indices,
            det_boxes,
            min_iou=float(self.config.match_iou),
            det_embs=det_embs,
            min_emb_cosine=float(self.config.track_agg_min_consistency),
        )
        min_cons = int(self.config.min_consecutive)
        matched_track_ids: set[int] = set()
        for tr_pos, det_idx in matched1:
            tr = stage1_pool[tr_pos]
            tr.update(
                bbox_norm=det_boxes[det_idx],
                det_score=float(faces[det_idx].get("det_score") or 0.0),
                t_now_s=t_s,
                captured_at=captured_at,
                pts_ms=pts_ms,
                min_consecutive=min_cons,
            )
            matched_track_ids.add(tr.local_track_id)
            assignments[det_idx] = TrackAssignment(
                local_track_id=tr.local_track_id if tr.state == "tracked" else None,
                track_started_at=tr.started_at,
                track_first_pts_ms=tr.first_pts_ms,
                track_frame_count=tr.frame_count,
            )

        # Stage 2: Remaining unmatched ACTIVE 'tracked' tracks vs low-score detections
        active_rem = [stage1_pool[pos] for pos in unm_tracks1_pos if stage1_pool[pos].state == "tracked"]
        matched2, _unm_active, _unm_low = _hungarian_match(
            active_rem,
            low_indices,
            det_boxes,
            min_iou=float(self.config.match_iou),
            det_embs=det_embs,
            min_emb_cosine=float(self.config.track_agg_min_consistency),
        )
        for tr_pos, det_idx in matched2:
            tr = active_rem[tr_pos]
            tr.update(
                bbox_norm=det_boxes[det_idx],
                det_score=float(faces[det_idx].get("det_score") or 0.0),
                t_now_s=t_s,
                captured_at=captured_at,
                pts_ms=pts_ms,
                min_consecutive=min_cons,
            )
            matched_track_ids.add(tr.local_track_id)
            assignments[det_idx] = TrackAssignment(
                local_track_id=tr.local_track_id,
                track_started_at=tr.started_at,
                track_first_pts_ms=tr.first_pts_ms,
                track_frame_count=tr.frame_count,
            )

        # Mark remaining unmatched tracks as lost and prune > TRACK_LOST_SECONDS
        kept_tracks: list[_KalmanBoxTrack] = []
        lost_limit = float(self.config.lost_seconds)
        for tr in pool.tracks:
            if tr.local_track_id in matched_track_ids:
                kept_tracks.append(tr)
                continue
            tr.state = "lost"
            if (t_s - tr.last_seen_s) <= lost_limit:
                kept_tracks.append(tr)
        pool.tracks = kept_tracks

        # Initialize new tracks ONLY from unmatched high-score detections
        for det_idx in unm_high:
            self._evict_oldest_if_capped(pool)
            tid = pool.next_track_id
            pool.next_track_id += 1
            pool.tracks_created += 1
            new_tr = _KalmanBoxTrack(
                local_track_id=tid,
                bbox_norm=det_boxes[det_idx],
                det_score=float(faces[det_idx].get("det_score") or 0.0),
                t_now_s=t_s,
                captured_at=captured_at,
                pts_ms=pts_ms,
                min_consecutive=min_cons,
                max_emb_frames=int(self.config.track_agg_max_frames),
            )
            pool.tracks.append(new_tr)
            assignments[det_idx] = TrackAssignment(
                local_track_id=new_tr.local_track_id if new_tr.state == "tracked" else None,
                track_started_at=new_tr.started_at,
                track_first_pts_ms=new_tr.first_pts_ms,
                track_frame_count=new_tr.frame_count,
            )

        return assignments
