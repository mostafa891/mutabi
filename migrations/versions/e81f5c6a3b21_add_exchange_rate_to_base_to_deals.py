"""add_exchange_rate_to_base_to_deals

Revision ID: e81f5c6a3b21
Revises: c72e8910dbc1
Create Date: 2026-11-09 18:25:00.000000

تثبيت سعر الصرف المؤرخ للصفقات (Dated Exchange Rate Snapshot):
إضافة عمود exchange_rate_to_base بجدول deals لتوثيق وتثبيت سعر الصرف لحظة إغلاق
الصفقة (Won) لمنع تغير أرقام المبيعات التاريخية عند تقلب العملات.
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "e81f5c6a3b21"
down_revision: str | Sequence[str] | None = "c72e8910dbc1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "deals",
        sa.Column(
            "exchange_rate_to_base",
            sa.Numeric(precision=12, scale=6),
            server_default="1.000000",
            nullable=False,
            comment="سعر الصرف المثبت للعملة الأساسية لحظة إغلاق الصفقة (Dated Exchange Rate Snapshot)",
        ),
    )


def downgrade() -> None:
    op.drop_column("deals", "exchange_rate_to_base")
