"""add_resume_at_to_workflow_runs

Revision ID: f92a7d8c1b34
Revises: e81f5c6a3b21
Create Date: 2026-11-09 21:10:00.000000

إضافة عمود resume_at وفهارس الاستئناف الزمني الدقيق لجلسات مسارات العمل (Workflow Runs):
- توثيق موعد الاستئناف بدقة بالثانية بعد انتهاء مدة عقدة التأخير (Delay Node).
- فهرس مركب (status, resume_at) لتمكين استعلامات المصالحة السريعة ومنع المسح الشامل للجدول.
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f92a7d8c1b34"
down_revision: str | Sequence[str] | None = "e81f5c6a3b21"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "workflow_runs",
        sa.Column(
            "resume_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="تاريخ ووقت استئناف المسار بعد انتهاء مدة عقدة التأخير الزمني (Delay Node)",
        ),
    )
    op.create_index(
        "ix_workflow_runs_resume_at",
        "workflow_runs",
        ["resume_at"],
    )
    op.create_index(
        "ix_workflow_runs_waiting_resume",
        "workflow_runs",
        ["status", "resume_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_workflow_runs_waiting_resume", table_name="workflow_runs")
    op.drop_index("ix_workflow_runs_resume_at", table_name="workflow_runs")
    op.drop_column("workflow_runs", "resume_at")
