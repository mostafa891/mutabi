"""
=============================================================================
Package: Ticket Domain Services
=============================================================================
Aggregates specialized support ticket services:
- SLAEngineService: SLA calculation, tracking, and automated escalation.
- TicketAssignmentService: Least-loaded automatic ticket assignment.
- TicketCommentService: Internal notes and outbound customer email replies.
- TicketLifecycleService: Ticket lifecycle, Kanban transitions, and CSV export.

Exposes the unified `TicketService` and `ticket_service` facade for 100% backward compatibility.
=============================================================================
"""

from typing import Any

from nexuscrm.core.i18n import get_current_locale, get_translation
from nexuscrm.modules.tickets.models import TicketPriority, TicketStatus
from nexuscrm.modules.tickets.repository import TicketRepository, ticket_repository
from nexuscrm.modules.tickets.services.assignment import TicketAssignmentService
from nexuscrm.modules.tickets.services.sla_engine import SLAEngineService
from nexuscrm.modules.tickets.services.ticket_comments import TicketCommentService
from nexuscrm.modules.tickets.services.ticket_lifecycle import TicketLifecycleService


class LocalizedTicketMetaDict(dict):
    """Ticket metadata dictionary that resolves labels dynamically for the active request locale."""

    def __init__(self, key: str, default_label: str, **kwargs: Any):
        super().__init__({"label": default_label, "label_key": key, **kwargs})
        self._key = key
        self._default_label = default_label

    @property
    def label(self) -> str:
        return get_translation(self._key, locale=get_current_locale())

    def __getitem__(self, item: str) -> Any:
        if item == "label":
            return self.label
        return super().__getitem__(item)

    def get(self, item: str, default: Any = None) -> Any:
        if item == "label":
            return self.label
        return super().get(item, default)


PRIORITY_METADATA: dict[TicketPriority, dict[str, Any]] = {
    TicketPriority.URGENT: LocalizedTicketMetaDict(
        key="priority_urgent",
        default_label="طارئة جداً",
        badge="badge-error text-white font-bold",
        dot="bg-error",
        text="text-error",
    ),
    TicketPriority.HIGH: LocalizedTicketMetaDict(
        key="priority_high",
        default_label="عالية",
        badge="badge-warning font-bold",
        dot="bg-warning",
        text="text-warning",
    ),
    TicketPriority.MEDIUM: LocalizedTicketMetaDict(
        key="priority_medium",
        default_label="متوسطة",
        badge="badge-info font-medium",
        dot="bg-info",
        text="text-info",
    ),
    TicketPriority.LOW: LocalizedTicketMetaDict(
        key="priority_low",
        default_label="منخفضة",
        badge="badge-ghost text-base-content/70",
        dot="bg-base-content/30",
        text="text-base-content/60",
    ),
}

STATUS_METADATA: dict[TicketStatus, dict[str, Any]] = {
    TicketStatus.OPEN: LocalizedTicketMetaDict(
        key="status_open",
        default_label="مفتوحة",
        badge="badge-primary font-bold",
        dot="bg-primary",
        text="text-primary",
    ),
    TicketStatus.IN_PROGRESS: LocalizedTicketMetaDict(
        key="status_in_progress",
        default_label="قيد العمل",
        badge="badge-secondary font-bold",
        dot="bg-secondary",
        text="text-secondary",
    ),
    TicketStatus.PENDING_CUSTOMER: LocalizedTicketMetaDict(
        key="status_pending_customer",
        default_label="بانتظار العميل",
        badge="badge-warning font-medium",
        dot="bg-warning",
        text="text-warning",
    ),
    TicketStatus.ON_HOLD: LocalizedTicketMetaDict(
        key="status_on_hold",
        default_label="معلقة (طرف ثالث)",
        badge="badge-warning/80 text-warning-content font-medium",
        dot="bg-warning/80",
        text="text-warning",
    ),
    TicketStatus.RESOLVED: LocalizedTicketMetaDict(
        key="status_resolved",
        default_label="تم الحل",
        badge="badge-success text-white font-bold",
        dot="bg-success",
        text="text-success",
    ),
    TicketStatus.CLOSED: LocalizedTicketMetaDict(
        key="status_closed",
        default_label="مغلقة",
        badge="badge-neutral text-base-content/60",
        dot="bg-base-content/30",
        text="text-base-content/60",
    ),
}


class TicketService(
    SLAEngineService,
    TicketAssignmentService,
    TicketCommentService,
    TicketLifecycleService,
):
    """Unified service facade for support tickets and SLA management."""

    def __init__(
        self,
        repo: TicketRepository | None = None,
        ticket_repo: TicketRepository | None = None,
    ):
        active_repo = ticket_repo or repo or ticket_repository
        TicketAssignmentService.__init__(self, repo=active_repo)
        TicketCommentService.__init__(self, repo=active_repo)
        TicketLifecycleService.__init__(self, repo=active_repo)


ticket_service = TicketService()

__all__ = [
    "SLAEngineService",
    "TicketAssignmentService",
    "TicketCommentService",
    "TicketLifecycleService",
    "TicketService",
    "ticket_service",
    "PRIORITY_METADATA",
    "STATUS_METADATA",
    "LocalizedTicketMetaDict",
]
