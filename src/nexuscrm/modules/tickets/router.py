from fastapi import APIRouter

from nexuscrm.modules.tickets.actions_router import (
    _assert_ticket_write_scope,
    assign_ticket,
)
from nexuscrm.modules.tickets.actions_router import router as actions_router
from nexuscrm.modules.tickets.bulk_router import router as bulk_router
from nexuscrm.modules.tickets.guided_router import router as guided_router
from nexuscrm.modules.tickets.service import ticket_service
from nexuscrm.modules.tickets.views_router import (
    create_ticket,
    export_tickets,
    list_tickets,
)
from nexuscrm.modules.tickets.views_router import router as views_router

router = APIRouter(prefix="/tickets", tags=["Tickets & SLA"])

router.add_api_route("", list_tickets, methods=["GET"])
router.add_api_route("", create_ticket, methods=["POST"])
router.include_router(bulk_router)
router.include_router(guided_router)
router.include_router(views_router)
router.include_router(actions_router)

__all__ = [
    "_assert_ticket_write_scope",
    "assign_ticket",
    "export_tickets",
    "router",
    "ticket_service",
]
