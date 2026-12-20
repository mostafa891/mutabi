"""
=============================================================================
Module: Support Tickets & SLA Engine
=============================================================================
Primary Responsibility:
    Manage support tickets, compute and monitor SLA deadlines and breaches,
    auto-assign tickets to the least-loaded agent, and maintain replies/notes.

Business Invariants:
    1. SLA deadlines are computed by priority: urgent (4h), high (24h), medium (48h), low (72h).
    2. Any ticket exceeding its deadline is marked `is_sla_breached = True`, escalated in priority, and emits a domain event.
    3. Moving a ticket to PENDING_CUSTOMER pauses the SLA timer; returning resumes counting.
    4. Tickets default to least-loaded auto-assignment when no assignee is specified.

State Machine Contract:
    [OPEN]                 --(start_work)----------> [IN_PROGRESS]
    [IN_PROGRESS]          --(wait_client)---------> [PENDING_CUSTOMER] | Side Effect: Pause SLA
    [PENDING_CUSTOMER]     --(client_replied)------> [IN_PROGRESS]      | Side Effect: Resume SLA + Add paused delta
    [IN_PROGRESS / OPEN]   --(issue_resolved)------> [RESOLVED]         | Side Effect: Record resolved_at
    [RESOLVED]             --(confirm_closed)------> [CLOSED]           | Side Effect: Finalize

Published Events:
    - TICKET_CREATED: Emitted when a new ticket is opened to notify the assignee and trigger automation.
    - TICKET_SLA_BREACHED: Emitted upon SLA deadline breach to escalate priority and alert management.
=============================================================================
"""

from nexuscrm.modules.tickets.models import (
    Ticket,
    TicketComment,
    TicketEmbedding,
    TicketPriority,
    TicketStatus,
)
from nexuscrm.modules.tickets.repository import TicketRepository, ticket_repository
from nexuscrm.modules.tickets.schemas import (
    TicketCommentCreate,
    TicketCreate,
    TicketFilter,
    TicketResponse,
    TicketUpdate,
)
from nexuscrm.modules.tickets.services import (
    PRIORITY_METADATA,
    STATUS_METADATA,
    LocalizedTicketMetaDict,
    SLAEngineService,
    TicketAssignmentService,
    TicketCommentService,
    TicketLifecycleService,
    TicketService,
    ticket_service,
)

__all__ = [
    "Ticket",
    "TicketComment",
    "TicketEmbedding",
    "TicketPriority",
    "TicketStatus",
    "TicketRepository",
    "ticket_repository",
    "TicketService",
    "ticket_service",
    "SLAEngineService",
    "TicketAssignmentService",
    "TicketCommentService",
    "TicketLifecycleService",
    "TicketCreate",
    "TicketUpdate",
    "TicketFilter",
    "TicketResponse",
    "TicketCommentCreate",
    "PRIORITY_METADATA",
    "STATUS_METADATA",
    "LocalizedTicketMetaDict",
    "router",
]


def __getattr__(name: str):
    if name == "router":
        from nexuscrm.modules.tickets.router import router

        return router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
