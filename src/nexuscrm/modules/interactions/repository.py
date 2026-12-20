from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from nexuscrm.core.repository import BaseRepository
from nexuscrm.modules.interactions.models import Interaction, InteractionChannel


class InteractionRepository(BaseRepository[Interaction]):
    """Repository for customer interactions, notes, and activity logs."""

    def __init__(self):
        super().__init__(Interaction)

    async def get_by_id(
        self,
        db: AsyncSession,
        interaction_id: int,
        include_deleted: bool = False,
    ) -> Interaction | None:
        """Fetch an interaction by ID with its associated user preloaded."""
        stmt = (
            select(Interaction)
            .options(selectinload(Interaction.user))
            .where(Interaction.id == interaction_id)
        )
        if not include_deleted:
            stmt = stmt.where(Interaction.is_deleted.is_(False))
        result = await db.execute(stmt)
        return result.scalars().first()

    async def get_by_contact_id(
        self,
        db: AsyncSession,
        contact_id: int,
        include_deleted: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[Interaction]:
        """
        Fetch a contact's interaction history ordered from newest to oldest (timeline order).
        """
        stmt = (
            select(Interaction)
            .options(selectinload(Interaction.user))
            .where(Interaction.contact_id == contact_id)
        )
        if not include_deleted:
            stmt = stmt.where(Interaction.is_deleted.is_(False))

        stmt = stmt.order_by(Interaction.created_at.desc()).offset(offset).limit(limit)
        result = await db.execute(stmt)
        return result.scalars().all()

    async def create_interaction(
        self,
        db: AsyncSession,
        contact_id: int,
        channel: InteractionChannel,
        raw_text: str,
        user_id: int | None = None,
        summary: str | None = None,
    ) -> Interaction:
        """Create and persist a new interaction in the database."""
        interaction = Interaction(
            contact_id=contact_id,
            user_id=user_id,
            channel=channel,
            summary=summary.strip() if summary else None,
            raw_text=raw_text.strip(),
        )
        db.add(interaction)
        await db.commit()
        await db.refresh(interaction)

        # إعادة تحميل المستخدم المرتبط
        return await self.get_by_id(db, interaction.id) or interaction

    async def soft_delete_interaction(
        self,
        db: AsyncSession,
        interaction_id: int,
    ) -> bool:
        """Soft-delete an interaction by moving it to the trash."""
        interaction = await self.get_by_id(db, interaction_id)
        if not interaction or interaction.is_deleted:
            return False

        interaction.soft_delete()
        await db.commit()
        return True

    async def count_by_contact(
        self,
        db: AsyncSession,
        contact_id: int,
    ) -> int:
        """Count active (non-deleted) interactions for a contact."""
        stmt = (
            select(func.count(Interaction.id))
            .where(Interaction.contact_id == contact_id)
            .where(Interaction.is_deleted.is_(False))
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none() or 0


interaction_repo = InteractionRepository()
interaction_repository = interaction_repo
