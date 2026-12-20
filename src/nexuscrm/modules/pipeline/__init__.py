"""
=============================================================================
Module: Sales Pipeline & Deal Lifecycle
=============================================================================
Core Responsibility:
    Manages the deal lifecycle across the six Kanban stages (Lead -> Won/Lost),
    computes real-time financial metrics (total and probability-weighted values),
    and synchronizes contact stages with their associated deals.

Strict Business Invariants:
    1. A deal cannot move to WON without a valid contact_id and positive value.
    2. A deal cannot move to LOST without recording a lost_reason.
    3. A contact with a previously WON deal cannot be downgraded directly to LOST.
    4. Row-level locking is enforced during Kanban card drag-and-drop to prevent races.

State Machine Contract:
    [Lead / Qualified / Proposal / Negotiation] --(WON)----> [WON]  | Side Effect: Emit DEAL_WON
    [Any Active Stage]                          --(LOST)---> [LOST] | Side Effect: Emit DEAL_LOST
    [Any Stage]                                 --(Change)-> [New]  | Side Effect: Emit DEAL_STAGE_CHANGED

Published Events:
    - DEAL_CREATED: Emitted when a new sales opportunity is created.
    - DEAL_STAGE_CHANGED: Emitted when a deal transitions stages on the Kanban board.
    - DEAL_WON: Emitted when a deal is won to trigger vector reindexing and team alerts.
    - DEAL_LOST: Emitted when a deal is lost to record the loss reason for AI analysis.
=============================================================================
"""

from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.pipeline.repository import DealRepository, deal_repository
from nexuscrm.modules.pipeline.schemas import DealBase, DealCreate, DealResponse, DealUpdate
from nexuscrm.modules.pipeline.services import (
    DealLifecycleService,
    DealService,
    KanbanBoardService,
    deal_service,
)

__all__ = [
    "Deal",
    "DealRepository",
    "deal_repository",
    "DealService",
    "deal_service",
    "KanbanBoardService",
    "DealLifecycleService",
    "DealBase",
    "DealCreate",
    "DealUpdate",
    "DealResponse",
    "router",
]


def __getattr__(name: str):
    if name == "router":
        from nexuscrm.modules.pipeline.router import router

        return router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
