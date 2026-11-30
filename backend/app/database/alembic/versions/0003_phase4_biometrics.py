"""Phase 4 biometrics schema: persons, face_embeddings, media_objects encryption extension.

Note: Downgrading this revision removes all Phase 4 biometric profiles, embeddings,
and reference_face media rows.

Revision ID: 0003_phase4_biometrics
Revises: 0002_phase3_mobile_streaming
Create Date: 2026-11-29 16:42:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0003_phase4_biometrics"
down_revision = "0002_phase3_mobile_streaming"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("media_objects") as batch_op:
        batch_op.alter_column("original_filename", existing_type=sa.String(length=255), nullable=True)
        batch_op.add_column(
            sa.Column("is_encrypted", sa.Boolean(), nullable=False, server_default=sa.false())
        )

    op.create_table(
        "persons",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("case_ref", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=100), nullable=False),
        sa.Column("case_type", sa.String(length=24), nullable=False),
        sa.Column("notes", sa.String(length=1000), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_persons_status", "persons", ["status"], unique=False)
    op.create_index("ix_persons_created_by", "persons", ["created_by"], unique=False)
    op.create_index("uq_persons_case_ref_lower", "persons", [sa.text("lower(case_ref)")], unique=True)

    op.create_table(
        "face_embeddings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("vector_data", sa.LargeBinary(), nullable=False),
        sa.Column("dimension", sa.Integer(), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("model_version", sa.String(length=128), nullable=False),
        sa.Column("detector_name", sa.String(length=128), nullable=False),
        sa.Column("detector_version", sa.String(length=128), nullable=False),
        sa.Column("alignment_spec", sa.String(length=64), nullable=False),
        sa.Column("embedding_normalization", sa.String(length=16), nullable=False),
        sa.Column("similarity_metric", sa.String(length=16), nullable=False),
        sa.Column("det_score", sa.Float(), nullable=False),
        sa.Column("bbox_json", sa.JSON(), nullable=False),
        sa.Column("quality_json", sa.JSON(), nullable=False),
        sa.Column("source_media_id", sa.Integer(), nullable=False),
        sa.Column("enrolled_by", sa.Integer(), nullable=False),
        sa.Column("authorization_confirmed", sa.Boolean(), nullable=False),
        sa.Column("warnings_acknowledged", sa.Boolean(), nullable=False),
        sa.Column("replace_reason", sa.String(length=500), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deactivated_reason", sa.String(length=64), nullable=True),
        sa.CheckConstraint("authorization_confirmed", name="ck_face_embeddings_auth_confirmed"),
        sa.ForeignKeyConstraint(["person_id"], ["persons.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_media_id"], ["media_objects.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["enrolled_by"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_face_embeddings_person_id", "face_embeddings", ["person_id"], unique=False)
    op.create_index("ix_face_embeddings_source_media_id", "face_embeddings", ["source_media_id"], unique=False)
    op.create_index("ix_face_embeddings_person_active", "face_embeddings", ["person_id", "is_active"], unique=False)
    op.create_index(
        "uq_face_embeddings_one_active_per_person",
        "face_embeddings",
        ["person_id"],
        unique=True,
        sqlite_where=sa.text("is_active = 1"),
        postgresql_where=sa.text("is_active IS TRUE"),
    )


def downgrade() -> None:
    op.drop_index("uq_face_embeddings_one_active_per_person", table_name="face_embeddings")
    op.drop_index("ix_face_embeddings_person_active", table_name="face_embeddings")
    op.drop_index("ix_face_embeddings_source_media_id", table_name="face_embeddings")
    op.drop_index("ix_face_embeddings_person_id", table_name="face_embeddings")
    op.drop_table("face_embeddings")

    op.drop_index("uq_persons_case_ref_lower", table_name="persons")
    op.drop_index("ix_persons_created_by", table_name="persons")
    op.drop_index("ix_persons_status", table_name="persons")
    op.drop_table("persons")

    op.execute(sa.text("DELETE FROM media_objects WHERE media_type = 'reference_face'"))
    with op.batch_alter_table("media_objects") as batch_op:
        batch_op.drop_column("is_encrypted")
        batch_op.alter_column("original_filename", existing_type=sa.String(length=255), nullable=False)
