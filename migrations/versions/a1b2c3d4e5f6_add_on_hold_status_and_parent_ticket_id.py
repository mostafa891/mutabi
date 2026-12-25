"""add_on_hold_status_and_parent_ticket_id

Revision ID: a1b2c3d4e5f6
Revises: f93b821a4e10
Create Date: 2026-11-17 16:10:00.000000

إضافة عمود parent_ticket_id لتذاكر المتابعة المرتبطة (Linked Follow-up Tickets)
ودعم حالة on_hold لانتظار الطرف الثالث مع تحديث قيد التحقق الرياضي للـ SLA.
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a1b2c3d4e5f6"
down_revision: str | Sequence[str] | None = "f93b821a4e10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. إضافة parent_ticket_id في جدول tickets
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    columns = [c["name"] for c in inspector.get_columns("tickets")]

    if "parent_ticket_id" not in columns:
        op.add_column(
            "tickets",
            sa.Column(
                "parent_ticket_id",
                sa.Integer(),
                sa.ForeignKey("tickets.id", ondelete="SET NULL"),
                nullable=True,
                comment="معرف التذكرة الأصلية عند إنشاء تذكرة متابعة مرتبطة",
            ),
        )
        op.create_index(
            "ix_tickets_parent_ticket_id",
            "tickets",
            ["parent_ticket_id"],
        )

    # 2. تحديث قيد فحص التجميد ليشمل on_hold
    dialect_name = conn.dialect.name
    if dialect_name == "postgresql":
        op.execute("ALTER TABLE tickets DROP CONSTRAINT IF EXISTS chk_tickets_pending_requires_pause_timestamp;")
        op.execute(
            """
            ALTER TABLE tickets ADD CONSTRAINT chk_tickets_pending_requires_pause_timestamp
            CHECK (LOWER(status::text) NOT IN ('pending', 'pending_customer', 'on_hold') OR sla_paused_at IS NOT NULL);
            """
        )


def downgrade() -> None:
    conn = op.get_bind()
    dialect_name = conn.dialect.name

    if dialect_name == "postgresql":
        op.execute("ALTER TABLE tickets DROP CONSTRAINT IF EXISTS chk_tickets_pending_requires_pause_timestamp;")
        op.execute(
            """
            ALTER TABLE tickets ADD CONSTRAINT chk_tickets_pending_requires_pause_timestamp
            CHECK (LOWER(status::text) NOT IN ('pending', 'pending_customer') OR sla_paused_at IS NOT NULL);
            """
        )

    op.drop_index("ix_tickets_parent_ticket_id", table_name="tickets")
    op.drop_column("tickets", "parent_ticket_id")
