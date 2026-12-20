"""
=============================================================================
Service: KanbanBoardService
=============================================================================
Single Responsibility:
    Aggregate and summarize Kanban board data and compute real-time financial
    metrics (total and probability-weighted values) without mutating the database.

Invariants:
    1. All methods in this module are idempotent and read-only; no mutations or
       side-effect writes are permitted during read/search requests.
    2. Weighted value = sum(value * probability / 100).

Strict Prohibitions:
    - Never call db.commit() or mutate entity state in this module.
=============================================================================
"""

import logging
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.contacts.repository import ContactRepository, contact_repository
from nexuscrm.modules.pipeline.repository import DealRepository, deal_repository

logger = logging.getLogger(__name__)

_STAGE_ROTTING_LIMITS = {
    "lead": 7,
    "qualified": 14,
    "proposal": 21,
    "negotiation": 14,
}


def _parse_kanban_dt(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        if isinstance(raw, str):
            s = raw.strip()
            if s.endswith("Z"):
                s = f"{s[:-1]}+00:00"
            dt = datetime.fromisoformat(s)
        else:
            dt = raw
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except Exception:
        return None


def _is_kanban_deal_rotting(deal_dict: dict[str, Any], now: datetime) -> bool:
    stg = str(deal_dict.get("stage", "")).lower()
    if stg in ("won", "lost"):
        return False
    na_dt = _parse_kanban_dt(deal_dict.get("next_action_at"))
    if na_dt and na_dt < now:
        return True
    limit_days = _STAGE_ROTTING_LIMITS.get(stg, 14)
    anchor = (
        deal_dict.get("stage_entered_at")
        or deal_dict.get("updated_at")
        or deal_dict.get("created_at")
    )
    anc_dt = _parse_kanban_dt(anchor)
    return bool(anc_dt and (now - anc_dt) > timedelta(days=limit_days))


def _compute_kanban_effective_probability(deal_dict: dict[str, Any], now: datetime) -> int:
    """Compute effective win probability with exponential decay for Kanban deal cards."""
    base_prob = int(deal_dict.get("probability") or 0)
    stg = str(deal_dict.get("stage", "")).lower()
    if stg in ("won", "lost"):
        return base_prob

    anchor = (
        deal_dict.get("stage_entered_at")
        or deal_dict.get("updated_at")
        or deal_dict.get("created_at")
    )
    anc_dt = _parse_kanban_dt(anchor)
    if not anc_dt:
        return base_prob

    days_in_stage = max(0, (now - anc_dt).days)
    limit_days = _STAGE_ROTTING_LIMITS.get(stg, 14)
    overdue_days = max(0, days_in_stage - limit_days)

    na_dt = _parse_kanban_dt(deal_dict.get("next_action_at"))
    if na_dt and na_dt < now:
        overdue_next_action_days = max(1, (now - na_dt).days)
        overdue_days = max(overdue_days, overdue_next_action_days)

    if overdue_days <= 0:
        return base_prob

    decay_factor = math.exp(-0.05 * overdue_days)
    return max(1, min(100, int(round(base_prob * decay_factor))))


def _sort_kanban_columns(
    grouped_deals: dict[str, list[dict[str, Any]]],
    sort_by: str,
    sort_order: str,
) -> None:
    if sort_by not in ("value", "probability", "title", "rotting"):
        return
    reverse = sort_order.lower() != "asc"
    epoch_min = datetime.min.replace(tzinfo=UTC)
    for deals in grouped_deals.values():
        if sort_by == "value":
            deals.sort(key=lambda d: Decimal(str(d.get("value") or 0)), reverse=reverse)
        elif sort_by == "probability":
            deals.sort(key=lambda d: int(d.get("probability") or 0), reverse=reverse)
        elif sort_by == "title":
            deals.sort(key=lambda d: str(d.get("title") or "").lower(), reverse=reverse)
        elif sort_by == "rotting":
            deals.sort(
                key=lambda d: (
                    0 if d.get("is_rotting") else 1,
                    _parse_kanban_dt(d.get("updated_at")) or epoch_min,
                )
            )


def _summarize_filtered_kanban(
    grouped_deals: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    stage_stats: dict[str, dict[str, Any]] = {}
    all_filtered: list[dict[str, Any]] = []
    for stg, deals in grouped_deals.items():
        stg_total = sum((Decimal(str(d.get("value") or 0)) for d in deals), Decimal("0"))
        stg_currencies = {str(d.get("currency") or "SAR").upper() for d in deals if deals}
        stage_stats[stg] = {
            "count": len(deals),
            "total_value": stg_total,
            "currency": next(iter(stg_currencies)) if len(stg_currencies) == 1 else "SAR",
            "is_multi_currency": len(stg_currencies) > 1,
        }
        all_filtered.extend(deals)

    total_val = sum((Decimal(str(d.get("value") or 0)) for d in all_filtered), Decimal("0"))
    weighted_val = sum(
        (
            Decimal(str(d.get("value") or 0))
            * Decimal(str(d.get("probability") or 0))
            / Decimal("100")
            for d in all_filtered
        ),
        Decimal("0"),
    )
    all_currencies = {str(d.get("currency") or "SAR").upper() for d in all_filtered}
    return {
        "stage_stats": stage_stats,
        "total_active": len(all_filtered),
        "total_value": total_val,
        "weighted_value": weighted_val,
        "is_multi_currency": len(all_currencies) > 1,
        "currency": next(iter(all_currencies)) if len(all_currencies) == 1 else "SAR",
    }


class KanbanBoardService:
    """Service for aggregating Kanban board deal data and pipeline statistics."""

    def __init__(
        self,
        deal_repo: DealRepository | None = None,
        contact_repo: ContactRepository | None = None,
    ):
        self.deal_repo = deal_repo or deal_repository
        self.contact_repo = contact_repo or contact_repository

    async def get_kanban_board_data(
        self,
        db: AsyncSession,
        search: str | None = None,
        stage: ContactStage | None = None,
        rotting_only: bool = False,
        sort_by: str = "created_at",
        sort_order: str = "desc",
    ) -> dict[str, Any]:
        """
        Fetch grouped Kanban board deal data with stage statistics and financial totals.
        Supports text search, stage filtering, rotting-only filtering, and column sorting.
        """
        grouped_deals = await self.deal_repo.get_deals_grouped_by_stage(
            db, search=search, stage=stage
        )
        rotting_count = await self.deal_repo.count_rotting_deals(db)

        now = datetime.now(UTC)
        for deals in grouped_deals.values():
            for d in deals:
                d["is_rotting"] = _is_kanban_deal_rotting(d, now)
                d["effective_probability"] = _compute_kanban_effective_probability(d, now)

        _sort_kanban_columns(grouped_deals, sort_by=sort_by, sort_order=sort_order)

        if rotting_only:
            grouped_deals = {
                stg: [d for d in deals if d.get("is_rotting")]
                for stg, deals in grouped_deals.items()
            }
            filtered_summary = _summarize_filtered_kanban(grouped_deals)
            return {
                "grouped_deals": grouped_deals,
                "stage_stats": filtered_summary["stage_stats"],
                "total_active": filtered_summary["total_active"],
                "total_value": filtered_summary["total_value"],
                "weighted_value": filtered_summary["weighted_value"],
                "is_multi_currency": filtered_summary["is_multi_currency"],
                "currency": filtered_summary["currency"],
                "stages": list(ContactStage),
                "rotting_count": rotting_count,
            }

        stage_stats = await self.deal_repo.get_pipeline_stats(db, search=search, stage=stage)
        financial_summary = await self.deal_repo.get_pipeline_financial_summary(
            db, search=search, stage=stage
        )

        return {
            "grouped_deals": grouped_deals,
            "stage_stats": stage_stats,
            "total_active": financial_summary["total_count"],
            "total_value": financial_summary["total_value"],
            "weighted_value": financial_summary["weighted_value"],
            "is_multi_currency": financial_summary.get("is_multi_currency", False),
            "currency": financial_summary.get("currency", "SAR"),
            "stages": list(ContactStage),
            "rotting_count": rotting_count,
        }

    async def get_pipeline_financial_summary(
        self,
        db: AsyncSession,
        search: str | None = None,
        stage: ContactStage | None = None,
    ) -> dict[str, Any]:
        """Retrieve overall pipeline metrics (deal count, total value, and weighted value)."""
        return await self.deal_repo.get_pipeline_financial_summary(db, search=search, stage=stage)

    async def get_trash_count(self, db: AsyncSession) -> int:
        """Return the total count of deals in the trash bin."""
        return await self.deal_repo.get_trash_count(db)

    async def get_deals_table_data(
        self,
        db: AsyncSession,
        search: str | None = None,
        stage: ContactStage | None = None,
        view_deleted: bool = False,
        rotting_only: bool = False,
        sort_by: str = "created_at",
        sort_order: str = "desc",
        page: int = 1,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Fetch paginated, searchable, sortable deal data for the pipeline table view."""
        deals, total_count = await self.deal_repo.search_deals_table(
            db,
            search=search,
            stage=stage,
            view_deleted=view_deleted,
            rotting_only=rotting_only,
            sort_by=sort_by,
            sort_order=sort_order,
            page=page,
            limit=limit,
        )
        trash_count = await self.get_trash_count(db)
        rotting_count = await self.deal_repo.count_rotting_deals(db)
        return {
            "deals": deals,
            "total_count": total_count,
            "trash_count": trash_count,
            "rotting_count": rotting_count,
        }
