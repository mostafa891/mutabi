from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Identity, func
from sqlalchemy.orm import Mapped, mapped_column


class TimestampMixin:
    """Mixin providing `id`, `created_at`, and `updated_at` columns for database tables."""

    id: Mapped[int] = mapped_column(Identity(start=1, increment=1), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class SoftDeleteMixin:
    """Mixin providing soft-delete tracking (`is_deleted` and `deleted_at`)."""

    is_deleted: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        nullable=False,
        index=True,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    def soft_delete(self) -> None:
        """Mark the record as soft-deleted and record the UTC deletion timestamp."""
        self.is_deleted = True
        self.deleted_at = datetime.now(UTC)

    def restore(self) -> None:
        """Restore a soft-deleted record by clearing its deletion flag and timestamp."""
        self.is_deleted = False
        self.deleted_at = None
