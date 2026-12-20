"""
=============================================================================
Service: TicketCommentService
=============================================================================
Single Responsibility:
    Record internal notes and public customer replies, and schedule outbound
    email notifications via the background task queue (ARQ).
=============================================================================
"""

import logging

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.tickets.models import TicketComment
from nexuscrm.modules.tickets.repository import TicketRepository, ticket_repository
from nexuscrm.modules.tickets.schemas import TicketCommentCreate

logger = logging.getLogger(__name__)


class TicketCommentService:
    """Service for managing ticket comments, notes, and reply notifications."""

    def __init__(self, repo: TicketRepository | None = None):
        self.repo = repo or ticket_repository

    async def add_comment(
        self,
        db: AsyncSession,
        ticket_id: int,
        comment_in: TicketCommentCreate,
        user_id: int | None = None,
    ) -> TicketComment:
        """Add a public reply or internal note to a ticket and notify the customer by email if public."""
        try:
            ticket = await self.repo.get_by_id(db, ticket_id)
            if not ticket:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="التذكرة غير موجودة أو تم حذفها مسبقاً",
                )

            # معيار Zendesk & ITIL الحرفي (Rule 24: Linked Follow-up on Closed Ticket):
            # إذا كانت التذكرة مغلقة نهائياً وورد رد عام أو من العميل، تُمنع إعادة فتحها
            # ويتم توليد تذكرة متابعة مرتبطة فوراً
            from nexuscrm.modules.tickets.models import Ticket, TicketStatus

            if ticket.status == TicketStatus.CLOSED and not comment_in.is_internal:
                from nexuscrm.modules.tickets.services.sla_engine import SLAEngineService

                follow_up_ticket = Ticket(
                    contact_id=ticket.contact_id,
                    deal_id=ticket.deal_id,
                    assigned_to_user_id=ticket.assigned_to_user_id,
                    parent_ticket_id=ticket.id,
                    subject=f"متابعة: {ticket.subject} [#{ticket.id}]",
                    description=f"تذكرة متابعة مرتبطة أُنشئت آلياً نتيجة رد العميل على التذكرة المغلقة #{ticket.id}:\n\n{comment_in.content}",
                    status=TicketStatus.OPEN,
                    priority=ticket.priority,
                    sla_deadline=SLAEngineService.calculate_sla_deadline(ticket.priority),
                )
                res = db.add(follow_up_ticket)
                if hasattr(res, "__await__"):
                    await res
                await db.flush()

                # تسجيل ملاحظة داخلية في التذكرة الأصلية للتوثيق
                await self.repo.add_comment(
                    db=db,
                    ticket_id=ticket.id,
                    content=f"ورد رد جديد من العميل بعد الإغلاق. تم آلياً إنشاء تذكرة متابعة مرتبطة برقم #{follow_up_ticket.id}.",
                    is_internal=True,
                    user_id=user_id,
                )

                # إضافة التعليق الأولي في التذكرة الجديدة
                new_comment = await self.repo.add_comment(
                    db=db,
                    ticket_id=follow_up_ticket.id,
                    content=comment_in.content,
                    is_internal=False,
                    user_id=user_id,
                )

                if ticket.contact and ticket.contact.email:
                    from nexuscrm.workers.queue import enqueue_ticket_reply_email

                    await enqueue_ticket_reply_email(
                        to_email=ticket.contact.email,
                        ticket_id=follow_up_ticket.id,
                        ticket_subject=follow_up_ticket.subject,
                        reply_content=f"شكراً لتواصلك. نظراً لأن التذكرة السابقة #{ticket.id} مغلقة نهائياً، فقد قمنا بفتح تذكرة متابعة جديدة برقم #{follow_up_ticket.id} لمساعدتك فوراً.",
                    )
                return new_comment

            # معيار ITIL و Zendesk (Rule 18: Customer Reply Reopens Pending, On-hold, or Solved to Open):
            # عندما يرسل العميل رداً جديداً على تذكرة في حالة انتظار العميل أو معلقة أو محلولة،
            # يُعاد فتح التذكرة تلقائياً إلى Open واستئناف مؤقت الـ SLA
            if (
                not comment_in.is_internal
                and user_id is None
                and ticket.status
                in (
                    TicketStatus.PENDING_CUSTOMER,
                    TicketStatus.ON_HOLD,
                    TicketStatus.RESOLVED,
                )
            ):
                from datetime import UTC, datetime

                from nexuscrm.modules.tickets.services.sla_engine import (
                    apply_ticket_status_and_priority_sla,
                )

                now = datetime.now(UTC)
                ticket.resolved_at = None
                apply_ticket_status_and_priority_sla(
                    ticket, TicketStatus.OPEN, ticket.priority, now
                )
                ticket.status = TicketStatus.OPEN
                ticket.version_id = (getattr(ticket, "version_id", None) or 1) + 1
                await db.flush()

            comment = await self.repo.add_comment(
                db=db,
                ticket_id=ticket_id,
                content=comment_in.content,
                is_internal=comment_in.is_internal,
                user_id=user_id,
            )
            # إرسال بريد للعميل إذا كان الرد خارجياً
            if not comment_in.is_internal:
                if ticket and ticket.contact and ticket.contact.email:
                    from nexuscrm.workers.queue import enqueue_ticket_reply_email

                    await enqueue_ticket_reply_email(
                        to_email=ticket.contact.email,
                        ticket_id=ticket.id,
                        ticket_subject=ticket.subject,
                        reply_content=comment_in.content,
                    )
            return comment
        except HTTPException:
            raise
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="التذكرة غير موجودة أو تم حذفها مسبقاً",
            )
