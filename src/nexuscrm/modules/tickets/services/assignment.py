"""
=============================================================================
Service: TicketAssignmentService
=============================================================================
Single Responsibility:
    Determine the best assignee using a least-loaded agent algorithm to
    balance workload across the support team.
=============================================================================
"""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.modules.tickets.repository import TicketRepository, ticket_repository

logger = logging.getLogger(__name__)


class TicketAssignmentService:
    """Service for automatic ticket assignment and workload balancing."""

    def __init__(self, repo: TicketRepository | None = None):
        self.repo = repo or ticket_repository

    async def get_least_loaded_agent(self, db: AsyncSession) -> int | None:
        """Return the active user ID with the fewest currently open tickets."""
        agent_id = await self.repo.get_least_loaded_agent(db)
        if agent_id:
            logger.debug(f"تم اختيار الموظف الأقل حملاً بنجاح: user_id={agent_id}")
        return agent_id
