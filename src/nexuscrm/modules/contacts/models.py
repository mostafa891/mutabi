import enum
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, ForeignKey, Index, String, Text, inspect, text
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.mutable import MutableDict
from sqlalchemy.orm import Mapped, mapped_column, relationship

from nexuscrm.core.base_models import SoftDeleteMixin, TimestampMixin
from nexuscrm.core.database import Base

if TYPE_CHECKING:
    from nexuscrm.modules.auth.models import User
    from nexuscrm.modules.interactions.models import Interaction
    from nexuscrm.modules.pipeline.models import Deal
    from nexuscrm.modules.tickets.models import Ticket


def _is_relationship_loaded(instance: Any, attr_name: str) -> bool:
    """Check whether a relationship is already loaded to prevent MissingGreenlet in async mode."""
    try:
        ins = inspect(instance)
        return attr_name not in ins.unloaded
    except Exception:
        return True


def _enum_val_lower(val: Any) -> str:
    """Safely extract a lowercase string value from either an Enum or a plain string."""
    if hasattr(val, "value"):
        return str(val.value).lower()
    return str(val or "").lower()


class ContactLifecycleStatus(str, enum.Enum):
    """Institutional contact lifecycle status."""

    LEAD = "lead"  # عميل محتمل لم يشترِ بعد
    ACTIVE_CUSTOMER = "active_customer"  # عميل نشط لديه صفقة رابحة على الأقل
    CHURNED = "churned"  # عميل خامل أو توقف التعامل معه


class ContactStage(str, enum.Enum):
    """Contact stages in the sales pipeline (Kanban stages)."""

    LEAD = "lead"  # عميل محتمل جديد
    QUALIFIED = "qualified"  # مؤهل
    PROPOSAL = "proposal"  # تم إرسال العرض
    NEGOTIATION = "negotiation"  # مفاوضات
    WON = "won"  # صفقة ناجحة
    LOST = "lost"  # صفقة خاسرة


class ContactSource(str, enum.Enum):
    """Acquisition source of a contact."""

    MANUAL = "manual"
    WHATSAPP = "whatsapp"
    EMAIL = "email"
    PHONE = "phone"
    WEBSITE = "website"


class CustomerHealthCategory(str, enum.Enum):
    """Institutional relationship health classification for a contact."""

    GOLDEN = "golden"  # عميل ذهبي: LTV مرتفع وصفر تذاكر SLA مخترقة
    AT_RISK = "at_risk"  # عميل في خطر: صفقات نشطة كبيرة ولديه تذاكر دعم متأخرة عن الـ SLA
    DRAINING = "draining"  # عميل مستنزف: استهلاك دعم فني مرتفع دون عائد مالي
    STANDARD = "standard"  # عميل قياسي في طور النمو


class Contact(Base, TimestampMixin, SoftDeleteMixin):
    """Contacts and customers table."""

    __tablename__ = "contacts"
    __table_args__ = (
        Index(
            "ix_contacts_custom_fields",
            "custom_fields",
            postgresql_using="gin",
            postgresql_ops={"custom_fields": "jsonb_path_ops"},
        ),
        Index(
            "idx_contacts_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
        Index(
            "idx_contacts_notes_trgm",
            "notes",
            postgresql_using="gin",
            postgresql_ops={"notes": "gin_trgm_ops"},
        ),
        Index(
            "uq_contacts_phone_active",
            "phone",
            unique=True,
            postgresql_where=text("is_deleted IS FALSE AND phone IS NOT NULL"),
        ),
        Index(
            "uq_contacts_email_active",
            "email",
            unique=True,
            postgresql_where=text("is_deleted IS FALSE AND email IS NOT NULL"),
        ),
    )

    name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
        index=True,
    )
    phone: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
        index=True,
    )
    email: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        index=True,
    )
    stage: Mapped[ContactStage] = mapped_column(
        SQLEnum(ContactStage, native_enum=False, length=30),
        default=ContactStage.LEAD,
        server_default=ContactStage.LEAD.value,
        nullable=False,
        index=True,
    )
    source: Mapped[ContactSource] = mapped_column(
        SQLEnum(ContactSource, native_enum=False, length=30),
        default=ContactSource.MANUAL,
        server_default=ContactSource.MANUAL.value,
        nullable=False,
    )
    notes: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    company: Mapped[str | None] = mapped_column(
        String(150),
        nullable=True,
        index=True,
    )
    job_title: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )
    owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    priority: Mapped[str] = mapped_column(
        String(20),
        default="medium",
        server_default="medium",
        nullable=False,
    )
    last_contacted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    custom_fields: Mapped[dict[str, Any]] = mapped_column(
        MutableDict.as_mutable(JSONB),
        default=dict,
        server_default="{}",
        nullable=False,
    )

    # العلاقات
    owner: Mapped["User | None"] = relationship(
        "User",
        foreign_keys=[owner_id],
        lazy="selectin",
    )
    deals: Mapped[list["Deal"]] = relationship(
        "Deal",
        back_populates="contact",
        cascade="all, delete-orphan",
    )
    interactions: Mapped[list["Interaction"]] = relationship(
        "Interaction",
        back_populates="contact",
        cascade="all, delete-orphan",
    )
    tickets: Mapped[list["Ticket"]] = relationship(
        "Ticket",
        back_populates="contact",
        cascade="all, delete-orphan",
    )
    embedding_record: Mapped["ContactEmbedding | None"] = relationship(
        "ContactEmbedding",
        back_populates="contact",
        uselist=False,
        cascade="all, delete-orphan",
    )

    @property
    def lifecycle_status(self) -> ContactLifecycleStatus:
        """Dynamically computed contact lifecycle status derived from recorded deals."""
        if hasattr(self, "_lifecycle_status") and self._lifecycle_status is not None:
            return self._lifecycle_status
        # إذا كان لديه صفقة WON واحدة على الأقل -> ACTIVE_CUSTOMER
        if _is_relationship_loaded(self, "deals") and self.deals:
            has_won = any(
                not getattr(d, "is_deleted", False)
                and _enum_val_lower(getattr(d, "stage", "")) == "won"
                for d in self.deals
            )
            if has_won:
                return ContactLifecycleStatus.ACTIVE_CUSTOMER
        if getattr(self, "stage", None) in (ContactStage.WON, "won"):
            return ContactLifecycleStatus.ACTIVE_CUSTOMER
        return ContactLifecycleStatus.LEAD

    @property
    def active_deals(self) -> list["Deal"]:
        """Active deals for the contact (non-deleted and not closed as lost)."""
        if not _is_relationship_loaded(self, "deals") or not self.deals:
            return []
        return [
            d
            for d in self.deals
            if not getattr(d, "is_deleted", False)
            and _enum_val_lower(getattr(d, "stage", "")) != "lost"
        ]

    @property
    def total_deals_value(self) -> Decimal:
        """Total monetary value of active and won deals (excluding lost deals)."""
        if hasattr(self, "_total_deals_value") and self._total_deals_value is not None:
            return self._total_deals_value
        if _is_relationship_loaded(self, "deals") and self.deals:
            return sum(
                (
                    d.value
                    for d in self.deals
                    if not getattr(d, "is_deleted", False)
                    and _enum_val_lower(getattr(d, "stage", "")) != "lost"
                ),
                Decimal("0.00"),
            )
        return Decimal("0.00")

    @property
    def won_deals_value(self) -> Decimal:
        """Total monetary value of won deals only (actual lifetime value / LTV)."""
        if hasattr(self, "_won_deals_value") and self._won_deals_value is not None:
            return self._won_deals_value
        if _is_relationship_loaded(self, "deals") and self.deals:
            return sum(
                (
                    d.value
                    for d in self.deals
                    if not getattr(d, "is_deleted", False)
                    and _enum_val_lower(getattr(d, "stage", "")) == "won"
                ),
                Decimal("0.00"),
            )
        return Decimal("0.00")

    @property
    def active_deals_count(self) -> int:
        """Total count of active (non-deleted, non-lost) deals."""
        if hasattr(self, "_active_deals_count") and self._active_deals_count is not None:
            return self._active_deals_count
        if _is_relationship_loaded(self, "deals") and self.deals:
            return sum(
                1
                for d in self.deals
                if not getattr(d, "is_deleted", False)
                and _enum_val_lower(getattr(d, "stage", "")) != "lost"
            )
        return 0

    @property
    def health_score(self) -> int:
        """
        Lead Health Score (0 to 100) measuring profile completeness and engagement:
        - Profile completeness (35 pts)
        - Deal volume and activity (30 pts)
        - Contact recency (20 pts)
        - Priority and pipeline indicators (15 pts)
        """
        score = 0
        if self.name:
            score += 10
        if self.phone:
            score += 10
        if self.email:
            score += 10
        if self.company:
            score += 3
        if self.job_title:
            score += 2

        deals_val = self.total_deals_value
        if deals_val > Decimal("50000"):
            score += 30
        elif deals_val > Decimal("10000"):
            score += 20
        elif deals_val > Decimal("0"):
            score += 15
        elif self.stage in (
            ContactStage.QUALIFIED,
            ContactStage.PROPOSAL,
            ContactStage.NEGOTIATION,
        ):
            score += 10

        from datetime import datetime

        now = datetime.now(UTC)
        last_c = self.last_contacted_at
        if last_c:
            if last_c.tzinfo is None:
                last_c = last_c.replace(tzinfo=UTC)
            days = (now - last_c).days
            if days <= 7:
                score += 20
            elif days <= 30:
                score += 12
            elif days <= 60:
                score += 5
        else:
            created = self.created_at
            if created:
                if created.tzinfo is None:
                    created = created.replace(tzinfo=UTC)
                if (now - created).days <= 14:
                    score += 10

        if self.priority == "high":
            score += 15
        elif self.priority == "medium":
            score += 10
        else:
            score += 5

        return min(100, max(0, score))

    @property
    def customer_health(self) -> dict[str, Any]:
        """
        Strategic customer relationship health indicator comparing total deal value (LTV)
        against support ticket load and SLA breaches:
        - GOLDEN: total deals >= 50,000 SAR and zero open SLA-breached tickets.
        - AT_RISK: active deals >= 20,000 SAR (or open active deals) with open SLA-breached tickets.
        - DRAINING: total deals < 5,000 SAR while consuming >= 5 support tickets.
        - STANDARD: normal growing accounts.
        """
        total_val = self.total_deals_value

        # حساب التذاكر المفتوحة والمخترقة للـ SLA بأمان
        if _is_relationship_loaded(self, "tickets") and self.tickets:
            open_tickets = [t for t in self.tickets if not getattr(t, "is_deleted", False)]
        else:
            open_tickets = []
        breached_open_tickets = [
            t
            for t in open_tickets
            if getattr(t, "is_sla_breached", False)
            and _enum_val_lower(getattr(t, "status", "")) not in ("resolved", "closed", "cancelled")
        ]

        if total_val >= Decimal("50000") and len(breached_open_tickets) == 0:
            return {
                "status": CustomerHealthCategory.GOLDEN,
                "code": "golden",
                "label": "عميل ذهبي",
                "badge_class": "bg-amber-500/10 text-amber-500 border border-amber-500/20",
                "dot_class": "bg-amber-500",
                "description": "إيرادات عالية ومشاكل دعم نادرة (LTV ممتاز)",
                "alert": None,
            }

        if len(breached_open_tickets) > 0 and (
            total_val >= Decimal("20000") or self.active_deals_count > 0
        ):
            return {
                "status": CustomerHealthCategory.AT_RISK,
                "code": "at_risk",
                "label": "عميل في خطر",
                "badge_class": "bg-error/10 text-error border border-error/20",
                "dot_class": "bg-error animate-pulse",
                "description": f"صفقات نشطة مع {len(breached_open_tickets)} تذكرة متأخرة عن الـ SLA",
                "alert": "تنبيه للإدارة: تدخل فوري مطلوب لحماية العميل من التسرب",
            }

        if total_val < Decimal("5000") and len(open_tickets) >= 5:
            return {
                "status": CustomerHealthCategory.DRAINING,
                "code": "draining",
                "label": "عميل مستنزف",
                "badge_class": "bg-base-content/10 text-base-content/70 border border-base-content/20",
                "dot_class": "bg-base-content/50",
                "description": f"استهلاك دعم فني مرتفع ({len(open_tickets)} تذكرة) دون عائد مالي كافٍ",
                "alert": None,
            }

        return {
            "status": CustomerHealthCategory.STANDARD,
            "code": "standard",
            "label": "عميل قياسي",
            "badge_class": "bg-info/10 text-info border border-info/20",
            "dot_class": "bg-info",
            "description": "علاقة تجارية مستقرة في طور النمو",
            "alert": None,
        }


class ContactEmbedding(Base, TimestampMixin):
    """
    Vertically partitioned embedding vectors table for contacts.
    Isolated to reduce memory usage and indexed with HNSW for fast semantic search.
    """

    __tablename__ = "contact_embeddings"
    __table_args__ = (
        Index(
            "idx_contact_embeddings_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    contact_id: Mapped[int] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
        comment="معرف العميل المرتبط بهذا المتجه (1-to-1)",
    )
    embedding: Mapped[list[float]] = mapped_column(
        Vector(384),
        nullable=False,
        comment="التضمين اللغوي لبيانات العميل واهتماماته وملاحظاته (384 أبعاد)",
    )

    # العلاقات
    contact: Mapped["Contact"] = relationship(
        "Contact",
        back_populates="embedding_record",
    )

    def __repr__(self) -> str:
        return f"<ContactEmbedding id={self.id} contact_id={self.contact_id}>"
