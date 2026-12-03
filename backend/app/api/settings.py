from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth.security import require_admin
from app.config import Settings, get_settings
from app.database.session import get_db
from app.models.user import User
from app.schemas.detection import (
    LiveOverlaySettingsOut,
    LiveOverlaySettingsUpdate,
    MatchingCalibrationOut,
    MatchingSettingsOut,
    MatchingSettingsResponse,
    MatchingSettingsUpdate,
    ReviewPolicyOut,
    ReviewPolicyUpdate,
)
from app.services.analysis.settings_store import (
    LiveOverlaySettingsManager,
    MatchingSettingsManager,
    get_effective_review_policy,
    set_review_policy,
)
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(tags=["settings"])


def _build_matching_response(
    db: Session, runtime: MobileRuntime, settings: Settings
) -> MatchingSettingsResponse:
    cfg = runtime.settings_manager.load_from_db(db)
    eff_policy = get_effective_review_policy(db, settings)
    cal_raw = MatchingSettingsManager.get_calibration(db)
    if cal_raw:
        cal_out = MatchingCalibrationOut(
            calibrated=True,
            recorded_at=cal_raw.get("recorded_at"),
            genuine_comparisons=int(cal_raw.get("genuine_comparisons") or len(cal_raw.get("genuine_scores") or [])),
            impostor_comparisons=int(cal_raw.get("impostor_comparisons") or len(cal_raw.get("impostor_scores") or [])),
            zero_fa_threshold=cal_raw.get("zero_fa_threshold"),
            eer_threshold=cal_raw.get("eer_threshold"),
            far_95_upper_bound=cal_raw.get("far_95_upper_bound"),
            note=str(
                cal_raw.get("note")
                or "PROVISIONAL small-sample calibration; scores are similarity values, not probabilities."
            ),
        )
    else:
        cal_out = MatchingCalibrationOut(calibrated=False)

    return MatchingSettingsResponse(
        settings=MatchingSettingsOut(
            match_threshold=cfg.match_threshold,
            ambiguity_margin=cfg.ambiguity_margin,
            uncertain_margin=cfg.uncertain_margin,
            probe_min_det_score=cfg.probe_min_det_score,
            probe_min_face_px=cfg.probe_min_face_px,
            dedup_window_seconds=cfg.dedup_window_seconds,
            review_policy=eff_policy,
            settings_version=cfg.version,
            updated_by=cfg.updated_by,
            updated_at=cfg.updated_at,
        ),
        calibration=cal_out,
    )


def _overlay_manager_for_runtime(runtime: MobileRuntime, settings: Settings) -> LiveOverlaySettingsManager:
    mgr = getattr(runtime, "overlay_settings_manager", None)
    if mgr is None:
        mgr = LiveOverlaySettingsManager(settings)
        runtime.overlay_settings_manager = mgr
    return mgr


@router.get("/api/settings/matching", response_model=MatchingSettingsResponse)
def get_matching_settings(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> MatchingSettingsResponse:
    return _build_matching_response(db, runtime, settings)


@router.patch("/api/settings/matching", response_model=MatchingSettingsResponse)
def patch_matching_settings(
    payload: MatchingSettingsUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> MatchingSettingsResponse:
    raw = payload.model_dump(exclude_unset=True)
    if "review_policy" in raw and raw["review_policy"] is not None:
        set_review_policy(db, policy=raw["review_policy"], actor=admin, settings=settings)

    threshold_updates = {
        k: v
        for k, v in raw.items()
        if k != "review_policy" and v is not None
    }
    if threshold_updates:
        runtime.settings_manager.update_from_db_values(db, updates=threshold_updates, actor=admin)
    return _build_matching_response(db, runtime, settings)


@router.get("/api/settings/review-policy", response_model=ReviewPolicyOut)
def get_review_policy(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ReviewPolicyOut:
    return ReviewPolicyOut(
        review_policy=get_effective_review_policy(db, settings),
        deployment_mode="operational" if settings.is_operational else "demo",
        locked=bool(settings.is_operational),
    )


@router.patch("/api/settings/review-policy", response_model=ReviewPolicyOut)
def patch_review_policy(
    payload: ReviewPolicyUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ReviewPolicyOut:
    updated = set_review_policy(db, policy=payload.review_policy, actor=admin, settings=settings)
    return ReviewPolicyOut(
        review_policy=updated,
        deployment_mode="operational" if settings.is_operational else "demo",
        locked=bool(settings.is_operational),
    )


@router.get("/api/settings/live-overlay", response_model=LiveOverlaySettingsOut)
def get_live_overlay_settings(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> LiveOverlaySettingsOut:
    mgr = _overlay_manager_for_runtime(runtime, settings)
    cfg = mgr.load_from_db(db)
    return LiveOverlaySettingsOut(
        **cfg.as_dict(),
        deployment_mode="operational" if settings.is_operational else "demo",
        updated_by=cfg.updated_by,
        updated_at=cfg.updated_at,
    )


@router.patch("/api/settings/live-overlay", response_model=LiveOverlaySettingsOut)
def patch_live_overlay_settings(
    payload: LiveOverlaySettingsUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> LiveOverlaySettingsOut:
    mgr = _overlay_manager_for_runtime(runtime, settings)
    updates = {k: v for k, v in payload.model_dump(exclude_unset=True).items() if v is not None}
    cfg = mgr.update_from_db_values(db, updates=updates, actor=admin)
    return LiveOverlaySettingsOut(
        **cfg.as_dict(),
        deployment_mode="operational" if settings.is_operational else "demo",
        updated_by=cfg.updated_by,
        updated_at=cfg.updated_at,
    )
