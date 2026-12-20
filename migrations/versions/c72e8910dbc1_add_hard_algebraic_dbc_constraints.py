"""add_hard_algebraic_dbc_constraints

Revision ID: c72e8910dbc1
Revises: b51e739ad001
Create Date: 2026-11-08 22:15:00.000000

قيود الجبر العلائقي الصارمة (Design by Contract - DbC Hard Constraints):
1. استحالة إغلاق صفقة رابحة بقيمة مالية صفرية أو سالبة (chk_deals_won_positive_value).
2. استحالة إغلاق صفقة خاسرة بدون سبب خسارة موثق من 3 أحرف على الأقل (chk_deals_lost_requires_reason).
3. استحالة تجميد تذكرة دعم فني دون طابع زمني دقيق للتوقف (chk_tickets_pending_requires_pause_timestamp).
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c72e8910dbc1"
down_revision: str | Sequence[str] | None = "b51e739ad001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """إضافة قيود الجبر العلائقي على مستوى نواة PostgreSQL مع دعم عدم حساسية حالة الأحرف (Case-Insensitive)."""
    # إسقاط القيود القديمة إن وجدت لتحديث صياغتها
    op.execute("ALTER TABLE deals DROP CONSTRAINT IF EXISTS chk_deals_won_positive_value;")
    op.execute("ALTER TABLE deals DROP CONSTRAINT IF EXISTS chk_deals_lost_requires_reason;")
    op.execute("ALTER TABLE tickets DROP CONSTRAINT IF EXISTS chk_tickets_pending_requires_pause_timestamp;")

    # 1. قيد إيجابية قيمة الصفقة الرابحة
    op.create_check_constraint(
        "chk_deals_won_positive_value",
        "deals",
        "LOWER(stage::text) != 'won' OR value > 0",
    )
    # 2. قيد إلزامية سبب الخسارة عند إغلاق الصفقة بالخسارة
    op.create_check_constraint(
        "chk_deals_lost_requires_reason",
        "deals",
        "LOWER(stage::text) != 'lost' OR (lost_reason IS NOT NULL AND length(btrim(lost_reason::text)) >= 3)",
    )
    # 3. قيد إلزامية طابع توقف الـ SLA عند تعليق التذكرة
    op.create_check_constraint(
        "chk_tickets_pending_requires_pause_timestamp",
        "tickets",
        "LOWER(status::text) NOT IN ('pending', 'pending_customer') OR sla_paused_at IS NOT NULL",
    )


def downgrade() -> None:
    """إلغاء قيود الجبر العلائقي."""
    op.drop_constraint("chk_tickets_pending_requires_pause_timestamp", "tickets", type_="check")
    op.drop_constraint("chk_deals_lost_requires_reason", "deals", type_="check")
    op.drop_constraint("chk_deals_won_positive_value", "deals", type_="check")
