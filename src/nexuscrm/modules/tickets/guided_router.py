import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user, require_write_permission
from nexuscrm.core.i18n import get_request_translator
from nexuscrm.core.rbac_policy import get_assignable_users
from nexuscrm.core.templates import templates
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.tickets.actions_router import _assert_ticket_write_scope
from nexuscrm.modules.tickets.models import (
    TicketComment,
    TicketPriority,
    TicketStatus,
)
from nexuscrm.modules.tickets.repository import ticket_repository
from nexuscrm.modules.tickets.service import (
    PRIORITY_METADATA,
    STATUS_METADATA,
    ticket_service,
)

router = APIRouter(tags=["Tickets & SLA"])


@router.post("/play-next")
async def play_next_guided_ticket(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """
    Zendesk Guided Play Mode: pulls the highest-priority ticket closest to SLA breach
    from the unassigned queue and opens its detail drawer/modal immediately while
    updating its table row and counters via `hx-swap-oob`.
    """
    from nexuscrm.core.market_parity_services import claim_next_guided_ticket

    _ = get_request_translator(request)
    try:
        claimed_ticket = await claim_next_guided_ticket(db, current_user)
        await db.commit()
        claimed_ticket = await ticket_repository.get_by_id(db, claimed_ticket.id) or claimed_ticket
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            response = templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={
                    "request": request,
                    "message": "عظيم! لا توجد تذاكر غير مسندة في الطابور حالياً، لقد تم إسناد كافة التذاكر.",
                    "alert_type": "info",
                },
                status_code=status.HTTP_200_OK,
            )
            response.headers["HX-Trigger"] = json.dumps(
                {
                    "showToast": {
                        "message": "لا توجد تذاكر غير مسندة في الطابور حالياً.",
                        "type": "info",
                    }
                }
            )
            return response
        raise exc

    users = await get_assignable_users(db)
    sla_info = ticket_service.get_sla_status(claimed_ticket)
    resolution_duration = (
        ticket_service.format_duration(claimed_ticket.created_at, claimed_ticket.resolved_at)
        if claimed_ticket.resolved_at
        else None
    )
    first_response_duration = (
        ticket_service.format_duration(claimed_ticket.created_at, claimed_ticket.first_responded_at)
        if claimed_ticket.first_responded_at
        else None
    )

    response = templates.TemplateResponse(
        request=request,
        name="tickets/partials/ticket_detail_modal.html",
        context={
            "request": request,
            "current_user": current_user,
            "ticket": claimed_ticket,
            "users": users,
            "sla": sla_info,
            "resolution_duration": resolution_duration,
            "first_response_duration": first_response_duration,
            "statuses": list(TicketStatus),
            "priorities": list(TicketPriority),
            "status_meta": STATUS_METADATA,
            "priority_meta": PRIORITY_METADATA,
            "ticket_service": ticket_service,
        },
    )

    response.headers["HX-Trigger"] = json.dumps(
        {
            "ticketUpdated": True,
            "showToast": {
                "message": f"تم سحب التذكرة #{claimed_ticket.id} وإسنادها إليك بنجاح!",
                "type": "success",
            },
        }
    )
    return response


@router.get("/{ticket_id:int}/skip-modal")
async def get_skip_modal_endpoint(
    request: Request,
    ticket_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
):
    """Render the mandatory skip-reason modal for a ticket in Guided Mode (Rule 12)."""
    return templates.TemplateResponse(
        request=request,
        name="tickets/partials/skip_reason_modal.html",
        context={"request": request, "ticket_id": ticket_id, "current_user": current_user},
    )


@router.post("/{ticket_id:int}/skip-guided")
async def skip_guided_ticket_endpoint(
    request: Request,
    ticket_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Skip a ticket in Guided Mode with a mandatory reason recorded in the audit log (Rule 12)."""
    if current_user.role == UserRole.ROOT:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="حساب الجذر السيادي (ROOT) مخصص للإدارة العليا ولا يمكنه معالجة طابور التذاكر.",
        )

    form = await request.form()
    reason = str(form.get("reason") or form.get("skip_reason") or "").strip()
    skip_notes = str(form.get("skip_notes") or "").strip()
    if not reason:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="يلزم توضيح مبرر تخطي التذكرة في الوضع الموجه (Guided Mode).",
        )

    skipped_ticket = await ticket_service.get_ticket(db, ticket_id)
    _assert_ticket_write_scope(skipped_ticket, current_user)

    skipped_ticket.assigned_to_user_id = current_user.id
    await db.flush()

    note_body = f"[تخطي في الوضع الموجه]: {reason}"
    if skip_notes:
        note_body += f" — ملاحظات: {skip_notes}"
    db.add(
        TicketComment(
            ticket_id=skipped_ticket.id,
            user_id=current_user.id,
            content=note_body,
            is_internal=True,
        )
    )

    await audit_service.log_event(
        db=db,
        action="GUIDED_TICKET_SKIPPED",
        entity_type="ticket",
        entity_id=ticket_id,
        actor=current_user,
        summary=f"تخطي التذكرة #{ticket_id} في الوضع الموجه بسبب: {reason}",
        changes={"skip_reason": reason, "skip_notes": skip_notes or None},
        request=request,
    )

    try:
        response = await play_next_guided_ticket(request=request, current_user=current_user, db=db)
        skipped_ticket.assigned_to_user_id = None
        if skipped_ticket.status == TicketStatus.IN_PROGRESS:
            skipped_ticket.status = TicketStatus.OPEN
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    return response


@router.post("/{ticket_id:int}/summarize")
async def summarize_ticket_thread_endpoint(
    request: Request,
    ticket_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """
    Summarize a ticket's thread of replies and notes into 3 points (3-Bullet Thread Summarizer):
    1. Core issue, 2. Work completed so far, 3. Immediate next action required.
    """
    from nexuscrm.core.market_parity_services import summarize_ticket_thread

    ticket = await ticket_service.get_ticket(db, ticket_id)
    if not ticket or ticket.is_deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="التذكرة غير موجودة أو محذوفة"
        )

    comments = ticket.comments if hasattr(ticket, "comments") and ticket.comments else []
    summary_data = await summarize_ticket_thread(ticket, comments)

    return templates.TemplateResponse(
        request=request,
        name="tickets/partials/thread_summary.html",
        context={
            "request": request,
            "ticket": ticket,
            "summary": summary_data,
        },
    )
