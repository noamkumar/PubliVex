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

MATCH_SETTINGS_KEY = "matching"
MATCHING_SETTINGS_KEY = "matching"
MATCHING_CALIBRATION_KEY = "matching_calibration"
REVIEW_POLICY_KEY = "review_policy"
LIVE_OVERLAY_KEY = "live_overlay"
MATCH_PROFILE_WARNING = "PROVISIONAL: presets adjust detector resolution, confidence, and face size while keeping identity match threshold at 0.55."
MATCH_PROFILE_ALIASES: dict[str, str] = {
    "strict": "strict",
    "clear_close_cctv": "strict",
    "balanced": "balanced",
    "normal_cctv": "balanced",
    "cctv_relaxed": "cctv_relaxed",
    "distant_low_quality_cctv": "cctv_relaxed",
}


@dataclass(frozen=True, slots=True)
class MatchProfileSpec:
    name: str
    match_threshold: float
    ambiguity_margin: float
    uncertain_margin: float
    probe_min_face_px: int
    probe_min_det_score: float
    det_size: int
    max_frame_side: int
    label: str = ""
    description: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label or self.name,
            "description": self.description,
            "match_threshold": self.match_threshold,
            "ambiguity_margin": self.ambiguity_margin,
            "uncertain_margin": self.uncertain_margin,
            "probe_min_face_px": self.probe_min_face_px,
            "probe_min_det_score": self.probe_min_det_score,
            "det_size": self.det_size,
            "max_frame_side": self.max_frame_side,
        }


MATCH_PROFILES: dict[str, MatchProfileSpec] = {
    "strict": MatchProfileSpec(
        name="strict",
        label="Clear and close CCTV",
        description="High-res close subjects (>=50 px, det>=0.60, det_size 640); lowest CPU cost, identity threshold 0.55.",
        match_threshold=0.55,
        ambiguity_margin=0.05,
        uncertain_margin=0.05,
        probe_min_face_px=50,
        probe_min_det_score=0.60,
        det_size=640,
        max_frame_side=1280,
    ),
    "balanced": MatchProfileSpec(
        name="balanced",
        label="Normal CCTV",
        description="Standard corridor/room CCTV (>=40 px, det>=0.50, det_size 800, 1280p frame); keeps identity threshold 0.55.",
        match_threshold=0.55,
        ambiguity_margin=0.05,
        uncertain_margin=0.05,
        probe_min_face_px=40,
        probe_min_det_score=0.50,
        det_size=800,
        max_frame_side=1280,
    ),
    "cctv_relaxed": MatchProfileSpec(
        name="cctv_relaxed",
        label="Distant and low-quality CCTV",
        description="Distant/off-angle capture (>=32 px, det>=0.40, det_size 960, 1080p frame); keeps identity threshold 0.55.",
        match_threshold=0.55,
        ambiguity_margin=0.06,
        uncertain_margin=0.06,
        probe_min_face_px=32,
        probe_min_det_score=0.40,
        det_size=960,
        max_frame_side=1920,
    ),
}


def default_match_profile_for_settings(settings: Settings) -> str:
    return "strict" if settings.is_operational else "balanced"


def resolve_match_profile_spec(profile_name: str | None, settings: Settings | None = None) -> MatchProfileSpec:
    clean = (profile_name or "").strip().lower()
    canonical = MATCH_PROFILE_ALIASES.get(clean)
    if canonical in MATCH_PROFILES:
        return MATCH_PROFILES[canonical]
    if settings is not None:
        return MATCH_PROFILES[default_match_profile_for_settings(settings)]
    return MATCH_PROFILES["strict"]


def _detect_profile_name(
    *,
    match_threshold: float,
    uncertain_margin: float,
    probe_min_face_px: int,
    probe_min_det_score: float,
    det_size: int,
    max_frame_side: int,
) -> str:
    for name, spec in MATCH_PROFILES.items():
        if (
            abs(float(match_threshold) - spec.match_threshold) < 1e-6
            and abs(float(uncertain_margin) - spec.uncertain_margin) < 1e-6
            and int(probe_min_face_px) == spec.probe_min_face_px
            and abs(float(probe_min_det_score) - spec.probe_min_det_score) < 1e-6
            and int(det_size) == spec.det_size
            and int(max_frame_side) == spec.max_frame_side
        ):
            return name
    return "custom"


@dataclass(frozen=True, slots=True)
class RuntimeMatchingConfig:
    match_threshold: float
    ambiguity_margin: float
    uncertain_margin: float
    probe_min_det_score: float
    probe_min_face_px: int
    dedup_window_seconds: float
    match_profile: str = "cctv_relaxed"
    det_size: int = 960
    max_frame_side: int = 1920
    version: int = 1
    updated_by: str | None = None
    updated_at: str | None = None


def _base_matching_config(base_settings: Settings) -> RuntimeMatchingConfig:
    prof_name = default_match_profile_for_settings(base_settings)
    prof = MATCH_PROFILES[prof_name]
    custom_override = (
        abs(float(base_settings.MATCH_THRESHOLD) - 0.55) > 1e-6
        or abs(float(base_settings.UNCERTAIN_MARGIN) - 0.05) > 1e-6
        or abs(float(base_settings.PROBE_MIN_DET_SCORE) - 0.60) > 1e-6
        or int(base_settings.PROBE_MIN_FACE_PX) != 50
        or int(base_settings.ANALYSIS_DET_SIZE) != 640
    )
    if custom_override:
        m_thr = float(base_settings.MATCH_THRESHOLD)
        a_mar = float(base_settings.AMBIGUITY_MARGIN)
        u_mar = float(base_settings.UNCERTAIN_MARGIN)
        p_det = float(base_settings.PROBE_MIN_DET_SCORE)
        p_px = int(base_settings.PROBE_MIN_FACE_PX)
        d_sz = int(base_settings.ANALYSIS_DET_SIZE)
        m_side = int(base_settings.MAX_FRAME_SIDE)
        detected = _detect_profile_name(
            match_threshold=m_thr,
            uncertain_margin=u_mar,
            probe_min_face_px=p_px,
            probe_min_det_score=p_det,
            det_size=d_sz,
            max_frame_side=m_side,
        )
    else:
        m_thr = prof.match_threshold
        a_mar = prof.ambiguity_margin
        u_mar = prof.uncertain_margin
        p_det = prof.probe_min_det_score
        p_px = prof.probe_min_face_px
        d_sz = prof.det_size
        m_side = prof.max_frame_side
        detected = prof_name
    return RuntimeMatchingConfig(
        match_threshold=m_thr,
        ambiguity_margin=a_mar,
        uncertain_margin=u_mar,
        probe_min_det_score=p_det,
        probe_min_face_px=p_px,
        dedup_window_seconds=float(base_settings.DEDUP_WINDOW_SECONDS),
        match_profile=detected,
        det_size=d_sz,
        max_frame_side=m_side,
        version=1,
        updated_by=None,
        updated_at=None,
    )


class MatchingSettingsManager:
    """Thread-safe matching threshold, sensitivity profile & calibration store backed by system_settings."""

    def __init__(self, base_settings: Settings) -> None:
        self._base = base_settings
        self._lock = threading.Lock()
        self._config = _base_matching_config(base_settings)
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
        base_cfg = _base_matching_config(self._base)
        with self._lock:
            if row is not None and isinstance(row.value_json, dict):
                val = row.value_json
                m_thr = float(val.get("match_threshold", base_cfg.match_threshold))
                a_mar = float(val.get("ambiguity_margin", base_cfg.ambiguity_margin))
                u_mar = float(val.get("uncertain_margin", base_cfg.uncertain_margin))
                p_det = float(val.get("probe_min_det_score", base_cfg.probe_min_det_score))
                p_px = int(val.get("probe_min_face_px", base_cfg.probe_min_face_px))
                d_win = float(val.get("dedup_window_seconds", base_cfg.dedup_window_seconds))
                d_sz = int(val.get("det_size", base_cfg.det_size))
                m_side = int(val.get("max_frame_side", base_cfg.max_frame_side))
                raw_prof = val.get("match_profile")
                eff_prof = (
                    str(raw_prof).strip().lower()
                    if isinstance(raw_prof, str) and str(raw_prof).strip().lower() in MATCH_PROFILES
                    else _detect_profile_name(
                        match_threshold=m_thr,
                        uncertain_margin=u_mar,
                        probe_min_face_px=p_px,
                        probe_min_det_score=p_det,
                        det_size=d_sz,
                        max_frame_side=m_side,
                    )
                )
                self._config = RuntimeMatchingConfig(
                    match_threshold=m_thr,
                    ambiguity_margin=a_mar,
                    uncertain_margin=u_mar,
                    probe_min_det_score=p_det,
                    probe_min_face_px=p_px,
                    dedup_window_seconds=d_win,
                    match_profile=eff_prof,
                    det_size=d_sz,
                    max_frame_side=m_side,
                    version=int(val.get("settings_version", self._config.version)),
                    updated_by=row.updater.username if row.updater else None,
                    updated_at=to_utc_iso(row.updated_at),
                )
            else:
                self._config = base_cfg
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
            "match_profile": old_cfg.match_profile,
            "match_threshold": old_cfg.match_threshold,
            "ambiguity_margin": old_cfg.ambiguity_margin,
            "uncertain_margin": old_cfg.uncertain_margin,
            "probe_min_det_score": old_cfg.probe_min_det_score,
            "probe_min_face_px": old_cfg.probe_min_face_px,
            "det_size": old_cfg.det_size,
            "max_frame_side": old_cfg.max_frame_side,
            "dedup_window_seconds": old_cfg.dedup_window_seconds,
        }
        merged = dict(old_dict)
        req_profile = updates.get("match_profile")
        if isinstance(req_profile, str) and req_profile.strip():
            prof_raw = req_profile.strip().lower()
            prof_key = MATCH_PROFILE_ALIASES.get(prof_raw)
            if not prof_key or prof_key not in MATCH_PROFILES:
                raise AppError(
                    422,
                    "VALIDATION_ERROR",
                    "match_profile must be strict, balanced, or cctv_relaxed.",
                    {"match_profile": "Must be strict, balanced, or cctv_relaxed."},
                )
            prof_spec = MATCH_PROFILES[prof_key]
            merged["match_profile"] = prof_spec.name
            if "match_threshold" not in updates:
                merged["match_threshold"] = max(
                    float(merged.get("match_threshold", prof_spec.match_threshold)),
                    float(prof_spec.match_threshold),
                )
            merged["ambiguity_margin"] = prof_spec.ambiguity_margin
            merged["uncertain_margin"] = prof_spec.uncertain_margin
            merged["probe_min_face_px"] = prof_spec.probe_min_face_px
            merged["probe_min_det_score"] = prof_spec.probe_min_det_score
            merged["det_size"] = prof_spec.det_size
            merged["max_frame_side"] = prof_spec.max_frame_side

        for k, v in updates.items():
            if v is not None and k in merged and k != "match_profile":
                merged[k] = int(v) if k in {"probe_min_face_px", "det_size", "max_frame_side"} else float(v)

        merged["match_profile"] = _detect_profile_name(
            match_threshold=float(merged["match_threshold"]),
            uncertain_margin=float(merged["uncertain_margin"]),
            probe_min_face_px=int(merged["probe_min_face_px"]),
            probe_min_det_score=float(merged["probe_min_det_score"]),
            det_size=int(merged["det_size"]),
            max_frame_side=int(merged["max_frame_side"]),
        )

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
            match_profile=str(merged["match_profile"]),
            det_size=int(merged["det_size"]),
            max_frame_side=int(merged["max_frame_side"]),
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


def _extract_review_policy_value(raw: Any) -> Literal["off", "required", "optional", "uncertain_only"] | None:
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in {"off", "required", "optional", "uncertain_only"}:
            return val  # type: ignore[return-value]
        return None
    if isinstance(raw, dict):
        for k in ("policy", "value", "review_policy"):
            v = raw.get(k)
            if isinstance(v, str) and v.strip().lower() in {"off", "required", "optional", "uncertain_only"}:
                return v.strip().lower()  # type: ignore[return-value]
    return None


def get_raw_stored_review_policy(db: Session) -> Literal["off", "required", "optional", "uncertain_only"] | None:
    row = db.scalar(select(SystemSetting).where(SystemSetting.key == REVIEW_POLICY_KEY))
    if row is None:
        return None
    return _extract_review_policy_value(row.value_json)


def get_effective_review_policy(db: Session, settings: Settings) -> Literal["off", "required", "optional", "uncertain_only"]:
    """Return 'required' in operational mode; in demo mode return stored value or 'off'."""
    if settings.is_operational:
        return "required"
    stored = get_raw_stored_review_policy(db)
    return stored if stored is not None else "off"


def set_review_policy(
    db: Session,
    *,
    policy: Literal["off", "required", "optional", "uncertain_only"],
    actor: User,
    settings: Settings,
) -> Literal["off", "required", "optional", "uncertain_only"]:
    if settings.is_operational:
        raise AppError(
            409,
            "REVIEW_POLICY_LOCKED",
            "Review policy cannot be changed in operational mode; review is always required.",
        )
    if policy not in {"off", "required", "optional", "uncertain_only"}:
        raise AppError(422, "VALIDATION_ERROR", "review_policy must be 'off', 'uncertain_only', 'required', or 'optional'.")

    actor_id = int(actor.id)
    now = utc_now()

    def _tx(session: Session) -> str:
        old_val = get_raw_stored_review_policy(session) or "off"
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


VALID_OVERLAY_STYLES = ("reference", "green")
VALID_NAME_BAR_SIZES = ("compact", "standard", "large")


@dataclass(frozen=True, slots=True)
class LiveOverlayConfig:
    show_names: bool
    uncertain_shows_name: bool
    show_score: bool
    show_no_match_label: bool
    show_landmarks: bool
    overlay_style: str = "reference"
    name_bar_size: str = "standard"
    show_unregistered_boxes: bool = False
    show_case_type_tag: bool = False
    snapshot_draw_box: bool = False
    updated_by: str | None = None
    updated_at: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "show_names": bool(self.show_names),
            "uncertain_shows_name": bool(self.uncertain_shows_name),
            "show_score": bool(self.show_score),
            "show_no_match_label": bool(self.show_no_match_label),
            "show_landmarks": bool(self.show_landmarks),
            "overlay_style": self.overlay_style if self.overlay_style in VALID_OVERLAY_STYLES else "reference",
            "name_bar_size": self.name_bar_size if self.name_bar_size in VALID_NAME_BAR_SIZES else "standard",
            "show_unregistered_boxes": bool(self.show_unregistered_boxes),
            "show_case_type_tag": bool(self.show_case_type_tag),
            "snapshot_draw_box": bool(self.snapshot_draw_box),
        }


def default_live_overlay_for_settings(settings: Settings) -> LiveOverlayConfig:
    snap_box = bool(getattr(settings, "SNAPSHOT_DRAW_BOX", False))
    if settings.is_operational:
        return LiveOverlayConfig(
            show_names=False,
            uncertain_shows_name=False,
            show_score=False,
            show_no_match_label=False,
            show_landmarks=False,
            overlay_style="reference",
            name_bar_size="standard",
            show_unregistered_boxes=False,
            show_case_type_tag=False,
            snapshot_draw_box=snap_box,
        )
    return LiveOverlayConfig(
        show_names=True,
        uncertain_shows_name=True,
        show_score=False,
        show_no_match_label=False,
        show_landmarks=False,
        overlay_style="reference",
        name_bar_size="standard",
        show_unregistered_boxes=False,
        show_case_type_tag=False,
        snapshot_draw_box=snap_box,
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
                unc_name = (
                    False
                    if self._base.is_operational
                    else bool(val.get("uncertain_shows_name", defaults.uncertain_shows_name))
                )
                raw_style = str(val.get("overlay_style") or defaults.overlay_style).strip().lower()
                raw_bar = str(val.get("name_bar_size") or defaults.name_bar_size).strip().lower()
                self._config = LiveOverlayConfig(
                    show_names=bool(val.get("show_names", defaults.show_names)),
                    uncertain_shows_name=unc_name,
                    show_score=bool(val.get("show_score", defaults.show_score)),
                    show_no_match_label=bool(val.get("show_no_match_label", defaults.show_no_match_label)),
                    show_landmarks=bool(val.get("show_landmarks", defaults.show_landmarks)),
                    overlay_style=raw_style if raw_style in VALID_OVERLAY_STYLES else defaults.overlay_style,
                    name_bar_size=raw_bar if raw_bar in VALID_NAME_BAR_SIZES else defaults.name_bar_size,
                    show_unregistered_boxes=bool(
                        val.get("show_unregistered_boxes", defaults.show_unregistered_boxes)
                    ),
                    show_case_type_tag=bool(val.get("show_case_type_tag", defaults.show_case_type_tag)),
                    snapshot_draw_box=bool(val.get("snapshot_draw_box", defaults.snapshot_draw_box)),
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
        for k in (
            "show_names",
            "uncertain_shows_name",
            "show_score",
            "show_no_match_label",
            "show_landmarks",
            "show_unregistered_boxes",
            "show_case_type_tag",
            "snapshot_draw_box",
        ):
            if k in updates and updates[k] is not None:
                merged[k] = bool(updates[k])
        if updates.get("overlay_style") is not None:
            cand_style = str(updates["overlay_style"]).strip().lower()
            if cand_style not in VALID_OVERLAY_STYLES:
                raise ValueError(f"Unsupported overlay_style: {cand_style}")
            merged["overlay_style"] = cand_style
        if updates.get("name_bar_size") is not None:
            cand_bar = str(updates["name_bar_size"]).strip().lower()
            if cand_bar not in VALID_NAME_BAR_SIZES:
                raise ValueError(f"Unsupported name_bar_size: {cand_bar}")
            merged["name_bar_size"] = cand_bar
        if self._base.is_operational:
            merged["uncertain_shows_name"] = False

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
            uncertain_shows_name=merged["uncertain_shows_name"],
            show_score=merged["show_score"],
            show_no_match_label=merged["show_no_match_label"],
            show_landmarks=merged["show_landmarks"],
            overlay_style=merged["overlay_style"],
            name_bar_size=merged["name_bar_size"],
            show_unregistered_boxes=merged["show_unregistered_boxes"],
            show_case_type_tag=merged["show_case_type_tag"],
            snapshot_draw_box=merged["snapshot_draw_box"],
            updated_by=actor_username,
            updated_at=to_utc_iso(now),
        )
        with self._lock:
            self._config = new_cfg
            self._loaded_from_db = True
        return new_cfg
