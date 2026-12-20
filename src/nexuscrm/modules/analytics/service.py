from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import Contact, ContactStage
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketStatus


class AnalyticsService:
    """
    Executive analytics service for sales funnels, SLA compliance, and leaderboards.
    Relies on PostgreSQL aggregate queries with period filtering and stage drill-downs.
    """

    STAGE_ORDER = [
        ContactStage.LEAD,
        ContactStage.QUALIFIED,
        ContactStage.PROPOSAL,
        ContactStage.NEGOTIATION,
        ContactStage.WON,
    ]

    PERIOD_MAP = {
        "today": 1,
        "7d": 7,
        "month": 30,
        "quarter": 90,
        "year": 365,
        "all": None,
    }

    @classmethod
    def _get_start_date(cls, period: str) -> datetime | None:
        days = cls.PERIOD_MAP.get(period, 30)
        if days is None:
            return None
        return datetime.now(UTC) - timedelta(days=days)

    @classmethod
    async def get_executive_analytics(
        cls,
        db: AsyncSession,
        period: str = "month",
        current_user: User | None = None,
    ) -> dict[str, Any]:
        """Aggregate sales funnel, SLA, revenue trend, and leaderboard metrics scoped by period and user role."""
        start_date = cls._get_start_date(period)

        base_deal_value = Deal.value * func.coalesce(Deal.exchange_rate_to_base, 1)

        # 1. قمع المبيعات مع السرعة ونسبة التحويل (Sales Pipeline Funnel with Velocity & Conversion)
        deal_where = [Deal.is_deleted.is_(False)]
        if current_user and current_user.role == UserRole.AGENT:
            deal_where.append(Deal.assigned_to_user_id == current_user.id)

        if start_date:
            deal_where.append(
                (Deal.created_at >= start_date)
                | ((Deal.stage == ContactStage.WON) & (Deal.updated_at >= start_date))
            )

        stage_stmt = (
            select(
                Deal.stage,
                func.count(Deal.id).label("deal_count"),
                func.coalesce(func.sum(base_deal_value), 0).label("total_value"),
                func.avg(func.extract("epoch", func.now() - Deal.created_at) / 86400.0).label(
                    "avg_days"
                ),
            )
            .where(*deal_where)
            .group_by(Deal.stage)
        )
        stage_res = await db.execute(stage_stmt)
        stage_rows = {row.stage: row for row in stage_res.all()}

        counts = [stage_rows[s].deal_count for s in cls.STAGE_ORDER if s in stage_rows]
        max_count = max(counts) if counts and max(counts) > 0 else 1

        funnel_steps = []
        prev_count = None
        for idx, stage in enumerate(cls.STAGE_ORDER):
            row = stage_rows.get(stage)
            count = row.deal_count if row else 0
            val = float(row.total_value) if row else 0.0
            avg_days = round(float(row.avg_days or 0.0), 1) if row else 0.0
            width_pct = max(int((count / max_count) * 100), 14) if count > 0 else 10
            stage_name = stage.value if hasattr(stage, "value") else str(stage)

            # حساب نسبة التحويل من المرحلة السابقة
            if prev_count is None or prev_count == 0:
                conv_rate = 100.0 if count > 0 else 0.0
            else:
                conv_rate = round((count / prev_count) * 100, 1)

            funnel_steps.append(
                {
                    "stage": stage_name,
                    "count": count,
                    "value": val,
                    "avg_days": avg_days,
                    "width_pct": width_pct,
                    "conv_rate": conv_rate,
                    "is_bottleneck": conv_rate < 35.0 and idx > 0 and count > 0,
                }
            )
            prev_count = count

        # 2. أسباب خسارة الصفقات (Lost Reasons Breakdown)
        lost_where = [Deal.is_deleted.is_(False), Deal.stage == ContactStage.LOST]
        if current_user and current_user.role == UserRole.AGENT:
            lost_where.append(Deal.assigned_to_user_id == current_user.id)
        if start_date:
            lost_where.append(
                func.coalesce(Deal.stage_entered_at, Deal.updated_at, Deal.created_at) >= start_date
            )

        loss_stmt = (
            select(
                func.coalesce(Deal.lost_reason, "غير محدد").label("reason"),
                func.count(Deal.id).label("count"),
                func.coalesce(func.sum(base_deal_value), 0).label("lost_value"),
            )
            .where(*lost_where)
            .group_by(Deal.lost_reason)
            .order_by(func.count(Deal.id).desc())
        )
        loss_rows = (await db.execute(loss_stmt)).all()
        loss_reasons = [
            {
                "reason": r.reason,
                "count": r.count,
                "lost_value": float(r.lost_value or 0),
            }
            for r in loss_rows
        ]

        # 3. مؤشرات التزام الـ SLA ومعدل وقت الحل (SLA Intelligence)
        sla_metrics = await cls._get_sla_metrics(db, start_date, current_user)
        sla_compliance_pct = sla_metrics["compliance_pct"]

        # 4. توزيع العملاء حسب المصدر (Lead Sources)
        sources = await cls._get_lead_sources(db, start_date, current_user)

        # 5. لوحة صدارة الموظفين (Team Performance Leaderboard)
        leaderboard = await cls._get_leaderboards(db, start_date, base_deal_value)

        # 6. مسار الإيرادات عبر الزمن (Revenue Trend for Frappe Charts)
        trend_data = await cls._get_revenue_trend(db, period, current_user=current_user)

        won_step = next((s for s in funnel_steps if s["stage"] == ContactStage.WON.value), None)
        won_value = won_step["value"] if won_step else 0.0
        won_count = won_step["count"] if won_step else 0
        total_pipeline_value = sum(s["value"] for s in funnel_steps)
        total_deals_count = sum(s["count"] for s in funnel_steps)

        # حساب نسبة الإغلاق المحسومة (Closed Win Rate = Won / (Won + Lost))
        lost_count = sum(r["count"] for r in loss_reasons)
        closed_deals_count = won_count + lost_count
        win_rate = (
            round((won_count / closed_deals_count) * 100, 1) if closed_deals_count > 0 else 0.0
        )

        # فحص تفكيك الإجماليات حسب العملة لمنع خلط العملات الأعمى (Multi-Currency Safety)
        currency_stmt = (
            select(
                Deal.currency,
                func.count(Deal.id).label("deal_count"),
                func.coalesce(func.sum(Deal.value), 0).label("total_value"),
            )
            .where(*deal_where, Deal.stage != ContactStage.LOST)
            .group_by(Deal.currency)
        )
        curr_res = await db.execute(currency_stmt)
        currency_totals = {
            (row.currency or "SAR"): {
                "count": row.deal_count,
                "total_value": float(row.total_value),
            }
            for row in curr_res.all()
        }
        is_multi_currency = len(currency_totals) > 1

        summary = {
            "won_revenue": won_value,
            "won_count": won_count,
            "pipeline_value": total_pipeline_value,
            "total_deals": total_deals_count,
            "win_rate": win_rate,
            "sla_compliance": sla_compliance_pct,
            "currency_totals": currency_totals,
            "is_multi_currency": is_multi_currency,
        }

        return {
            "period": period,
            "summary": summary,
            "funnel_steps": funnel_steps,
            "loss_reasons": loss_reasons,
            "currency_totals": currency_totals,
            "is_multi_currency": is_multi_currency,
            "sla_metrics": sla_metrics,
            "lead_sources": sources,
            "leaderboard": leaderboard,
            "trend_chart": trend_data,
        }

    @classmethod
    async def _get_sla_metrics(
        cls,
        db: AsyncSession,
        start_date: datetime | None,
        current_user: User | None,
    ) -> dict[str, Any]:
        """Compute SLA compliance and resolution/first-response averages, accounting for overdue and paused tickets."""
        now_utc = datetime.now(UTC)
        ticket_where = [Ticket.is_deleted.is_(False)]
        if current_user and current_user.role == UserRole.AGENT:
            ticket_where.append(Ticket.assigned_to_user_id == current_user.id)
        if start_date:
            ticket_where.append(Ticket.created_at >= start_date)

        is_breached_expr = or_(
            Ticket.is_sla_breached.is_(True),
            and_(
                Ticket.status.notin_(
                    [
                        TicketStatus.RESOLVED,
                        TicketStatus.CLOSED,
                        TicketStatus.PENDING_CUSTOMER,
                        TicketStatus.ON_HOLD,
                    ]
                ),
                Ticket.sla_paused_at.is_(None),
                Ticket.sla_deadline.is_not(None),
                Ticket.sla_deadline < now_utc,
            ),
        )

        sla_stmt = select(
            func.count(Ticket.id).label("total_tickets"),
            func.sum(case((~is_breached_expr, 1), else_=0)).label("within_sla"),
            func.sum(case((is_breached_expr, 1), else_=0)).label("breached_sla"),
            func.sum(
                case((Ticket.status.in_([TicketStatus.RESOLVED, TicketStatus.CLOSED]), 1), else_=0)
            ).label("resolved_count"),
            func.avg(
                case(
                    (
                        Ticket.resolved_at.is_not(None),
                        func.extract("epoch", Ticket.resolved_at - Ticket.created_at) / 3600.0,
                    ),
                    else_=None,
                )
            ).label("avg_resolution_hours"),
            func.avg(
                case(
                    (
                        Ticket.first_responded_at.is_not(None),
                        func.extract("epoch", Ticket.first_responded_at - Ticket.created_at)
                        / 3600.0,
                    ),
                    else_=None,
                )
            ).label("avg_first_response_hours"),
        ).where(*ticket_where)

        sla_row = (await db.execute(sla_stmt)).first()
        total_tck = sla_row.total_tickets if sla_row and sla_row.total_tickets else 0
        within_sla = int(sla_row.within_sla or 0) if sla_row else 0
        breached_sla = int(sla_row.breached_sla or 0) if sla_row else 0
        resolved_count = int(sla_row.resolved_count or 0) if sla_row else 0
        sla_compliance_pct = round((within_sla / total_tck) * 100, 1) if total_tck > 0 else 100.0
        avg_res_hours = round(float(sla_row.avg_resolution_hours or 0.0), 1) if sla_row else 0.0
        avg_resp_hours = (
            round(float(sla_row.avg_first_response_hours or 0.0), 1) if sla_row else 0.0
        )
        return {
            "total": total_tck,
            "within_sla": within_sla,
            "breached": breached_sla,
            "resolved": resolved_count,
            "compliance_pct": sla_compliance_pct,
            "avg_resolution_hours": avg_res_hours,
            "avg_first_response_hours": avg_resp_hours,
        }

    @classmethod
    async def _get_lead_sources(
        cls,
        db: AsyncSession,
        start_date: datetime | None,
        current_user: User | None,
    ) -> list[dict[str, Any]]:
        """Aggregate contact counts by acquisition source within the period and user scope."""
        contact_where = [Contact.is_deleted.is_(False)]
        if current_user and current_user.role == UserRole.AGENT:
            contact_where.append(Contact.owner_id == current_user.id)
        if start_date:
            contact_where.append(Contact.created_at >= start_date)

        source_stmt = (
            select(Contact.source, func.count(Contact.id).label("count"))
            .where(*contact_where)
            .group_by(Contact.source)
            .order_by(func.count(Contact.id).desc())
        )
        source_rows = (await db.execute(source_stmt)).all()
        return [
            {
                "source": r.source.value
                if hasattr(r.source, "value")
                else str(r.source or "manual"),
                "count": r.count,
            }
            for r in source_rows
        ]

    @classmethod
    async def _get_leaderboards(
        cls,
        db: AsyncSession,
        start_date: datetime | None,
        base_deal_value: Any,
    ) -> dict[str, Any]:
        """Compile top sales and support leaderboards for the given period."""
        won_deal_filter = [Deal.is_deleted.is_(False), Deal.stage == ContactStage.WON]
        if start_date:
            won_deal_filter.append(
                (Deal.created_at >= start_date) | (Deal.updated_at >= start_date)
            )

        sales_rep_stmt = (
            select(
                User.id,
                User.full_name,
                User.email,
                User.avatar_url,
                func.count(Deal.id).label("deals_won_count"),
                func.coalesce(func.sum(base_deal_value), 0).label("won_value"),
            )
            .join(Deal, Deal.assigned_to_user_id == User.id)
            .where(*won_deal_filter)
            .group_by(User.id, User.full_name, User.email, User.avatar_url)
            .order_by(func.sum(base_deal_value).desc())
            .limit(5)
        )
        sales_rep_rows = (await db.execute(sales_rep_stmt)).all()
        top_sales_reps = [
            {
                "id": r.id,
                "name": r.full_name or r.email.split("@")[0],
                "email": r.email,
                "avatar_url": r.avatar_url,
                "deals_won": r.deals_won_count,
                "won_value": float(r.won_value or 0),
            }
            for r in sales_rep_rows
        ]

        unassigned_stmt = select(
            func.count(Deal.id).label("count"),
            func.coalesce(func.sum(base_deal_value), 0).label("value"),
        ).where(
            *won_deal_filter,
            Deal.assigned_to_user_id.is_(None),
        )
        unassigned_res = (await db.execute(unassigned_stmt)).first()
        if unassigned_res and unassigned_res.count > 0:
            top_sales_reps.append(
                {
                    "id": 0,
                    "name": "مبيعات عامة (فريق العمل)",
                    "email": "team@nexuscrm.com",
                    "avatar_url": None,
                    "deals_won": unassigned_res.count,
                    "won_value": float(unassigned_res.value or 0),
                }
            )
            top_sales_reps.sort(key=lambda x: x["won_value"], reverse=True)
            top_sales_reps = top_sales_reps[:5]

        support_where = [
            Ticket.is_deleted.is_(False),
            Ticket.status.in_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
        ]
        if start_date:
            support_where.append(func.coalesce(Ticket.resolved_at, Ticket.updated_at) >= start_date)

        support_rep_stmt = (
            select(
                User.id,
                User.full_name,
                User.email,
                User.avatar_url,
                func.count(Ticket.id).label("resolved_count"),
                func.sum(case((Ticket.is_sla_breached.is_(False), 1), else_=0)).label(
                    "within_sla_count"
                ),
            )
            .join(Ticket, Ticket.assigned_to_user_id == User.id)
            .where(*support_where)
            .group_by(User.id, User.full_name, User.email, User.avatar_url)
            .order_by(func.count(Ticket.id).desc())
            .limit(5)
        )
        support_rep_rows = (await db.execute(support_rep_stmt)).all()
        top_support_reps = [
            {
                "id": r.id,
                "name": r.full_name or r.email.split("@")[0],
                "email": r.email,
                "avatar_url": r.avatar_url,
                "resolved": r.resolved_count,
                "compliance": round((r.within_sla_count / r.resolved_count) * 100, 1)
                if r.resolved_count > 0
                else 100.0,
            }
            for r in support_rep_rows
        ]
        return {"sales_reps": top_sales_reps, "support_reps": top_support_reps}

    @classmethod
    def _build_trend_buckets(
        cls, period: str, now: datetime
    ) -> list[tuple[str, datetime, datetime]]:
        """Build non-overlapping time buckets for the revenue trend chart based on period."""
        if period == "today":
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            return [
                (
                    f"{i * 6:02d}:00",
                    day_start + timedelta(hours=i * 6),
                    day_start + timedelta(hours=(i + 1) * 6),
                )
                for i in range(4)
            ]
        if period == "7d":
            buckets: list[tuple[str, datetime, datetime]] = []
            for i in range(6, -1, -1):
                day_start = (now - timedelta(days=i)).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                buckets.append(
                    (day_start.strftime("%A")[:3], day_start, day_start + timedelta(days=1))
                )
            return buckets
        if period in ("month", "quarter"):
            total_days = 30 if period == "month" else 90
            step = timedelta(days=total_days / 4)
            anchor = now - timedelta(days=total_days)
            return [
                (f"الفترة {i + 1}", anchor + step * i, anchor + step * (i + 1)) for i in range(4)
            ]

        buckets = []
        cur_year, cur_month = now.year, now.month
        for offset in range(5, -1, -1):
            total_m = cur_year * 12 + (cur_month - 1) - offset
            y, m0 = divmod(total_m, 12)
            m = m0 + 1
            m_start = datetime(y, m, 1, tzinfo=UTC)
            next_y, next_m0 = divmod(total_m + 1, 12)
            m_end = datetime(next_y, next_m0 + 1, 1, tzinfo=UTC)
            buckets.append((m_start.strftime("%b"), m_start, m_end))
        return buckets

    @classmethod
    async def _get_revenue_trend(
        cls,
        db: AsyncSession,
        period: str,
        current_user: User | None = None,
    ) -> dict[str, Any]:
        """Compute chart series points for won-deal revenue trends over time."""
        now = datetime.now(UTC)
        buckets = cls._build_trend_buckets(period, now)
        base_deal_value = Deal.value * func.coalesce(Deal.exchange_rate_to_base, 1)
        won_date_expr = func.coalesce(Deal.stage_entered_at, Deal.updated_at, Deal.created_at)

        won_filters = [Deal.is_deleted.is_(False), Deal.stage == ContactStage.WON]
        if current_user and current_user.role == UserRole.AGENT:
            won_filters.append(Deal.assigned_to_user_id == current_user.id)

        labels: list[str] = []
        values: list[float] = []
        counts: list[int] = []

        for label, b_start, b_end in buckets:
            labels.append(label)
            stmt = select(
                func.count(Deal.id),
                func.coalesce(func.sum(base_deal_value), 0),
            ).where(
                *won_filters,
                won_date_expr >= b_start,
                won_date_expr < b_end,
            )
            res = (await db.execute(stmt)).first()
            counts.append(int(res[0]) if res else 0)
            values.append(float(res[1] or 0.0) if res else 0.0)

        return {
            "labels": labels,
            "datasets": [
                {"name": "القيمة المالية (ر.س)", "values": values},
                {"name": "عدد الصفقات", "values": counts},
            ],
        }

    @classmethod
    async def get_stage_drilldown_deals(
        cls,
        db: AsyncSession,
        stage_name: str,
        period: str = "month",
        current_user: User | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch top deals for a specific funnel stage drill-down with agent-level access isolation."""
        start_date = cls._get_start_date(period)
        now = datetime.now(UTC)

        clean_stage = stage_name.strip().lower()
        stage_enum = next((s for s in ContactStage if s.value == clean_stage), None)
        if stage_enum is None:
            return []

        where_clauses = [Deal.is_deleted.is_(False), Deal.stage == stage_enum]
        if current_user and current_user.role == UserRole.AGENT:
            where_clauses.append(Deal.assigned_to_user_id == current_user.id)
        if start_date:
            where_clauses.append(
                (Deal.created_at >= start_date)
                | ((Deal.stage == ContactStage.WON) & (Deal.updated_at >= start_date))
            )

        stmt = (
            select(Deal)
            .options(joinedload(Deal.contact), joinedload(Deal.assigned_to))
            .where(*where_clauses)
            .order_by(Deal.value.desc())
            .limit(20)
        )
        res = await db.execute(stmt)
        deals = res.scalars().all()

        results = []
        for d in deals:
            age_days = 0
            if d.created_at:
                created = d.created_at if d.created_at.tzinfo else d.created_at.replace(tzinfo=UTC)
                age_days = max((now - created).days, 0)

            results.append(
                {
                    "id": d.id,
                    "title": d.title,
                    "value": float(d.value),
                    "contact_name": d.contact.name if d.contact else "—",
                    "contact_id": d.contact.id if d.contact else None,
                    "assignee_name": d.assigned_to.full_name or d.assigned_to.email
                    if d.assigned_to
                    else "غير مسند",
                    "assignee_avatar": d.assigned_to.avatar_url if d.assigned_to else None,
                    "age_days": max(age_days, 1),
                    "created_at": d.created_at.strftime("%Y-%m-%d") if d.created_at else "—",
                }
            )
        return results


analytics_service = AnalyticsService()
