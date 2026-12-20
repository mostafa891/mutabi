from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from nexuscrm.core.query_helpers import apply_smart_table_search, normalize_arabic_py
from nexuscrm.core.repository import BaseRepository
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.interactions.models import Interaction
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket


class DealRepository(BaseRepository[Deal]):
    """
    Repository for deals data access.
    Handles queries against the deals table, stage grouping, and eager loading of related contacts.
    """

    def __init__(self):
        super().__init__(Deal)

    async def get_by_id(
        self,
        db: AsyncSession,
        deal_id: int,
        include_deleted: bool = False,
    ) -> Deal | None:
        """Fetch a deal by ID with its linked contact and assignee loaded."""
        query = (
            select(Deal)
            .options(selectinload(Deal.contact), selectinload(Deal.assigned_to))
            .where(Deal.id == deal_id)
        )
        if not include_deleted:
            query = query.where(Deal.is_deleted == False)
        result = await db.execute(query)
        return result.scalar_one_or_none()

    async def get_by_id_for_update(
        self,
        db: AsyncSession,
        deal_id: int,
        include_deleted: bool = False,
        skip_locked: bool = False,
    ) -> Deal | None:
        """Fetch a deal by ID with a row-level lock (SELECT ... FOR UPDATE), optionally skipping locked rows."""
        query = (
            select(Deal)
            .options(selectinload(Deal.contact), selectinload(Deal.assigned_to))
            .where(Deal.id == deal_id)
            .with_for_update(skip_locked=skip_locked)
        )
        if not include_deleted:
            query = query.where(Deal.is_deleted == False)
        result = await db.execute(query)
        return result.scalar_one_or_none()

    async def get_by_contact_id(
        self,
        db: AsyncSession,
        contact_id: int,
        include_deleted: bool = False,
    ) -> list[Deal]:
        """Fetch all deals for a given contact ordered from newest to oldest."""
        query = select(Deal).where(Deal.contact_id == contact_id)
        if not include_deleted:
            query = query.where(Deal.is_deleted == False)
        query = query.order_by(Deal.created_at.desc())
        result = await db.execute(query)
        return list(result.scalars().all())

    async def get_deals_grouped_by_stage(
        self,
        db: AsyncSession,
        search: str | None = None,
        stage: ContactStage | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """
        Fetch and group active deals across the six stages using PostgreSQL JSON aggregation:
        - Supports text search across deal title, notes, reference ID, and contact name/phone/email.
        - Supports optional filtering by stage.
        - Performs grouping, sorting, and contact joining in a single query.
        - Automatically excludes deals belonging to soft-deleted contacts.
        """
        params: dict[str, Any] = {}
        search_clause = ""
        if search and search.strip():
            clean_search = normalize_arabic_py(search)
            search_clause = """
                AND (
                    translate(COALESCE(d.title, ''), 'أإآٱةىؤئ', 'ااااهيءء') ILIKE :search
                    OR translate(COALESCE(d.notes, ''), 'أإآٱةىؤئ', 'ااااهيءء') ILIKE :search
                    OR d.reference_id ILIKE :search
                    OR EXISTS (
                        SELECT 1 FROM contacts c3
                        WHERE c3.id = d.contact_id
                          AND (
                              translate(COALESCE(c3.name, ''), 'أإآٱةىؤئ', 'ااااهيءء') ILIKE :search
                              OR c3.phone ILIKE :search
                              OR c3.email ILIKE :search
                          )
                    )
                )
            """
            params["search"] = f"%{clean_search}%"

        stage_where = ""
        if stage:
            stage_where = "WHERE LOWER(s.stage) = :selected_stage"
            params["selected_stage"] = (
                stage.value.lower() if hasattr(stage, "value") else str(stage).lower()
            )

        sql = text(f"""
            WITH stages AS (
                SELECT unnest(ARRAY['LEAD', 'QUALIFIED', 'PROPOSAL', 'NEGOTIATION', 'WON', 'LOST']::text[]) AS stage
            )
            SELECT
                LOWER(s.stage) AS stage,
                COALESCE(
                    json_agg(
                        json_build_object(
                            'id', d.id,
                            'reference_id', d.reference_id,
                            'title', d.title,
                            'value', d.value,
                            'currency', d.currency,
                            'stage', LOWER(d.stage),
                            'probability', d.probability,
                            'next_action_at', d.next_action_at,
                            'next_action_state', CASE
                                WHEN LOWER(d.stage::text) IN ('won', 'lost') THEN 'future_gray'
                                WHEN d.next_action_at IS NULL THEN 'unscheduled_amber'
                                WHEN d.next_action_at < NOW() THEN 'overdue_red'
                                WHEN CAST((d.next_action_at AT TIME ZONE 'UTC' AT TIME ZONE 'Africa/Cairo') AS date) = CAST((NOW() AT TIME ZONE 'Africa/Cairo') AS date) THEN 'today_green'
                                ELSE 'future_gray'
                            END,
                            'has_urgent_open_ticket', EXISTS (
                                SELECT 1 FROM tickets t
                                WHERE t.contact_id = d.contact_id
                                  AND t.is_deleted = false
                                  AND LOWER(t.status::text) IN ('open', 'in_progress')
                                  AND (LOWER(t.priority::text) = 'urgent' OR t.is_sla_breached = true)
                            ),
                            'notes', d.notes,
                            'lost_reason', d.lost_reason,
                            'ai_detected_loss_reason', d.ai_detected_loss_reason,
                            'stage_entered_at', d.stage_entered_at,
                            'updated_at', d.updated_at,
                            'contact_id', d.contact_id,
                            'assigned_to', CASE
                                WHEN u.id IS NOT NULL THEN json_build_object(
                                    'id', u.id,
                                    'full_name', u.full_name,
                                    'email', u.email
                                )
                                ELSE NULL
                            END,
                            'contact', CASE
                                WHEN c.id IS NOT NULL THEN json_build_object(
                                    'id', c.id,
                                    'name', c.name,
                                    'phone', c.phone,
                                    'email', c.email
                                )
                                ELSE NULL
                            END
                        ) ORDER BY
                            CASE
                                WHEN LOWER(d.stage::text) NOT IN ('won', 'lost') AND d.next_action_at IS NOT NULL AND d.next_action_at < NOW() THEN 0
                                WHEN LOWER(d.stage::text) NOT IN ('won', 'lost') AND (
                                    EXTRACT(EPOCH FROM NOW() - COALESCE(d.stage_entered_at, d.updated_at, d.created_at)) / 86400.0 >= 14
                                ) THEN 1
                                WHEN LOWER(d.stage::text) NOT IN ('won', 'lost') AND CAST((d.next_action_at AT TIME ZONE 'UTC' AT TIME ZONE 'Africa/Cairo') AS date) = CAST((NOW() AT TIME ZONE 'Africa/Cairo') AS date) THEN 2
                                WHEN LOWER(d.stage::text) NOT IN ('won', 'lost') AND d.next_action_at IS NOT NULL THEN 3
                                ELSE 4
                            END ASC,
                            d.created_at DESC
                    ) FILTER (WHERE d.id IS NOT NULL),
                    '[]'::json
                ) AS deals
            FROM stages s
            LEFT JOIN deals d ON LOWER(d.stage::text) = LOWER(s.stage) AND d.is_deleted = false
                AND EXISTS (SELECT 1 FROM contacts c2 WHERE c2.id = d.contact_id AND c2.is_deleted = false)
                {search_clause}
            LEFT JOIN contacts c ON d.contact_id = c.id AND c.is_deleted = false
            LEFT JOIN users u ON d.assigned_to_user_id = u.id
            {stage_where}
            GROUP BY s.stage;
        """)
        result = await db.execute(sql, params)
        rows = result.all()
        return {row.stage: row.deals for row in rows}

    async def get_pipeline_stats(
        self,
        db: AsyncSession,
        search: str | None = None,
        stage: ContactStage | None = None,
    ) -> dict[str, dict[str, Any]]:
        """
        Compute per-stage pipeline counts and financial totals in PostgreSQL.
        Supports matching search filters to update column headers accurately.
        """
        params: dict[str, Any] = {}
        search_clause = ""
        if search and search.strip():
            clean_search = normalize_arabic_py(search)
            search_clause = """
                AND (
                    translate(COALESCE(d.title, ''), 'أإآٱةىؤئ', 'ااااهيءء') ILIKE :search
                    OR translate(COALESCE(d.notes, ''), 'أإآٱةىؤئ', 'ااااهيءء') ILIKE :search
                    OR d.reference_id ILIKE :search
                    OR EXISTS (
                        SELECT 1 FROM contacts c3
                        WHERE c3.id = d.contact_id
                          AND (
                              translate(COALESCE(c3.name, ''), 'أإآٱةىؤئ', 'ااااهيءء') ILIKE :search
                              OR c3.phone ILIKE :search
                              OR c3.email ILIKE :search
                          )
                    )
                )
            """
            params["search"] = f"%{clean_search}%"

        stage_where = ""
        if stage:
            stage_where = "WHERE LOWER(s.stage) = :selected_stage"
            params["selected_stage"] = (
                stage.value.lower() if hasattr(stage, "value") else str(stage).lower()
            )

        sql = text(f"""
            WITH stages AS (
                SELECT unnest(ARRAY['LEAD', 'QUALIFIED', 'PROPOSAL', 'NEGOTIATION', 'WON', 'LOST']::text[]) AS stage
            )
            SELECT
                LOWER(s.stage) AS stage,
                COUNT(d.id) AS count,
                COALESCE(SUM(d.value), 0) AS total_value,
                COUNT(DISTINCT d.currency) AS currency_count,
                MAX(d.currency) AS single_currency
            FROM stages s
            LEFT JOIN deals d ON LOWER(d.stage::text) = LOWER(s.stage) AND d.is_deleted = false
                AND EXISTS (SELECT 1 FROM contacts c2 WHERE c2.id = d.contact_id AND c2.is_deleted = false)
                {search_clause}
            {stage_where}
            GROUP BY s.stage;
        """)
        result = await db.execute(sql, params)
        rows = result.all()
        return {
            row.stage: {
                "count": int(row.count),
                "total_value": Decimal(str(row.total_value)),
                "currency": row.single_currency or "SAR",
                "is_multi_currency": (row.currency_count or 0) > 1,
            }
            for row in rows
        }

    async def get_pipeline_financial_summary(
        self,
        db: AsyncSession,
        search: str | None = None,
        stage: ContactStage | None = None,
    ) -> dict[str, Any]:
        """
        Compute overall pipeline financial metrics directly in PostgreSQL:
        - Active deal count (COUNT)
        - Total value (SUM)
        - Probability-weighted value (WEIGHTED SUM)
        - Multi-currency indicator flag
        """
        clean_search = normalize_arabic_py(search) if search and search.strip() else None
        params: dict[str, Any] = {
            "search": f"%{clean_search}%" if clean_search else None,
            "selected_stage": (
                stage.value.lower() if hasattr(stage, "value") else str(stage).lower()
            )
            if stage
            else None,
        }

        where_clauses = ["d.is_deleted = false", "c.is_deleted = false"]
        if clean_search:
            where_clauses.append("""
                (
                    translate(COALESCE(d.title, ''), 'أإآٱةىؤئ', 'ااااهيءء') ILIKE :search
                    OR translate(COALESCE(d.notes, ''), 'أإآٱةىؤئ', 'ااااهيءء') ILIKE :search
                    OR d.reference_id ILIKE :search
                    OR translate(COALESCE(c.name, ''), 'أإآٱةىؤئ', 'ااااهيءء') ILIKE :search
                    OR c.phone ILIKE :search
                    OR c.email ILIKE :search
                )
            """)
        if stage:
            where_clauses.append("LOWER(d.stage::text) = :selected_stage")

        query_str = f"""
            SELECT
                count(d.id) AS total_count,
                coalesce(sum(d.value), 0) AS total_value,
                coalesce(sum(d.value * d.probability / 100), 0) AS weighted_value,
                count(distinct d.currency) AS currency_count,
                max(d.currency) AS single_currency
            FROM deals d
            JOIN contacts c ON d.contact_id = c.id
            WHERE {" AND ".join(where_clauses)}
        """
        result = await db.execute(text(query_str), params)
        row = result.one()
        return {
            "total_count": int(row.total_count),
            "total_value": Decimal(str(row.total_value)),
            "weighted_value": Decimal(str(row.weighted_value)),
            "currency": row.single_currency or "SAR",
            "is_multi_currency": (row.currency_count or 0) > 1,
        }

    async def count_all(self, db: AsyncSession) -> int:
        """Return the total count of active (non-deleted) deals."""
        query = select(func.count(Deal.id)).where(Deal.is_deleted == False)
        result = await db.execute(query)
        return result.scalar() or 0

    async def soft_delete(self, db: AsyncSession, deal: Deal) -> Deal:
        """Soft-delete a deal record."""
        deal.is_deleted = True
        deal.deleted_at = datetime.now(UTC)
        db.add(deal)
        await db.commit()
        await db.refresh(deal)
        return deal

    async def restore(self, db: AsyncSession, deal: Deal) -> Deal:
        """Restore a soft-deleted deal from the trash bin."""
        deal.is_deleted = False
        deal.deleted_at = None
        db.add(deal)
        await db.commit()
        await db.refresh(deal)
        return deal

    async def purge(self, db: AsyncSession, deal: Deal) -> None:
        """Permanently delete a deal record from the database."""
        await db.delete(deal)
        await db.commit()

    async def get_trash_count(self, db: AsyncSession) -> int:
        """Return the total count of soft-deleted deals in the trash bin."""
        query = select(func.count(Deal.id)).where(Deal.is_deleted == True)
        result = await db.execute(query)
        return result.scalar() or 0

    async def exists_open_deal_with_title(
        self,
        db: AsyncSession,
        contact_id: int,
        title: str,
        exclude_deal_id: int | None = None,
    ) -> bool:
        """
        Check via PostgreSQL EXISTS whether an open deal with the same title exists for a contact.
        Avoids loading deal records into Python memory for validation.
        """
        from nexuscrm.modules.contacts.models import ContactStage

        stmt = select(Deal.id).where(
            Deal.contact_id == contact_id,
            func.lower(func.trim(Deal.title)) == title.strip().lower(),
            Deal.stage.notin_([ContactStage.WON, ContactStage.LOST]),
            Deal.is_deleted == False,
        )
        if exclude_deal_id is not None:
            stmt = stmt.where(Deal.id != exclude_deal_id)
        result = await db.execute(select(stmt.exists()))
        return bool(result.scalar())

    async def bulk_sync_stage_for_contact(
        self,
        db: AsyncSession,
        contact_id: int,
        new_stage: Any,
    ) -> int:
        """
        Synchronize the stage of all open deals for a contact in a single SQL UPDATE statement.
        Excludes terminal stages (WON and LOST).
        """
        from sqlalchemy import update

        from nexuscrm.modules.contacts.models import ContactStage

        stmt = (
            update(Deal)
            .where(
                Deal.contact_id == contact_id,
                Deal.is_deleted == False,
                Deal.stage.notin_([ContactStage.WON, ContactStage.LOST]),
            )
            .values(stage=new_stage, updated_at=datetime.now(UTC))
        )
        result = await db.execute(stmt)
        await db.commit()
        return result.rowcount

    async def get_contact_deals_summary(
        self,
        db: AsyncSession,
        contact_id: int,
    ) -> dict[str, Any]:
        """Compute the count and total value of a contact's non-lost, non-deleted deals in PostgreSQL."""
        stmt = select(
            func.count(Deal.id).label("count"),
            func.coalesce(func.sum(Deal.value), Decimal("0.00")).label("total_value"),
        ).where(
            Deal.contact_id == contact_id,
            Deal.is_deleted.is_(False),
            Deal.stage != ContactStage.LOST,
        )
        result = await db.execute(stmt)
        row = result.one()
        return {
            "count": int(row.count),
            "total_value": Decimal(str(row.total_value)),
        }

    async def count_rotting_deals(self, db: AsyncSession) -> int:
        """Count rotting deals directly via the centralized SQL hybrid expression."""
        query = select(func.count(Deal.id)).where(Deal.is_rotting.is_(True))
        result = await db.execute(query)
        return result.scalar() or 0

    async def search_deals_table(
        self,
        db: AsyncSession,
        search: str | None = None,
        stage: Any | None = None,
        view_deleted: bool = False,
        rotting_only: bool = False,
        sort_by: str = "created_at",
        sort_order: str = "desc",
        page: int = 1,
        limit: int = 25,
    ) -> tuple[list[Deal], int]:
        """
        Fetch and filter deals for the paginated table view with sorting and smart search.
        Combines Arabic normalization and trigram similarity via apply_smart_table_search,
        and supports database-level Deal.is_rotting filtering.
        """
        stmt = (
            select(Deal)
            .outerjoin(Contact, Deal.contact_id == Contact.id)
            .options(selectinload(Deal.contact), selectinload(Deal.assigned_to))
        )
        count_stmt = select(func.count(Deal.id)).outerjoin(Contact, Deal.contact_id == Contact.id)

        if view_deleted:
            stmt = stmt.where(Deal.is_deleted == True)
            count_stmt = count_stmt.where(Deal.is_deleted == True)
        else:
            stmt = stmt.where(Deal.is_deleted == False)
            count_stmt = count_stmt.where(Deal.is_deleted == False)

        if stage:
            stmt = stmt.where(Deal.stage == stage)
            count_stmt = count_stmt.where(Deal.stage == stage)

        if rotting_only:
            stmt = stmt.where(Deal.is_rotting.is_(True))
            count_stmt = count_stmt.where(Deal.is_rotting.is_(True))

        if search and search.strip():
            filter_search = apply_smart_table_search(
                search,
                Deal.title,
                Deal.notes,
                Deal.reference_id,
                Contact.name,
                Contact.phone,
                Contact.email,
            )
            stmt = stmt.where(filter_search)
            count_stmt = count_stmt.where(filter_search)

        total_count = (await db.execute(count_stmt)).scalar() or 0

        # ترتيب النتائج
        is_asc = sort_order.lower() == "asc"
        if sort_by == "rotting":
            stmt = stmt.order_by(Deal.is_rotting.desc(), Deal.updated_at.asc())
        elif sort_by == "value":
            stmt = stmt.order_by(Deal.value.asc() if is_asc else Deal.value.desc())
        elif sort_by == "probability":
            stmt = stmt.order_by(Deal.probability.asc() if is_asc else Deal.probability.desc())
        elif sort_by == "title":
            stmt = stmt.order_by(Deal.title.asc() if is_asc else Deal.title.desc())
        else:
            stmt = stmt.order_by(
                case(
                    (Deal.stage.in_([ContactStage.WON, ContactStage.LOST]), 1),
                    else_=0,
                ),
                Deal.is_rotting.desc(),
                Deal.created_at.asc() if is_asc else Deal.created_at.desc(),
            )

        offset = max(0, (page - 1) * limit)
        stmt = stmt.offset(offset).limit(limit)

        result = await db.execute(stmt)
        deals = list(result.scalars().all())
        return deals, total_count

    async def get_workqueue_deals(
        self,
        db: AsyncSession,
        user_id: int | None = None,
        limit: int = 30,
    ) -> list[Deal]:
        """Fetch prioritized active deals for the sales workqueue."""
        user_filter = [
            Deal.is_deleted.is_(False),
            Deal.stage.notin_([ContactStage.WON, ContactStage.LOST]),
        ]
        if user_id is not None:
            user_filter.append(
                or_(Deal.assigned_to_user_id == user_id, Deal.assigned_to_user_id.is_(None))
            )

        stmt = (
            select(Deal)
            .options(selectinload(Deal.contact), selectinload(Deal.assigned_to))
            .where(and_(*user_filter))
            .order_by(
                case((Deal.is_rotting.is_(True), 0), else_=1),
                case((Deal.next_action_at.is_not(None), 0), else_=1),
                Deal.next_action_at.asc().nulls_last(),
                Deal.updated_at.asc(),
            )
            .limit(limit)
        )
        res = await db.execute(stmt)
        return list(res.scalars().all())

    async def get_contact_recent_interactions(
        self,
        db: AsyncSession,
        contact_id: int,
        limit: int = 10,
    ) -> list[Interaction]:
        """Fetch recent non-deleted interactions for a contact with author loaded."""
        stmt = (
            select(Interaction)
            .options(selectinload(Interaction.user))
            .where(
                Interaction.contact_id == contact_id,
                Interaction.is_deleted.is_(False),
            )
            .order_by(Interaction.created_at.desc())
            .limit(limit)
        )
        res = await db.execute(stmt)
        return list(res.scalars().all())

    async def get_handoff_ticket_summary(
        self,
        db: AsyncSession,
        deal_id: int,
    ) -> tuple[int, str | None] | None:
        """Fetch the latest auto-created handoff ticket ID and assignee name for a won deal."""
        row = (
            await db.execute(
                select(Ticket.id, User.full_name)
                .outerjoin(User, User.id == Ticket.assigned_to_user_id)
                .where(Ticket.deal_id == deal_id, Ticket.is_deleted.is_(False))
                .order_by(Ticket.id.desc())
                .limit(1)
            )
        ).first()
        if not row:
            return None
        return int(row[0]), row[1]


deal_repository = DealRepository()
