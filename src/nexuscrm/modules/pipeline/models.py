import enum
import math
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    and_,
    case,
    func,
    inspect,
    or_,
)
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.ext.mutable import MutableDict
from sqlalchemy.orm import Mapped, mapped_column, relationship, synonym

from nexuscrm.core.base_models import SoftDeleteMixin, TimestampMixin
from nexuscrm.core.database import Base


def _is_relationship_loaded(instance: Any, attr_name: str) -> bool:
    """Check whether a relationship is already loaded to avoid MissingGreenlet in async mode."""
    try:
        return attr_name not in inspect(instance).unloaded
    except Exception:
        return True


class DealStage(str, enum.Enum):
    """Sales pipeline Kanban stages for deals."""

    LEAD = "lead"  # عميل محتمل جديد
    QUALIFIED = "qualified"  # مؤهل
    PROPOSAL = "proposal"  # تم إرسال العرض
    NEGOTIATION = "negotiation"  # مفاوضات
    WON = "won"  # صفقة ناجحة
    LOST = "lost"  # صفقة خاسرة


# اسم بديل للتوافقية العكسية
ContactStage = DealStage

if TYPE_CHECKING:
    from nexuscrm.modules.auth.models import User
    from nexuscrm.modules.contacts.models import Contact


class Deal(Base, TimestampMixin, SoftDeleteMixin):
    """
    Deals / Opportunities table.
    Links each deal to a contact and sales assignee, tracking monetary value and Kanban stage.
    """

    __tablename__ = "deals"
    __table_args__ = (
        Index(
            "ix_deals_custom_fields",
            "custom_fields",
            postgresql_using="gin",
            postgresql_ops={"custom_fields": "jsonb_path_ops"},
        ),
        CheckConstraint(
            "LOWER(stage::text) != 'won' OR value > 0", name="chk_deals_won_positive_value"
        ),
        CheckConstraint(
            "LOWER(stage::text) != 'lost' OR (lost_reason IS NOT NULL AND length(btrim(lost_reason::text)) >= 3)",
            name="chk_deals_lost_requires_reason",
        ),
    )

    title: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        index=True,
    )
    reference_id: Mapped[str | None] = mapped_column(
        String(30),
        unique=True,
        index=True,
        nullable=True,
    )
    value: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        default=Decimal("0.00"),
        server_default="0.00",
        nullable=False,
    )
    currency: Mapped[str] = mapped_column(
        String(3),
        default="SAR",
        server_default="SAR",
        nullable=False,
    )
    exchange_rate_to_base: Mapped[Decimal] = mapped_column(
        Numeric(12, 6),
        default=Decimal("1.000000"),
        server_default="1.000000",
        nullable=False,
        comment="سعر الصرف المثبت للعملة الأساسية لحظة إغلاق الصفقة (Dated Exchange Rate Snapshot)",
    )
    stage: Mapped[ContactStage] = mapped_column(
        SQLEnum(ContactStage, native_enum=False, length=30),
        default=ContactStage.LEAD,
        server_default=ContactStage.LEAD.value,
        nullable=False,
        index=True,
    )
    probability: Mapped[int] = mapped_column(
        Integer,
        default=50,
        server_default="50",
        nullable=False,
    )
    expected_close_date: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )
    next_action_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
        index=True,
    )
    notes: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    lost_reason: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )
    ai_detected_loss_reason: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )
    contact_id: Mapped[int] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    assigned_to_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    owner_id = synonym("assigned_to_user_id")
    stage_entered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
        index=True,
        comment="وقت دخول الصفقة إلى مرحلتها الحالية لحساب الركود بدقة دون التأثر بتحديث الملاحظات",
    )
    version_id: Mapped[int] = mapped_column(
        Integer,
        default=1,
        server_default="1",
        nullable=False,
        comment="عداد القفل التفاؤلي لمنع مسح تعديلات الزميل المتزامنة",
    )
    loss_reason = synonym("lost_reason")
    custom_fields: Mapped[dict[str, Any]] = mapped_column(
        MutableDict.as_mutable(JSONB),
        default=dict,
        server_default="{}",
        nullable=False,
    )

    # العلاقات
    contact: Mapped["Contact"] = relationship(
        "Contact",
        back_populates="deals",
        lazy="selectin",
    )
    assigned_to: Mapped["User | None"] = relationship(
        "User",
        back_populates="assigned_deals",
        lazy="selectin",
    )
    embedding_record: Mapped["DealEmbedding | None"] = relationship(
        "DealEmbedding",
        back_populates="deal",
        uselist=False,
        cascade="all, delete-orphan",
    )

    @property
    def weighted_value(self) -> Decimal:
        """Probability-weighted expected deal value (Value * Probability / 100)."""
        val = self.value or Decimal("0")
        prob = self.probability if self.probability is not None else 0
        return (val * Decimal(str(prob)) / Decimal("100")).quantize(Decimal("1"))

    @hybrid_property
    def is_rotting(self) -> bool:
        """
        Detect rotting deals:
        A deal is considered rotting if it is active and has exceeded its stage
        inactivity threshold or passed its scheduled next_action_at without an update.
        """
        if getattr(self, "is_deleted", False):
            return False
        stage_str = (
            self.stage.value.lower()
            if hasattr(self.stage, "value")
            else str(getattr(self, "stage", "")).lower()
        )
        if stage_str in ("won", "lost"):
            return False

        now = datetime.now(UTC)

        # 1. فحص تجاوز موعد المتابعة القادم
        if self.next_action_at:
            act = self.next_action_at
            if act.tzinfo is None:
                act = act.replace(tzinfo=UTC)
            if act < now:
                return True

        # 2. فحص ركود المرحلة الحالية
        last_act = (
            getattr(self, "stage_entered_at", None)
            or self.updated_at
            or getattr(self, "created_at", None)
        )
        if last_act:
            if last_act.tzinfo is None:
                last_act = last_act.replace(tzinfo=UTC)
            days_in_stage = (now - last_act).days
            stage_limits = {
                "lead": 7,
                "qualified": 14,
                "proposal": 21,
                "negotiation": 14,
            }
            limit = stage_limits.get(stage_str, 14)
            if days_in_stage >= limit:
                return True

        return False

    @is_rotting.expression
    def is_rotting(cls):
        """
        SQL expression equivalent for WHERE and ORDER BY filtering in PostgreSQL.
        """
        now = func.now()
        anchor = func.coalesce(cls.stage_entered_at, cls.updated_at, cls.created_at)
        age_days = func.extract("epoch", now - anchor) / 86400.0
        stage_str = func.lower(cls.stage)
        threshold_days = case(
            (stage_str == "lead", 7),
            (stage_str == "qualified", 14),
            (stage_str == "proposal", 21),
            (stage_str == "negotiation", 14),
            else_=14,
        )
        return and_(
            cls.is_deleted.is_(False),
            stage_str.notin_(["won", "lost"]),
            or_(
                and_(cls.next_action_at.is_not(None), cls.next_action_at < now),
                age_days >= threshold_days,
            ),
        )

    @property
    def effective_probability(self) -> int:
        """
        Compute win probability with exponential decay when a deal is rotting:
        P_effective = round(P_stage * exp(-0.05 * overdue_days)).
        Returns the base probability unchanged for non-overdue or closed deals.
        """
        base_prob = self.probability if self.probability is not None else 0
        if getattr(self, "is_deleted", False) or self.stage in (
            ContactStage.WON,
            ContactStage.LOST,
        ):
            return base_prob

        now = datetime.now(UTC)
        last_act = getattr(self, "stage_entered_at", None) or self.updated_at or self.created_at
        if not last_act:
            return base_prob

        if last_act.tzinfo is None:
            last_act = last_act.replace(tzinfo=UTC)

        days_in_stage = max(0, (now - last_act).days)
        stage_limits = {
            ContactStage.LEAD: 7,
            ContactStage.QUALIFIED: 14,
            ContactStage.PROPOSAL: 21,
            ContactStage.NEGOTIATION: 14,
        }
        limit = stage_limits.get(self.stage, 14)
        overdue_days = max(0, days_in_stage - limit)

        # فحص تجاوز موعد المتابعة القادم إن وجد
        if self.next_action_at:
            act = self.next_action_at
            if act.tzinfo is None:
                act = act.replace(tzinfo=UTC)
            if act < now:
                overdue_next_action_days = max(1, (now - act).days)
                overdue_days = max(overdue_days, overdue_next_action_days)

        if overdue_days <= 0:
            return base_prob

        decay_factor = math.exp(-0.05 * overdue_days)
        return max(1, min(100, int(round(base_prob * decay_factor))))

    @property
    def next_action_state(self) -> str:
        """Evaluate the Pipedrive-style follow-up traffic light badge aligned to local time."""
        if hasattr(self, "_next_action_state") and self._next_action_state:
            return str(self._next_action_state)
        from nexuscrm.core.market_parity_services import evaluate_deal_next_action_badge

        st_val = self.stage.value if hasattr(self.stage, "value") else str(self.stage)
        return evaluate_deal_next_action_badge(st_val, self.next_action_at)

    @next_action_state.setter
    def next_action_state(self, value: str) -> None:
        self._next_action_state = value

    @property
    def has_urgent_open_ticket(self) -> bool:
        """Cross-module radar: return True if the linked contact has an urgent or SLA-breached open ticket."""
        if hasattr(self, "_has_urgent_open_ticket") and self._has_urgent_open_ticket is not None:
            return bool(self._has_urgent_open_ticket)
        if (
            _is_relationship_loaded(self, "contact")
            and self.contact
            and _is_relationship_loaded(self.contact, "tickets")
            and self.contact.tickets
        ):
            from nexuscrm.modules.tickets.models import TicketPriority, TicketStatus

            return any(
                not t.is_deleted
                and t.status in (TicketStatus.OPEN, TicketStatus.IN_PROGRESS)
                and (t.priority == TicketPriority.URGENT or t.is_sla_breached)
                for t in self.contact.tickets
            )
        return False

    @has_urgent_open_ticket.setter
    def has_urgent_open_ticket(self, value: bool) -> None:
        self._has_urgent_open_ticket = value


class DealEmbedding(Base, TimestampMixin):
    """
    Deal vector embeddings table.
    Enables semantic search and similar-deal retrieval via pgvector (HNSW index),
    isolated from the deals table to keep standard queries lightweight.
    """

    __tablename__ = "deal_embeddings"
    __table_args__ = (
        Index(
            "idx_deal_embeddings_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    deal_id: Mapped[int] = mapped_column(
        ForeignKey("deals.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
        comment="معرف الصفقة المرتبطة بهذا المتجه (1-to-1)",
    )
    embedding: Mapped[list[float]] = mapped_column(
        Vector(384),
        nullable=False,
        comment="التضمين اللغوي لعنوان وتفاصيل الصفقة (384 أبعاد)",
    )

    # العلاقات
    deal: Mapped["Deal"] = relationship(
        "Deal",
        back_populates="embedding_record",
    )
