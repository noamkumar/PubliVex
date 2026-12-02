from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import threading
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.config import Settings
from app.database.base import to_utc_iso, utc_now
from app.models.detection import SystemSetting
from app.models.user import User
from app.services.audit_service import record_audit_log

MATCHING_SETTINGS_KEY = "matching"
MATCHING_CALIBRATION_KEY = "matching_calibration"


@dataclass(frozen=True, slots=True)
class RuntimeMatchingConfig:
    match_threshold: float
    ambiguity_margin: float
    uncertain_margin: float
    probe_min_det_score: float
    probe_min_face_px: int
    dedup_window_seconds: float
    version: int = 1
    updated_by: str | None = None
    updated_at: str | None = None


class MatchingSettingsManager:
    """Thread-safe matching threshold & calibration store backed by system_settings."""

    def __init__(self, base_settings: Settings) -> None:
        self._base = base_settings
        self._lock = threading.Lock()
        self._config = RuntimeMatchingConfig(
            match_threshold=float(base_settings.MATCH_THRESHOLD),
            ambiguity_margin=float(base_settings.AMBIGUITY_MARGIN),
            uncertain_margin=float(base_settings.UNCERTAIN_MARGIN),
            probe_min_det_score=float(base_settings.PROBE_MIN_DET_SCORE),
            probe_min_face_px=int(base_settings.PROBE_MIN_FACE_PX),
            dedup_window_seconds=float(base_settings.DEDUP_WINDOW_SECONDS),
            version=1,
            updated_by=None,
            updated_at=None,
        )
        self._loaded_from_db = False

    def current(self) -> RuntimeMatchingConfig:
        with self._lock:
            return self._config

    def load_from_db(self, db: Session) -> RuntimeMatchingConfig:
        row = db.scalar(
            select(SystemSetting)
            .options(joinedload(SystemSetting.updater))
            .where(SystemSetting.key == MATCHING_SETTINGS_KEY)
        )
        with self._lock:
            if row is not None and isinstance(row.value_json, dict):
                val = row.value_json
                self._config = RuntimeMatchingConfig(
                    match_threshold=float(val.get("match_threshold", self._base.MATCH_THRESHOLD)),
                    ambiguity_margin=float(val.get("ambiguity_margin", self._base.AMBIGUITY_MARGIN)),
                    uncertain_margin=float(val.get("uncertain_margin", self._base.UNCERTAIN_MARGIN)),
                    probe_min_det_score=float(val.get("probe_min_det_score", self._base.PROBE_MIN_DET_SCORE)),
                    probe_min_face_px=int(val.get("probe_min_face_px", self._base.PROBE_MIN_FACE_PX)),
                    dedup_window_seconds=float(val.get("dedup_window_seconds", self._base.DEDUP_WINDOW_SECONDS)),
                    version=int(val.get("settings_version", self._config.version)),
                    updated_by=row.updater.username if row.updater else None,
                    updated_at=to_utc_iso(row.updated_at),
                )
            self._loaded_from_db = True
            return self._config

    def ensure_loaded(self, session_factory: Any) -> RuntimeMatchingConfig:
        with self._lock:
            if self._loaded_from_db:
                return self._config
        with session_factory() as db:
            return self.load_from_db(db)

    def update_from_db_values(
        self,
        db: Session,
        *,
        updates: dict[str, Any],
        actor: User,
    ) -> RuntimeMatchingConfig:
        self.load_from_db(db)
        old_cfg = self.current()
        old_dict = {
            "match_threshold": old_cfg.match_threshold,
            "ambiguity_margin": old_cfg.ambiguity_margin,
            "uncertain_margin": old_cfg.uncertain_margin,
            "probe_min_det_score": old_cfg.probe_min_det_score,
            "probe_min_face_px": old_cfg.probe_min_face_px,
            "dedup_window_seconds": old_cfg.dedup_window_seconds,
        }
        merged = dict(old_dict)
        for k, v in updates.items():
            if v is not None and k in merged:
                merged[k] = int(v) if k == "probe_min_face_px" else float(v)

        next_version = old_cfg.version + 1
        now = utc_now()
        stored_payload = {
            **merged,
            "settings_version": next_version,
        }
        row = db.scalar(select(SystemSetting).where(SystemSetting.key == MATCHING_SETTINGS_KEY))
        if row is None:
            row = SystemSetting(
                key=MATCHING_SETTINGS_KEY,
                value_json=stored_payload,
                updated_by=actor.id,
                updated_at=now,
            )
            db.add(row)
        else:
            row.value_json = stored_payload
            row.updated_by = actor.id
            row.updated_at = now

        record_audit_log(
            db,
            user_id=actor.id,
            action="matching_settings_changed",
            entity_type="system_settings",
            entity_id=MATCHING_SETTINGS_KEY,
            details={
                "old": old_dict,
                "new": merged,
                "settings_version": next_version,
            },
        )
        db.commit()

        new_cfg = RuntimeMatchingConfig(
            match_threshold=float(merged["match_threshold"]),
            ambiguity_margin=float(merged["ambiguity_margin"]),
            uncertain_margin=float(merged["uncertain_margin"]),
            probe_min_det_score=float(merged["probe_min_det_score"]),
            probe_min_face_px=int(merged["probe_min_face_px"]),
            dedup_window_seconds=float(merged["dedup_window_seconds"]),
            version=next_version,
            updated_by=actor.username,
            updated_at=to_utc_iso(now),
        )
        with self._lock:
            self._config = new_cfg
            self._loaded_from_db = True
        return new_cfg

    @staticmethod
    def get_calibration(db: Session) -> dict[str, Any] | None:
        row = db.scalar(select(SystemSetting).where(SystemSetting.key == MATCHING_CALIBRATION_KEY))
        if row is None or not isinstance(row.value_json, dict):
            return None
        return dict(row.value_json)

    @staticmethod
    def save_calibration(
        db: Session,
        *,
        summary: dict[str, Any],
        genuine_scores: list[float],
        impostor_scores: list[float],
        actor_id: int | None = None,
    ) -> dict[str, Any]:
        # Hard cap at 2000 sorted scores rounded to 4 decimals (scores only, never images/vectors)
        clean_genuine = sorted(round(float(s), 4) for s in genuine_scores)[:2000]
        clean_impostor = sorted(round(float(s), 4) for s in impostor_scores)[:2000]
        now = utc_now()
        payload = {
            **summary,
            "recorded_at": to_utc_iso(now),
            "genuine_scores": clean_genuine,
            "impostor_scores": clean_impostor,
        }
        row = db.scalar(select(SystemSetting).where(SystemSetting.key == MATCHING_CALIBRATION_KEY))
        if row is None:
            row = SystemSetting(
                key=MATCHING_CALIBRATION_KEY,
                value_json=payload,
                updated_by=actor_id,
                updated_at=now,
            )
            db.add(row)
        else:
            row.value_json = payload
            row.updated_by = actor_id
            row.updated_at = now
        db.commit()
        return payload
