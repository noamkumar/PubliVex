from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import threading
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.config import Settings
from app.database.backend import write_with_retry
from app.database.base import to_utc_iso, utc_now
from app.errors import AppError
from app.models.detection import SystemSetting
from app.models.user import User
from app.services.audit_service import record_audit_log

MATCHING_SETTINGS_KEY = "matching"
MATCHING_CALIBRATION_KEY = "matching_calibration"
REVIEW_POLICY_KEY = "review_policy"
LIVE_OVERLAY_KEY = "live_overlay"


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


def _extract_review_policy_value(raw: Any) -> Literal["required", "optional"] | None:
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in {"required", "optional"}:
            return val  # type: ignore[return-value]
        return None
    if isinstance(raw, dict):
        for k in ("policy", "value", "review_policy"):
            v = raw.get(k)
            if isinstance(v, str) and v.strip().lower() in {"required", "optional"}:
                return v.strip().lower()  # type: ignore[return-value]
    return None


def get_raw_stored_review_policy(db: Session) -> Literal["required", "optional"] | None:
    row = db.scalar(select(SystemSetting).where(SystemSetting.key == REVIEW_POLICY_KEY))
    if row is None:
        return None
    return _extract_review_policy_value(row.value_json)


def get_effective_review_policy(db: Session, settings: Settings) -> Literal["required", "optional"]:
    """Return 'required' in operational mode; in demo mode return stored value or 'optional'."""
    if settings.is_operational:
        return "required"
    stored = get_raw_stored_review_policy(db)
    return stored if stored is not None else "optional"


def set_review_policy(
    db: Session,
    *,
    policy: Literal["required", "optional"],
    actor: User,
    settings: Settings,
) -> Literal["required", "optional"]:
    if settings.is_operational:
        raise AppError(
            409,
            "REVIEW_POLICY_LOCKED",
            "Review policy cannot be changed in operational mode; review is always required.",
        )
    if policy not in {"required", "optional"}:
        raise AppError(422, "VALIDATION_ERROR", "review_policy must be 'required' or 'optional'.")

    actor_id = int(actor.id)
    now = utc_now()

    def _tx(session: Session) -> str:
        old_val = get_raw_stored_review_policy(session) or "optional"
        row = session.scalar(select(SystemSetting).where(SystemSetting.key == REVIEW_POLICY_KEY))
        payload = {"policy": policy, "value": policy}
        if row is None:
            row = SystemSetting(
                key=REVIEW_POLICY_KEY,
                value_json=payload,
                updated_by=actor_id,
                updated_at=now,
            )
            session.add(row)
        else:
            row.value_json = payload
            row.updated_by = actor_id
            row.updated_at = now

        record_audit_log(
            session,
            user_id=actor_id,
            action="review_policy_changed",
            entity_type="system_settings",
            entity_id=REVIEW_POLICY_KEY,
            details={"old": old_val, "new": policy},
        )
        return policy

    write_with_retry(db, _tx, immediate=True)
    from app.services import analytics_service

    analytics_service.invalidate_dashboard_cache()
    return policy


@dataclass(frozen=True, slots=True)
class LiveOverlayConfig:
    show_names: bool
    show_score: bool
    show_no_match_label: bool
    show_landmarks: bool
    updated_by: str | None = None
    updated_at: str | None = None

    def as_dict(self) -> dict[str, bool]:
        return {
            "show_names": bool(self.show_names),
            "show_score": bool(self.show_score),
            "show_no_match_label": bool(self.show_no_match_label),
            "show_landmarks": bool(self.show_landmarks),
        }


def default_live_overlay_for_settings(settings: Settings) -> LiveOverlayConfig:
    if settings.is_operational:
        return LiveOverlayConfig(
            show_names=False,
            show_score=True,
            show_no_match_label=False,
            show_landmarks=False,
        )
    return LiveOverlayConfig(
        show_names=True,
        show_score=True,
        show_no_match_label=True,
        show_landmarks=False,
    )


class LiveOverlaySettingsManager:
    """Thread-safe cache and DB persistence for live_overlay settings."""

    def __init__(self, base_settings: Settings) -> None:
        self._base = base_settings
        self._lock = threading.Lock()
        self._config = default_live_overlay_for_settings(base_settings)
        self._loaded_from_db = False

    def current(self) -> LiveOverlayConfig:
        with self._lock:
            return self._config

    def load_from_db(self, db: Session) -> LiveOverlayConfig:
        row = db.scalar(
            select(SystemSetting)
            .options(joinedload(SystemSetting.updater))
            .where(SystemSetting.key == LIVE_OVERLAY_KEY)
        )
        defaults = default_live_overlay_for_settings(self._base)
        with self._lock:
            if row is not None and isinstance(row.value_json, dict):
                val = row.value_json
                self._config = LiveOverlayConfig(
                    show_names=bool(val.get("show_names", defaults.show_names)),
                    show_score=bool(val.get("show_score", defaults.show_score)),
                    show_no_match_label=bool(val.get("show_no_match_label", defaults.show_no_match_label)),
                    show_landmarks=bool(val.get("show_landmarks", defaults.show_landmarks)),
                    updated_by=row.updater.username if row.updater else None,
                    updated_at=to_utc_iso(row.updated_at),
                )
            else:
                self._config = defaults
            self._loaded_from_db = True
            return self._config

    def ensure_loaded(self, session_factory: Any) -> LiveOverlayConfig:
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
    ) -> LiveOverlayConfig:
        self.load_from_db(db)
        old_cfg = self.current()
        old_dict = old_cfg.as_dict()
        merged = dict(old_dict)
        for k in ("show_names", "show_score", "show_no_match_label", "show_landmarks"):
            if k in updates and updates[k] is not None:
                merged[k] = bool(updates[k])

        actor_id = int(actor.id)
        actor_username = actor.username
        now = utc_now()

        def _tx(session: Session) -> None:
            row = session.scalar(select(SystemSetting).where(SystemSetting.key == LIVE_OVERLAY_KEY))
            if row is None:
                row = SystemSetting(
                    key=LIVE_OVERLAY_KEY,
                    value_json=merged,
                    updated_by=actor_id,
                    updated_at=now,
                )
                session.add(row)
            else:
                row.value_json = merged
                row.updated_by = actor_id
                row.updated_at = now

            record_audit_log(
                session,
                user_id=actor_id,
                action="live_overlay_settings_changed",
                entity_type="system_settings",
                entity_id=LIVE_OVERLAY_KEY,
                details={
                    "old": old_dict,
                    "new": merged,
                    "deployment_mode": self._base.deployment_mode_normalized,
                },
            )

        write_with_retry(db, _tx, immediate=True)

        new_cfg = LiveOverlayConfig(
            show_names=merged["show_names"],
            show_score=merged["show_score"],
            show_no_match_label=merged["show_no_match_label"],
            show_landmarks=merged["show_landmarks"],
            updated_by=actor_username,
            updated_at=to_utc_iso(now),
        )
        with self._lock:
            self._config = new_cfg
            self._loaded_from_db = True
        return new_cfg
