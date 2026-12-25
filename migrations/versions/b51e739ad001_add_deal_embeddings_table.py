"""add_deal_embeddings_table

Revision ID: b51e739ad001
Revises: 43ff780159a6
Create Date: 2026-11-07 05:32:00.000000

"""
from collections.abc import Sequence

from alembic import op
import pgvector
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "b51e739ad001"
down_revision: str | Sequence[str] | None = "43ff780159a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema: Create deal_embeddings table with HNSW index."""
    op.create_table(
        "deal_embeddings",
        sa.Column("deal_id", sa.Integer(), nullable=False, comment="معرف الصفقة المرتبطة بهذا المتجه (1-to-1)"),
        sa.Column("embedding", pgvector.sqlalchemy.vector.VECTOR(dim=384), nullable=False, comment="التضمين اللغوي لبيانات الصفقة (384 أبعاد)"),
        sa.Column("id", sa.Integer(), sa.Identity(always=False, start=1, increment=1), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["deal_id"], ["deals.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_deal_embeddings_hnsw",
        "deal_embeddings",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index(
        op.f("ix_deal_embeddings_deal_id"),
        "deal_embeddings",
        ["deal_id"],
        unique=True,
    )


def downgrade() -> None:
    """Downgrade schema: Drop deal_embeddings table."""
    op.drop_index(op.f("ix_deal_embeddings_deal_id"), table_name="deal_embeddings")
    op.drop_index(
        "idx_deal_embeddings_hnsw",
        table_name="deal_embeddings",
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.drop_table("deal_embeddings")
