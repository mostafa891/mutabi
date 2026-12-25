"""add_normalized_msa_summary_and_ai_sentiment

Revision ID: 89bea2a50255
Revises: 451c77220e67
Create Date: 2026-10-30 11:45:33.591494

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import pgvector


# revision identifiers, used by Alembic.
revision: str = '89bea2a50255'
down_revision: Union[str, Sequence[str], None] = '451c77220e67'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('interactions', sa.Column('normalized_msa_summary', sa.Text(), nullable=True, comment='ملخص LLM بالفصحى لتحسين جودة ILIKE + HNSW الدلالي'))
    op.add_column('interactions', sa.Column('ai_sentiment', sa.String(length=20), nullable=True, comment='positive / negative / neutral / hesitant / angry'))
    op.create_index(op.f('ix_interactions_ai_sentiment'), 'interactions', ['ai_sentiment'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_interactions_ai_sentiment'), table_name='interactions')
    op.drop_column('interactions', 'ai_sentiment')
    op.drop_column('interactions', 'normalized_msa_summary')
