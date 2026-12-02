from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth.security import require_admin
from app.database.session import get_db
from app.models.user import User
from app.schemas.detection import (
    MatchingCalibrationOut,
    MatchingSettingsOut,
    MatchingSettingsResponse,
    MatchingSettingsUpdate,
)
from app.services.analysis.settings_store import MatchingSettingsManager
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(tags=["settings"])


def _build_matching_response(db: Session, runtime: MobileRuntime) -> MatchingSettingsResponse:
    cfg = runtime.settings_manager.load_from_db(db)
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
            settings_version=cfg.version,
            updated_by=cfg.updated_by,
            updated_at=cfg.updated_at,
        ),
        calibration=cal_out,
    )


@router.get("/api/settings/matching", response_model=MatchingSettingsResponse)
def get_matching_settings(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> MatchingSettingsResponse:
    return _build_matching_response(db, runtime)


@router.patch("/api/settings/matching", response_model=MatchingSettingsResponse)
def patch_matching_settings(
    payload: MatchingSettingsUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> MatchingSettingsResponse:
    updates = {
        k: v
        for k, v in payload.model_dump(exclude_unset=True).items()
        if v is not None
    }
    runtime.settings_manager.update_from_db_values(db, updates=updates, actor=admin)
    return _build_matching_response(db, runtime)
