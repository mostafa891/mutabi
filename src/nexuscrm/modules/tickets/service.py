"""
NexusCRM — Ticket Service Re-export Facade.
Provides full backward compatibility for legacy imports by re-exporting from `services/`.
"""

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
    "TicketService",
    "ticket_service",
    "SLAEngineService",
    "TicketAssignmentService",
    "TicketCommentService",
    "TicketLifecycleService",
    "PRIORITY_METADATA",
    "STATUS_METADATA",
    "LocalizedTicketMetaDict",
]
