from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.i18n import LocalizedDict
from nexuscrm.modules.interactions.models import Interaction, InteractionChannel
from nexuscrm.modules.interactions.repository import (
    InteractionRepository,
    interaction_repo,
)
from nexuscrm.modules.interactions.schemas import InteractionCreate

CHANNEL_METADATA: dict[InteractionChannel, dict[str, Any]] = {
    InteractionChannel.PHONE: LocalizedDict(
        key_mappings={"title": "channel_phone"},
        defaults={
            "title": "مكالمة هاتفية",
            "badge": "badge-primary",
            "bg": "bg-primary/10",
            "text": "text-primary",
        },
    ),
    InteractionChannel.WHATSAPP: LocalizedDict(
        key_mappings={"title": "channel_whatsapp"},
        defaults={
            "title": "محادثة واتساب",
            "badge": "badge-success",
            "bg": "bg-success/10",
            "text": "text-success",
        },
    ),
    InteractionChannel.MEETING: LocalizedDict(
        key_mappings={"title": "channel_meeting"},
        defaults={
            "title": "اجتماع",
            "badge": "badge-warning",
            "bg": "bg-warning/10",
            "text": "text-warning",
        },
    ),
    InteractionChannel.NOTES: LocalizedDict(
        key_mappings={"title": "channel_notes"},
        defaults={
            "title": "ملاحظة سريعة",
            "badge": "badge-info",
            "bg": "bg-info/10",
            "text": "text-info",
        },
    ),
    InteractionChannel.EMAIL: LocalizedDict(
        key_mappings={"title": "channel_email"},
        defaults={
            "title": "بريد إلكتروني",
            "badge": "badge-secondary",
            "bg": "bg-secondary/10",
            "text": "text-secondary",
        },
    ),
    InteractionChannel.TELEGRAM: LocalizedDict(
        key_mappings={"title": "channel_telegram"},
        defaults={
            "title": "تليجرام",
            "badge": "badge-accent",
            "bg": "bg-accent/10",
            "text": "text-accent",
        },
    ),
    InteractionChannel.OTHER: LocalizedDict(
        key_mappings={"title": "channel_other"},
        defaults={
            "title": "نشاط آخر",
            "badge": "badge-ghost",
            "bg": "bg-base-200",
            "text": "text-base-content/70",
        },
    ),
}


class InteractionService:
    """Service for managing interactions, activity logs, and timelines."""

    def __init__(self, repo: InteractionRepository = interaction_repo):
        self.repo = repo

    async def log_interaction(
        self,
        db: AsyncSession,
        contact_id: int,
        user_id: int | None,
        data: InteractionCreate,
    ) -> Interaction:
        """
        Log a new interaction or activity for a contact and update `last_contacted_at`.
        """
        from nexuscrm.modules.contacts.repository import contact_repository

        contact = await contact_repository.get_by_id(db, contact_id)
        if not contact or contact.is_deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="العميل غير موجود أو تم حذفه مسبقاً",
            )

        interaction = await self.repo.create_interaction(
            db=db,
            contact_id=contact_id,
            user_id=user_id,
            channel=data.channel,
            raw_text=data.raw_text,
            summary=data.summary,
        )

        # تحديث موعد آخر تواصل للعميل
        contact.last_contacted_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(interaction)

        from nexuscrm.workers.queue import enqueue_interaction_embedding

        await enqueue_interaction_embedding(interaction.id)

        return interaction

    async def get_timeline(
        self,
        db: AsyncSession,
        contact_id: int,
    ) -> list[Interaction]:
        """Fetch the full interaction timeline for a contact."""
        from nexuscrm.modules.contacts.repository import contact_repository

        contact = await contact_repository.get_by_id(db, contact_id, include_deleted=True)
        if not contact:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="العميل غير موجود",
            )

        interactions = await self.repo.get_by_contact_id(db, contact_id)
        return list(interactions)

    async def delete_interaction(
        self,
        db: AsyncSession,
        interaction_id: int,
    ) -> bool:
        """Soft-delete an interaction."""
        success = await self.repo.soft_delete_interaction(db, interaction_id)
        if not success:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="التفاعل غير موجود أو تم حذفه مسبقاً",
            )
        return True


interaction_service = InteractionService()
