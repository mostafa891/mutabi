"""
=============================================================================
Package: Pipeline Domain Services
=============================================================================
Aggregates specialized pipeline services:
- KanbanBoardService: Kanban board aggregations and real-time financial metrics.
- DealLifecycleService: Deal lifecycle, stage transitions, and WON/LOST guards.

Exposes the unified `DealService` and `deal_service` facade for 100% compatibility.
=============================================================================
"""

from nexuscrm.modules.contacts.repository import ContactRepository, contact_repository
from nexuscrm.modules.pipeline.repository import DealRepository, deal_repository
from nexuscrm.modules.pipeline.services.deal_lifecycle import DealLifecycleService
from nexuscrm.modules.pipeline.services.kanban_board import KanbanBoardService


class DealService(DealLifecycleService, KanbanBoardService):
    """Unified deal service facade combining lifecycle and Kanban board operations."""

    def __init__(
        self,
        deal_repo: DealRepository | None = None,
        contact_repo: ContactRepository | None = None,
    ):
        DealLifecycleService.__init__(
            self,
            deal_repo=deal_repo or deal_repository,
            contact_repo=contact_repo or contact_repository,
        )
        KanbanBoardService.__init__(
            self,
            deal_repo=deal_repo or deal_repository,
            contact_repo=contact_repo or contact_repository,
        )


deal_service = DealService()

__all__ = [
    "KanbanBoardService",
    "DealLifecycleService",
    "DealService",
    "deal_service",
]
