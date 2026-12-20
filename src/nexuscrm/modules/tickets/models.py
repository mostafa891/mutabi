import enum
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    inspect,
)
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship, synonym

from nexuscrm.core.base_models import SoftDeleteMixin, TimestampMixin
from nexuscrm.core.database import Base

if TYPE_CHECKING:
    from nexuscrm.modules.auth.models import User
    from nexuscrm.modules.contacts.models import Contact
    from nexuscrm.modules.pipeline.models import Deal


def _is_relationship_loaded(instance: Any, attr_name: str) -> bool:
    """Check whether a relationship is already loaded in memory to avoid async MissingGreenlet."""
    try:
        return attr_name not in inspect(instance).unloaded
    except Exception:
        return True


class TicketStatus(str, enum.Enum):
    """Support ticket lifecycle statuses."""

    OPEN = "open"  # تذكرة جديدة مفتوحة
    IN_PROGRESS = "in_progress"  # قيد العمل والمتابعة
    PENDING_CUSTOMER = "pending_customer"  # بانتظار رد العميل (إيقاف مؤقت للـ SLA)
    ON_HOLD = "on_hold"  # معلقة بانتظار طرف ثالث (إيقاف وقت عمل الموظف فقط)
    RESOLVED = "resolved"  # تم حل المشكلة
    CLOSED = "closed"  # أغلقت نهائياً


class TicketPriority(str, enum.Enum):
    """Ticket priority levels governing SLA deadlines."""

    LOW = "low"  # أولوية منخفضة
    MEDIUM = "medium"  # أولوية عادية
    HIGH = "high"  # أولوية عالية
    URGENT = "urgent"  # طارئة جداً


class Ticket(Base, TimestampMixin, SoftDeleteMixin):
    """
    Support ticket, complaint, and customer request table (lean core model).
    Tracks SLA deadlines and countdown timers; embeddings are isolated in
    `ticket_embeddings` to keep everyday queries lightweight.
    """

    __tablename__ = "tickets"
    __table_args__ = (
        Index(
            "idx_tickets_subject_trgm",
            "subject",
            postgresql_using="gin",
            postgresql_ops={"subject": "gin_trgm_ops"},
        ),
        CheckConstraint(
            "LOWER(status::text) NOT IN ('pending', 'pending_customer', 'on_hold') OR sla_paused_at IS NOT NULL",
            name="chk_tickets_pending_requires_pause_timestamp",
        ),
    )

    parent_ticket_id: Mapped[int | None] = mapped_column(
        ForeignKey("tickets.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="معرف التذكرة الأصلية عند إنشاء تذكرة متابعة مرتبطة (Linked Follow-up Ticket)",
    )

    contact_id: Mapped[int] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    deal_id: Mapped[int | None] = mapped_column(
        ForeignKey("deals.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="معرف الصفقة المرتبطة بالتذكرة (تسليم / تنفيذ / عقد)",
    )
    assigned_to_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    subject: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        index=True,
    )
    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    status: Mapped[TicketStatus] = mapped_column(
        SQLEnum(TicketStatus, native_enum=False, length=30),
        default=TicketStatus.OPEN,
        server_default=TicketStatus.OPEN.value,
        nullable=False,
        index=True,
    )
    priority: Mapped[TicketPriority] = mapped_column(
        SQLEnum(TicketPriority, native_enum=False, length=30),
        default=TicketPriority.MEDIUM,
        server_default=TicketPriority.MEDIUM.value,
        nullable=False,
        index=True,
    )
    version_id: Mapped[int] = mapped_column(
        Integer,
        default=1,
        server_default="1",
        nullable=False,
        comment="عداد القفل التفاؤلي لمنع مسح تعديلات الزميل المتزامنة",
    )
    sla_deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
        comment="الموعد النهائي للرد أو الحل حسب اتفاقية مستوى الخدمة SLA",
    )
    first_responded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="تاريخ ووقت أول رد من موظف الدعم على التذكرة",
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="تاريخ ووقت حل التذكرة الفعلي بالثانية",
    )
    is_sla_breached: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        nullable=False,
        index=True,
        comment="مؤشر يحدد هل خرقت التذكرة مهلة الـ SLA المحددة",
    )
    sla_paused_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="تاريخ ووقت إيقاف مؤقت الـ SLA عند انتظار رد العميل",
    )
    total_paused_seconds: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False,
        comment="إجمالي ثواني العمل الرسمية التي توقفتها التذكرة في حالة الانتظار",
    )

    # العلاقات (تحميل مسبق ذكي لمنع استعلامات N+1)
    contact: Mapped["Contact"] = relationship(
        "Contact",
        back_populates="tickets",
        lazy="selectin",
    )
    deal: Mapped["Deal | None"] = relationship(
        "Deal",
        lazy="selectin",
    )
    assigned_to: Mapped["User | None"] = relationship(
        "User",
        lazy="selectin",
    )
    embedding_record: Mapped["TicketEmbedding | None"] = relationship(
        "TicketEmbedding",
        back_populates="ticket",
        uselist=False,
        cascade="all, delete-orphan",
    )
    parent_ticket: Mapped["Ticket | None"] = relationship(
        "Ticket",
        remote_side="Ticket.id",
        foreign_keys=[parent_ticket_id],
    )
    comments: Mapped[list["TicketComment"]] = relationship(
        "TicketComment",
        back_populates="ticket",
        cascade="all, delete-orphan",
        order_by="TicketComment.created_at.asc()",
    )

    @property
    def contact_name(self) -> str | None:
        if _is_relationship_loaded(self, "contact") and self.contact:
            return self.contact.name
        return None

    @property
    def assigned_to_name(self) -> str | None:
        if _is_relationship_loaded(self, "assigned_to") and self.assigned_to:
            return self.assigned_to.full_name or self.assigned_to.email
        return None

    # المرادفات للتوافقية مع المساعد الذكي وواجهات البحث ومسار العمل
    title = synonym("subject")
    assigned_to_id = synonym("assigned_to_user_id")
    sla_due_at = synonym("sla_deadline")

    @property
    def is_terminal(self) -> bool:
        """Return True if the ticket is in a terminal state requiring no immediate action."""
        st = (
            self.status.value if hasattr(self.status, "value") else str(self.status or "")
        ).lower()
        return st in {"resolved", "closed", "cancelled"}

    @property
    def is_paused(self) -> bool:
        """Return True if the ticket SLA timer is paused (awaiting customer or third party)."""
        st = (
            self.status.value if hasattr(self.status, "value") else str(self.status or "")
        ).lower()
        return st in {"pending_customer", "pending", "on_hold"} or self.sla_paused_at is not None

    @property
    def is_overdue(self) -> bool:
        """Check SLA breach in UTC, excluding terminal/paused tickets while preserving prior breaches."""
        if self.is_terminal:
            return False
        if bool(self.is_sla_breached):
            return True
        if self.is_paused or not self.sla_deadline:
            return False
        from datetime import UTC, date

        now = datetime.now(UTC)
        target = self.sla_deadline
        if isinstance(target, datetime):
            if target.tzinfo is None:
                target = target.replace(tzinfo=UTC)
            return target < now
        if isinstance(target, date):
            return target < now.date()
        return False

    @property
    def show_emergency_badge(self) -> bool:
        """Show the emergency badge only on non-terminal urgent/high-priority or breached tickets."""
        if self.is_terminal:
            return False
        pr = (
            self.priority.value if hasattr(self.priority, "value") else str(self.priority or "")
        ).lower()
        return pr in {"urgent", "critical", "high"} or self.is_sla_breached

    @property
    def due_date(self) -> datetime | None:
        """Alias property for backward compatibility with `due_date` callers."""
        return self.sla_deadline

    @property
    def remaining_sla_seconds(self) -> int:
        """Return effective remaining SLA seconds (frozen while paused to prevent timer decay)."""
        if not self.sla_deadline or self.is_terminal:
            return 0
        from datetime import UTC

        ref_time = datetime.now(UTC)
        if self.is_paused and self.sla_paused_at:
            ref_time = (
                self.sla_paused_at
                if self.sla_paused_at.tzinfo
                else self.sla_paused_at.replace(tzinfo=UTC)
            )
        deadline = (
            self.sla_deadline if self.sla_deadline.tzinfo else self.sla_deadline.replace(tzinfo=UTC)
        )
        diff = int((deadline - ref_time).total_seconds())
        return diff

    def __repr__(self) -> str:
        status_val = self.status.value if self.status else "none"
        return f"<Ticket id={self.id} subject='{self.subject}' status={status_val}>"


class TicketComment(Base, TimestampMixin):
    """
    Ticket reply and comment log:
    - Supports customer-facing public replies.
    - Supports internal private notes visible only to staff.
    """

    __tablename__ = "ticket_comments"

    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="معرف التذكرة المرتبطة",
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="المستخدم/الموظف صاحب الرد",
    )
    content: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="نص الرد أو الملاحظة الداخلية",
    )
    is_internal: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        nullable=False,
        index=True,
        comment="هل هو تعليق داخلي سري للموظفين فقط أم رد مرئي للعميل",
    )

    # العلاقات
    ticket: Mapped["Ticket"] = relationship(
        "Ticket",
        back_populates="comments",
    )
    user: Mapped["User | None"] = relationship(
        "User",
        lazy="selectin",
    )

    @property
    def user_name(self) -> str | None:
        if self.user:
            return self.user.full_name or self.user.email
        return None

    def __repr__(self) -> str:
        return (
            f"<TicketComment id={self.id} ticket_id={self.ticket_id} internal={self.is_internal}>"
        )


class TicketEmbedding(Base, TimestampMixin):
    """
    Vector embedding table for support tickets (vertical partitioning).
    Isolated from the core `tickets` table to avoid memory overhead in daily operations;
    used exclusively for duplicate detection, semantic search, and solution matching.
    """

    __tablename__ = "ticket_embeddings"
    __table_args__ = (
        Index(
            "idx_ticket_embeddings_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
        comment="معرف التذكرة المرتبطة بهذا المتجه (1-to-1)",
    )
    embedding: Mapped[list[float]] = mapped_column(
        Vector(384),
        nullable=False,
        comment="التضمين اللغوي لعنوان وتفاصيل التذكرة عبر multilingual-e5-small (384 أبعاد)",
    )

    # العلاقات
    ticket: Mapped["Ticket"] = relationship(
        "Ticket",
        back_populates="embedding_record",
    )

    def __repr__(self) -> str:
        return f"<TicketEmbedding id={self.id} ticket_id={self.ticket_id}>"
