import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import require_write_permission
from nexuscrm.core.i18n import get_request_translator
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.tickets.actions_router import _assert_ticket_write_scope
from nexuscrm.modules.tickets.models import TicketStatus
from nexuscrm.modules.tickets.repository import ticket_repository
from nexuscrm.modules.tickets.service import ticket_service

router = APIRouter(tags=["Tickets & SLA"])


def _parse_ticket_ids_from_form(raw_items: list[object]) -> list[int]:
    """Extract a deduplicated list of ticket IDs from form inputs."""
    ids: list[int] = []
    for item in raw_items:
        if isinstance(item, str):
            for part in item.split(","):
                cleaned = part.strip()
                if cleaned.isdigit():
                    ids.append(int(cleaned))
        elif isinstance(item, int):
            ids.append(item)
    return list(dict.fromkeys(ids))


@router.post("/bulk/status")
async def bulk_update_ticket_status(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Update the status of multiple selected tickets in bulk."""
    form = await request.form()
    ids = _parse_ticket_ids_from_form(form.getlist("ticket_ids"))

    new_status_str = str(form.get("status", "")).strip()
    if not ids or not new_status_str:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="يجب تحديد تذكرة واحدة على الأقل وتحديد حالة صالحة",
        )

    try:
        status_enum = TicketStatus(new_status_str)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="الحالة المحددة غير صالحة",
        )

    if status_enum == TicketStatus.CLOSED and current_user.role not in (
        UserRole.ADMIN,
        UserRole.ROOT,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="الإغلاق النهائي للتذكرة يتم آلياً بعد 4 أيام من حلها، أو بتدخل مباشر من مدير النظام.",
        )

    pending_reason = str(form.get("pending_reason") or form.get("reason") or "").strip()
    if status_enum in (TicketStatus.PENDING_CUSTOMER, TicketStatus.ON_HOLD) and not pending_reason:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="لا يمكن تجميد أو تعليق التذاكر جماعياً بدون ذكر السبب (pending_reason)",
        )

    if current_user.role == UserRole.AGENT:
        for tid in ids:
            ticket = await ticket_repository.get_by_id(db, tid)
            if ticket is not None:
                _assert_ticket_write_scope(ticket, current_user)

    _ = get_request_translator(request)
    updated_count = await ticket_service.bulk_update_status(db, ids, status_enum)
    audit_changes: dict[str, object] = {"ticket_ids": ids, "new_status": status_enum.value}
    if pending_reason:
        audit_changes["pending_reason"] = pending_reason
    await audit_service.log_event(
        db=db,
        action="TICKETS_BULK_STATUS_UPDATED",
        entity_type="ticket",
        entity_id=ids[0] if ids else None,
        actor=current_user,
        summary=f"تم تحديث حالة ({updated_count}) تذاكر إلى '{status_enum.value}' دفعة واحدة",
        changes=audit_changes,
        request=request,
    )
    await db.commit()
    response = Response(status_code=status.HTTP_200_OK, content="")
    response.headers["HX-Trigger"] = json.dumps(
        {
            "ticketSaved": True,
            "showToast": {
                "message": _("toast_ticket_status_updated"),
                "type": "success",
            },
        }
    )
    return response


@router.post("/bulk/delete")
async def bulk_delete_tickets(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Soft-delete multiple selected tickets to the trash in bulk."""
    _ = get_request_translator(request)
    form = await request.form()
    ids = _parse_ticket_ids_from_form(form.getlist("ticket_ids"))

    if not ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_("toast_bulk_tickets_deleted", count=0),
        )

    if current_user.role == UserRole.AGENT:
        for tid in ids:
            ticket = await ticket_repository.get_by_id(db, tid)
            if ticket is not None:
                _assert_ticket_write_scope(ticket, current_user)

    count = await ticket_service.bulk_soft_delete(db, ids)
    await audit_service.log_event(
        db=db,
        action="TICKETS_BULK_DELETED",
        entity_type="ticket",
        entity_id=ids[0] if ids else None,
        actor=current_user,
        summary=f"تم نقل ({count}) تذاكر لسلة المحذوفات دفعة واحدة",
        changes={"ticket_ids": ids},
        request=request,
    )
    await db.commit()
    response = Response(status_code=status.HTTP_200_OK, content="")
    response.headers["HX-Trigger"] = json.dumps(
        {
            "ticketDeleted": True,
            "showToast": {
                "message": _("toast_bulk_tickets_deleted", count=count),
                "type": "success",
            },
        }
    )
    return response
