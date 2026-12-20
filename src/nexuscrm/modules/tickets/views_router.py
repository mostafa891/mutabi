import json
import math
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import (
    get_current_user,
    require_admin,
    require_write_permission,
)
from nexuscrm.core.i18n import get_request_translator
from nexuscrm.core.rbac_policy import assert_can_assign_work_to, get_assignable_users
from nexuscrm.core.templates import templates
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.auth.service import auth_service
from nexuscrm.modules.contacts.service import contact_service
from nexuscrm.modules.tickets.actions_router import _assert_ticket_write_scope
from nexuscrm.modules.tickets.models import TicketPriority, TicketStatus
from nexuscrm.modules.tickets.schemas import (
    TicketCreate,
    TicketFilter,
    TicketResponse,
)
from nexuscrm.modules.tickets.service import (
    PRIORITY_METADATA,
    STATUS_METADATA,
    ticket_service,
)

router = APIRouter(tags=["Tickets & SLA"])


async def list_tickets(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    priority_filter: Annotated[str | None, Query(alias="priority")] = None,
    search: Annotated[str | None, Query()] = None,
    query: Annotated[str | None, Query(description="نص البحث البديل لتوحيد المعايير")] = None,
    contact_id: Annotated[int | None, Query()] = None,
    queue: Annotated[str | None, Query()] = None,
    is_overdue: Annotated[bool | None, Query()] = None,
    view_deleted: Annotated[bool, Query()] = False,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
):
    """Render the support ticket list with sorting, filtering, live search, and trash view."""
    if view_deleted and current_user.role == UserRole.VIEWER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="حساب المراقب لا يملك صلاحية استعراض سلة المحذوفات.",
        )

    status_enum = None
    if status_filter:
        try:
            status_enum = TicketStatus(status_filter)
        except ValueError:
            pass

    priority_enum = None
    if priority_filter:
        try:
            priority_enum = TicketPriority(priority_filter)
        except ValueError:
            pass

    raw_search = (search or query or "").strip()
    clean_search = raw_search if raw_search else None

    skip = (page - 1) * limit
    filter_obj = TicketFilter(
        status=status_enum,
        priority=priority_enum,
        search=clean_search,
        contact_id=contact_id,
        is_overdue=is_overdue,
        queue=queue,
        current_user_id=current_user.id,
        view_deleted=view_deleted,
        skip=skip,
        limit=limit,
    )

    tickets, total_count = await ticket_service.list_tickets(db, filter_obj)
    kpis = await ticket_service.get_kpis(db)

    total_pages = max(1, math.ceil(total_count / limit))
    start_item = skip + 1 if total_count > 0 else 0
    end_item = min(skip + len(tickets), total_count)
    has_prev = page > 1
    has_next = page < total_pages

    window_start = max(1, page - 2)
    window_end = min(total_pages, window_start + 4)
    if window_end - window_start < 4:
        window_start = max(1, window_end - 4)
    page_numbers = list(range(window_start, window_end + 1))

    context = {
        "request": request,
        "current_user": current_user,
        "tickets": tickets,
        "total_count": total_count,
        "kpis": kpis,
        "selected_status": status_filter,
        "selected_priority": priority_filter,
        "selected_queue": queue or "all",
        "search_query": clean_search or "",
        "search": clean_search or "",
        "query": clean_search or "",
        "statuses": list(TicketStatus),
        "priorities": list(TicketPriority),
        "status_meta": STATUS_METADATA,
        "priority_meta": PRIORITY_METADATA,
        "ticket_service": ticket_service,
        "page": page,
        "limit": limit,
        "total_pages": total_pages,
        "start_item": start_item,
        "end_item": end_item,
        "has_prev": has_prev,
        "has_next": has_next,
        "page_numbers": page_numbers,
        "is_overdue": is_overdue,
        "view_deleted": view_deleted,
    }

    if request.headers.get("HX-Request") and not request.headers.get("HX-Boosted"):
        return templates.TemplateResponse(
            request=request,
            name="tickets/partials/ticket_table.html",
            context=context,
        )

    return templates.TemplateResponse(
        request=request,
        name="tickets/list.html",
        context=context,
    )


@router.get("/kanban")
async def tickets_kanban_view(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    search: Annotated[str | None, Query()] = None,
    query: Annotated[str | None, Query(description="نص البحث البديل لتوحيد المعايير")] = None,
    priority: Annotated[str | None, Query()] = None,
    assigned_to_user_id: Annotated[int | None, Query()] = None,
):
    """Render the ticket Kanban board with filtering, search, and HTMX responses."""
    priority_enum = None
    if priority:
        try:
            priority_enum = TicketPriority(priority)
        except ValueError:
            pass

    raw_kanban_search = (search or query or "").strip()
    clean_kanban_search = raw_kanban_search if raw_kanban_search else None

    columns = await ticket_service.get_kanban_board_data(
        db=db,
        search=clean_kanban_search,
        priority=priority_enum,
        assigned_to_user_id=assigned_to_user_id,
    )
    kpis = await ticket_service.get_kpis(db)

    context = {
        "request": request,
        "current_user": current_user,
        "columns": columns,
        "kpis": kpis,
        "priority_meta": PRIORITY_METADATA,
        "status_meta": STATUS_METADATA,
        "search": clean_kanban_search or "",
        "query": clean_kanban_search or "",
        "selected_priority": priority,
        "view_mode": "kanban",
        "ticket_service": ticket_service,
    }

    if request.headers.get("HX-Request") and not request.headers.get("HX-Boosted"):
        return templates.TemplateResponse(
            request,
            "tickets/partials/kanban_board.html",
            context,
        )
    return templates.TemplateResponse(
        request,
        "tickets/list.html",
        context,
    )


@router.patch("/{ticket_id}/move-status")
async def move_ticket_kanban_status(
    request: Request,
    ticket_id: int,
    new_status: Annotated[str, Form()],
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Move a ticket on the Kanban board with SLA timer pause/resume and OOB counter updates."""
    try:
        status_enum = TicketStatus(new_status)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"حالة التذكرة غير صالحة: {new_status}",
        )

    existing = await ticket_service.get_ticket(db, ticket_id)
    _assert_ticket_write_scope(existing, current_user)
    old_status_value = existing.status.value

    move_result = await ticket_service.transition_ticket_status(
        db=db,
        ticket_id=ticket_id,
        new_status=status_enum,
        actor=current_user,
    )
    await audit_service.log_event(
        db=db,
        action="TICKET_STATUS_UPDATED",
        entity_type="ticket",
        entity_id=ticket_id,
        actor=current_user,
        summary=f"تم نقل التذكرة #{ticket_id} إلى '{status_enum.value}' في لوحة الكانبان",
        changes={"old_status": old_status_value, "new_status": status_enum.value},
        request=request,
    )
    await db.commit()
    kpis = await ticket_service.get_kpis(db)

    return templates.TemplateResponse(
        request,
        "tickets/partials/ticket_move_oob.html",
        {
            "request": request,
            "ticket": move_result["ticket"],
            "old_col": move_result["old_column_summary"],
            "new_col": move_result["new_column_summary"],
            "kpis": kpis,
            "priority_meta": PRIORITY_METADATA,
            "status_meta": STATUS_METADATA,
            "ticket_service": ticket_service,
        },
    )


@router.get("/export")
async def export_tickets(
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    priority_filter: Annotated[str | None, Query(alias="priority")] = None,
    search: Annotated[str | None, Query()] = None,
    query: Annotated[str | None, Query(description="نص البحث البديل لتوحيد المعايير")] = None,
    contact_id: Annotated[int | None, Query()] = None,
    queue: Annotated[str | None, Query()] = None,
    is_overdue: Annotated[bool | None, Query()] = None,
):
    """Export support tickets to CSV with active filters and Excel formula-injection protection."""
    status_enum = None
    if status_filter:
        try:
            status_enum = TicketStatus(status_filter)
        except ValueError:
            pass

    priority_enum = None
    if priority_filter:
        try:
            priority_enum = TicketPriority(priority_filter)
        except ValueError:
            pass

    filter_obj = TicketFilter(
        status=status_enum,
        priority=priority_enum,
        search=search,
        contact_id=contact_id,
        is_overdue=is_overdue,
    )

    csv_content = await ticket_service.export_tickets_csv(db, filter_obj)
    filename = f"nexuscrm_tickets_{datetime.now(UTC).strftime('%Y%m%d_%H%M')}.csv"
    return Response(
        content=csv_content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-cache",
        },
    )


@router.get("/new")
async def get_create_ticket_modal(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    contact_id: Annotated[int | None, Query()] = None,
):
    """Return the create-ticket modal form HTML."""
    contacts = await contact_service.list_all(db, limit=100)
    users = await get_assignable_users(db)

    selected_contact = None
    if contact_id:
        try:
            selected_contact = await contact_service.get_contact(db, contact_id)
        except Exception:
            selected_contact = None

    return templates.TemplateResponse(
        request=request,
        name="tickets/partials/ticket_form_modal.html",
        context={
            "request": request,
            "current_user": current_user,
            "ticket": None,
            "contacts": contacts,
            "users": users,
            "selected_contact": selected_contact,
            "priorities": list(TicketPriority),
            "priority_meta": PRIORITY_METADATA,
            "error": None,
        },
    )


async def create_ticket(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
    contact_id: int = Form(...),
    subject: str = Form(...),
    description: str | None = Form(default=None),
    priority: str = Form(default=TicketPriority.MEDIUM.value),
    assigned_to_user_id: int | None = Form(default=None),
):
    """Create a new support ticket and compute its SLA deadline automatically."""
    clean_subject = subject.strip()
    if len(clean_subject) < 3:
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={
                    "error": "موضوع التذكرة يجب أن يحتوي على 3 أحرف على الأقل",
                    "type": "error",
                },
                status_code=status.HTTP_400_BAD_REQUEST,
                headers={
                    "HX-Retarget": "#ticket-form-alert",
                    "HX-Reswap": "innerHTML",
                },
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="موضوع التذكرة يجب أن يحتوي على 3 أحرف على الأقل",
        )

    try:
        priority_enum = TicketPriority(priority)
    except ValueError:
        priority_enum = TicketPriority.MEDIUM

    if assigned_to_user_id:
        target_u = await auth_service.user_repo.get_by_id(db, assigned_to_user_id)
        if target_u:
            assert_can_assign_work_to(current_user, target_u, entity_type="ticket")

    create_data = TicketCreate(
        contact_id=contact_id,
        subject=clean_subject,
        description=description.strip() if description else None,
        priority=priority_enum,
        assigned_to_user_id=assigned_to_user_id,
    )

    ticket = await ticket_service.create_ticket(db, create_data)

    await audit_service.log_event(
        db=db,
        action="TICKET_CREATED",
        entity_type="ticket",
        entity_id=ticket.id,
        actor=current_user,
        summary=f"تم إنشاء تذكرة جديدة #{ticket.id} ({ticket.subject})",
        changes={
            "subject": ticket.subject,
            "priority": str(ticket.priority),
            "contact_id": ticket.contact_id,
        },
        request=request,
    )

    _ = get_request_translator(request)
    if request.headers.get("HX-Request"):
        hx_current_url = request.headers.get("HX-Current-URL", "")
        if contact_id and f"/contacts/{contact_id}" in hx_current_url:
            response = Response(status_code=status.HTTP_204_NO_CONTENT)
            response.headers["HX-Trigger"] = json.dumps(
                {
                    "ticketSaved": True,
                    "showToast": {
                        "message": _("toast_ticket_created"),
                        "type": "success",
                    },
                }
            )
            response.headers["HX-Refresh"] = "true"
            return response

        limit = 25
        page = 1
        tickets, total_count = await ticket_service.list_tickets(
            db, TicketFilter(limit=limit, skip=0)
        )
        kpis = await ticket_service.get_kpis(db)

        total_pages = max(1, math.ceil(total_count / limit))
        start_item = 1 if total_count > 0 else 0
        end_item = min(len(tickets), total_count)
        has_prev = False
        has_next = total_pages > 1
        page_numbers = list(range(1, min(total_pages, 5) + 1))

        response = templates.TemplateResponse(
            request=request,
            name="tickets/partials/ticket_table.html",
            context={
                "request": request,
                "current_user": current_user,
                "tickets": tickets,
                "total_count": total_count,
                "kpis": kpis,
                "statuses": list(TicketStatus),
                "priorities": list(TicketPriority),
                "status_meta": STATUS_METADATA,
                "priority_meta": PRIORITY_METADATA,
                "ticket_service": ticket_service,
                "page": page,
                "limit": limit,
                "total_pages": total_pages,
                "start_item": start_item,
                "end_item": end_item,
                "has_prev": has_prev,
                "has_next": has_next,
                "page_numbers": page_numbers,
            },
            status_code=status.HTTP_201_CREATED,
        )
        response.headers["HX-Trigger"] = json.dumps(
            {
                "ticketSaved": True,
                "showToast": {"message": _("toast_ticket_created"), "type": "success"},
            }
        )
        return response

    return TicketResponse.model_validate(ticket)


@router.get("/kpis")
async def get_ticket_kpis(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Return updated top KPI summary cards via HTMX."""
    kpis = await ticket_service.get_kpis(db)
    return templates.TemplateResponse(
        request=request,
        name="tickets/partials/stats_cards.html",
        context={"request": request, "kpis": kpis},
    )


@router.get("/{ticket_id:int}")
async def get_ticket_details(
    request: Request,
    ticket_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render ticket details, SLA timeline, conversation history, and internal notes."""
    ticket = await ticket_service.get_ticket(db, ticket_id)

    if request.headers.get("HX-Request"):
        users = await get_assignable_users(db)
        sla_info = ticket_service.get_sla_status(ticket)
        resolution_duration = (
            ticket_service.format_duration(ticket.created_at, ticket.resolved_at)
            if ticket.resolved_at
            else None
        )
        first_response_duration = (
            ticket_service.format_duration(ticket.created_at, ticket.first_responded_at)
            if ticket.first_responded_at
            else None
        )

        return templates.TemplateResponse(
            request=request,
            name="tickets/partials/ticket_detail_modal.html",
            context={
                "request": request,
                "current_user": current_user,
                "ticket": ticket,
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

    accept_header = request.headers.get("accept", "")
    if "text/html" in accept_header and "application/json" not in accept_header:
        return RedirectResponse(
            url=f"/tickets?search={ticket.subject}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    return TicketResponse.model_validate(ticket)
