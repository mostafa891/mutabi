"""
src/nexuscrm/modules/dashboard/service.py
Dashboard metrics aggregation and morning activity cockpit service:
1. Strict multi-currency grouping to prevent blind summation across currencies.
2. SQL-level exponential probability decay for stagnant deals.
3. Role-scoped financial and statistical isolation for regular agents.
4. Safe closed win-rate calculation guarding against division by zero.
5. Standardized month-start timestamps in the local org timezone converted to UTC.
6. Batched/consolidated SQL queries to minimize response latency.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Float, and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from nexuscrm.core.config import settings
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact
from nexuscrm.modules.pipeline.models import ContactStage, Deal
from nexuscrm.modules.tickets.models import Ticket, TicketStatus

_ORG_TZ_NAME = getattr(settings, "APP_TIMEZONE", "Africa/Cairo")
try:
    ORG_TZ = ZoneInfo(_ORG_TZ_NAME)
except Exception:
    _ORG_TZ_NAME = "UTC"
    ORG_TZ = UTC


class DashboardService:
    """Statistical and financial calculation service for the dashboard and morning cockpit."""

    @staticmethod
    async def get_scoped_dashboard_metrics(
        session: AsyncSession,
        current_user: User,
        filter_user_id: int | None = None,
    ) -> dict[str, Any]:
        """
        Compute dashboard KPIs with accounting and engineering precision:
        - Monetary totals strictly grouped per active currency (SAR, EGP, USD, etc.).
        - Weighted forecasts apply exponential win-probability decay for stagnant deals.
        - Role isolation: AGENT users see only their own deals, tickets, and base metrics.
        """
        now_local = datetime.now(ORG_TZ)
        month_start_utc = now_local.replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        ).astimezone(UTC)
        now_utc = datetime.now(UTC)
        now_naive = now_utc.replace(tzinfo=None)

        # 1. إعداد فلاتر العزل الصارم (RBAC Scoping)
        deal_filters = [Deal.is_deleted.is_(False)]
        ticket_filters = [
            Ticket.is_deleted.is_(False),
            ~Ticket.subject.ilike("%Playwright%"),
        ]
        contact_filters = [Contact.is_deleted.is_(False)]

        target_agent_id = None
        if current_user.role == UserRole.AGENT:
            target_agent_id = current_user.id
        elif filter_user_id is not None:
            target_agent_id = filter_user_id

        if target_agent_id is not None:
            deal_filters.append(Deal.assigned_to_user_id == target_agent_id)
            ticket_filters.append(Ticket.assigned_to_user_id == target_agent_id)
            contact_filters.append(Contact.owner_id == target_agent_id)

        # 2. بناء معادلة التلاشي الأسّي الموزونة للصفقات الراكدة في PostgreSQL:
        # P_effective(d) = P_stage * e^(-0.05 * overdue_days)
        anchor_dt = func.coalesce(Deal.stage_entered_at, Deal.updated_at, Deal.created_at)
        stagnant_days = func.greatest(0.0, func.extract("epoch", func.now() - anchor_dt) / 86400.0)
        stage_limit = case(
            (Deal.stage == ContactStage.LEAD, 7.0),
            (Deal.stage == ContactStage.QUALIFIED, 14.0),
            (Deal.stage == ContactStage.PROPOSAL, 21.0),
            (Deal.stage == ContactStage.NEGOTIATION, 14.0),
            else_=14.0,
        )
        overdue_days_expr = func.greatest(0.0, stagnant_days - stage_limit)

        decayed_weighted_value = (
            Deal.value
            * (func.cast(Deal.probability, Float) / 100.0)
            * func.exp(-0.05 * overdue_days_expr)
        )

        # 3. الاستعلام التجميعي الموحد للصفقات مفصولاً حسب العملة (Multi-Currency Grouping)
        deals_by_currency_stmt = (
            select(
                Deal.currency,
                func.count(Deal.id)
                .filter(Deal.stage.notin_([ContactStage.WON, ContactStage.LOST]))
                .label("active_count"),
                func.coalesce(
                    func.sum(Deal.value).filter(
                        Deal.stage.notin_([ContactStage.WON, ContactStage.LOST])
                    ),
                    0,
                ).label("active_pipeline_sum"),
                func.coalesce(
                    func.sum(decayed_weighted_value).filter(
                        Deal.stage.notin_([ContactStage.WON, ContactStage.LOST])
                    ),
                    0.0,
                ).label("weighted_forecast_sum"),
                func.coalesce(
                    func.sum(Deal.value).filter(
                        and_(
                            Deal.stage == ContactStage.WON,
                            func.coalesce(Deal.stage_entered_at, Deal.updated_at)
                            >= month_start_utc,
                        )
                    ),
                    0,
                ).label("won_this_month_sum"),
                func.count(Deal.id).filter(Deal.stage == ContactStage.WON).label("won_count"),
                func.count(Deal.id).filter(Deal.stage == ContactStage.LOST).label("lost_count"),
            )
            .where(and_(*deal_filters))
            .group_by(Deal.currency)
        )

        currency_rows = (await session.execute(deals_by_currency_stmt)).all()

        pipeline_by_currency: dict[str, Decimal] = {}
        forecast_by_currency: dict[str, Decimal] = {}
        won_month_by_currency: dict[str, Decimal] = {}
        active_deals_by_currency: dict[str, int] = {}

        total_active_deals = 0
        total_won = 0
        total_lost = 0

        for row in currency_rows:
            curr = str(row.currency or "SAR").upper()
            active_val = Decimal(str(round(float(row.active_pipeline_sum or 0), 2)))
            forecast_val = Decimal(str(round(float(row.weighted_forecast_sum or 0), 2)))
            won_val = Decimal(str(round(float(row.won_this_month_sum or 0), 2)))
            act_count = int(row.active_count or 0)

            pipeline_by_currency[curr] = active_val
            forecast_by_currency[curr] = forecast_val
            won_month_by_currency[curr] = won_val
            active_deals_by_currency[curr] = act_count

            total_active_deals += act_count
            total_won += int(row.won_count or 0)
            total_lost += int(row.lost_count or 0)

        # 4. حساب نسبة الحسم المغلقة بدقة مع حماية القسمة على الصفر
        closed_total = total_won + total_lost
        win_rate_pct = round((total_won / closed_total) * 100, 1) if closed_total > 0 else 0.0

        # 5. الاستعلام التجميعي الموحد للتذاكر ومؤشرات الـ SLA
        active_overdue_expr = and_(
            Ticket.status.in_([TicketStatus.OPEN, TicketStatus.IN_PROGRESS]),
            Ticket.sla_paused_at.is_(None),
            Ticket.sla_deadline.is_not(None),
            Ticket.sla_deadline < now_utc,
        )
        all_breached_expr = or_(Ticket.is_sla_breached.is_(True), active_overdue_expr)

        tickets_stmt = select(
            func.count(Ticket.id).label("total_tickets"),
            func.count(Ticket.id)
            .filter(
                Ticket.status.in_(
                    [
                        TicketStatus.OPEN,
                        TicketStatus.IN_PROGRESS,
                        TicketStatus.PENDING_CUSTOMER,
                        TicketStatus.ON_HOLD,
                    ]
                )
            )
            .label("open_tickets"),
            func.count(Ticket.id)
            .filter(
                and_(
                    Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
                    all_breached_expr,
                )
            )
            .label("breached_tickets"),
            func.count(Ticket.id).filter(all_breached_expr).label("total_breached_all"),
            func.count(Ticket.id)
            .filter(
                and_(
                    Ticket.status.in_([TicketStatus.OPEN, TicketStatus.IN_PROGRESS]),
                    Ticket.sla_paused_at.is_(None),
                    Ticket.sla_deadline.is_not(None),
                    Ticket.sla_deadline >= now_utc,
                    Ticket.sla_deadline <= (now_utc + timedelta(hours=2)),
                    Ticket.is_sla_breached.is_(False),
                )
            )
            .label("near_breach_tickets"),
        ).where(and_(*ticket_filters))

        t_row = (await session.execute(tickets_stmt)).one()
        t_total = int(t_row.total_tickets or 0)
        t_open = int(t_row.open_tickets or 0)
        t_breached = int(t_row.breached_tickets or 0)
        t_breached_all = int(t_row.total_breached_all or 0)
        t_near_breach = int(t_row.near_breach_tickets or 0)
        sla_compliance_pct = (
            round(((t_total - t_breached_all) / t_total) * 100, 1) if t_total > 0 else 100.0
        )

        # 6. إحصائيات مراحل قمع المبيعات (Pipeline Funnel Breakdown)
        base_funnel_val = Deal.value * func.coalesce(Deal.exchange_rate_to_base, 1)
        funnel_stmt = (
            select(
                Deal.stage,
                Deal.currency,
                func.count(Deal.id).label("count"),
                func.coalesce(func.sum(Deal.value), 0).label("total_value"),
                func.coalesce(func.sum(base_funnel_val), 0).label("total_value_base"),
            )
            .where(and_(*deal_filters))
            .group_by(Deal.stage, Deal.currency)
        )
        funnel_rows = (await session.execute(funnel_stmt)).all()

        pipeline_funnel_stats: dict[str, dict[str, Any]] = {
            s.value: {"count": 0, "currencies": {}, "total_value_sar_eq": Decimal("0.00")}
            for s in ContactStage
        }
        for f_row in funnel_rows:
            st_key = f_row.stage.value if hasattr(f_row.stage, "value") else str(f_row.stage)
            c_code = str(f_row.currency or "SAR").upper()
            c_val = Decimal(str(round(float(f_row.total_value or 0), 2)))
            c_base_val = Decimal(str(round(float(f_row.total_value_base or 0), 2)))
            c_count = int(f_row.count or 0)

            if st_key in pipeline_funnel_stats:
                pipeline_funnel_stats[st_key]["count"] += c_count
                pipeline_funnel_stats[st_key]["currencies"][c_code] = c_val
                pipeline_funnel_stats[st_key]["total_value_sar_eq"] += c_base_val

        # 7. قمرة الأنشطة الصباحية (Zero-Inbox Morning Cockpit Queries)
        # أ. صفقات تجاوزت موعد المتابعة (next_action_at <= now)
        due_followups_stmt = (
            select(Deal)
            .options(joinedload(Deal.contact))
            .where(
                and_(
                    *deal_filters,
                    Deal.stage.notin_([ContactStage.WON, ContactStage.LOST]),
                    Deal.next_action_at.is_not(None),
                    Deal.next_action_at <= now_naive,
                )
            )
            .order_by(Deal.next_action_at.asc())
            .limit(5)
        )
        due_followups = (await session.execute(due_followups_stmt)).scalars().all()

        # ب. صفقات راكدة بدأت تفقد احتمالية فوزها أسياً (overdue_days > 0)
        rotting_deals_stmt = (
            select(Deal)
            .options(joinedload(Deal.contact))
            .where(
                and_(
                    *deal_filters,
                    Deal.stage.notin_([ContactStage.WON, ContactStage.LOST]),
                    overdue_days_expr > 0,
                )
            )
            .order_by(overdue_days_expr.desc(), Deal.updated_at.asc())
            .limit(5)
        )
        rotting_deals = (await session.execute(rotting_deals_stmt)).scalars().all()

        # ج. تذاكر عاجلة توشك على خرق الـ SLA أو مخترقة بالفعل
        urgent_tickets_stmt = (
            select(Ticket)
            .options(joinedload(Ticket.contact))
            .where(
                and_(
                    *ticket_filters,
                    Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
                    or_(
                        Ticket.is_sla_breached.is_(True),
                        and_(
                            Ticket.status.in_([TicketStatus.OPEN, TicketStatus.IN_PROGRESS]),
                            Ticket.sla_paused_at.is_(None),
                            Ticket.sla_deadline.is_not(None),
                            Ticket.sla_deadline <= (now_utc + timedelta(hours=2)),
                        ),
                    ),
                )
            )
            .order_by(
                Ticket.is_sla_breached.desc(),
                Ticket.sla_deadline.asc().nulls_last(),
            )
            .limit(5)
        )
        urgent_tickets = (await session.execute(urgent_tickets_stmt)).scalars().all()

        # 8. إجمالي العملاء في النطاق المصرح به
        contacts_count = (
            await session.scalar(select(func.count(Contact.id)).where(and_(*contact_filters)))
        ) or 0

        # أحدث الصفقات النشطة المسندة (استبعاد الصفقات المنتهية تاريخياً)
        recent_deals_stmt = (
            select(Deal)
            .options(joinedload(Deal.contact))
            .where(
                and_(
                    *deal_filters,
                    Deal.stage.notin_([ContactStage.WON, ContactStage.LOST]),
                )
            )
            .order_by(Deal.created_at.desc())
            .limit(5)
        )
        recent_deals = (await session.execute(recent_deals_stmt)).scalars().all()

        return {
            "contacts_count": contacts_count,
            "total_active_deals": total_active_deals,
            "pipeline_by_currency": pipeline_by_currency,
            "forecast_by_currency": forecast_by_currency,
            "won_month_by_currency": won_month_by_currency,
            "active_deals_by_currency": active_deals_by_currency,
            "win_rate_pct": win_rate_pct,
            "total_won": total_won,
            "total_lost": total_lost,
            "closed_total": closed_total,
            "open_tickets": t_open,
            "breached_tickets": t_breached,
            "near_breach_tickets": t_near_breach,
            "sla_compliance_pct": sla_compliance_pct,
            "pipeline_funnel_stats": pipeline_funnel_stats,
            "due_followups": due_followups,
            "rotting_deals": rotting_deals,
            "urgent_tickets": urgent_tickets,
            "recent_deals": recent_deals,
            "current_timezone": _ORG_TZ_NAME,
        }


dashboard_service = DashboardService()
get_scoped_dashboard_metrics = DashboardService.get_scoped_dashboard_metrics
