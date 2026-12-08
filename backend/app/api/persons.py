from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile, status
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ai_engine.worker import FaceEngineError
from app.auth.access import require_permission
from app.auth.security import get_current_user, require_admin
from app.database.backend import write_with_retry
from app.database.session import get_db
from app.errors import AppError
from app.models.user import User
from app.schemas.biometric import (
    EngineHealthOut,
    FaceAnalysisResponse,
    PersonCreateRequest,
    PersonDeactivateRequest,
    PersonDeletePreviewOut,
    PersonDeleteResponse,
    PersonDetailOut,
    PersonEmbeddingOut,
    PersonListResponse,
    PersonRegisterResponse,
    PersonUpdateRequest,
)
from app.services import person_service
from app.services.audit_service import record_audit_log
from app.services.erasure_service import erase_person_sync, get_person_erasure_preview_sync
from app.services.image_intake import intake_uploaded_face_image
from app.services.runtime import MobileRuntime, get_mobile_runtime
from app.storage import build_media_store
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter(tags=["biometrics"])


class PersonEraseRequest(BaseModel):
    confirm_case_ref: str = Field(..., min_length=1, max_length=64)
    reason_category: str = Field(..., min_length=1, max_length=32)
    reason: str = Field(..., min_length=10, max_length=500)


def _validate_person_create_form(
    *,
    case_ref: str,
    display_name: str,
    case_type: str,
    notes: str | None,
) -> PersonCreateRequest:
    try:
        return PersonCreateRequest(
            case_ref=case_ref,
            display_name=display_name,
            case_type=case_type,
            notes=notes,
        )
    except ValidationError as exc:
        fields = {}
        for err in exc.errors():
            loc = [str(part) for part in err.get("loc", [])]
            key = ".".join(loc) if loc else "request"
            fields[key] = err.get("msg", "Invalid value")
        raise AppError(422, "VALIDATION_ERROR", "Person registration validation failed.", fields) from exc


@router.post("/api/face-analysis", response_model=FaceAnalysisResponse)
async def analyze_face_photo(
    photo: UploadFile = File(...),
    current_user: User = Depends(require_permission("enroll")),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> FaceAnalysisResponse:
    processed = await intake_uploaded_face_image(photo, runtime.settings)

    def _run() -> dict:
        with runtime.session_factory() as db:
            return person_service.analyze_face_sync(
                db,
                processed=processed,
                user=current_user,
                settings=runtime.settings,
                face_engine=runtime.face_engine,
                rate_limiter=runtime.enroll_rate_limiter,
            )

    res = await asyncio.to_thread(_run)
    return FaceAnalysisResponse(**res)


@router.post("/api/persons", response_model=PersonDetailOut, status_code=status.HTTP_201_CREATED)
async def create_person_profile(
    payload: PersonCreateRequest,
    current_user: User = Depends(require_permission("enroll")),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonDetailOut:
    def _run() -> PersonDetailOut:
        with runtime.session_factory() as db:
            return person_service.create_person_profile_only(
                db,
                payload=payload,
                actor=current_user,
                settings=runtime.settings,
                face_engine=runtime.face_engine,
            )

    return await asyncio.to_thread(_run)


@router.post("/api/persons/register", response_model=PersonRegisterResponse, status_code=status.HTTP_201_CREATED)
async def register_person_with_photo(
    photo: UploadFile = File(...),
    case_ref: str = Form(...),
    display_name: str = Form(...),
    case_type: str = Form(...),
    notes: str | None = Form(default=None),
    authorization_confirmed: bool = Form(default=False),
    acknowledge_warnings: bool = Form(default=False),
    current_user: User = Depends(require_permission("enroll")),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonRegisterResponse:
    person_payload = _validate_person_create_form(
        case_ref=case_ref,
        display_name=display_name,
        case_type=case_type,
        notes=notes,
    )
    processed = await intake_uploaded_face_image(photo, runtime.settings)

    def _run() -> tuple[PersonDetailOut, dict]:
        with runtime.session_factory() as db:
            return person_service.register_or_enroll_sync(
                db,
                processed=processed,
                actor=current_user,
                settings=runtime.settings,
                face_engine=runtime.face_engine,
                rate_limiter=runtime.enroll_rate_limiter,
                authorization_confirmed=authorization_confirmed,
                acknowledge_warnings=acknowledge_warnings,
                new_person_payload=person_payload,
            )

    detail, analysis = await asyncio.to_thread(_run)
    if runtime.gallery_cache is not None:
        runtime.gallery_cache.invalidate()
    return PersonRegisterResponse(person=detail, analysis=FaceAnalysisResponse(**analysis))


@router.post("/api/persons/{person_id}/enroll", response_model=PersonRegisterResponse)
async def enroll_existing_person(
    person_id: int,
    photo: UploadFile = File(...),
    authorization_confirmed: bool = Form(default=False),
    acknowledge_warnings: bool = Form(default=False),
    replace: bool = Form(default=False),
    replace_reason: str | None = Form(default=None),
    add_photo: bool = Form(default=False),
    current_user: User = Depends(require_permission("enroll")),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonRegisterResponse:
    processed = await intake_uploaded_face_image(photo, runtime.settings)

    def _run() -> tuple[PersonDetailOut, dict]:
        with runtime.session_factory() as db:
            return person_service.register_or_enroll_sync(
                db,
                processed=processed,
                actor=current_user,
                settings=runtime.settings,
                face_engine=runtime.face_engine,
                rate_limiter=runtime.enroll_rate_limiter,
                authorization_confirmed=authorization_confirmed,
                acknowledge_warnings=acknowledge_warnings,
                target_person_id=person_id,
                replace=replace,
                replace_reason=replace_reason,
                add_photo=add_photo,
            )

    detail, analysis = await asyncio.to_thread(_run)
    if hasattr(runtime, "handle_person_biometric_updated"):
        await runtime.handle_person_biometric_updated(person_id=person_id, mode="enrolled")
    elif runtime.gallery_cache is not None:
        runtime.gallery_cache.invalidate()
    return PersonRegisterResponse(person=detail, analysis=FaceAnalysisResponse(**analysis))


@router.get("/api/persons/{person_id}/embeddings", response_model=list[PersonEmbeddingOut])
async def list_person_embeddings(
    person_id: int,
    _current_user: User = Depends(require_permission("biometric_view")),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> list[PersonEmbeddingOut]:
    def _run() -> list[PersonEmbeddingOut]:
        with runtime.session_factory() as db:
            return person_service.list_person_embeddings_sync(db, person_id=person_id)

    return await asyncio.to_thread(_run)


@router.post("/api/persons/{person_id}/embeddings", response_model=PersonRegisterResponse, status_code=status.HTTP_201_CREATED)
async def add_person_reference_photo(
    person_id: int,
    photo: UploadFile = File(...),
    authorization_confirmed: bool = Form(default=False),
    acknowledge_warnings: bool = Form(default=False),
    current_user: User = Depends(require_permission("enroll")),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonRegisterResponse:
    processed = await intake_uploaded_face_image(photo, runtime.settings)

    def _run() -> tuple[PersonDetailOut, dict]:
        with runtime.session_factory() as db:
            return person_service.register_or_enroll_sync(
                db,
                processed=processed,
                actor=current_user,
                settings=runtime.settings,
                face_engine=runtime.face_engine,
                rate_limiter=runtime.enroll_rate_limiter,
                authorization_confirmed=authorization_confirmed,
                acknowledge_warnings=acknowledge_warnings,
                target_person_id=person_id,
                replace=False,
                replace_reason=None,
                add_photo=True,
            )

    detail, analysis = await asyncio.to_thread(_run)
    if hasattr(runtime, "handle_person_biometric_updated"):
        await runtime.handle_person_biometric_updated(person_id=person_id, mode="enrolled")
    elif runtime.gallery_cache is not None:
        runtime.gallery_cache.invalidate()
    return PersonRegisterResponse(person=detail, analysis=FaceAnalysisResponse(**analysis))


@router.delete("/api/persons/{person_id}/embeddings/{embedding_id}", response_model=PersonDetailOut)
async def remove_person_reference_photo(
    person_id: int,
    embedding_id: int,
    reason: str | None = Query(default=None, max_length=64),
    current_user: User = Depends(require_permission("enroll")),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonDetailOut:
    def _run() -> PersonDetailOut:
        with runtime.session_factory() as db:
            return person_service.remove_person_embedding_sync(
                db,
                person_id=person_id,
                embedding_id=embedding_id,
                reason=reason,
                actor=current_user,
                settings=runtime.settings,
                face_engine=runtime.face_engine,
            )

    detail = await asyncio.to_thread(_run)
    if hasattr(runtime, "handle_person_biometric_removed"):
        await runtime.handle_person_biometric_removed(person_id=person_id, mode="photo_removed")
    elif runtime.gallery_cache is not None:
        runtime.gallery_cache.invalidate()
    return detail


@router.get("/api/persons/{person_id}/embeddings/{embedding_id}/image")
async def get_person_embedding_image(
    person_id: int,
    embedding_id: int,
    current_user: User = Depends(require_permission("biometric_view")),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> Response:
    def _run() -> bytes:
        with runtime.session_factory() as db:
            return person_service.get_decrypted_reference_image_sync(
                db,
                person_id=person_id,
                embedding_id=embedding_id,
                actor=current_user,
                settings=runtime.settings,
                audit_view=True,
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


@router.get("/api/persons", response_model=PersonListResponse)
async def list_persons(
    q: str | None = Query(default=None, max_length=100),
    status_filter: str | None = Query(default=None, alias="status"),
    enrollment_status: str | None = Query(default=None),
    case_type: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonListResponse:
    def _run() -> PersonListResponse:
        with runtime.session_factory() as db:
            return person_service.list_persons_sync(
                db,
                q=q,
                status=status_filter,
                enrollment_status=enrollment_status,
                case_type=case_type,
                page=page,
                page_size=page_size,
                actor=current_user,
                settings=runtime.settings,
                face_engine=runtime.face_engine,
            )

    return await asyncio.to_thread(_run)


@router.get("/api/persons/{person_id}", response_model=PersonDetailOut)
async def get_person(
    person_id: int,
    _current_user: User = Depends(get_current_user),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonDetailOut:
    def _run() -> PersonDetailOut:
        with runtime.session_factory() as db:
            return person_service.get_person_detail(
                db,
                person_id,
                settings=runtime.settings,
                face_engine=runtime.face_engine,
            )

    return await asyncio.to_thread(_run)


@router.patch("/api/persons/{person_id}", response_model=PersonDetailOut)
async def update_person(
    person_id: int,
    payload: PersonUpdateRequest,
    current_user: User = Depends(require_permission("enroll")),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonDetailOut:
    def _run() -> PersonDetailOut:
        with runtime.session_factory() as db:
            return person_service.update_person_sync(
                db,
                person_id=person_id,
                payload=payload,
                actor=current_user,
                settings=runtime.settings,
                face_engine=runtime.face_engine,
            )

    return await asyncio.to_thread(_run)


@router.post("/api/persons/{person_id}/deactivate", response_model=PersonDetailOut)
async def deactivate_person(
    person_id: int,
    payload: PersonDeactivateRequest,
    current_user: User = Depends(require_permission("enroll")),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonDetailOut:
    def _run() -> PersonDetailOut:
        with runtime.session_factory() as db:
            return person_service.set_person_status_sync(
                db,
                person_id=person_id,
                active=False,
                reason=payload.reason,
                actor=current_user,
                settings=runtime.settings,
                face_engine=runtime.face_engine,
            )

    detail = await asyncio.to_thread(_run)
    if hasattr(runtime, "handle_person_biometric_removed"):
        await runtime.handle_person_biometric_removed(person_id=person_id, mode="deactivated")
    elif runtime.gallery_cache is not None:
        runtime.gallery_cache.invalidate()
    return detail


@router.post("/api/persons/{person_id}/reactivate", response_model=PersonDetailOut)
async def reactivate_person(
    person_id: int,
    current_user: User = Depends(require_permission("enroll")),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonDetailOut:
    def _run() -> PersonDetailOut:
        with runtime.session_factory() as db:
            return person_service.set_person_status_sync(
                db,
                person_id=person_id,
                active=True,
                reason=None,
                actor=current_user,
                settings=runtime.settings,
                face_engine=runtime.face_engine,
            )

    detail = await asyncio.to_thread(_run)
    if hasattr(runtime, "handle_person_biometric_updated"):
        await runtime.handle_person_biometric_updated(person_id=person_id, mode="reactivated")
    elif runtime.gallery_cache is not None:
        runtime.gallery_cache.invalidate()
    return detail


@router.get("/api/persons/{person_id}/reference-image")
async def get_person_reference_image(
    request: Request,
    person_id: int,
    embedding_id: int | None = Query(default=None),
    current_user: User = Depends(require_permission("biometric_view")),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> Response:
    from app.services.thumb_cache import etag_matches  # noqa: PLC0415

    if_none_match = request.headers.get("if-none-match")
    actor_ref = SimpleNamespace(
        id=int(current_user.id),
        username=str(current_user.username),
        role=str(current_user.role),
    )
    if db.in_transaction():
        db.rollback()
    db.close()

    def _run() -> tuple[bytes, str]:
        with runtime.session_factory() as thread_db:
            return person_service.get_cached_reference_image_sync(
                thread_db,
                person_id=person_id,
                embedding_id=embedding_id,
                actor=actor_ref,
                settings=runtime.settings,
                audit_view=True,
                max_px=None,
            )

    jpeg_bytes, etag = await asyncio.to_thread(_run)
    hdrs = {
        "Cache-Control": "no-store",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    if etag_matches(if_none_match, etag):
        return Response(status_code=304, headers=hdrs)
    return Response(content=jpeg_bytes, media_type="image/jpeg", headers=hdrs)


@router.get("/api/persons/{person_id}/thumbnail")
async def get_person_thumbnail(
    request: Request,
    person_id: int,
    embedding_id: int | None = Query(default=None),
    current_user: User = Depends(require_permission("biometric_view")),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> Response:
    from app.services.thumb_cache import etag_matches  # noqa: PLC0415

    if_none_match = request.headers.get("if-none-match")
    actor_ref = SimpleNamespace(
        id=int(current_user.id),
        username=str(current_user.username),
        role=str(current_user.role),
    )
    if db.in_transaction():
        db.rollback()
    db.close()

    def _run() -> tuple[bytes, str]:
        with runtime.session_factory() as thread_db:
            return person_service.get_cached_reference_image_sync(
                thread_db,
                person_id=person_id,
                embedding_id=embedding_id,
                actor=actor_ref,
                settings=runtime.settings,
                audit_view=False,
                max_px=128,
            )

    thumb_bytes, etag = await asyncio.to_thread(_run)
    hdrs = {
        "Cache-Control": "no-store",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    if etag_matches(if_none_match, etag):
        return Response(status_code=304, headers=hdrs)
    return Response(content=thumb_bytes, media_type="image/jpeg", headers=hdrs)


@router.post("/api/face-engine/warmup", response_model=EngineHealthOut)
async def warmup_face_engine(
    admin: User = Depends(require_admin),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> EngineHealthOut:
    actor_id = int(admin.id)
    try:
        status_dict = await asyncio.to_thread(runtime.face_engine.warmup)
    except FaceEngineError as exc:
        def _audit_fail() -> None:
            with runtime.session_factory() as db:
                write_with_retry(
                    db,
                    lambda s: record_audit_log(
                        s,
                        user_id=actor_id,
                        action="engine_warmup",
                        entity_type="face_engine",
                        entity_id=None,
                        details={"state": "error", "code": exc.code},
                    ),
                    immediate=True,
                )

        await asyncio.to_thread(_audit_fail)
        raise AppError(exc.http_status, exc.code, exc.message) from exc

    def _audit_ok() -> None:
        with runtime.session_factory() as db:
            write_with_retry(
                db,
                lambda s: record_audit_log(
                    s,
                    user_id=actor_id,
                    action="engine_warmup",
                    entity_type="face_engine",
                    entity_id=status_dict.get("model_version"),
                    details={
                        "state": status_dict.get("state"),
                        "model_name": status_dict.get("model_name"),
                        "dimension": status_dict.get("dimension"),
                        "device": status_dict.get("device"),
                    },
                ),
                immediate=True,
            )

    await asyncio.to_thread(_audit_ok)
    return EngineHealthOut(**status_dict, license_note_url="/docs/face-model-license.md")


@router.get("/api/persons/{person_id}/erase/preview")
def preview_person_erasure(
    person_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    return get_person_erasure_preview_sync(db, person_id)


@router.post("/api/persons/{person_id}/erase")
def erase_person_data(
    person_id: int,
    payload: PersonEraseRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> dict:
    store = runtime.media_store or build_media_store(runtime.settings)
    result = erase_person_sync(
        db,
        person_id=person_id,
        confirm_case_ref=payload.confirm_case_ref,
        reason_category=payload.reason_category,
        reason=payload.reason,
        actor=admin,
        settings=runtime.settings,
        store=store,
        gallery_cache=runtime.gallery_cache,
    )
    if hasattr(runtime, "handle_person_biometric_removed_sync"):
        runtime.handle_person_biometric_removed_sync(person_id=person_id, mode="all")
    return result


@router.get("/api/persons/{person_id}/delete-preview", response_model=PersonDeletePreviewOut)
def preview_person_delete(
    person_id: int,
    current_user: User = Depends(require_permission("enroll")),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonDeletePreviewOut:
    if runtime.settings.is_operational and current_user.role != "admin":
        raise AppError(403, "FORBIDDEN", "Administrator privileges are required in operational mode.")

    preview = get_person_erasure_preview_sync(db, person_id)
    return PersonDeletePreviewOut(
        person_id=int(preview["person_id"]),
        case_ref=str(preview["case_ref"]),
        display_name=str(preview["display_name"]),
        embeddings_count=int(preview["embeddings_count"]),
        media_count=int(preview["media_count"]),
        detections_count=int(preview["detections_count"]),
        samples_count=int(preview.get("samples_count") or 0),
        reviews_count=int(preview["reviews_count"]),
        track_links_count=int(preview["track_links_count"]),
        can_delete_all=True,
        can_remove_recognition=True,
    )


@router.delete("/api/persons/{person_id}", response_model=PersonDeleteResponse)
def delete_person_demo(
    person_id: int,
    mode: Literal["all", "recognition_only"] = Query(default="all"),
    current_user: User = Depends(require_permission("enroll")),
    db: Session = Depends(get_db),
    runtime: MobileRuntime = Depends(get_mobile_runtime),
) -> PersonDeleteResponse:
    if runtime.settings.is_operational:
        raise AppError(
            403,
            "OPERATIONAL_ERASURE_REQUIRED",
            "Operational mode requires administrator confirmation on /erase instead of quick delete.",
        )

    store = runtime.media_store or build_media_store(runtime.settings)
    if mode == "recognition_only":
        response = person_service.remove_person_recognition_sync(
            db,
            person_id=person_id,
            actor=current_user,
            settings=runtime.settings,
            face_engine=runtime.face_engine,
        )
    else:
        erased = erase_person_sync(
            db,
            person_id=person_id,
            confirm_case_ref="",
            reason_category="test_data",
            reason="Authorized demo mode profile removal.",
            actor=current_user,
            settings=runtime.settings,
            store=store,
            gallery_cache=runtime.gallery_cache,
            demo_mode_bypass=True,
        )
        response = PersonDeleteResponse(
            person_id=int(person_id),
            mode="all",
            person_deleted=True,
            erasure_ref=str(erased.get("erasure_ref") or ""),
            embeddings_deleted=int(erased.get("embeddings_deleted") or 0),
            media_purged=int(erased.get("media_files_purged") or 0),
            detections_deleted=int(erased.get("detections_deleted") or 0),
            samples_deleted=int(erased.get("samples_deleted") or 0),
            enrollment_status=None,
            audit_action="person_erasure",
        )

    if hasattr(runtime, "handle_person_biometric_removed_sync"):
        runtime.handle_person_biometric_removed_sync(person_id=person_id, mode=mode)
    return response
