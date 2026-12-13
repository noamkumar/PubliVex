from __future__ import annotations

from dataclasses import dataclass
import logging
import threading
import time
from typing import Any, Callable

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, sessionmaker

from ai_engine.face_matching.similarity import (
    are_compatible,
    validate_normalized_vector,
)
from app.config import Settings
from app.database.backend import short_sqlite_busy_timeout
from app.models.biometric import FaceEmbedding, Person
from app.services.background_worker import WorkerStoppedError
from app.services.biometric_crypto import decrypt_embedding_vector

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class GallerySnapshot:
    version: int
    model_meta: dict[str, Any]
    dimension: int
    matrix: np.ndarray  # float32 shape (N, D)
    person_ids: tuple[int, ...]
    case_refs: tuple[str, ...]
    size: int  # unique enrolled active compatible persons count
    excluded_incompatible: int
    excluded_inactive: int
    fingerprint: tuple[tuple[int, str, str, int, str, str], ...]
    display_names: tuple[str, ...] = ()
    case_types: tuple[str, ...] = ()
    quality_tiers: tuple[str, ...] = ()
    pose_categories: tuple[str, ...] = ()
    names_digest: str = ""
    invalidation_seq: int = 0


class GalleryCache:
    """In-memory normalized gallery matrix synchronized cleanly with authorized reference templates."""

    def __init__(
        self,
        settings: Settings,
        *,
        reconcile_interval_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._reconcile_interval = float(reconcile_interval_seconds)
        self._clock = clock
        self._state_lock = threading.Lock()
        self._rebuild_lock = threading.Lock()
        self._version = 0
        self._invalidation_seq = 0
        self._loaded_invalidation = -1
        self._last_reconcile_mono = 0.0
        self._snapshot: GallerySnapshot | None = None

    def invalidate(self) -> int:
        with self._state_lock:
            self._invalidation_seq += 1
            return self._invalidation_seq

    def current_invalidation_seq(self) -> int:
        with self._state_lock:
            return int(self._invalidation_seq)

    def is_snapshot_current(self, snap: GallerySnapshot | None) -> bool:
        with self._state_lock:
            return snap is not None and self._snapshot is snap and self._loaded_invalidation == self._invalidation_seq

    def get_cached_if_fresh(self, engine_meta: dict[str, Any]) -> GallerySnapshot | None:
        """Non-blocking lock check returning valid in-memory GallerySnapshot without executor dispatch."""
        now = self._clock()
        with self._state_lock:
            snap = self._snapshot
            if (
                snap is not None
                and self._loaded_invalidation == self._invalidation_seq
                and self._meta_matches_engine(snap.model_meta, engine_meta)
                and (now - self._last_reconcile_mono) < self._reconcile_interval
            ):
                return snap
        return None

    def current_metrics(self) -> dict[str, Any]:
        with self._state_lock:
            snap = self._snapshot
            if snap is None:
                return {
                    "gallery_version": self._version,
                    "gallery_size": 0,
                    "gallery_excluded_incompatible": 0,
                    "gallery_excluded_inactive": 0,
                }
            return {
                "gallery_version": snap.version,
                "gallery_size": snap.size,
                "gallery_excluded_incompatible": snap.excluded_incompatible,
                "gallery_excluded_inactive": snap.excluded_inactive,
            }

    def get_snapshot(
        self,
        session_factory: sessionmaker[Session],
        *,
        engine_meta: dict[str, Any],
        force: bool = False,
        stop_event: threading.Event | None = None,
    ) -> GallerySnapshot:
        if stop_event is not None and stop_event.is_set():
            raise WorkerStoppedError("Gallery snapshot interrupted by shutdown.")
        now = self._clock()
        with self._state_lock:
            snap = self._snapshot
            inv_seq = self._invalidation_seq
            need_rebuild = (
                force
                or snap is None
                or self._loaded_invalidation != inv_seq
                or not self._meta_matches_engine(snap.model_meta, engine_meta)
                or (now - self._last_reconcile_mono) >= self._reconcile_interval
            )
            if not need_rebuild and snap is not None:
                return snap

        with self._rebuild_lock:
            if stop_event is not None and stop_event.is_set():
                raise WorkerStoppedError("Gallery rebuild interrupted by shutdown.")
            now = self._clock()
            with self._state_lock:
                snap = self._snapshot
                inv_seq = self._invalidation_seq
                still_needed = (
                    force
                    or snap is None
                    or self._loaded_invalidation != inv_seq
                    or not self._meta_matches_engine(snap.model_meta, engine_meta)
                    or (now - self._last_reconcile_mono) >= self._reconcile_interval
                )
                if not still_needed and snap is not None:
                    return snap

            built = self._rebuild_from_db(
                session_factory,
                engine_meta=engine_meta,
                current_snap=snap,
                invalidation_seq=inv_seq,
                stop_event=stop_event,
            )
            with self._state_lock:
                self._snapshot = built
                self._loaded_invalidation = inv_seq
                self._last_reconcile_mono = self._clock()
                return built

    @staticmethod
    def _meta_matches_engine(snap_meta: dict[str, Any], engine_meta: dict[str, Any]) -> bool:
        if not engine_meta.get("model_version"):
            return True
        return (
            snap_meta.get("model_name") == engine_meta.get("model_name")
            and snap_meta.get("model_version") == engine_meta.get("model_version")
            and snap_meta.get("dimension") == engine_meta.get("dimension")
        )

    def _rebuild_from_db(
        self,
        session_factory: sessionmaker[Session],
        *,
        engine_meta: dict[str, Any],
        current_snap: GallerySnapshot | None,
        invalidation_seq: int = 0,
        stop_event: threading.Event | None = None,
    ) -> GallerySnapshot:
        target_dim = int(engine_meta.get("dimension") or 512)
        target_meta = {
            "model_name": engine_meta.get("model_name") or self._settings.FACE_MODEL_NAME,
            "model_version": engine_meta.get("model_version") or "",
            "dimension": target_dim,
            "alignment_spec": engine_meta.get("alignment_spec") or "arcface_112_5pt_similarity",
            "embedding_normalization": engine_meta.get("embedding_normalization") or "l2",
        }

        with session_factory() as db:
            with short_sqlite_busy_timeout(db, 500):
                rows = list(
                    db.scalars(
                        select(FaceEmbedding)
                        .options(joinedload(FaceEmbedding.person))
                        .where(
                            FaceEmbedding.is_active.is_(True),
                            FaceEmbedding.authorization_confirmed.is_(True),
                        )
                        .order_by(FaceEmbedding.person_id.asc(), FaceEmbedding.id.asc())
                    ).all()
                )

        fingerprint_items: list[tuple[int, str, str, int, str, str]] = []
        vecs: list[np.ndarray] = []
        person_ids: list[int] = []
        case_refs: list[str] = []
        display_names: list[str] = []
        case_types: list[str] = []
        quality_tiers: list[str] = []
        pose_categories: list[str] = []
        name_hash_pairs: list[tuple[int, str]] = []
        included_persons: set[int] = set()
        excluded_incompatible = 0
        excluded_inactive = 0

        for emb in rows:
            if stop_event is not None and stop_event.is_set():
                raise WorkerStoppedError("Gallery decrypt loop interrupted by shutdown.")
            person: Person | None = emb.person
            if person is None or person.status != "active":
                excluded_inactive += 1
                if person is not None:
                    fingerprint_items.append(
                        (person.id, person.status, person.case_ref, emb.id, emb.model_version, "inactive")
                    )
                continue

            if target_meta["model_version"]:
                ok_compat, _ = are_compatible(emb, target_meta)
                if not ok_compat:
                    excluded_incompatible += 1
                    fingerprint_items.append(
                        (person.id, person.status, person.case_ref, emb.id, emb.model_version, "incompatible")
                    )
                    continue

            try:
                vec = decrypt_embedding_vector(emb.vector_data, emb.dimension, self._settings)
                clean_vec = validate_normalized_vector(vec, expected_dim=target_dim, name="gallery_embedding")
            except Exception as exc:
                logger.warning(
                    "Excluding incompatible/corrupted active embedding id=%s person_id=%s: %s",
                    emb.id,
                    person.id,
                    type(exc).__name__,
                )
                excluded_incompatible += 1
                fingerprint_items.append(
                    (person.id, person.status, person.case_ref, emb.id, emb.model_version, "invalid")
                )
                continue

            vecs.append(clean_vec.astype(np.float32, copy=False))
            person_ids.append(person.id)
            case_refs.append(person.case_ref)
            d_name = str(person.display_name or person.case_ref)
            display_names.append(d_name)
            c_type = str(getattr(person, "case_type", None) or "other")
            case_types.append(c_type)
            q_json = emb.quality_json if isinstance(emb.quality_json, dict) else {}
            quality_tiers.append(str(q_json.get("quality_tier") or "high"))
            pose_obj = q_json.get("pose") if isinstance(q_json.get("pose"), dict) else {}
            pose_categories.append(str(pose_obj.get("pose_category") or "frontal"))
            name_hash_pairs.append((person.id, d_name))
            included_persons.add(person.id)
            fingerprint_items.append(
                (person.id, person.status, person.case_ref, emb.id, emb.model_version, "active")
            )

        import hashlib

        digest_h = hashlib.sha256()
        for pid_n, nm in name_hash_pairs:
            digest_h.update(f"{pid_n}:{nm}|".encode("utf-8"))
        names_digest = digest_h.hexdigest()

        fp = tuple(fingerprint_items)
        if (
            current_snap is not None
            and current_snap.fingerprint == fp
            and current_snap.names_digest == names_digest
            and self._meta_matches_engine(current_snap.model_meta, target_meta)
        ):
            # Also reflect manual invalidation version bump if requested, or preserve version cleanly
            if self._loaded_invalidation != self._invalidation_seq:
                self._version += 1
            else:
                return GallerySnapshot(
                    version=current_snap.version,
                    model_meta=current_snap.model_meta,
                    dimension=current_snap.dimension,
                    matrix=current_snap.matrix,
                    person_ids=current_snap.person_ids,
                    case_refs=current_snap.case_refs,
                    size=current_snap.size,
                    excluded_incompatible=current_snap.excluded_incompatible,
                    excluded_inactive=current_snap.excluded_inactive,
                    fingerprint=current_snap.fingerprint,
                    display_names=current_snap.display_names,
                    case_types=current_snap.case_types,
                    quality_tiers=current_snap.quality_tiers,
                    pose_categories=current_snap.pose_categories,
                    names_digest=current_snap.names_digest,
                    invalidation_seq=invalidation_seq,
                )
        else:
            self._version += 1

        if vecs:
            matrix = np.ascontiguousarray(np.vstack(vecs), dtype=np.float32)
        else:
            matrix = np.zeros((0, target_dim), dtype=np.float32)

        return GallerySnapshot(
            version=self._version,
            model_meta=target_meta,
            dimension=target_dim,
            matrix=matrix,
            person_ids=tuple(person_ids),
            case_refs=tuple(case_refs),
            size=len(included_persons),
            excluded_incompatible=excluded_incompatible,
            excluded_inactive=excluded_inactive,
            fingerprint=fp,
            display_names=tuple(display_names),
            case_types=tuple(case_types),
            quality_tiers=tuple(quality_tiers),
            pose_categories=tuple(pose_categories),
            names_digest=names_digest,
            invalidation_seq=invalidation_seq,
        )
