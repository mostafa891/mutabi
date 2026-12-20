import json
import logging
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import (
    require_root,
    require_write_permission,
)
from nexuscrm.core.i18n import get_request_translator
from nexuscrm.core.rbac_policy import assert_can_assign_work_to, get_assignable_users
from nexuscrm.core.templates import templates
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.auth.service import auth_service
from nexuscrm.modules.tickets.models import (
    Ticket,
    TicketComment,
    TicketPriority,
    TicketStatus,
)
from nexuscrm.modules.tickets.repository import ticket_repository
from nexuscrm.modules.tickets.schemas import (
    TicketCommentCreate,
    TicketCommentResponse,
    TicketResponse,
    TicketUpdate,
)
from nexuscrm.modules.tickets.service import (
    PRIORITY_METADATA,
    STATUS_METADATA,
    ticket_service,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Tickets & SLA"])


def _assert_ticket_write_scope(ticket: Ticket, current_user: User) -> None:
    """Verify that an AGENT user has permission to modify or delete the ticket within their scope."""
    if current_user.role != UserRole.AGENT:
        return
    if ticket.assigned_to_user_id is not None and ticket.assigned_to_user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="عذراً، لا تملك صلاحية تعديل أو حذف تذكرة مسندة لموظف آخر.",
        )


def _allowed_statuses_for_user(current_user: User) -> list[TicketStatus]:
    return [
        s
        for s in TicketStatus
        if s != TicketStatus.CLOSED or current_user.role in (UserRole.ADMIN, UserRole.ROOT)
    ]


async def _record_ticket_interaction(
    db: AsyncSession,
    *,
    contact_id: int | None,
    user_id: int,
    summary: str,
    raw_text: str,
    extracted_json: dict[str, object],
    flush_session: bool = False,
) -> None:
    """Record a ticket event on the contact timeline without failing the main flow on error."""
    if not contact_id:
        return
    try:
        from nexuscrm.modules.interactions.models import Interaction, InteractionChannel

        timeline_int = Interaction(
            contact_id=contact_id,
            user_id=user_id,
            channel=InteractionChannel.NOTES,
            summary=summary,
            raw_text=raw_text,
            extracted_json=extracted_json,
        )
        res_add = db.add(timeline_int)
        if hasattr(res_add, "__await__"):
            await res_add
        if flush_session:
            res_flush = db.flush()
            if hasattr(res_flush, "__await__"):
                await res_flush
    except Exception as ex:
        logger.warning(f"تعذر إنشاء نشاط زمني للتذكرة: {ex}")


@router.post("/{ticket_id:int}/comments")
async def add_ticket_comment(
    request: Request,
    ticket_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
    content: str = Form(...),
    is_internal: bool = Form(default=False),
):
    """Add a customer-facing public reply or staff-only internal note to a ticket."""
    clean_content = content.strip()
    if not clean_content:
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={
                    "error": "لا يمكن إضافة تعليق فارغ",
                    "type": "error",
                },
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="لا يمكن إضافة تعليق فارغ",
        )

    comment_in = TicketCommentCreate(
        content=clean_content,
        is_internal=is_internal,
    )
    new_comment = await ticket_service.add_comment(
        db=db,
        ticket_id=ticket_id,
        comment_in=comment_in,
        user_id=current_user.id,
    )

    if request.headers.get("HX-Request"):
        response = templates.TemplateResponse(
            request=request,
            name="tickets/partials/ticket_comment_item.html",
            context={
                "request": request,
                "current_user": current_user,
                "comment": new_comment,
            },
            status_code=status.HTTP_201_CREATED,
        )
        _ = get_request_translator(request)
        response.headers["HX-Trigger"] = json.dumps(
            {
                "commentAdded": True,
                "showToast": {
                    "message": _("toast_ticket_comment_added"),
                    "type": "success",
                },
            }
        )
        return response

    return TicketCommentResponse.model_validate(new_comment)


@router.post("/{ticket_id}/claim")
async def claim_ticket(
    request: Request,
    ticket_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """
    Claim an unassigned ticket for the current user using an atomic `FOR UPDATE` row lock.
    Returns 409 Conflict if another agent claimed the ticket concurrently.
    """
    if current_user.role == UserRole.ROOT:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="حساب الجذر السيادي (ROOT) مخصص للإدارة العليا ولا يمكنه سحب التذاكر التشغيلية.",
        )

    ticket = await ticket_repository.get_by_id_for_update(db, ticket_id)
    if not ticket:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="التذكرة غير موجودة")

    # فحص التنافس: هل سحبها موظف آخر بالفعل؟
    if ticket.assigned_to_user_id is not None and ticket.assigned_to_user_id != current_user.id:
        claimed_by = await ticket_repository.get_user_display_name(db, ticket.assigned_to_user_id)

        if request.headers.get("HX-Request"):
            response = templates.TemplateResponse(
                request=request,
                name="tickets/partials/ticket_row.html",
                context={
                    "request": request,
                    "current_user": current_user,
                    "ticket": ticket,
                    "statuses": list(TicketStatus),
                    "priorities": list(TicketPriority),
                    "status_meta": STATUS_METADATA,
                    "priority_meta": PRIORITY_METADATA,
                    "ticket_service": ticket_service,
                },
                status_code=status.HTTP_409_CONFLICT,
            )
            response.headers["HX-Trigger"] = json.dumps(
                {
                    "showToast": {
                        "message": f"سبقك الزميل ({claimed_by}) بسحب هذه التذكرة للتو!",
                        "type": "warning",
                    }
                }
            )
            return response
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"سبقك الزميل ({claimed_by}) بسحب هذه التذكرة للتو!",
        )

    # سحب التذكرة بنجاح للمستخدم الحالي
    ticket.assigned_to_user_id = current_user.id
    if ticket.status == TicketStatus.OPEN:
        ticket_service._apply_status_transition(ticket, TicketStatus.IN_PROGRESS, datetime.now(UTC))

    actor_name = current_user.full_name or current_user.email
    comment = TicketComment(
        ticket_id=ticket.id,
        user_id=current_user.id,
        content=f"قام {actor_name} بسحب التذكرة وتولي معالجتها.",
        is_internal=True,
    )
    db.add(comment)

    await _record_ticket_interaction(
        db,
        contact_id=ticket.contact_id,
        user_id=current_user.id,
        summary=f"سحب وتكليف تذكرة: #{ticket.id}",
        raw_text=f"قام {actor_name} بسحب التذكرة #{ticket.id} ({ticket.subject}) وتولي معالجتها.",
        extracted_json={"system_event": "ticket_claimed", "ticket_id": ticket.id},
    )

    await audit_service.log_event(
        db=db,
        action="TICKET_CLAIMED",
        entity_type="ticket",
        entity_id=ticket.id,
        actor=current_user,
        summary=f"تم سحب التذكرة #{ticket.id} وتولي معالجتها",
        request=request,
    )
    await db.commit()
    ticket = await ticket_repository.get_by_id(db, ticket.id) or ticket

    if request.headers.get("HX-Request"):
        response = templates.TemplateResponse(
            request=request,
            name="tickets/partials/ticket_row.html",
            context={
                "request": request,
                "current_user": current_user,
                "ticket": ticket,
                "statuses": list(TicketStatus),
                "priorities": list(TicketPriority),
                "status_meta": STATUS_METADATA,
                "priority_meta": PRIORITY_METADATA,
                "ticket_service": ticket_service,
            },
        )
        response.headers["HX-Trigger"] = json.dumps(
            {
                "showToast": {
                    "message": f"تم سحب التذكرة #{ticket.id} بنجاح وتكليفك بها!",
                    "type": "success",
                },
                "ticketUpdated": True,
            }
        )
        return response

    return {"message": "claimed", "ticket_id": ticket.id, "assigned_to_user_id": current_user.id}


@router.patch("/{ticket_id}/status")
async def update_ticket_status(  # noqa: C901
    request: Request,
    ticket_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
    status_value: Annotated[str, Form(alias="status")],
):
    """Quickly update a ticket status (mini-select transition) with pending-reason guard."""
    try:
        new_status = TicketStatus(status_value)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="حالة التذكرة المحددة غير صالحة",
        )

    ticket = await ticket_repository.get_by_id_for_update(db, ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="التذكرة غير موجودة")

    old_status_value = ticket.status.value
    form = await request.form()

    # القفل التفاؤلي المتوافق عكسياً (Backward-Compatible Optimistic Lock)
    client_version_raw = form.get("version_id")
    if client_version_raw is not None and str(client_version_raw).strip():
        try:
            client_version = int(str(client_version_raw).strip())
            if hasattr(ticket, "version_id") and ticket.version_id != client_version:
                conflict_msg = "تم تعديل هذه التذكرة بواسطة مستخدم آخر للتو، يرجى تحديث الصفحة لعرض البيانات الأحدث."
                if request.headers.get("HX-Request"):
                    return Response(
                        status_code=status.HTTP_409_CONFLICT,
                        content=json.dumps({"detail": conflict_msg}),
                        media_type="application/json",
                        headers={
                            "HX-Trigger": json.dumps(
                                {"showToast": {"message": conflict_msg, "type": "error"}}
                            )
                        },
                    )
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=conflict_msg)
        except ValueError:
            pass

    # قاعدة الحوكمة 23 (Closed State is System Automation Only - Rule 23)
    if new_status == TicketStatus.CLOSED and current_user.role not in (
        UserRole.ADMIN,
        UserRole.ROOT,
    ):
        closed_err_msg = (
            "الإغلاق النهائي للتذكرة يتم آلياً بعد 4 أيام من حلها، أو بتدخل مباشر من مدير النظام."
        )
        if request.headers.get("HX-Request"):
            response = templates.TemplateResponse(
                request=request,
                name="tickets/partials/ticket_row.html",
                context={
                    "request": request,
                    "current_user": current_user,
                    "ticket": ticket,
                    "statuses": _allowed_statuses_for_user(current_user),
                    "priorities": list(TicketPriority),
                    "status_meta": STATUS_METADATA,
                    "priority_meta": PRIORITY_METADATA,
                    "ticket_service": ticket_service,
                },
                status_code=403,
            )
            response.headers["HX-Trigger"] = json.dumps(
                {"showToast": {"message": closed_err_msg, "type": "error"}}
            )
            return response
        raise HTTPException(status_code=403, detail=closed_err_msg)

    pending_reason = str(form.get("pending_reason") or form.get("reason") or "").strip()
    if new_status in (TicketStatus.PENDING_CUSTOMER, TicketStatus.ON_HOLD) and not pending_reason:
        target_label = (
            "معلقة (طرف ثالث)" if new_status == TicketStatus.ON_HOLD else "بانتظار العميل"
        )
        if request.headers.get("HX-Request"):
            response = templates.TemplateResponse(
                request=request,
                name="tickets/partials/ticket_row.html",
                context={
                    "request": request,
                    "current_user": current_user,
                    "ticket": ticket,
                    "statuses": _allowed_statuses_for_user(current_user),
                    "priorities": list(TicketPriority),
                    "status_meta": STATUS_METADATA,
                    "priority_meta": PRIORITY_METADATA,
                    "ticket_service": ticket_service,
                },
                status_code=422,
            )
            response.headers["HX-Trigger"] = json.dumps(
                {
                    "showToast": {
                        "message": f"لا يمكن تجميد التذكرة ({target_label}) بدون تسجيل سبب التعليق في حقل الملاحظات!",
                        "type": "warning",
                    }
                }
            )
            return response
        raise HTTPException(
            status_code=422,
            detail=f"لا يمكن تجميد أو تعليق التذكرة ({target_label}) بدون ذكر السبب (pending_reason)",
        )

    # قاعدة الجودة 22 (Solved Requires Assignee - Rule 22)
    auto_assigned_notice = ""
    if new_status == TicketStatus.RESOLVED and not ticket.assigned_to_user_id:
        ticket.assigned_to_user_id = current_user.id
        auto_assigned_notice = "تم إسناد التذكرة إليك وحفظها كمحلولة بنجاح."

    if new_status in (TicketStatus.PENDING_CUSTOMER, TicketStatus.ON_HOLD) and pending_reason:
        reason_prefix = (
            "سبب تعليق التذكرة بانتظار طرف ثالث: "
            if new_status == TicketStatus.ON_HOLD
            else "سبب تعليق التذكرة بانتظار العميل: "
        )
        db.add(
            TicketComment(
                ticket_id=ticket.id,
                user_id=current_user.id,
                content=f"{reason_prefix}{pending_reason}",
                is_internal=True,
            )
        )

    now = datetime.now(UTC)
    ticket_service._apply_status_transition(ticket, new_status, now)
    if hasattr(ticket, "version_id"):
        ticket.version_id = (ticket.version_id or 1) + 1

    await audit_service.log_event(
        db=db,
        action="TICKET_STATUS_CHANGED",
        entity_type="ticket",
        entity_id=ticket.id,
        actor=current_user,
        summary=f"تم تغيير حالة التذكرة #{ticket_id} إلى '{new_status.value}'",
        changes={"old_status": old_status_value, "new_status": new_status.value},
        request=request,
    )

    actor_name = current_user.full_name or current_user.email
    await _record_ticket_interaction(
        db,
        contact_id=ticket.contact_id,
        user_id=current_user.id,
        summary=f"تحديث حالة تذكرة: #{ticket_id}",
        raw_text=f"تم تغيير حالة التذكرة #{ticket_id} ({ticket.subject}) من '{old_status_value}' إلى '{new_status.value}' بواسطة {actor_name}.",
        extracted_json={
            "system_event": "ticket_status_changed",
            "ticket_id": ticket_id,
            "old_status": old_status_value,
            "new_status": new_status.value,
        },
        flush_session=True,
    )

    await db.commit()
    updated_ticket = await ticket_repository.get_by_id(db, ticket_id) or ticket

    if request.headers.get("HX-Request"):
        response = templates.TemplateResponse(
            request=request,
            name="tickets/partials/ticket_row.html",
            context={
                "request": request,
                "current_user": current_user,
                "ticket": updated_ticket,
                "statuses": _allowed_statuses_for_user(current_user),
                "priorities": list(TicketPriority),
                "status_meta": STATUS_METADATA,
                "priority_meta": PRIORITY_METADATA,
                "ticket_service": ticket_service,
            },
        )
        _ = get_request_translator(request)
        toast_msg = auto_assigned_notice or _("toast_ticket_status_updated")
        response.headers["HX-Trigger"] = json.dumps(
            {
                "ticketUpdated": True,
                "showToast": {
                    "message": toast_msg,
                    "type": "success" if auto_assigned_notice else "info",
                },
            }
        )
        return response

    return {"status": updated_ticket.status.value, "id": updated_ticket.id}


@router.patch("/{ticket_id}/assign")
async def assign_ticket(
    request: Request,
    ticket_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Assign a ticket to a specific user or unassign it back to the general queue."""
    form = await request.form()
    raw_val = form.get("assigned_to_user_id")
    transfer_reason = str(form.get("transfer_reason") or form.get("reason") or "").strip() or None

    ticket = await ticket_service.get_ticket(db, ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="التذكرة غير موجودة")

    if current_user.role == UserRole.AGENT:
        if ticket.assigned_to_user_id is not None and ticket.assigned_to_user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="لا تملك صلاحية إعادة إسناد تذكرة مسندة لموظف آخر. يقتصر ذلك على مدراء النظام أو الموظف المسؤول عنها.",
            )

    assigned_to_user_id: int | None = None
    target_user: User | None = None
    if raw_val not in (None, "", "0"):
        try:
            assigned_to_user_id = int(raw_val)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="معرف الموظف غير صالح",
            )

        target_user = await auth_service.user_repo.get_by_id(db, assigned_to_user_id)
        if not target_user or not target_user.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="الموظف المحدد غير موجود في النظام أو غير نشط",
            )

        assert_can_assign_work_to(
            actor=current_user,
            assignee=target_user,
            entity_type="ticket",
            transfer_reason=transfer_reason,
        )

    updated_ticket = await ticket_service.update_ticket(
        db,
        ticket_id,
        TicketUpdate(assigned_to_user_id=assigned_to_user_id),
    )

    if target_user and target_user.id != current_user.id and transfer_reason:
        await ticket_service.add_comment(
            db,
            ticket_id=ticket_id,
            comment_in=TicketCommentCreate(
                content=f"[تحويل تذكرة]: تم تحويل التذكرة إلى {target_user.full_name or target_user.email}. سبب التحويل: {transfer_reason}",
                is_internal=True,
            ),
            user_id=current_user.id,
        )
        updated_ticket = await ticket_repository.get_by_id(db, ticket_id) or updated_ticket

    if request.headers.get("HX-Request"):
        users = await get_assignable_users(db)
        response = templates.TemplateResponse(
            request=request,
            name="tickets/partials/ticket_assignee_card.html",
            context={
                "request": request,
                "current_user": current_user,
                "ticket": updated_ticket,
                "users": users,
            },
        )
        _ = get_request_translator(request)
        response.headers["HX-Trigger"] = json.dumps(
            {
                "ticketUpdated": True,
                "showToast": {
                    "message": _("toast_ticket_updated"),
                    "type": "success" if assigned_to_user_id else "info",
                },
            }
        )
        return response

    return TicketResponse.model_validate(updated_ticket)


@router.delete("/{ticket_id}")
async def delete_ticket(
    request: Request,
    ticket_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Soft-delete a ticket and move it to the trash."""
    _ = get_request_translator(request)
    existing = await ticket_service.get_ticket(db, ticket_id)
    _assert_ticket_write_scope(existing, current_user)
    await ticket_service.delete_ticket(db, ticket_id)

    await audit_service.log_event(
        db=db,
        action="TICKET_DELETED",
        entity_type="ticket",
        entity_id=ticket_id,
        actor=current_user,
        summary=f"تم حذف التذكرة #{ticket_id} ناعماً",
        request=request,
    )
    await db.commit()

    if request.headers.get("HX-Request"):
        response = Response(status_code=status.HTTP_200_OK, content="")
        response.headers["HX-Trigger"] = json.dumps(
            {
                "ticketDeleted": True,
                "showToast": {"message": _("toast_ticket_deleted"), "type": "warning"},
            }
        )
        return response

    return JSONResponse(
        status_code=status.HTTP_200_OK, content={"status": "deleted", "id": ticket_id}
    )


@router.post("/{ticket_id}/restore")
async def restore_ticket(
    request: Request,
    ticket_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Restore a soft-deleted ticket from the trash."""
    _ = get_request_translator(request)
    existing = await ticket_repository.get_by_id(db, ticket_id, include_deleted=True)
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="التذكرة غير موجودة")
    _assert_ticket_write_scope(existing, current_user)
    await ticket_service.restore_ticket(db, ticket_id)
    await audit_service.log_event(
        db=db,
        action="TICKET_RESTORED",
        entity_type="ticket",
        entity_id=ticket_id,
        actor=current_user,
        summary=f"تم استرجاع التذكرة #{ticket_id} من سلة المحذوفات",
        request=request,
    )
    await db.commit()

    if request.headers.get("HX-Request"):
        response = Response(status_code=status.HTTP_200_OK, content="")
        response.headers["HX-Trigger"] = json.dumps(
            {
                "ticketRestored": True,
                "showToast": {
                    "message": _("toast_ticket_restored"),
                    "type": "success",
                },
            }
        )
        return response

    return JSONResponse(
        status_code=status.HTTP_200_OK, content={"status": "restored", "id": ticket_id}
    )


@router.delete("/{ticket_id}/purge")
async def purge_ticket(
    request: Request,
    ticket_id: int,
    current_user: Annotated[User, Depends(require_root)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Permanently purge a ticket from the database."""
    _ = get_request_translator(request)
    await ticket_service.purge_ticket(db, ticket_id)
    await audit_service.log_event(
        db=db,
        action="TICKET_PURGED",
        entity_type="ticket",
        entity_id=ticket_id,
        actor=current_user,
        summary=f"تم حذف التذكرة #{ticket_id} نهائياً وبلا رجعة",
        request=request,
    )
    await db.commit()

    if request.headers.get("HX-Request"):
        response = Response(status_code=status.HTTP_200_OK, content="")
        response.headers["HX-Trigger"] = json.dumps(
            {
                "ticketPurged": True,
                "showToast": {
                    "message": _("toast_ticket_purged"),
                    "type": "error",
                },
            }
        )
        return response

    return JSONResponse(
        status_code=status.HTTP_200_OK, content={"status": "purged", "id": ticket_id}
    )
