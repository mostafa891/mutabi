from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from nexuscrm.core.query_helpers import apply_smart_table_search
from nexuscrm.core.repository import BaseRepository
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketComment, TicketPriority, TicketStatus
from nexuscrm.modules.tickets.schemas import TicketFilter


class TicketRepository(BaseRepository[Ticket]):
    """Repository for support ticket and customer service persistence."""

    def __init__(self):
        super().__init__(Ticket)

    async def get_by_id(
        self,
        db: AsyncSession,
        ticket_id: int,
        include_deleted: bool = False,
    ) -> Ticket | None:
        """Fetch a ticket by ID with contact, assignee, and comments eager-loaded."""
        stmt = (
            select(Ticket)
            .options(
                selectinload(Ticket.contact).selectinload(
                    Contact.deals.and_(Deal.is_deleted.is_(False))
                ),
                selectinload(Ticket.assigned_to),
                selectinload(Ticket.comments).selectinload(TicketComment.user),
            )
            .execution_options(populate_existing=True)
            .where(Ticket.id == ticket_id)
        )
        if not include_deleted:
            stmt = stmt.where(Ticket.is_deleted.is_(False))
        result = await db.execute(stmt)
        return result.scalars().first()

    async def get_by_id_for_update(
        self,
        db: AsyncSession,
        ticket_id: int,
        include_deleted: bool = False,
    ) -> Ticket | None:
        """Fetch a ticket with an atomic `SELECT ... FOR UPDATE` row lock for status and optimistic-lock updates."""
        stmt = (
            select(Ticket)
            .options(
                selectinload(Ticket.contact).selectinload(
                    Contact.deals.and_(Deal.is_deleted.is_(False))
                ),
                selectinload(Ticket.assigned_to),
                selectinload(Ticket.comments).selectinload(TicketComment.user),
            )
            .where(Ticket.id == ticket_id)
            .with_for_update()
        )
        if not include_deleted:
            stmt = stmt.where(Ticket.is_deleted.is_(False))
        result = await db.execute(stmt)
        return result.scalars().first()

    async def search_tickets(
        self,
        db: AsyncSession,
        filters: TicketFilter,
    ) -> tuple[Sequence[Ticket], int]:
        """Search tickets with multi-criteria filters and return matching rows plus total count."""
        stmt = (
            select(Ticket)
            .options(
                selectinload(Ticket.contact),
                selectinload(Ticket.assigned_to),
                selectinload(Ticket.comments),
            )
            .join(Contact, Ticket.contact_id == Contact.id)
        )

        if filters.view_deleted:
            stmt = stmt.where(Ticket.is_deleted.is_(True))
        elif not filters.include_deleted:
            stmt = stmt.where(Ticket.is_deleted.is_(False))

        # فلاتر الحالة والأولوية
        if filters.status:
            stmt = stmt.where(Ticket.status == filters.status)
        if filters.priority:
            stmt = stmt.where(Ticket.priority == filters.priority)
            # قاعدة استبعاد التذاكر المنتهية من الطوارئ:
            # إذا طُلبت التذاكر الطارئة ولم يحدد المستخدم حالة تاريخية معينة عمداً، تُستبعد التذاكر المحلولة والمغلقة
            if filters.priority == TicketPriority.URGENT and not filters.status:
                stmt = stmt.where(
                    Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED])
                )
        if filters.contact_id:
            stmt = stmt.where(Ticket.contact_id == filters.contact_id)
        if filters.assigned_to_user_id:
            stmt = stmt.where(Ticket.assigned_to_user_id == filters.assigned_to_user_id)

        # فلاتر الطوابير السريعة (Queue Tabs)
        now = datetime.now(UTC)
        if filters.queue == "unassigned":
            stmt = stmt.where(Ticket.assigned_to_user_id.is_(None))
        elif filters.queue == "my_tickets" and filters.current_user_id:
            stmt = stmt.where(Ticket.assigned_to_user_id == filters.current_user_id)
        elif filters.queue == "breached" or filters.is_overdue is True:
            stmt = stmt.where(
                Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
                or_(
                    Ticket.is_sla_breached.is_(True),
                    and_(
                        Ticket.status.notin_([TicketStatus.PENDING_CUSTOMER, TicketStatus.ON_HOLD]),
                        Ticket.sla_paused_at.is_(None),
                        Ticket.sla_deadline.is_not(None),
                        Ticket.sla_deadline < now,
                    ),
                ),
            )

        # البحث النصي الذكي الموحد مع دعم رقم التذكرة #ID وتطبيع العربية وTrigram Similarity
        if filters.search and filters.search.strip():
            raw_s = filters.search.strip()
            digits_s = raw_s.lstrip("#")
            text_filter = apply_smart_table_search(
                raw_s,
                Ticket.subject,
                Ticket.description,
                Contact.name,
                Contact.phone,
                Contact.email,
            )
            if digits_s.isdigit():
                stmt = stmt.where(or_(Ticket.id == int(digits_s), text_filter))
            else:
                stmt = stmt.where(text_filter)

        # حساب الإجمالي
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total_count = (await db.execute(count_stmt)).scalar_one_or_none() or 0

        # الترتيب: معايير Zendesk/ITIL للأولوية التجارية (النشطة أولاً، ثم الطارئة/المخترقة، ثم الأقرب لمهلة الـ SLA ثم تاريخ الإنشاء)
        stmt = (
            stmt.order_by(
                case(
                    (Ticket.status.in_([TicketStatus.CLOSED, TicketStatus.RESOLVED]), 1),
                    else_=0,
                ),
                case(
                    (Ticket.priority == TicketPriority.URGENT, 0),
                    (Ticket.is_sla_breached.is_(True), 1),
                    (Ticket.priority == TicketPriority.HIGH, 2),
                    else_=3,
                ),
                Ticket.sla_deadline.asc().nulls_last(),
                Ticket.updated_at.desc(),
                Ticket.created_at.desc(),
            )
            .offset(filters.skip)
            .limit(filters.limit)
        )

        result = await db.execute(stmt)
        return result.scalars().all(), total_count

    async def create_ticket(
        self,
        db: AsyncSession,
        contact_id: int,
        subject: str,
        description: str | None,
        priority: TicketPriority,
        sla_deadline: datetime | None,
        assigned_to_user_id: int | None = None,
        deal_id: int | None = None,
    ) -> Ticket:
        """Create and persist a new ticket in the database."""
        ticket = Ticket(
            contact_id=contact_id,
            deal_id=deal_id,
            assigned_to_user_id=assigned_to_user_id,
            subject=subject.strip(),
            description=description.strip() if description else None,
            status=TicketStatus.OPEN,
            priority=priority,
            sla_deadline=sla_deadline,
        )
        db.add(ticket)
        await db.commit()
        await db.refresh(ticket)
        return await self.get_by_id(db, ticket.id) or ticket

    async def get_least_loaded_agent(self, db: AsyncSession) -> int | None:
        """
        Least-Loaded Agent assignment algorithm:
        1. Acquire a PostgreSQL advisory transaction lock to prevent concurrent assignment races.
        2. Count open and in-progress tickets for each active `UserRole.AGENT`.
        3. Sort agents ascending by ticket count and pick the least loaded (breaking ties by `User.id`).
        4. Fall back to the first active `UserRole.ADMIN` if no active agent is available.
        """
        try:
            # قفل ذري لمعاملة PostgreSQL يضمن تسلسل توزيع الأحمال ومنع التضارب
            if db.bind and hasattr(db.bind, "dialect") and db.bind.dialect.name == "postgresql":
                await db.execute(text("SELECT pg_advisory_xact_lock(742189)"))
        except Exception:
            pass

        # 1. البحث بين وكلاء الدعم الفني النشطين (Agents)
        stmt = (
            select(User.id, func.count(Ticket.id).label("open_tickets"))
            .outerjoin(
                Ticket,
                and_(
                    Ticket.assigned_to_user_id == User.id,
                    Ticket.status.in_([TicketStatus.OPEN, TicketStatus.IN_PROGRESS]),
                    Ticket.is_deleted.is_(False),
                ),
            )
            .where(
                and_(
                    User.role == UserRole.AGENT,
                    User.is_active.is_(True),
                )
            )
            .group_by(User.id)
            .order_by(func.count(Ticket.id).asc(), User.id.asc())
            .limit(1)
        )
        res = (await db.execute(stmt)).first()
        if res and res[0] is not None:
            return int(res[0])

        # 2. بديل أمان: إذا لم يوجد أي Agent نشط، نسند لأول مدير نشط (Admin)
        admin_stmt = (
            select(User.id)
            .where(
                and_(
                    User.role == UserRole.ADMIN,
                    User.is_active.is_(True),
                )
            )
            .order_by(User.id.asc())
            .limit(1)
        )
        admin_res = (await db.execute(admin_stmt)).scalar_one_or_none()
        return int(admin_res) if admin_res is not None else None

    async def update_ticket(
        self,
        db: AsyncSession,
        ticket: Ticket,
        update_data: dict[str, Any],
    ) -> Ticket:
        """Update ticket fields and persist the changes."""
        for key, value in update_data.items():
            if hasattr(ticket, key):
                setattr(ticket, key, value)
        await db.commit()
        await db.refresh(ticket)
        return await self.get_by_id(db, ticket.id) or ticket

    async def update_status(
        self,
        db: AsyncSession,
        ticket_id: int,
        new_status: TicketStatus,
    ) -> Ticket | None:
        """Quickly update ticket status (mini-select transition) and track resolution/SLA breach."""
        ticket = await self.get_by_id(db, ticket_id)
        if not ticket or ticket.is_deleted:
            return None

        ticket.status = new_status
        now = datetime.now(UTC)

        if new_status == TicketStatus.RESOLVED:
            if not ticket.resolved_at:
                ticket.resolved_at = now
            if ticket.sla_deadline and ticket.resolved_at > ticket.sla_deadline:
                ticket.is_sla_breached = True
        elif new_status in (TicketStatus.OPEN, TicketStatus.IN_PROGRESS):
            ticket.resolved_at = None
            if ticket.sla_deadline and now > ticket.sla_deadline:
                ticket.is_sla_breached = True

        await db.commit()
        return await self.get_by_id(db, ticket.id) or ticket

    async def add_comment(
        self,
        db: AsyncSession,
        ticket_id: int,
        content: str,
        is_internal: bool = False,
        user_id: int | None = None,
    ) -> TicketComment:
        """Add a reply or internal note to a ticket and record first-response timestamp."""
        ticket = await self.get_by_id(db, ticket_id)
        if not ticket or ticket.is_deleted:
            raise ValueError("التذكرة غير موجودة أو تم حذفها مسبقاً")

        now = datetime.now(UTC)
        # إذا لم يتم الرد على التذكرة مسبقاً وكان الرد عاماً للعميل من موظف (وليس رد العميل أو ملاحظة داخلية)، نسجل أول استجابة
        if not is_internal and user_id is not None and ticket.first_responded_at is None:
            ticket.first_responded_at = now
            if ticket.status == TicketStatus.OPEN:
                ticket.status = TicketStatus.IN_PROGRESS

        comment = TicketComment(
            ticket_id=ticket_id,
            user_id=user_id,
            content=content.strip(),
            is_internal=is_internal,
        )
        db.add(comment)
        await db.commit()
        await db.refresh(comment)

        stmt = (
            select(TicketComment)
            .options(selectinload(TicketComment.user))
            .where(TicketComment.id == comment.id)
        )
        result = await db.execute(stmt)
        return result.scalars().first() or comment

    async def soft_delete_ticket(
        self,
        db: AsyncSession,
        ticket_id: int,
    ) -> bool:
        """Move a ticket to the trash (soft delete)."""
        ticket = await self.get_by_id(db, ticket_id)
        if not ticket or ticket.is_deleted:
            return False

        ticket.soft_delete()
        await db.commit()
        return True

    async def restore_ticket(
        self,
        db: AsyncSession,
        ticket_id: int,
    ) -> Ticket | None:
        """Restore a soft-deleted ticket back to the active list."""
        ticket = await self.get_by_id(db, ticket_id, include_deleted=True)
        if not ticket or not ticket.is_deleted:
            return None

        ticket.restore()
        await db.commit()
        return await self.get_by_id(db, ticket.id) or ticket

    async def purge_ticket(
        self,
        db: AsyncSession,
        ticket_id: int,
    ) -> bool:
        """Permanently purge a ticket from the database."""
        ticket = await self.get_by_id(db, ticket_id, include_deleted=True)
        if not ticket:
            return False

        await db.delete(ticket)
        await db.commit()
        return True

    async def get_kpi_counts(self, db: AsyncSession) -> dict[str, int]:
        """Compute operational ticket KPI counts, including trash count."""
        now = datetime.now(UTC)

        # استعلام تجميعي واحد فائق السرعة
        stmt = select(
            func.count().filter(Ticket.is_deleted.is_(False)).label("total_all"),
            func.count().filter(Ticket.is_deleted.is_(True)).label("deleted_count"),
            func.count()
            .filter(
                and_(
                    Ticket.is_deleted.is_(False),
                    Ticket.status.in_([TicketStatus.OPEN, TicketStatus.IN_PROGRESS]),
                )
            )
            .label("active_total"),
            func.count()
            .filter(
                and_(
                    Ticket.is_deleted.is_(False),
                    Ticket.status == TicketStatus.OPEN,
                )
            )
            .label("open_count"),
            func.count()
            .filter(
                and_(
                    Ticket.is_deleted.is_(False),
                    Ticket.status == TicketStatus.IN_PROGRESS,
                )
            )
            .label("in_progress_count"),
            func.count()
            .filter(
                and_(
                    Ticket.is_deleted.is_(False),
                    Ticket.status == TicketStatus.RESOLVED,
                )
            )
            .label("resolved_count"),
            func.count()
            .filter(
                and_(
                    Ticket.is_deleted.is_(False),
                    Ticket.status == TicketStatus.PENDING_CUSTOMER,
                )
            )
            .label("pending_count"),
            func.count()
            .filter(
                and_(
                    Ticket.is_deleted.is_(False),
                    Ticket.priority == TicketPriority.URGENT,
                    Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
                )
            )
            .label("urgent_active_count"),
            func.count()
            .filter(
                and_(
                    Ticket.is_deleted.is_(False),
                    Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
                    or_(
                        Ticket.is_sla_breached.is_(True),
                        and_(
                            Ticket.status.notin_(
                                [TicketStatus.PENDING_CUSTOMER, TicketStatus.ON_HOLD]
                            ),
                            Ticket.sla_paused_at.is_(None),
                            Ticket.sla_deadline.is_not(None),
                            Ticket.sla_deadline < now,
                        ),
                    ),
                )
            )
            .label("overdue_count"),
        ).select_from(Ticket)

        row = (await db.execute(stmt)).one()
        return {
            "total_all": row.total_all or 0,
            "deleted_count": row.deleted_count or 0,
            "active_total": row.active_total or 0,
            "open_count": row.open_count or 0,
            "in_progress_count": row.in_progress_count or 0,
            "pending_count": row.pending_count or 0,
            "resolved_count": row.resolved_count or 0,
            "overdue_count": row.overdue_count or 0,
            "breached_count": row.overdue_count or 0,
            "sla_breached_count": row.overdue_count or 0,
            "urgent_active_count": getattr(row, "urgent_active_count", 0) or 0,
            "urgent_count": getattr(row, "urgent_active_count", 0) or 0,
        }

    async def get_by_contact_id(
        self,
        db: AsyncSession,
        contact_id: int,
        limit: int = 20,
    ) -> Sequence[Ticket]:
        """Fetch tickets for a specific contact profile page."""
        stmt = (
            select(Ticket)
            .options(selectinload(Ticket.assigned_to))
            .where(
                and_(
                    Ticket.contact_id == contact_id,
                    Ticket.is_deleted.is_(False),
                )
            )
            .order_by(
                Ticket.status == TicketStatus.CLOSED,
                Ticket.created_at.desc(),
            )
            .limit(limit)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    async def bulk_update_status(
        self,
        db: AsyncSession,
        ticket_ids: list[int],
        status: TicketStatus,
    ) -> int:
        """Bulk-update the status of multiple tickets at once."""
        if not ticket_ids:
            return 0
        now = datetime.now(UTC)
        values: dict[str, Any] = {
            "status": status,
            "updated_at": now,
            "version_id": Ticket.version_id + 1,
        }
        if status in (TicketStatus.RESOLVED, TicketStatus.CLOSED):
            values["resolved_at"] = func.coalesce(Ticket.resolved_at, now)
            values["sla_paused_at"] = None
        elif status in (TicketStatus.PENDING_CUSTOMER, TicketStatus.ON_HOLD):
            values["sla_paused_at"] = func.coalesce(Ticket.sla_paused_at, now)
        elif status in (TicketStatus.OPEN, TicketStatus.IN_PROGRESS):
            values["resolved_at"] = None
            values["sla_paused_at"] = None
        stmt = (
            update(Ticket)
            .where(and_(Ticket.id.in_(ticket_ids), Ticket.is_deleted.is_(False)))
            .values(**values)
        )
        result = await db.execute(stmt)
        await db.commit()
        return result.rowcount

    async def bulk_soft_delete(
        self,
        db: AsyncSession,
        ticket_ids: list[int],
    ) -> int:
        """Bulk soft-delete multiple tickets into the trash."""
        if not ticket_ids:
            return 0
        now = datetime.now(UTC)
        stmt = (
            update(Ticket)
            .where(and_(Ticket.id.in_(ticket_ids), Ticket.is_deleted.is_(False)))
            .values(is_deleted=True, deleted_at=now, updated_at=now)
        )
        result = await db.execute(stmt)
        await db.commit()
        return result.rowcount

    async def count_by_status(self, db: AsyncSession, status: TicketStatus) -> int:
        """Count non-deleted tickets matching a given status."""
        stmt = select(func.count(Ticket.id)).where(
            Ticket.is_deleted.is_(False),
            Ticket.status == status,
        )
        return (await db.execute(stmt)).scalar_one() or 0

    async def get_tickets_for_kanban(
        self,
        db: AsyncSession,
        search: str | None = None,
        priority: TicketPriority | None = None,
        assigned_to_user_id: int | None = None,
    ) -> dict[TicketStatus, list[Ticket]]:
        """Fetch tickets grouped by status with required relations for the Kanban board."""
        stmt = (
            select(Ticket)
            .options(
                selectinload(Ticket.contact),
                selectinload(Ticket.assigned_to),
                selectinload(Ticket.comments),
            )
            .where(Ticket.is_deleted.is_(False))
        )
        if search and search.strip():
            stmt = stmt.join(Contact, Ticket.contact_id == Contact.id).where(
                apply_smart_table_search(
                    search,
                    Ticket.subject,
                    Ticket.description,
                    Contact.name,
                    Contact.phone,
                    Contact.email,
                )
            )
        if priority:
            stmt = stmt.where(Ticket.priority == priority)
            if priority == TicketPriority.URGENT:
                stmt = stmt.where(
                    Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED])
                )
        if assigned_to_user_id:
            stmt = stmt.where(Ticket.assigned_to_user_id == assigned_to_user_id)

        stmt = stmt.order_by(
            case(
                (Ticket.priority == TicketPriority.URGENT, 0),
                (Ticket.is_sla_breached.is_(True), 1),
                (Ticket.priority == TicketPriority.HIGH, 2),
                else_=3,
            ),
            Ticket.sla_deadline.asc().nulls_last(),
            Ticket.created_at.desc(),
        )
        result = await db.execute(stmt)
        tickets = result.scalars().all()

        grouped: dict[TicketStatus, list[Ticket]] = {st: [] for st in TicketStatus}
        for t in tickets:
            if t.status in grouped:
                grouped[t.status].append(t)
        return grouped

    async def get_critical_sla_tickets(
        self,
        db: AsyncSession,
        hours_threshold: int = 2,
    ) -> list[Ticket]:
        """Fetch open/in-progress tickets nearing SLA breach within the given hour threshold."""
        now = datetime.now(UTC)
        threshold_time = now + timedelta(hours=hours_threshold)
        stmt = (
            select(Ticket)
            .options(selectinload(Ticket.contact), selectinload(Ticket.assigned_to))
            .where(
                Ticket.is_deleted.is_(False),
                Ticket.status.in_([TicketStatus.OPEN, TicketStatus.IN_PROGRESS]),
                Ticket.sla_paused_at.is_(None),
                Ticket.sla_deadline.is_not(None),
                Ticket.sla_deadline <= threshold_time,
            )
            .order_by(Ticket.sla_deadline.asc())
        )
        res = await db.execute(stmt)
        return list(res.scalars().all())

    async def list_for_agent_queue(
        self,
        db: AsyncSession,
        limit: int = 25,
        offset: int = 0,
        agent_id: int | None = None,
    ) -> list[Ticket]:
        """
        Smart Agent Queue query:
        - Prioritizes urgent tickets and those closest to SLA breach at the top.
        - Pushes terminal tickets (RESOLVED and CLOSED) to the bottom.
        - Supports scoping to a specific `agent_id` or viewing the shared queue.
        """
        terminal_rank = case(
            (Ticket.status.in_([TicketStatus.RESOLVED, TicketStatus.CLOSED]), 1),
            else_=0,
        )
        priority_rank = case(
            (Ticket.priority == TicketPriority.URGENT, 1),
            (Ticket.priority == TicketPriority.HIGH, 2),
            (Ticket.priority == TicketPriority.MEDIUM, 3),
            else_=4,
        )
        sla_null_rank = case(
            (Ticket.sla_deadline.is_(None), 1),
            else_=0,
        )

        filters = [Ticket.is_deleted.is_(False)]
        if agent_id is not None:
            filters.append(Ticket.assigned_to_user_id == agent_id)

        stmt = (
            select(Ticket)
            .options(
                selectinload(Ticket.contact),
                selectinload(Ticket.assigned_to),
            )
            .where(and_(*filters))
            .order_by(
                terminal_rank.asc(),
                priority_rank.asc(),
                sla_null_rank.asc(),
                Ticket.sla_deadline.asc(),
                Ticket.updated_at.desc(),
                Ticket.created_at.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        result = await db.execute(stmt)
        return list(result.scalars().all())

    async def get_user_display_name(
        self,
        db: AsyncSession,
        user_id: int,
    ) -> str:
        """Return the user's display name or email for conflict notifications."""
        stmt = select(User).where(User.id == user_id)
        user_obj = (await db.execute(stmt)).scalar_one_or_none()
        if user_obj:
            return user_obj.full_name or user_obj.email
        return "زميل آخر"


ticket_repository = TicketRepository()
