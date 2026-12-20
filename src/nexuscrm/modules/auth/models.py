import enum
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Integer, Numeric, String, text
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from nexuscrm.core.base_models import TimestampMixin
from nexuscrm.core.database import Base

if TYPE_CHECKING:
    from nexuscrm.modules.contacts.models import Contact
    from nexuscrm.modules.pipeline.models import Deal
    from nexuscrm.modules.tickets.models import Ticket


class UserRole(str, enum.Enum):
    """System user roles and permission levels."""

    ROOT = "root"
    ADMIN = "admin"
    AGENT = "agent"
    VIEWER = "viewer"


class User(Base, TimestampMixin):
    """Database model for system users and staff members."""

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        index=True,
        nullable=False,
    )
    hashed_password: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    full_name: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )
    avatar_url: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )
    role: Mapped[UserRole] = mapped_column(
        SQLEnum(UserRole, native_enum=False, length=20),
        default=UserRole.AGENT,
        server_default=UserRole.AGENT.value,
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default="true",
        nullable=False,
    )
    phone: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
    )
    timezone: Mapped[str] = mapped_column(
        String(64),
        default="Africa/Cairo",
        server_default="'Africa/Cairo'",
        nullable=False,
    )
    telegram_chat_id: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
    )
    token_version: Mapped[int] = mapped_column(
        Integer,
        default=1,
        server_default="1",
        nullable=False,
    )
    monthly_quota: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        default=Decimal("0.0"),
        server_default="0",
        nullable=False,
    )

    # المصادقة الثنائية (2FA / TOTP)
    totp_secret: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    is_2fa_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        nullable=False,
    )
    backup_codes: Mapped[list[str]] = mapped_column(
        JSONB,
        default=list,
        server_default=text("'[]'::jsonb"),
        nullable=False,
    )

    # العلاقات (يُحظر lazy="selectin" على التجمعات لمنع تضخم الاستعلامات عند تحميل current_user)
    assigned_deals: Mapped[list["Deal"]] = relationship(
        "Deal",
        back_populates="assigned_to",
    )
    owned_contacts: Mapped[list["Contact"]] = relationship(
        "Contact",
        back_populates="owner",
        foreign_keys="Contact.owner_id",
    )
    assigned_tickets: Mapped[list["Ticket"]] = relationship(
        "Ticket",
        back_populates="assigned_to",
    )
