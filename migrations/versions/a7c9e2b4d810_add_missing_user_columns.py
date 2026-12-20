"""add_missing_user_columns

Revision ID: a7c9e2b4d810
Revises: 31d22c6bc9ab
Create Date: 2026-12-20 14:25:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7c9e2b4d810"
down_revision: str | Sequence[str] | None = "31d22c6bc9ab"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Ensure all User profile, quota, and session revocation columns exist."""
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS phone VARCHAR(32)")
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS timezone VARCHAR(64) NOT NULL DEFAULT 'Africa/Cairo'"
    )
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS telegram_chat_id VARCHAR(32)")
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 1"
    )
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS monthly_quota NUMERIC(12, 2) NOT NULL DEFAULT 0"
    )


def downgrade() -> None:
    """Drop columns added by this repair migration if rolled back."""
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS monthly_quota")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS token_version")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS telegram_chat_id")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS timezone")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS phone")
