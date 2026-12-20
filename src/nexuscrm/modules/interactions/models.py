import enum
from typing import TYPE_CHECKING, Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import Enum as SQLEnum
from sqlalchemy import ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from nexuscrm.core.base_models import SoftDeleteMixin, TimestampMixin
from nexuscrm.core.database import Base

if TYPE_CHECKING:
    from nexuscrm.modules.auth.models import User
    from nexuscrm.modules.contacts.models import Contact


class InteractionChannel(str, enum.Enum):
    """Communication channels and sources for conversations and interactions."""

    WHATSAPP = "whatsapp"
    PHONE = "phone"
    EMAIL = "email"
    MEETING = "meeting"
    NOTES = "notes"
    TELEGRAM = "telegram"
    OTHER = "other"


class Interaction(Base, TimestampMixin, SoftDeleteMixin):
    """
    Lightweight customer interactions and conversations table without heavy vector columns.
    Stores the raw conversation text and AI-extracted structured data (JSONB).
    The embedding vector is isolated in a separate table (`interaction_embeddings`) to minimize memory usage.
    """

    __tablename__ = "interactions"
    __table_args__ = (
        Index(
            "idx_interactions_raw_text_trgm",
            "raw_text",
            postgresql_using="gin",
            postgresql_ops={"raw_text": "gin_trgm_ops"},
        ),
    )

    contact_id: Mapped[int] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="معرف المستخدم الذي سجل التفاعل",
    )
    channel: Mapped[InteractionChannel] = mapped_column(
        SQLEnum(InteractionChannel, native_enum=False, length=30),
        default=InteractionChannel.WHATSAPP,
        server_default=InteractionChannel.WHATSAPP.value,
        nullable=False,
    )
    summary: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="عنوان أو ملخص سريع للتفاعل",
    )
    raw_text: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="النص الأصلي الكامل للمحادثة أو الملاحظة كما أُدخلت",
    )
    extracted_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB,
        nullable=True,
        comment="البيانات المستخرجة آلياً بواسطة الذكاء الاصطناعي (JSON)",
    )
    normalized_msa_summary: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="ملخص LLM بالفصحى لتحسين جودة ILIKE + HNSW الدلالي",
    )
    ai_sentiment: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
        index=True,
        comment="positive / negative / neutral / hesitant / angry",
    )

    # العلاقات
    contact: Mapped["Contact"] = relationship(
        "Contact",
        back_populates="interactions",
    )
    user: Mapped["User | None"] = relationship(
        "User",
        foreign_keys=[user_id],
        lazy="selectin",
    )
    embedding_record: Mapped["InteractionEmbedding | None"] = relationship(
        "InteractionEmbedding",
        back_populates="interaction",
        uselist=False,
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        channel_val = self.channel.value if self.channel else "none"
        return f"<Interaction id={self.id} contact_id={self.contact_id} channel={channel_val}>"


class InteractionEmbedding(Base, TimestampMixin):
    """
    Vertically partitioned embedding vectors table for interactions.
    Isolated from the main interactions table to avoid bloating memory/cache in routine queries.
    Used exclusively for semantic search queries.
    """

    __tablename__ = "interaction_embeddings"
    __table_args__ = (
        Index(
            "idx_interaction_embeddings_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    interaction_id: Mapped[int] = mapped_column(
        ForeignKey("interactions.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
        comment="معرف التفاعل المرتبط بهذا المتجه (1-to-1)",
    )
    embedding: Mapped[list[float]] = mapped_column(
        Vector(384),
        nullable=False,
        comment="التضمين اللغوي للنص عبر multilingual-e5-small (384 أبعاد) للبحث الدلالي",
    )

    # العلاقات
    interaction: Mapped["Interaction"] = relationship(
        "Interaction",
        back_populates="embedding_record",
    )

    def __repr__(self) -> str:
        return f"<InteractionEmbedding id={self.id} interaction_id={self.interaction_id}>"
