"""add_user_id_and_summary_to_interactions

Revision ID: 2d0d60228096
Revises: de58709e0612
Create Date: 2026-10-12 17:09:28.889017

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import pgvector


# revision identifiers, used by Alembic.
revision: str = '2d0d60228096'
down_revision: Union[str, Sequence[str], None] = 'de58709e0612'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('interactions', sa.Column('user_id', sa.Integer(), nullable=True, comment='معرف المستخدم الذي سجل التفاعل'))
    op.add_column('interactions', sa.Column('summary', sa.String(length=255), nullable=True, comment='عنوان أو ملخص سريع للتفاعل'))
    op.create_index(op.f('ix_interactions_user_id'), 'interactions', ['user_id'], unique=False)
    op.create_foreign_key('fk_interactions_user_id_users', 'interactions', 'users', ['user_id'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('fk_interactions_user_id_users', 'interactions', type_='foreignkey')
    op.drop_index(op.f('ix_interactions_user_id'), table_name='interactions')
    op.drop_column('interactions', 'summary')
    op.drop_column('interactions', 'user_id')
