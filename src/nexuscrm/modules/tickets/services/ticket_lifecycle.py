"""
=============================================================================
Service: TicketLifecycleService
=============================================================================
Single Responsibility:
    Create and update tickets, manage soft-delete and restore, handle Kanban
    status transitions, and export tickets to CSV with formula injection sanitization.

State Machine Contract:
    [OPEN]                 --(work_starts)---------> [IN_PROGRESS]
    [IN_PROGRESS]          --(awaiting_customer)---> [PENDING_CUSTOMER] | Side Effect: Pause SLA timer
    [PENDING_CUSTOMER]     --(customer_replied)----> [IN_PROGRESS]      | Side Effect: Resume SLA + Add pause delta
    [IN_PROGRESS / OPEN]   --(issue_fixed)---------> [RESOLVED]         | Side Effect: Record resolved_at
    [RESOLVED]             --(confirm_closure)-----> [CLOSED]           | Side Effect: Finalize ticket
=============================================================================
"""

import csv
import io
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.event_bus import event_bus
from nexuscrm.core.events import CustomerEvent, EventTypes
from nexuscrm.core.security import sanitize_csv_cell
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.repository import contact_repository
from nexuscrm.modules.tickets.models import (
    Ticket,
    TicketPriority,
    TicketStatus,
)
from nexuscrm.modules.tickets.repository import TicketRepository, ticket_repository
from nexuscrm.modules.tickets.schemas import (
    TicketCreate,
    TicketFilter,
    TicketUpdate,
)
from nexuscrm.modules.tickets.services.sla_engine import (
    SLAEngineService,
    apply_ticket_status_and_priority_sla,
)

logger = logging.getLogger(__name__)


class TicketLifecycleService:
    """Service for ticket lifecycle CRUD, status transitions, and data export."""

    def __init__(self, repo: TicketRepository | None = None):
        self.repo = repo or ticket_repository

    async def get_ticket(
        self,
        db: AsyncSession,
        ticket_id: int,
    ) -> Ticket:
        """Fetch a non-deleted ticket by ID or raise 404."""
        ticket = await self.repo.get_by_id(db, ticket_id)
        if not ticket or ticket.is_deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="التذكرة غير موجودة أو تم حذفها مسبقاً",
            )
        return ticket

    async def create_ticket(
        self,
        db: AsyncSession,
        ticket_in: TicketCreate,
    ) -> Ticket:
        """Create a ticket, compute its SLA deadline, and enqueue background embedding generation."""
        contact = await contact_repository.get_by_id(db, ticket_in.contact_id)
        if not contact or contact.is_deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="العميل المحدد غير موجود أو تم حذفه مسبقاً",
            )

        deadline = SLAEngineService.calculate_sla_deadline(ticket_in.priority)

        # الإسناد الذكي التلقائي لأقل موظف نشط إذا لم يُحدد موظف أو كان الموظف المحدد غير نشط (Failure Pattern 14)
        assigned_user_id = ticket_in.assigned_to_user_id
        if assigned_user_id is not None:
            assigned_user = await db.get(User, assigned_user_id)
            if not assigned_user or not getattr(assigned_user, "is_active", True):
                assigned_user_id = None

        if assigned_user_id is None:
            assigned_user_id = await self.repo.get_least_loaded_agent(db)

        created_ticket = await self.repo.create_ticket(
            db=db,
            contact_id=ticket_in.contact_id,
            subject=ticket_in.subject,
            description=ticket_in.description,
            priority=ticket_in.priority,
            sla_deadline=deadline,
            assigned_to_user_id=assigned_user_id,
            deal_id=ticket_in.deal_id,
        )

        from nexuscrm.workers.queue import enqueue_ticket_embedding

        await enqueue_ticket_embedding(created_ticket.id)

        # نشر حدث إنشاء التذكرة
        try:
            await event_bus.publish(
                CustomerEvent(
                    name=EventTypes.TICKET_CREATED,
                    contact_id=created_ticket.contact_id,
                    actor_user_id=created_ticket.assigned_to_user_id,
                    payload={
                        "ticket_id": created_ticket.id,
                        "subject": created_ticket.subject,
                        "priority": created_ticket.priority.value,
                        "contact_id": created_ticket.contact_id,
                        "assigned_to_user_id": created_ticket.assigned_to_user_id,
                    },
                ),
                db=db,
            )
        except Exception as exc:
            logger.warning("فشل نشر حدث إنشاء التذكرة في الناقل الحدثي: %s", exc)

        return created_ticket

    async def update_ticket(
        self,
        db: AsyncSession,
        ticket_id: int,
        ticket_in: TicketUpdate,
    ) -> Ticket:
        """Update ticket fields and recalculate SLA state when status or priority changes."""
        ticket = await self.get_ticket(db, ticket_id)
        update_data = ticket_in.model_dump(exclude_unset=True)
        now = datetime.now(UTC)

        target_status = update_data.get("status", ticket.status)
        target_priority = update_data.get("priority", ticket.priority)

        # تطبيق آلة حالات الـ SLA الحتمية وحظر التبييض
        was_breached = bool(ticket.is_sla_breached)
        apply_ticket_status_and_priority_sla(ticket, target_status, target_priority, now)
        if not was_breached:
            update_data["sla_deadline"] = ticket.sla_deadline
        update_data["is_sla_breached"] = ticket.is_sla_breached
        update_data["total_paused_seconds"] = ticket.total_paused_seconds
        update_data["sla_paused_at"] = ticket.sla_paused_at

        if target_status in (TicketStatus.RESOLVED, TicketStatus.CLOSED) and not ticket.resolved_at:
            update_data["resolved_at"] = now
        elif target_status in (TicketStatus.OPEN, TicketStatus.IN_PROGRESS):
            update_data["resolved_at"] = None
        update_data["version_id"] = (getattr(ticket, "version_id", None) or 1) + 1

        updated_ticket = await self.repo.update_ticket(db, ticket, update_data)

        if "subject" in update_data or "description" in update_data:
            from nexuscrm.workers.queue import enqueue_ticket_embedding

            await enqueue_ticket_embedding(updated_ticket.id)

        return updated_ticket

    def _apply_status_transition(
        self, ticket: Ticket, new_status: TicketStatus, now: datetime
    ) -> None:
        """Apply ticket status transition rules, SLA pause/resume tracking, and breach preservation."""
        apply_ticket_status_and_priority_sla(ticket, new_status, ticket.priority, now)

        if new_status in (TicketStatus.RESOLVED, TicketStatus.CLOSED) and not ticket.resolved_at:
            ticket.resolved_at = now
            if ticket.sla_deadline:
                deadline = (
                    ticket.sla_deadline
                    if ticket.sla_deadline.tzinfo
                    else ticket.sla_deadline.replace(tzinfo=UTC)
                )
                now_utc = now if now.tzinfo else now.replace(tzinfo=UTC)
                if now_utc > deadline:
                    ticket.is_sla_breached = True
        elif new_status in (TicketStatus.OPEN, TicketStatus.IN_PROGRESS):
            ticket.resolved_at = None

        ticket.status = new_status

    async def update_status(
        self,
        db: AsyncSession,
        ticket_id: int,
        new_status: TicketStatus,
    ) -> Ticket:
        """Quickly update ticket status with SLA timer pause/resume enforcement."""
        ticket = await self.get_ticket(db, ticket_id)
        now = datetime.now(UTC)
        self._apply_status_transition(ticket, new_status, now)
        ticket.version_id = (getattr(ticket, "version_id", None) or 1) + 1
        await db.commit()
        return await self.repo.get_by_id(db, ticket.id) or ticket

    async def delete_ticket(self, db: AsyncSession, ticket_id: int) -> bool:
        """Soft-delete a ticket and move it to the trash."""
        success = await self.repo.soft_delete_ticket(db, ticket_id)
        if not success:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="التذكرة غير موجودة أو تم حذفها مسبقاً",
            )
        return True

    async def restore_ticket(self, db: AsyncSession, ticket_id: int) -> Ticket:
        """Restore a soft-deleted ticket from the trash."""
        ticket = await self.repo.restore_ticket(db, ticket_id)
        if not ticket:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="التذكرة غير موجودة في سلة المحذوفات أو تم استرجاعها مسبقاً",
            )
        return ticket

    async def purge_ticket(self, db: AsyncSession, ticket_id: int) -> bool:
        """Permanently purge a ticket from the database."""
        success = await self.repo.purge_ticket(db, ticket_id)
        if not success:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="التذكرة غير موجودة",
            )
        return True

    async def list_tickets(
        self,
        db: AsyncSession,
        filters: TicketFilter,
    ) -> tuple[Sequence[Ticket], int]:
        """Return filtered ticket search results and total count."""
        return await self.repo.search_tickets(db, filters)

    async def get_kpis(self, db: AsyncSession) -> dict[str, int]:
        """Return operational ticket KPI counts."""
        return await self.repo.get_kpi_counts(db)

    async def bulk_update_status(
        self,
        db: AsyncSession,
        ticket_ids: list[int],
        status_val: TicketStatus,
    ) -> int:
        """Update the status of multiple tickets in bulk."""
        return await self.repo.bulk_update_status(db, ticket_ids, status_val)

    async def bulk_soft_delete(
        self,
        db: AsyncSession,
        ticket_ids: list[int],
    ) -> int:
        """Soft-delete multiple tickets in bulk."""
        return await self.repo.bulk_soft_delete(db, ticket_ids)

    async def export_tickets_csv(
        self,
        db: AsyncSession,
        filters: TicketFilter,
    ) -> str:
        """Export support tickets to CSV with Excel formula-injection sanitization."""
        export_filter = TicketFilter(
            status=filters.status,
            priority=filters.priority,
            search=filters.search,
            contact_id=filters.contact_id,
            assigned_to_user_id=filters.assigned_to_user_id,
            is_overdue=filters.is_overdue,
            skip=0,
            limit=10000,
        )
        tickets, _ = await self.repo.search_tickets(db, export_filter)

        output = io.StringIO()
        output.write("\ufeff")
        writer = csv.writer(output)

        writer.writerow(
            [
                "رقم التذكرة",
                "الموضوع",
                "الوصف",
                "اسم العميل",
                "هاتف العميل",
                "بريد العميل",
                "الأولوية",
                "الحالة",
                "مهلة الـ SLA",
                "حالة الـ SLA",
                "الموظف المكلف",
                "تاريخ الفتح",
                "آخر تحديث",
            ]
        )

        for t in tickets:
            sla_info = SLAEngineService.get_sla_status(t)
            assigned_name = (
                t.assigned_to.full_name or t.assigned_to.email if t.assigned_to else "غير معين"
            )
            c_name = t.contact.name if t.contact else "غير معروف"
            c_phone = t.contact.phone if t.contact else ""
            c_email = t.contact.email if t.contact else ""
            sla_deadline_str = t.sla_deadline.strftime("%Y-%m-%d %H:%M") if t.sla_deadline else ""
            created_str = t.created_at.strftime("%Y-%m-%d %H:%M") if t.created_at else ""
            updated_str = t.updated_at.strftime("%Y-%m-%d %H:%M") if t.updated_at else ""

            writer.writerow(
                [
                    sanitize_csv_cell(t.id),
                    sanitize_csv_cell(t.subject),
                    sanitize_csv_cell(t.description),
                    sanitize_csv_cell(c_name),
                    sanitize_csv_cell(c_phone),
                    sanitize_csv_cell(c_email),
                    sanitize_csv_cell(t.priority.value),
                    sanitize_csv_cell(t.status.value),
                    sanitize_csv_cell(sla_deadline_str),
                    sanitize_csv_cell(sla_info["text"]),
                    sanitize_csv_cell(assigned_name),
                    sanitize_csv_cell(created_str),
                    sanitize_csv_cell(updated_str),
                ]
            )

        return output.getvalue()

    async def get_kanban_board_data(
        self,
        db: AsyncSession,
        search: str | None = None,
        priority: TicketPriority | None = None,
        assigned_to_user_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch grouped Kanban board column data for support tickets."""
        from nexuscrm.modules.tickets.services import STATUS_METADATA

        grouped_tickets = await self.repo.get_tickets_for_kanban(
            db,
            search=search,
            priority=priority,
            assigned_to_user_id=assigned_to_user_id,
        )
        columns = []
        for st in TicketStatus:
            meta = STATUS_METADATA.get(st, {})
            t_list = grouped_tickets.get(st, [])
            columns.append(
                {
                    "status": st.value,
                    "label": meta.get("label", st.value),
                    "badge": meta.get("badge", "badge-ghost"),
                    "dot_class": meta.get("dot", "bg-base-content/30"),
                    "text_class": meta.get("text", "text-base-content"),
                    "count": len(t_list),
                    "tickets": t_list,
                }
            )
        return columns

    async def transition_ticket_status(
        self,
        db: AsyncSession,
        ticket_id: int,
        new_status: TicketStatus,
        actor: Any = None,
    ) -> dict[str, Any]:
        """Transition a ticket on the Kanban board with SLA pause/resume and column count updates."""
        ticket = await self.get_ticket(db, ticket_id)
        old_status = ticket.status
        now = datetime.now(UTC)

        # قاعدة الحوكمة 23 (Closed State is System Automation Only - Rule 23):
        # يُحظر على الموظفين تحويل التذكرة إلى مغلقة يدوياً (الإغلاق يتم آلياً أو لمدراء النظام فقط)
        if new_status == TicketStatus.CLOSED and actor:
            from nexuscrm.modules.auth.models import UserRole

            actor_role = getattr(actor, "role", None)
            if actor_role not in (UserRole.ADMIN, UserRole.ROOT):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="الإغلاق النهائي للتذكرة يتم آلياً بعد 4 أيام من حلها، أو بتدخل مباشر من مدير النظام.",
                )

        # قاعدة الجودة 22 (Solved Requires Assignee - Rule 22):
        # يُمنع حل أي تذكرة في طابور غير مخصص؛ ويتم إسنادها ذاتياً للموظف الحالي الذي يحلها فوراً
        if new_status == TicketStatus.RESOLVED:
            if not ticket.assigned_to_user_id:
                if actor and getattr(actor, "id", None):
                    ticket.assigned_to_user_id = actor.id
                else:
                    raise HTTPException(
                        status_code=422,
                        detail="لا يمكن حل تذكرة غير مسندة لموظف. يرجى إسنادها أولاً.",
                    )

        self._apply_status_transition(ticket, new_status, now)
        ticket.version_id = (getattr(ticket, "version_id", None) or 1) + 1
        await db.commit()
        ticket = await self.repo.get_by_id(db, ticket.id) or ticket

        old_col_count = await self.repo.count_by_status(db, old_status)
        new_col_count = await self.repo.count_by_status(db, new_status)

        return {
            "ticket": ticket,
            "old_column_summary": {"status": old_status.value, "count": old_col_count},
            "new_column_summary": {"status": new_status.value, "count": new_col_count},
        }
