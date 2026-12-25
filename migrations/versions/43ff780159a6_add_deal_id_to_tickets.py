"""add_deal_id_to_tickets

Revision ID: 43ff780159a6
Revises: 26b70303d421
Create Date: 2026-11-04 22:25:36.170997

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import pgvector


# revision identifiers, used by Alembic.
revision: str = '43ff780159a6'
down_revision: Union[str, Sequence[str], None] = '26b70303d421'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('tickets', sa.Column('deal_id', sa.Integer(), nullable=True, comment='معرف الصفقة المرتبطة بالتذكرة (تسليم / تنفيذ / عقد)'))
    op.create_index(op.f('ix_tickets_deal_id'), 'tickets', ['deal_id'], unique=False)
    op.create_foreign_key('fk_tickets_deal_id_deals', 'tickets', 'deals', ['deal_id'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('fk_tickets_deal_id_deals', 'tickets', type_='foreignkey')
    op.drop_index(op.f('ix_tickets_deal_id'), table_name='tickets')
    op.drop_column('tickets', 'deal_id')
