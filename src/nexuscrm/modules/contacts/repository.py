import re
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from nexuscrm.core.query_helpers import apply_smart_table_search
from nexuscrm.core.repository import BaseRepository
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage


def _build_contact_health_score_expr(deals_sum_sub: Any) -> Any:
    """Build a SQL expression to compute a contact's health score directly in queries."""
    profile_score = (
        case((and_(Contact.name.is_not(None), Contact.name != ""), 10), else_=0)
        + case((and_(Contact.phone.is_not(None), Contact.phone != ""), 10), else_=0)
        + case((and_(Contact.email.is_not(None), Contact.email != ""), 10), else_=0)
        + case((and_(Contact.company.is_not(None), Contact.company != ""), 3), else_=0)
        + case((and_(Contact.job_title.is_not(None), Contact.job_title != ""), 2), else_=0)
    )
    deals_score = case(
        (deals_sum_sub > Decimal("50000"), 30),
        (deals_sum_sub > Decimal("10000"), 20),
        (deals_sum_sub > Decimal("0"), 15),
        (
            Contact.stage.in_(
                [ContactStage.QUALIFIED, ContactStage.PROPOSAL, ContactStage.NEGOTIATION]
            ),
            10,
        ),
        else_=0,
    )
    priority_score = case(
        (Contact.priority == "high", 15),
        (Contact.priority == "medium", 10),
        else_=5,
    )
    return profile_score + deals_score + priority_score


def _build_health_category_filter(cat: str, deals_sum_sub: Any, deals_cnt_sub: Any) -> Any:
    """Build a SQL filter matching the Contact.customer_health category logic."""
    from nexuscrm.modules.tickets.models import Ticket, TicketStatus

    clean_cat = cat.lower().strip()
    has_breached_open_ticket = (
        select(Ticket.id)
        .where(
            Ticket.contact_id == Contact.id,
            Ticket.is_deleted.is_(False),
            Ticket.is_sla_breached.is_(True),
            Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
        )
        .exists()
    )
    tickets_cnt_sub = (
        select(func.count(Ticket.id))
        .where(Ticket.contact_id == Contact.id, Ticket.is_deleted.is_(False))
        .scalar_subquery()
    )
    is_golden = and_(deals_sum_sub >= Decimal("50000"), ~has_breached_open_ticket)
    is_at_risk = and_(
        has_breached_open_ticket,
        or_(deals_sum_sub >= Decimal("20000"), deals_cnt_sub > 0),
    )
    is_draining = and_(
        deals_sum_sub < Decimal("5000"),
        tickets_cnt_sub >= 5,
        ~is_at_risk,
    )

    if clean_cat == "golden":
        return is_golden
    if clean_cat == "at_risk":
        return is_at_risk
    if clean_cat == "draining":
        return is_draining
    if clean_cat == "standard":
        return and_(~is_golden, ~is_at_risk, ~is_draining)
    return None


class ContactRepository(BaseRepository[Contact]):
    """
    Repository for `contacts` table queries, handling soft-delete filtering
    and advanced search.
    """

    def __init__(self):
        super().__init__(Contact)

    async def list_all(
        self,
        db: AsyncSession,
        skip: int = 0,
        limit: int = 100,
        include_deleted: bool = False,
    ) -> Sequence[Contact]:
        """List contacts, excluding soft-deleted records by default."""
        stmt = select(Contact)
        if not include_deleted:
            stmt = stmt.where(Contact.is_deleted == False)
        stmt = (
            stmt.order_by(Contact.updated_at.desc().nulls_last(), Contact.id.desc())
            .offset(skip)
            .limit(limit)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    async def get_by_id(
        self,
        db: AsyncSession,
        contact_id: int,
        include_deleted: bool = False,
    ) -> Contact | None:
        """Fetch a contact by ID with active deals, owner, and active tickets preloaded."""
        from nexuscrm.modules.pipeline.models import Deal
        from nexuscrm.modules.tickets.models import Ticket

        query = (
            select(Contact)
            .options(
                selectinload(Contact.deals.and_(Deal.is_deleted.is_(False))),
                selectinload(Contact.owner),
                selectinload(Contact.tickets.and_(Ticket.is_deleted.is_(False))),
            )
            .where(Contact.id == contact_id)
        )
        if not include_deleted:
            query = query.where(Contact.is_deleted == False)
        result = await db.execute(query)
        return result.scalar_one_or_none()

    async def resolve_or_create_contact_for_deal(
        self,
        db: AsyncSession,
        *,
        contact_id: int | None = None,
        name: str | None = None,
        phone: str | None = None,
        email: str | None = None,
        company: str | None = None,
        owner_id: int | None = None,
    ) -> Contact:
        """
        Resolve an existing contact or create a new one for a deal without duplicates:
        1. If `contact_id` is given and active, return it.
        2. If phone or email is given, match an active contact (including last-9-digits phone match).
        3. Otherwise create and flush a new contact within the same transaction.
        """
        if contact_id:
            existing = await db.scalar(
                select(Contact).where(Contact.id == contact_id, Contact.is_deleted.is_(False))
            )
            if existing:
                return existing

        filters = []
        if phone:
            clean_digits = re.sub(r"\D", "", phone)
            if len(clean_digits) >= 8:
                last_digits = clean_digits[-9:]
                filters.append(func.right(Contact.phone, len(last_digits)) == last_digits)
                filters.append(Contact.phone == phone.strip())

        if email and "@" in email:
            filters.append(Contact.email == email.strip().lower())

        if filters:
            matched = await db.scalar(
                select(Contact).where(Contact.is_deleted.is_(False), or_(*filters))
            )
            if matched:
                return matched

        new_contact = Contact(
            name=(name or "عميل جديد").strip(),
            phone=phone.strip() if phone else None,
            email=email.strip().lower() if email else None,
            company=company.strip() if company else None,
            owner_id=owner_id,
        )
        db.add(new_contact)
        await db.flush()
        return new_contact

    async def get_by_email(
        self,
        db: AsyncSession,
        email: str,
        exclude_id: int | None = None,
    ) -> Contact | None:
        """Find an active contact by email to prevent duplicates."""
        query = select(Contact).where(
            Contact.email == email,
            Contact.is_deleted == False,
        )
        if exclude_id is not None:
            query = query.where(Contact.id != exclude_id)
        result = await db.execute(query)
        return result.scalars().first()

    async def get_by_phone(
        self,
        db: AsyncSession,
        phone: str,
        exclude_id: int | None = None,
    ) -> Contact | None:
        """Find an active contact by phone number to prevent duplicates."""
        query = select(Contact).where(
            Contact.phone == phone,
            Contact.is_deleted == False,
        )
        if exclude_id is not None:
            query = query.where(Contact.id != exclude_id)
        result = await db.execute(query)
        return result.scalars().first()

    async def exists_by_email(
        self,
        db: AsyncSession,
        email: str,
        exclude_id: int | None = None,
    ) -> bool:
        """Check via PostgreSQL EXISTS whether an active contact with this email exists."""
        stmt = select(Contact.id).where(
            Contact.email == email.strip().lower(),
            Contact.is_deleted == False,
        )
        if exclude_id is not None:
            stmt = stmt.where(Contact.id != exclude_id)
        result = await db.execute(select(stmt.exists()))
        return bool(result.scalar())

    async def exists_by_phone(
        self,
        db: AsyncSession,
        phone: str,
        exclude_id: int | None = None,
    ) -> bool:
        """Check via PostgreSQL EXISTS whether an active contact with this phone exists."""
        stmt = select(Contact.id).where(
            Contact.phone == phone.strip(),
            Contact.is_deleted == False,
        )
        if exclude_id is not None:
            stmt = stmt.where(Contact.id != exclude_id)
        result = await db.execute(select(stmt.exists()))
        return bool(result.scalar())

    async def get_deleted_by_phone_or_email(
        self,
        db: AsyncSession,
        phone: str | None = None,
        email: str | None = None,
    ) -> Contact | None:
        """Find a soft-deleted contact in the trash matching the given phone or email."""
        conditions = []
        if phone and phone.strip():
            conditions.append(Contact.phone == phone.strip())
        if email and email.strip():
            conditions.append(Contact.email == email.strip().lower())
        if not conditions:
            return None
        stmt = select(Contact).where(Contact.is_deleted == True, or_(*conditions)).limit(1)
        return (await db.execute(stmt)).scalar_one_or_none()

    async def search(
        self,
        db: AsyncSession,
        query: str | None = None,
        stage: ContactStage | None = None,
        source: ContactSource | None = None,
        owner_id: int | None = None,
        priority: str | None = None,
        health_category: str | None = None,
        sort_by: str = "created_at",
        sort_order: str = "desc",
        include_deleted: bool = False,
        only_deleted: bool = False,
        skip: int = 0,
        limit: int = 50,
    ) -> tuple[Sequence[Contact], int]:
        """
        Advanced contact search and sorting:
        - Unified smart search supporting Arabic normalization and trigram similarity.
        - Filtering by stage, source, priority, owner, or customer health category.
        - Flexible sorting by created/updated date, name, deal value, priority, or health score.
        - Returns paginated results along with the total matching count.
        """
        stmt = select(Contact)

        if only_deleted:
            stmt = stmt.where(Contact.is_deleted == True)
        elif not include_deleted:
            stmt = stmt.where(Contact.is_deleted == False)

        if query and query.strip():
            stmt = stmt.where(
                apply_smart_table_search(
                    query,
                    Contact.name,
                    Contact.email,
                    Contact.phone,
                    Contact.company,
                    Contact.job_title,
                    Contact.notes,
                )
            )

        if stage:
            stmt = stmt.where(Contact.stage == stage)

        if source:
            stmt = stmt.where(Contact.source == source)

        if priority:
            stmt = stmt.where(Contact.priority == priority)

        if owner_id:
            stmt = stmt.where(Contact.owner_id == owner_id)

        from nexuscrm.modules.pipeline.models import Deal
        from nexuscrm.modules.tickets.models import Ticket

        deals_sum_sub = (
            select(func.coalesce(func.sum(Deal.value), Decimal("0.00")))
            .where(
                Deal.contact_id == Contact.id,
                Deal.is_deleted.is_(False),
                Deal.stage != ContactStage.LOST,
            )
            .scalar_subquery()
            .label("deals_sum")
        )
        deals_cnt_sub = (
            select(func.count(Deal.id))
            .where(
                Deal.contact_id == Contact.id,
                Deal.is_deleted.is_(False),
                Deal.stage != ContactStage.LOST,
            )
            .scalar_subquery()
            .label("deals_cnt")
        )

        if health_category:
            health_cond = _build_health_category_filter(
                health_category, deals_sum_sub, deals_cnt_sub
            )
            if health_cond is not None:
                stmt = stmt.where(health_cond)

        # حساب إجمالي عدد النتائج المطابقة للفلتر
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total_count = (await db.execute(count_stmt)).scalar() or 0

        # ترتيب النتائج
        order_clauses = []
        is_asc = sort_order.lower() == "asc"

        if sort_by in ("health", "health_score"):
            health_expr = _build_contact_health_score_expr(deals_sum_sub)
            order_clauses.append(health_expr.asc() if is_asc else health_expr.desc())
        elif sort_by == "name":
            order_clauses.append(Contact.name.asc() if is_asc else Contact.name.desc())
        elif sort_by == "deals_value":
            order_clauses.append(deals_sum_sub.asc() if is_asc else deals_sum_sub.desc())
        elif sort_by == "priority":
            order_clauses.append(Contact.priority.asc() if is_asc else Contact.priority.desc())
        else:
            order_clauses.extend(
                [
                    Contact.updated_at.asc() if is_asc else Contact.updated_at.desc(),
                    Contact.id.asc() if is_asc else Contact.id.desc(),
                ]
            )

        # جلب السجلات مرتبة مع تحميل الصفقات والمسؤول وإرفاق المجاميع المحسوبة من محرك قاعدة البيانات
        stmt = (
            stmt.add_columns(deals_sum_sub, deals_cnt_sub)
            .options(
                selectinload(Contact.deals.and_(Deal.is_deleted.is_(False))),
                selectinload(Contact.owner),
                selectinload(Contact.tickets.and_(Ticket.is_deleted.is_(False))),
            )
            .order_by(*order_clauses)
            .offset(skip)
            .limit(limit)
        )
        result = await db.execute(stmt)
        rows = result.all()
        contacts = []
        for row in rows:
            c = row[0]
            c._total_deals_value = Decimal(str(row[1]))
            c._active_deals_count = int(row[2])
            contacts.append(c)

        return contacts, total_count

    async def bulk_update_stage(
        self,
        db: AsyncSession,
        contact_ids: list[int],
        stage: ContactStage,
    ) -> int:
        """Bulk-update the pipeline stage for multiple active contacts."""
        from sqlalchemy import update

        stmt = (
            update(Contact)
            .where(Contact.id.in_(contact_ids), Contact.is_deleted == False)
            .values(stage=stage, updated_at=datetime.now(UTC))
        )
        result = await db.execute(stmt)
        await db.commit()
        return result.rowcount

    async def bulk_soft_delete(
        self,
        db: AsyncSession,
        contact_ids: list[int],
    ) -> int:
        """Bulk soft-delete active contacts by moving them to the trash."""
        from sqlalchemy import update

        stmt = (
            update(Contact)
            .where(Contact.id.in_(contact_ids), Contact.is_deleted == False)
            .values(is_deleted=True, deleted_at=datetime.now(UTC), updated_at=datetime.now(UTC))
        )
        result = await db.execute(stmt)
        await db.commit()
        return result.rowcount

    async def get_all_for_export(
        self,
        db: AsyncSession,
        query: str | None = None,
        stage: ContactStage | None = None,
        source: ContactSource | None = None,
        priority: str | None = None,
        owner_id: int | None = None,
        include_deleted: bool = False,
    ) -> Sequence[Contact]:
        """Fetch all matching contacts with SQL-computed deal totals for fast CSV export."""
        from decimal import Decimal

        from nexuscrm.modules.pipeline.models import Deal
        from nexuscrm.modules.tickets.models import Ticket

        deals_sum_sub = (
            select(func.coalesce(func.sum(Deal.value), Decimal("0.00")))
            .where(
                Deal.contact_id == Contact.id,
                Deal.is_deleted.is_(False),
                Deal.stage != ContactStage.LOST,
            )
            .scalar_subquery()
            .label("deals_sum")
        )
        deals_cnt_sub = (
            select(func.count(Deal.id))
            .where(
                Deal.contact_id == Contact.id,
                Deal.is_deleted.is_(False),
                Deal.stage != ContactStage.LOST,
            )
            .scalar_subquery()
            .label("deals_cnt")
        )

        stmt = (
            select(Contact)
            .add_columns(deals_sum_sub, deals_cnt_sub)
            .options(
                selectinload(Contact.owner),
                selectinload(Contact.deals.and_(Deal.is_deleted.is_(False))),
                selectinload(Contact.tickets.and_(Ticket.is_deleted.is_(False))),
            )
        )
        if not include_deleted:
            stmt = stmt.where(Contact.is_deleted == False)

        if query:
            clean_query = f"%{query.strip()}%"
            stmt = stmt.where(
                or_(
                    Contact.name.ilike(clean_query),
                    Contact.email.ilike(clean_query),
                    Contact.phone.ilike(clean_query),
                    Contact.company.ilike(clean_query),
                )
            )

        if stage:
            stmt = stmt.where(Contact.stage == stage)

        if source:
            stmt = stmt.where(Contact.source == source)

        if priority:
            stmt = stmt.where(Contact.priority == priority)

        if owner_id:
            stmt = stmt.where(Contact.owner_id == owner_id)

        stmt = stmt.order_by(Contact.updated_at.desc().nulls_last(), Contact.id.desc())
        result = await db.execute(stmt)
        rows = result.all()
        contacts = []
        for row in rows:
            c = row[0]
            c._total_deals_value = Decimal(str(row[1]))
            c._active_deals_count = int(row[2])
            contacts.append(c)
        return contacts

    async def soft_delete(self, db: AsyncSession, contact: Contact) -> Contact:
        """Mark a contact as soft-deleted and record `deleted_at`."""
        contact.is_deleted = True
        contact.deleted_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(contact)
        return contact

    async def restore(self, db: AsyncSession, contact: Contact) -> Contact:
        """Restore a soft-deleted contact back to active status."""
        contact.is_deleted = False
        contact.deleted_at = None
        await db.commit()
        await db.refresh(contact)
        return contact

    async def hard_delete(self, db: AsyncSession, contact: Contact) -> None:
        """Permanently delete a contact from the database (purge from trash)."""
        await db.delete(contact)
        await db.commit()

    async def count_by_stage(self, db: AsyncSession) -> dict[str, int]:
        """Count active contacts across all six pipeline stages directly in PostgreSQL."""
        sql = text("""
            WITH stages AS (
                SELECT unnest(ARRAY['LEAD', 'QUALIFIED', 'PROPOSAL', 'NEGOTIATION', 'WON', 'LOST']::text[]) AS stage
            )
            SELECT LOWER(s.stage) AS stage, COUNT(c.id) AS count
            FROM stages s
            LEFT JOIN contacts c ON c.stage = s.stage AND c.is_deleted = false
            GROUP BY s.stage;
        """)
        result = await db.execute(sql)
        rows = result.all()
        return {row.stage: int(row.count) for row in rows}

    async def count_active(self, db: AsyncSession) -> int:
        """Count total active (non-deleted) contacts directly in PostgreSQL."""
        stmt = select(func.count(Contact.id)).where(Contact.is_deleted == False)
        return (await db.execute(stmt)).scalar() or 0

    async def count_deleted(self, db: AsyncSession) -> int:
        """Count soft-deleted contacts currently in the trash."""
        stmt = select(func.count(Contact.id)).where(Contact.is_deleted == True)
        return (await db.execute(stmt)).scalar() or 0

    async def get_contacts_grouped_by_stage(
        self,
        db: AsyncSession,
        limit_per_stage: int = 50,
    ) -> dict[str, list[dict[str, Any]]]:
        """
        Fetch active contacts grouped by the six Kanban stages directly in PostgreSQL:
        - Combines a window function with JSON aggregation.
        - Avoids Python-side looping and sorting overhead.
        """
        sql = text("""
            WITH ranked_contacts AS (
                SELECT
                    id, name, phone, email, stage, notes,
                    ROW_NUMBER() OVER (PARTITION BY stage ORDER BY id DESC) as rn
                FROM contacts
                WHERE is_deleted = false
            ),
            stages AS (
                SELECT unnest(ARRAY['LEAD', 'QUALIFIED', 'PROPOSAL', 'NEGOTIATION', 'WON', 'LOST']::text[]) AS stage
            )
            SELECT
                LOWER(s.stage) AS stage,
                COALESCE(
                    json_agg(
                        json_build_object(
                            'id', c.id,
                            'name', c.name,
                            'phone', c.phone,
                            'email', c.email,
                            'stage', LOWER(c.stage),
                            'notes', c.notes
                        ) ORDER BY c.id DESC
                    ) FILTER (WHERE c.id IS NOT NULL),
                    '[]'::json
                ) AS contacts
            FROM stages s
            LEFT JOIN ranked_contacts c ON c.stage = s.stage AND c.rn <= :limit_per_stage
            GROUP BY s.stage;
        """)
        result = await db.execute(sql, {"limit_per_stage": limit_per_stage})
        rows = result.all()
        return {row.stage: row.contacts for row in rows}

    async def _match_exact(
        self,
        db: AsyncSession,
        column,
        value: str,
        reason: str,
        exclude_id: int | None,
        seen_ids: set[int],
        candidates: list[tuple[Contact, float, str]],
    ) -> None:
        stmt = select(Contact).where(Contact.is_deleted.is_(False), column == value)
        if exclude_id:
            stmt = stmt.where(Contact.id != exclude_id)
        res = await db.execute(stmt)
        for c in res.scalars().all():
            if c.id not in seen_ids:
                seen_ids.add(c.id)
                candidates.append((c, 100.0, reason))

    async def _match_similarity(
        self,
        db: AsyncSession,
        column,
        value: str,
        threshold: float,
        reason_template: str,
        exclude_id: int | None,
        seen_ids: set[int],
        candidates: list[tuple[Contact, float, str]],
        limit: int,
    ) -> None:
        try:
            sim_expr = func.similarity(column, value).label("sim")
            stmt = select(Contact, sim_expr).where(
                Contact.is_deleted.is_(False), sim_expr >= threshold
            )
            if exclude_id:
                stmt = stmt.where(Contact.id != exclude_id)
            res = await db.execute(stmt.order_by(sim_expr.desc()).limit(limit))
            for c, score in res.all():
                if c.id not in seen_ids:
                    seen_ids.add(c.id)
                    pct = round(float(score) * 100, 1)
                    candidates.append((c, pct, reason_template.format(pct=pct)))
        except Exception:
            stmt = select(Contact).where(Contact.is_deleted.is_(False), column.ilike(f"%{value}%"))
            if exclude_id:
                stmt = stmt.where(Contact.id != exclude_id)
            res = await db.execute(stmt.limit(limit))
            for c in res.scalars().all():
                if c.id not in seen_ids:
                    seen_ids.add(c.id)
                    candidates.append((c, 85.0, "تطابق جزئي في النص"))

    async def find_potential_duplicates(
        self,
        db: AsyncSession,
        name: str | None = None,
        company: str | None = None,
        email: str | None = None,
        phone: str | None = None,
        exclude_id: int | None = None,
        limit: int = 5,
    ) -> list[tuple[Contact, float, str]]:
        """
        Detect potential duplicate contacts via exact and fuzzy text matching:
        Checks email, phone, and pg_trgm similarity on name and company.
        Returns a list of `(contact, score_0_to_100, reason)`.
        """
        candidates: list[tuple[Contact, float, str]] = []
        seen_ids: set[int] = {exclude_id} if exclude_id else set()

        clean_email = email.strip().lower() if email and email.strip() else None
        clean_phone = phone.strip() if phone and phone.strip() else None
        clean_name = name.strip() if name and name.strip() else None
        clean_company = company.strip() if company and company.strip() else None

        if clean_email:
            await self._match_exact(
                db,
                func.lower(Contact.email),
                clean_email,
                "تطابق تام في البريد الإلكتروني",
                exclude_id,
                seen_ids,
                candidates,
            )
        if clean_phone:
            # فحص سلة المحذوفات أولاً لتنبيه المستخدم بإمكانية الاستعادة
            deleted_c = await self.get_deleted_by_phone_or_email(db, clean_phone, clean_email)
            if deleted_c and deleted_c.id not in seen_ids:
                seen_ids.add(deleted_c.id)
                candidates.append(
                    (
                        deleted_c,
                        100.0,
                        "هذا الرقم مسجل لعميل في سلة المحذوفات — هل ترغب في استعادته؟",
                    )
                )

            await self._match_exact(
                db,
                Contact.phone,
                clean_phone,
                "تطابق تام في رقم الهاتف",
                exclude_id,
                seen_ids,
                candidates,
            )
            # تطبيع رقم الهاتف لمطابقة الصيغ المختلفة (المحلية والدولية)
            digits = re.sub(r"\D", "", clean_phone)
            if len(digits) >= 9:
                normalized_suffix = digits[-9:]
                stmt_phone = select(Contact).where(
                    Contact.is_deleted.is_(False),
                    Contact.phone.ilike(f"%{normalized_suffix}"),
                )
                if exclude_id:
                    stmt_phone = stmt_phone.where(Contact.id != exclude_id)
                res_phone = await db.execute(stmt_phone.limit(limit))
                for c in res_phone.scalars().all():
                    if c.id not in seen_ids:
                        seen_ids.add(c.id)
                        candidates.append((c, 95.0, "تطابق رقم الهاتف بالصيغة الدولية والمحلية"))

        if clean_name:
            if len(clean_name) >= 3:
                await self._match_similarity(
                    db,
                    Contact.name,
                    clean_name,
                    0.35,
                    "تشابه في الاسم بنسبة {pct}%",
                    exclude_id,
                    seen_ids,
                    candidates,
                    limit,
                )
            else:
                # حماية الأسماء الثنائية القصيرة (Short-Query Prefix Fallback)
                stmt_prefix = select(Contact).where(
                    Contact.is_deleted.is_(False),
                    Contact.name.ilike(f"{clean_name}%"),
                )
                if exclude_id:
                    stmt_prefix = stmt_prefix.where(Contact.id != exclude_id)
                res_prefix = await db.execute(stmt_prefix.limit(limit))
                for c in res_prefix.scalars().all():
                    if c.id not in seen_ids:
                        seen_ids.add(c.id)
                        candidates.append((c, 85.0, "تطابق بادئة الاسم القصير بنسبة 85%"))
        if clean_company and len(clean_company) >= 4:
            await self._match_similarity(
                db,
                Contact.company,
                clean_company,
                0.50,
                "تشابه في اسم الشركة بنسبة {pct}%",
                exclude_id,
                seen_ids,
                candidates,
                limit,
            )

        candidates.sort(key=lambda x: x[1], reverse=True)
        return candidates[:limit]

    async def merge_contacts(
        self,
        db: AsyncSession,
        primary_id: int,
        secondary_id: int,
        field_updates: dict[str, Any] | None = None,
        append_notes: bool = True,
    ) -> dict[str, Any]:
        """
        Atomic contact merge engine:
        1. Acquires row locks in ascending ID order to prevent deadlocks.
        2. Migrates deals, tickets, interactions, and workflow runs from secondary to primary.
        3. Resolves active deal title conflicts automatically.
        4. Soft-deletes the secondary contact and updates primary contact fields.
        """
        from datetime import UTC, datetime

        from sqlalchemy import update

        from nexuscrm.modules.interactions.models import Interaction
        from nexuscrm.modules.pipeline.models import Deal
        from nexuscrm.modules.tickets.models import Ticket
        from nexuscrm.modules.workflows.models import WorkflowRun

        if primary_id == secondary_id:
            raise ValueError("لا يمكن دمج العميل مع نفسه.")

        # 1. قفل السجلين بترتيب تصاعدي ثابت لمنع أي Deadlock بين المعاملات المتزامنة
        first_id, second_id = min(primary_id, secondary_id), max(primary_id, secondary_id)
        stmt_first = select(Contact).where(Contact.id == first_id).with_for_update()
        stmt_second = select(Contact).where(Contact.id == second_id).with_for_update()

        res_first = await db.execute(stmt_first)
        contact_first = res_first.scalar_one_or_none()

        res_second = await db.execute(stmt_second)
        contact_second = res_second.scalar_one_or_none()

        primary = contact_first if primary_id == first_id else contact_second
        secondary = contact_second if secondary_id == second_id else contact_first

        if not primary or getattr(primary, "is_deleted", False):
            raise ValueError(f"العميل الأساسي (ID: {primary_id}) غير موجود أو محذوف.")
        if not secondary or getattr(secondary, "is_deleted", False):
            raise ValueError(f"العميل الثانوي (ID: {secondary_id}) غير موجود أو محذوف.")

        now_utc = datetime.now(UTC)
        now_iso = now_utc.isoformat()

        # 2. أرشفة العميل الثانوي أولاً مع flush لتحرير الفهارس الفريدة (phone/email) قبل نقل قيمه للأساسي
        secondary.is_deleted = True
        secondary.deleted_at = now_utc
        sec_custom = dict(secondary.custom_fields or {})
        sec_custom["merged_into_id"] = primary.id
        sec_custom["merged_at"] = now_iso
        secondary.custom_fields = sec_custom
        await db.flush()

        # 3. تحديث الحقول المختارة للعميل الأساسي وتطبيع الهاتف والبريد
        if field_updates:
            for k, v in field_updates.items():
                if v and hasattr(primary, k):
                    if k == "email" and isinstance(v, str):
                        setattr(primary, k, v.strip().lower())
                    elif k == "phone" and isinstance(v, str):
                        setattr(primary, k, v.strip())
                    else:
                        setattr(primary, k, v)

        # 4. إلحاق الملاحظات
        if append_notes and secondary.notes:
            header = f"\n\n--- [سجلات مدمجة من العميل #{secondary.id} ({secondary.name})] ---\n"
            primary.notes = (primary.notes or "") + header + secondary.notes

        # 5. حل تضارب عناوين الصفقات النشطة
        deals_stmt = select(Deal).where(Deal.contact_id == secondary.id, Deal.is_deleted.is_(False))
        deals_res = await db.execute(deals_stmt)
        secondary_deals = deals_res.scalars().all()

        existing_titles_stmt = select(func.lower(Deal.title)).where(
            Deal.contact_id == primary.id,
            Deal.is_deleted.is_(False),
        )
        existing_titles = set((await db.execute(existing_titles_stmt)).scalars().all())

        deals_migrated = len(secondary_deals)
        for deal in secondary_deals:
            t_lower = deal.title.strip().lower()
            if t_lower in existing_titles:
                deal.title = f"{deal.title} (مدمجة من #{secondary.id})"
            deal.contact_id = primary.id

        # 6. نقل التذاكر والتفاعلات وجلسات العمل
        tickets_stmt = (
            update(Ticket).where(Ticket.contact_id == secondary.id).values(contact_id=primary.id)
        )
        tickets_res = await db.execute(tickets_stmt)
        tickets_migrated = int(tickets_res.rowcount or 0)

        interactions_stmt = (
            update(Interaction)
            .where(Interaction.contact_id == secondary.id)
            .values(contact_id=primary.id)
        )
        inter_res = await db.execute(interactions_stmt)
        interactions_migrated = int(inter_res.rowcount or 0)

        workflows_stmt = (
            update(WorkflowRun)
            .where(WorkflowRun.contact_id == secondary.id)
            .values(contact_id=primary.id)
        )
        await db.execute(workflows_stmt)

        # 7. توثيق سجل الدمج في الـ JSONB للعميل الأساسي
        pri_custom = dict(primary.custom_fields or {})
        history = list(pri_custom.get("merged_from_ids", []))
        history.append(secondary.id)
        pri_custom["merged_from_ids"] = history
        primary.custom_fields = pri_custom

        await db.commit()
        await db.refresh(primary)

        return {
            "primary_id": primary.id,
            "secondary_id": secondary.id,
            "deals_migrated": deals_migrated,
            "tickets_migrated": tickets_migrated,
            "interactions_migrated": interactions_migrated,
            "status": "success",
        }


# كائن عام جاهز للحقن في الـ Services
contact_repository = ContactRepository()
