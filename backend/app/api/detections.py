from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.auth.security import get_current_user
from app.config import Settings, get_settings
from app.database.session import get_db
from app.models.user import User
from app.schemas.detection import (
    DetectionDetailOut,
    DetectionListResponse,
    DetectionReviewRequest,
    ReviewStatsResponse,
)
from app.services import detection_service
from app.services.runtime import MobileRuntime, get_mobile_runtime

router = APIRouter(tags=["detections"])


@router.get("/api/detections", response_model=DetectionListResponse)
def list_detections(
    q: str | None = Query(default=None, max_length=120),
    person: str | None = Query(default=None, max_length=100),
    camera_id: int | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    min_score: float | None = Query(default=None, ge=-1.0, le=1.0),
    max_score: float | None = Query(default=None, ge=-1.0, le=1.0),
    review_status: str | None = Query(default=None),
    session_id: str | None = Query(default=None, max_length=64),
    ambiguous: bool | None = Query(default=None),
    uncertain: bool | None = Query(default=None),
    sort: str = Query(default="newest", pattern="^(newest|score_desc|uncertain_first)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
    _current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DetectionListResponse:
    return detection_service.list_detections_sync(
        db,
        q=q,
        person=person,
        camera_id=camera_id,
        date_from=date_from,
        date_to=date_to,
        min_score=min_score,
        max_score=max_score,
        review_status=review_status,
        session_id=session_id,
        ambiguous=ambiguous,
        uncertain=uncertain,
        sort=sort,
        page=page,
        page_size=page_size,
    )


@router.get("/api/detections/review-stats", response_model=ReviewStatsResponse)
def get_review_stats(
    since: str | None = Query(default=None),
    _current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReviewStatsResponse:
    return detection_service.get_review_stats_sync(db, since=since)


@router.get("/api/detections/summary")
def get_detections_dashboard_summary(
    _current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    return detection_service.get_dashboard_detection_counts_sync(db)


@router.get("/api/detections/{detection_id}", response_model=DetectionDetailOut)
def get_detection_detail(
    detection_id: int,
    _current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DetectionDetailOut:
    return detection_service.get_detection_detail_sync(
        db, detection_id, storage_backend=settings.STORAGE_BACKEND
    )


@router.get("/api/detections/{detection_id}/evidence")
async def get_detection_evidence(
    detection_id: int,
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> Response:
    def _run() -> bytes:
        with runtime.session_factory() as db:
            return detection_service.get_decrypted_detection_evidence_sync(
                db,
                detection_id=detection_id,
                actor=current_user,
                settings=settings,
            )

    jpeg_bytes = await asyncio.to_thread(_run)
    return Response(
        content=jpeg_bytes,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/api/detections/{detection_id}/review", response_model=DetectionDetailOut)
def review_detection(
    detection_id: int,
    payload: DetectionReviewRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DetectionDetailOut:
    return detection_service.review_detection_sync(
        db,
        detection_id=detection_id,
        payload=payload,
        actor=current_user,
    )
