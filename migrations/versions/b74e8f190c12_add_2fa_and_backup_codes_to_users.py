"""add_2fa_and_backup_codes_to_users

Revision ID: b74e8f190c12
Revises: 923c4f50f1db
Create Date: 2026-10-20 17:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'b74e8f190c12'
down_revision: str | Sequence[str] | None = '923c4f50f1db'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema to add 2FA fields to users table."""
    op.add_column(
        'users',
        sa.Column('totp_secret', sa.String(length=64), nullable=True, comment='المفتاح السري لتطبيق المصادقة الثنائية TOTP')
    )
    op.add_column(
        'users',
        sa.Column('is_2fa_enabled', sa.Boolean(), server_default='false', nullable=False, comment='حالة تفعيل المصادقة الثنائية')
    )
    op.add_column(
        'users',
        sa.Column('backup_codes', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False, comment='أكواد الطوارئ الاحتياطية')
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('users', 'backup_codes')
    op.drop_column('users', 'is_2fa_enabled')
    op.drop_column('users', 'totp_secret')
