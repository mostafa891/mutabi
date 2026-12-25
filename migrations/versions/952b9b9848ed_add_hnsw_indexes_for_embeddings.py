"""add_hnsw_indexes_for_embeddings

Revision ID: 952b9b9848ed
Revises: 2d0d60228096
Create Date: 2026-10-14 21:48:00.486017

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '952b9b9848ed'
down_revision: Union[str, Sequence[str], None] = '2d0d60228096'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """إضافة فهارس HNSW الذكية لجدولي المتجهات اللغوية لتسريع البحث الدلالي."""
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")

    # 1. فهرس HNSW لجدول متجهات التفاعلات والمحادثات
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_interaction_embeddings_hnsw
        ON interaction_embeddings
        USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 64);
        """
    )

    # 2. فهرس HNSW لجدول متجهات تذاكر الدعم والشكاوى
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ticket_embeddings_hnsw
        ON ticket_embeddings
        USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 64);
        """
    )


def downgrade() -> None:
    """حذف فهارس HNSW عند التراجع."""
    op.execute("DROP INDEX IF EXISTS idx_ticket_embeddings_hnsw;")
    op.execute("DROP INDEX IF EXISTS idx_interaction_embeddings_hnsw;")
