import enum
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, synonym

from nexuscrm.core.base_models import SoftDeleteMixin, TimestampMixin
from nexuscrm.core.database import Base

if TYPE_CHECKING:
    from nexuscrm.modules.auth.models import User
    from nexuscrm.modules.contacts.models import Contact


class WorkflowTriggerType(str, enum.Enum):
    """Trigger types for automated workflows."""

    CONTACT_CREATED = "contact.created"  # عند إنشاء عميل جديد
    CONTACT_STAGE_CHANGED = "contact.stage_changed"  # عند تغيير مرحلة العميل
    DEAL_STAGE_CHANGED = "deal.stage_changed"  # عند تغيير مرحلة الصفقة (فوز / خسارة)
    TICKET_CREATED = "ticket.created"  # عند فتح تذكرة جديدة
    TICKET_SLA_BREACHED = "ticket.sla_breached"  # عند خرق مهلة الـ SLA
    WEBHOOK_RECEIVED = (
        "webhook.received"  # عند استقبال إشارة Webhook خارجية (سلة متروكة / طلب جديد)
    )
    SCHEDULED_CRON = "scheduled.cron"  # تشغيل مجدول زمني دوري
    MANUAL = "manual"  # تشغيل يدوي من قبل الموظف


class WorkflowRunStatus(str, enum.Enum):
    """Execution status values for workflow runs."""

    RUNNING = "running"  # قيد التنفيذ اللحظي
    WAITING = "waiting"  # معلقة في خطوة تأخير زمني أو انتظار حدث (Delay / Wait)
    COMPLETED = "completed"  # اكتملت بنجاح لجميع العقد
    FAILED = "failed"  # توقفت بسبب خطأ في التنفيذ
    CANCELLED = "cancelled"  # أُلغيت يدوياً من الإدارة


class WorkflowStepStatus(str, enum.Enum):
    """Execution status values for an individual workflow step."""

    SUCCESS = "success"  # نُفذت بنجاح
    FAILED = "failed"  # فشل تنفيذها
    SKIPPED = "skipped"  # تم تجاوزها بناءً على شرط فرعي


class Workflow(Base, TimestampMixin, SoftDeleteMixin):
    """
    Workflow definition entity.
    Stores the workflow node graph, trigger type, and trigger configuration.
    """

    __tablename__ = "workflows"

    name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
        index=True,
        comment="اسم مسار العمل",
    )
    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="وصف تفصيلي للغرض من المسار",
    )
    trigger_type: Mapped[WorkflowTriggerType] = mapped_column(
        SQLEnum(WorkflowTriggerType, native_enum=False),
        nullable=False,
        index=True,
        comment="نوع المشغل الذي يبدأ هذا المسار",
    )
    trigger_config: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        server_default=text("'{}'::jsonb"),
        nullable=False,
        default=dict,
        comment="إعدادات وفلاتر المشغل (مثل: القيمة أكبر من X أو مرحلة معينة)",
    )
    workflow_graph: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        server_default=text("'{}'::jsonb"),
        nullable=False,
        default=dict,
        comment="مخطط العقد والروابط بينها (Nodes & Edges) من واجهة Drawflow",
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default="true",
        nullable=False,
        index=True,
        comment="هل المسار نشط ويعالج الأحداث الواردة تلقائياً",
    )
    created_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="المستخدم الذي أنشأ المسار",
    )

    # العلاقات
    created_by: Mapped["User | None"] = relationship(
        "User",
        lazy="selectin",
    )
    runs: Mapped[list["WorkflowRun"]] = relationship(
        "WorkflowRun",
        back_populates="workflow",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Workflow id={self.id} name='{self.name}' trigger={self.trigger_type.value} active={self.is_active}>"


class WorkflowRun(Base, TimestampMixin):
    """
    Workflow execution run entity.
    Tracks a single contact or event journey step by step, supporting pause and resume.
    """

    __tablename__ = "workflow_runs"
    __table_args__ = (
        Index("ix_workflow_runs_status_workflow", "status", "workflow_id"),
        Index("ix_workflow_runs_waiting_resume", "status", "resume_at"),
    )

    workflow_id: Mapped[int] = mapped_column(
        ForeignKey("workflows.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="المسار الذي تتبع له هذه الجلسة",
    )
    contact_id: Mapped[int | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="العميل المرتبط بجلسة التشغيل (إن وجد)",
    )
    status: Mapped[WorkflowRunStatus] = mapped_column(
        SQLEnum(WorkflowRunStatus, native_enum=False),
        default=WorkflowRunStatus.RUNNING,
        server_default=text(f"'{WorkflowRunStatus.RUNNING.value}'"),
        nullable=False,
        index=True,
        comment="حالة الجلسة: جارية، معلقة، مكتملة، فاشلة",
    )
    current_node_id: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        index=True,
        comment="معرف العقدة الحالية التي يقف عندها المسار أثناء الانتظار أو التنفيذ",
    )
    resume_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
        comment="تاريخ ووقت استئناف المسار بعد انتهاء مدة عقدة التأخير الزمني (Delay Node)",
    )
    context_data: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        server_default=text("'{}'::jsonb"),
        nullable=False,
        default=dict,
        comment="البيانات الحية وسياق المتغيرات المتراكمة أثناء تنفيذ الخطوات",
    )
    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="تفاصيل الخطأ في حال تعثر أو فشل المسار",
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="تاريخ ووقت اكتمال المسار بالكامل",
    )

    @property
    def current_node(self) -> str | None:
        """Alias for current_node_id for test specification compatibility."""
        return str(self.current_node_id) if self.current_node_id is not None else None

    # العلاقات
    workflow: Mapped["Workflow"] = relationship(
        "Workflow",
        back_populates="runs",
        lazy="selectin",
    )
    contact: Mapped["Contact | None"] = relationship(
        "Contact",
        lazy="selectin",
    )
    step_logs: Mapped[list["WorkflowStepLog"]] = relationship(
        "WorkflowStepLog",
        back_populates="run",
        cascade="all, delete-orphan",
        order_by="asc(WorkflowStepLog.executed_at), asc(WorkflowStepLog.id)",
    )

    def __repr__(self) -> str:
        return (
            f"<WorkflowRun id={self.id} workflow_id={self.workflow_id} status={self.status.value}>"
        )


class WorkflowStepLog(Base):
    """
    Audit and execution trace log for workflow steps.
    Records timing, inputs/outputs, and status for every executed node.
    """

    __tablename__ = "workflow_step_logs"
    __table_args__ = (Index("ix_step_logs_run_executed", "workflow_run_id", "executed_at"),)

    id: Mapped[int] = mapped_column(
        Identity(start=1, increment=1),
        primary_key=True,
    )
    workflow_run_id: Mapped[int] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="جلسة التشغيل المرتبطة",
    )
    run_id = synonym("workflow_run_id")
    node_id: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
        comment="معرف العقدة في المخطط الشبكي (مثل: node_delay_1)",
    )
    node_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        comment="نوع العقدة: trigger, action, condition, delay",
    )
    action_name: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        comment="اسم الإجراء المنفذ (مثل: send_whatsapp, update_stage)",
    )
    input_data: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        server_default=text("'{}'::jsonb"),
        nullable=False,
        default=dict,
        comment="المدخلات التي استقبلتها العقدة",
    )
    output_data: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        server_default=text("'{}'::jsonb"),
        nullable=False,
        default=dict,
        comment="المخرجات الناتجة عن تنفيذ العقدة أو استجابة الـ API الخارجي",
    )
    status: Mapped[WorkflowStepStatus] = mapped_column(
        SQLEnum(WorkflowStepStatus, native_enum=False),
        default=WorkflowStepStatus.SUCCESS,
        server_default=text(f"'{WorkflowStepStatus.SUCCESS.value}'"),
        nullable=False,
        comment="حالة نجاح أو فشل أو تجاوز الخطوة",
    )
    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="تفاصيل الخطأ في حال فشل العقدة",
    )
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        index=True,
        comment="تاريخ ووقت تنفيذ الخطوة بالثانية",
    )

    # العلاقات
    run: Mapped["WorkflowRun"] = relationship(
        "WorkflowRun",
        back_populates="step_logs",
    )

    def __repr__(self) -> str:
        return f"<WorkflowStepLog id={self.id} run_id={self.workflow_run_id} node={self.node_id} status={self.status.value}>"
