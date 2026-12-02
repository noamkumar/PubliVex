from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    LargeBinary,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, UTCTimestamp, utc_now


class Person(Base):
    __tablename__ = "persons"
    __table_args__ = (
        CheckConstraint("case_type IN ('missing_child', 'criminal', 'other')", name="ck_persons_case_type"),
        CheckConstraint("status IN ('active', 'inactive', 'archived', 'resolved')", name="ck_persons_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    case_type: Mapped[str] = mapped_column(String(24), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", index=True)
    created_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)

    creator = relationship("User", foreign_keys=[created_by])
    embeddings: Mapped[list["FaceEmbedding"]] = relationship(
        "FaceEmbedding", back_populates="person", cascade="all, delete-orphan"
    )


Index("uq_persons_case_ref_lower", func.lower(Person.case_ref), unique=True)


class FaceEmbedding(Base):
    __tablename__ = "face_embeddings"
    __table_args__ = (
        CheckConstraint("authorization_confirmed", name="ck_face_embeddings_auth_confirmed"),
        CheckConstraint("dimension > 0", name="ck_face_embeddings_dimension_pos"),
        Index("ix_face_embeddings_person_active", "person_id", "is_active"),
        Index(
            "uq_face_embeddings_one_active_per_person",
            "person_id",
            unique=True,
            sqlite_where=text("is_active = 1"),
            postgresql_where=text("is_active IS TRUE"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    person_id: Mapped[int] = mapped_column(
        ForeignKey("persons.id", ondelete="CASCADE"), nullable=False, index=True
    )
    vector_data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    dimension: Mapped[int] = mapped_column(Integer, nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    model_version: Mapped[str] = mapped_column(String(128), nullable=False)
    detector_name: Mapped[str] = mapped_column(String(128), nullable=False)
    detector_version: Mapped[str] = mapped_column(String(128), nullable=False)
    alignment_spec: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding_normalization: Mapped[str] = mapped_column(String(16), nullable=False, default="l2")
    similarity_metric: Mapped[str] = mapped_column(String(16), nullable=False, default="cosine")
    det_score: Mapped[float] = mapped_column(Float, nullable=False)
    bbox_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    quality_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    source_media_id: Mapped[int] = mapped_column(
        ForeignKey("media_objects.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    enrolled_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    authorization_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    warnings_acknowledged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    replace_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCTimestamp(), nullable=False, default=utc_now)
    deactivated_at: Mapped[datetime | None] = mapped_column(UTCTimestamp(), nullable=True)
    deactivated_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)

    person: Mapped[Person] = relationship("Person", back_populates="embeddings")
    source_media = relationship("MediaObject")
    enroller = relationship("User", foreign_keys=[enrolled_by])
