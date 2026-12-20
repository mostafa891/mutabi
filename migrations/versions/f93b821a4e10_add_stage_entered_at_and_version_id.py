"""add_stage_entered_at_and_version_id_to_deals_and_tickets

Revision ID: f93b821a4e10
Revises: f92a7d8c1b34
Create Date: 2026-11-13 19:20:00.000000

إضافة عمود stage_entered_at المستقل لحساب ركود الصفقات بدقة دون التأثر بتحديث الملاحظات،
وإضافة أعمدة version_id للقفل التفاؤلي المتوافق عكسياً (Optimistic Locking) في صفقات وتذاكر المنظومة.
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f93b821a4e10"
down_revision: str | Sequence[str] | None = "f92a7d8c1b34"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. إضافة stage_entered_at في جدول deals
    op.add_column(
        "deals",
        sa.Column(
            "stage_entered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="وقت دخول الصفقة إلى مرحلتها الحالية لحساب الركود بدقة دون التأثر بتحديث الملاحظات",
        ),
    )
    op.create_index(
        "ix_deals_stage_entered_at",
        "deals",
        ["stage_entered_at"],
        unique=False,
    )

    # 2. إضافة version_id في جدول deals
    op.add_column(
        "deals",
        sa.Column(
            "version_id",
            sa.Integer(),
            server_default="1",
            nullable=False,
            comment="عداد القفل التفاؤلي لمنع مسح تعديلات الزميل المتزامنة",
        ),
    )

    # 3. إضافة version_id في جدول tickets
    op.add_column(
        "tickets",
        sa.Column(
            "version_id",
            sa.Integer(),
            server_default="1",
            nullable=False,
            comment="عداد القفل التفاؤلي لمنع مسح تعديلات الزميل المتزامنة",
        ),
    )


def downgrade() -> None:
    op.drop_column("tickets", "version_id")
    op.drop_column("deals", "version_id")
    op.drop_index("ix_deals_stage_entered_at", table_name="deals")
    op.drop_column("deals", "stage_entered_at")
