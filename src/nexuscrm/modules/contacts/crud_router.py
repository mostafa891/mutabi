import json
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import (
    get_current_user,
    require_root,
    require_write_permission,
)
from nexuscrm.core.exceptions import ContactNotFoundError, DuplicateContactError
from nexuscrm.core.form_helpers import parse_custom_fields_from_form
from nexuscrm.core.i18n import get_request_translator
from nexuscrm.core.pipeline_config import STAGE_METADATA
from nexuscrm.core.rbac_policy import get_assignable_users
from nexuscrm.core.templates import templates
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.models import ContactSource, ContactStage
from nexuscrm.modules.contacts.schemas import ContactCreate, ContactFilter, ContactUpdate
from nexuscrm.modules.contacts.service import contact_service

router = APIRouter(tags=["Contacts"])


@router.get("/new")
async def get_create_contact_form(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    from_pipeline: Annotated[bool, Query(description="هل تم فتح النموذج من شاشة الكانبان")] = False,
):
    """Return the new-contact modal form via HTMX."""
    users = await get_assignable_users(db)
    return templates.TemplateResponse(
        request=request,
        name="contacts/partials/contact_form_modal.html",
        context={
            "request": request,
            "contact": None,
            "error": None,
            "message": None,
            "from_pipeline": from_pipeline,
            "users": users,
        },
    )


async def create_contact_submit(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
    from_pipeline: Annotated[bool, Query(description="هل تم الإرسال من شاشة الكانبان")] = False,
):
    """Handle interactive contact creation form submission via HTMX."""
    form = await request.form()
    try:
        owner_id_raw = form.get("owner_id")
        owner_id = int(owner_id_raw) if owner_id_raw and str(owner_id_raw).isdigit() else None
        raw_data = {
            "name": str(form.get("name", "")).strip(),
            "phone": str(form["phone"]).strip()
            if form.get("phone") and str(form["phone"]).strip()
            else None,
            "email": str(form["email"]).strip()
            if form.get("email") and str(form["email"]).strip()
            else None,
            "stage": form.get("stage") or ContactStage.LEAD,
            "source": form.get("source") or ContactSource.MANUAL,
            "notes": str(form["notes"]).strip()
            if form.get("notes") and str(form["notes"]).strip()
            else None,
            "company": str(form["company"]).strip()
            if form.get("company") and str(form["company"]).strip()
            else None,
            "job_title": str(form["job_title"]).strip()
            if form.get("job_title") and str(form["job_title"]).strip()
            else None,
            "owner_id": owner_id,
            "priority": str(form.get("priority", "medium")).strip() or "medium",
            "custom_fields": parse_custom_fields_from_form(form),
        }
        contact_in = ContactCreate(**raw_data)
        new_contact = await contact_service.create_contact(db, contact_in)

        await audit_service.log_event(
            db=db,
            action="CONTACT_CREATED",
            entity_type="contact",
            entity_id=new_contact.id,
            actor=current_user,
            summary=f"تم إنشاء العميل '{new_contact.name}' بنجاح",
            changes={
                "name": new_contact.name,
                "phone": new_contact.phone,
                "email": new_contact.email,
            },
            request=request,
        )

        if (
            form.get("create_deal") == "true"
            or from_pipeline
            or (form.get("deal_value") and str(form.get("deal_value")).strip())
        ):
            from nexuscrm.modules.pipeline.schemas import DealCreate
            from nexuscrm.modules.pipeline.service import deal_service

            raw_val = str(form.get("deal_value", "0")).strip() or "0"
            try:
                deal_val = Decimal(raw_val)
            except Exception:
                deal_val = Decimal("0.00")
            deal_curr = str(form.get("deal_currency", "SAR")).strip().upper()[:3] or "SAR"
            deal_in = DealCreate(
                title=f"صفقة - {new_contact.name}",
                value=deal_val,
                currency=deal_curr,
                stage=new_contact.stage,
                contact_id=new_contact.id,
                notes=new_contact.notes,
            )
            await deal_service.create_deal(db, deal_in)
    except (ValidationError, ValueError, DuplicateContactError, HTTPException) as err:
        users = await get_assignable_users(db)
        if isinstance(err, HTTPException):
            error_msg = str(err.detail)
            resp_status = err.status_code
        else:
            error_msg = getattr(err, "message", None) or (
                err.errors()[0]["msg"] if hasattr(err, "errors") else str(err)
            )
            resp_status = status.HTTP_400_BAD_REQUEST
        response = templates.TemplateResponse(
            request=request,
            name="contacts/partials/contact_form_modal.html",
            context={
                "request": request,
                "contact": None,
                "contact_data": raw_data,
                "error": error_msg,
                "message": error_msg,
                "from_pipeline": from_pipeline,
                "users": users,
            },
            status_code=resp_status,
        )
        response.headers["HX-Retarget"] = "#contact-modal-body"
        response.headers["HX-Reswap"] = "innerHTML"
        return response

    if from_pipeline:
        from nexuscrm.modules.pipeline.service import deal_service

        board_data = await deal_service.get_kanban_board_data(db)
        response = templates.TemplateResponse(
            request=request,
            name="pipeline/partials/kanban_board.html",
            context={
                "request": request,
                "current_user": current_user,
                "grouped_deals": board_data["grouped_deals"],
                "stage_stats": board_data["stage_stats"],
                "total_active": board_data["total_active"],
                "total_value": board_data["total_value"],
                "stages": list(ContactStage),
                "stage_meta": STAGE_METADATA,
            },
            status_code=status.HTTP_201_CREATED,
        )
        _ = get_request_translator(request)
        response.headers["HX-Trigger"] = json.dumps(
            {
                "contactSaved": True,
                "showToast": {
                    "message": _("toast_contact_created"),
                    "type": "success",
                },
            }
        )
        return response

    contacts, total_count = await contact_service.list_contacts(db, ContactFilter())
    stage_counts = await contact_service.get_pipeline_stats(db)
    deleted_count = await contact_service.get_deleted_count(db)
    active_count = await contact_service.count_active(db)

    _ = get_request_translator(request)
    response = templates.TemplateResponse(
        request=request,
        name="contacts/partials/contact_table.html",
        context={
            "request": request,
            "contacts": contacts,
            "total_count": total_count,
            "stage_counts": stage_counts,
            "active_count": active_count,
            "deleted_count": deleted_count,
            "view_deleted": False,
        },
        status_code=status.HTTP_201_CREATED,
    )
    response.headers["HX-Trigger"] = json.dumps(
        {
            "contactSaved": True,
            "showToast": {
                "message": _("toast_contact_created"),
                "type": "success",
            },
        }
    )
    return response


@router.get("/{contact_id}/drawer")
async def get_contact_drawer(
    request: Request,
    contact_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Return the slide-over quick-view drawer for a contact via HTMX."""
    try:
        contact = await contact_service.get_contact(db, contact_id, include_deleted=True)
        await contact_service.verify_contact_access_scope(
            db, contact, current_user, require_write=False
        )
    except ContactNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)

    from nexuscrm.modules.pipeline.service import deal_service

    deals = await deal_service.get_contact_deals(db, contact_id)
    return templates.TemplateResponse(
        request=request,
        name="contacts/partials/drawer.html",
        context={
            "request": request,
            "current_user": current_user,
            "contact": contact,
            "deals": deals,
            "stage_meta": STAGE_METADATA,
        },
    )


@router.get("/{contact_id}/edit")
async def get_edit_contact_form(
    request: Request,
    contact_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    from_detail: Annotated[bool, Query(description="هل تم فتح النموذج من صفحة التفاصيل")] = False,
):
    """Return the edit-contact modal form populated with current contact data."""
    try:
        contact = await contact_service.get_contact(db, contact_id)
        await contact_service.verify_contact_access_scope(
            db, contact, current_user, require_write=True
        )
    except ContactNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)

    users = await get_assignable_users(db)
    return templates.TemplateResponse(
        request=request,
        name="contacts/partials/contact_form_modal.html",
        context={
            "request": request,
            "contact": contact,
            "error": None,
            "message": None,
            "from_detail": from_detail,
            "users": users,
        },
    )


@router.patch("/{contact_id}")
async def update_contact_submit(
    request: Request,
    contact_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
    from_detail: Annotated[bool, Query(description="هل تم التعديل من صفحة التفاصيل")] = False,
):
    """Update contact details and refresh its table row or detail page."""
    existing_contact = await contact_service.get_contact(db, contact_id)
    if not existing_contact:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="العميل غير موجود")
    await contact_service.verify_contact_access_scope(
        db, existing_contact, current_user, require_write=True
    )

    form = await request.form()
    try:
        update_data = {}
        for field in [
            "name",
            "phone",
            "email",
            "stage",
            "source",
            "notes",
            "company",
            "job_title",
            "priority",
        ]:
            if field in form:
                val = form[field]
                if isinstance(val, str):
                    val = val.strip()
                if field in ("phone", "email", "notes", "company", "job_title") and val == "":
                    val = None
                update_data[field] = val

        if "owner_id" in form:
            owner_raw = str(form["owner_id"]).strip()
            update_data["owner_id"] = int(owner_raw) if owner_raw.isdigit() else None

        if "cf_key" in form or "custom_fields" in form:
            update_data["custom_fields"] = parse_custom_fields_from_form(form)

        contact_in = ContactUpdate(**update_data)
        updated_contact = await contact_service.update_contact(db, contact_id, contact_in)

        if "stage" in update_data and update_data["stage"]:
            from nexuscrm.modules.pipeline.service import deal_service

            await deal_service.bulk_sync_stage_for_contact(
                db, contact_id, ContactStage(update_data["stage"])
            )

        updated_contact = await contact_service.get_contact(db, contact_id)

        await audit_service.log_event(
            db=db,
            action="CONTACT_UPDATED",
            entity_type="contact",
            entity_id=contact_id,
            actor=current_user,
            summary=f"تم تحديث بيانات العميل #{contact_id} ({updated_contact.name})",
            changes=update_data,
            request=request,
        )
    except (ValidationError, ValueError, DuplicateContactError) as err:
        contact = await contact_service.get_contact(db, contact_id)
        users = await get_assignable_users(db)
        error_msg = getattr(err, "message", None) or (
            err.errors()[0]["msg"] if hasattr(err, "errors") else str(err)
        )
        response = templates.TemplateResponse(
            request=request,
            name="contacts/partials/contact_form_modal.html",
            context={
                "request": request,
                "contact": contact,
                "contact_data": update_data,
                "error": error_msg,
                "message": error_msg,
                "from_detail": from_detail,
                "users": users,
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )
        response.headers["HX-Retarget"] = "#contact-modal-body"
        response.headers["HX-Reswap"] = "innerHTML"
        return response
    except ContactNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)

    _ = get_request_translator(request)
    trigger_payload = json.dumps(
        {
            "contactSaved": True,
            "showToast": {
                "message": _("toast_contact_updated"),
                "type": "success",
            },
        }
    )

    if from_detail:
        response = Response(status_code=status.HTTP_200_OK, content="")
        response.headers["HX-Trigger"] = trigger_payload
        return response

    response = templates.TemplateResponse(
        request=request,
        name="contacts/partials/contact_row.html",
        context={"request": request, "contact": updated_contact},
    )
    response.headers["HX-Trigger"] = trigger_payload
    return response


@router.delete("/{contact_id}")
async def delete_contact_submit(
    request: Request,
    contact_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Soft-delete a contact and return an empty response so HTMX removes the row smoothly."""
    existing_contact = await contact_service.get_contact(db, contact_id)
    if not existing_contact:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="العميل غير موجود")
    await contact_service.verify_contact_access_scope(
        db, existing_contact, current_user, require_write=True
    )

    _ = get_request_translator(request)
    try:
        await contact_service.soft_delete_contact(db, contact_id)
        await audit_service.log_event(
            db=db,
            action="CONTACT_DELETED",
            entity_type="contact",
            entity_id=contact_id,
            actor=current_user,
            summary=f"تم حذف العميل #{contact_id} ({existing_contact.name}) ناعماً",
            request=request,
        )
    except ContactNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)

    response = Response(status_code=status.HTTP_200_OK, content="")
    response.headers["HX-Trigger"] = json.dumps(
        {
            "contactDeleted": True,
            "showToast": {
                "message": _("toast_contact_deleted"),
                "type": "info",
            },
        }
    )
    return response


@router.post("/{contact_id}/restore")
async def restore_contact_submit(
    request: Request,
    contact_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
    from_trash: Annotated[
        bool, Query(description="هل تم الاستدعاء من واجهة سلة المحذوفات")
    ] = False,
):
    """Restore a contact from the trash and re-render its row as active."""
    _ = get_request_translator(request)
    try:
        existing = await contact_service.get_contact(db, contact_id, include_deleted=True)
        await contact_service.verify_contact_access_scope(
            db, existing, current_user, require_write=True
        )
        restored = await contact_service.restore_contact(db, contact_id)
        await audit_service.log_event(
            db=db,
            action="CONTACT_RESTORED",
            entity_type="contact",
            entity_id=contact_id,
            actor=current_user,
            summary=f"تم استرجاع العميل #{contact_id} ({restored.name}) من سلة المحذوفات",
            request=request,
        )
    except ContactNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)
    except DuplicateContactError as err:
        response = Response(status_code=status.HTTP_400_BAD_REQUEST, content="")
        response.headers["HX-Reswap"] = "none"
        response.headers["HX-Trigger"] = json.dumps(
            {
                "showToast": {
                    "message": _("toast_contact_restore_error", message=err.message),
                    "type": "error",
                }
            }
        )
        return response

    if from_trash:
        response = Response(status_code=status.HTTP_200_OK, content="")
        response.headers["HX-Trigger"] = json.dumps(
            {
                "contactRestored": True,
                "showToast": {
                    "message": _("toast_contact_restored"),
                    "type": "success",
                },
            }
        )
        return response

    response = templates.TemplateResponse(
        request=request,
        name="contacts/partials/contact_row.html",
        context={"request": request, "contact": restored},
    )
    response.headers["HX-Trigger"] = json.dumps(
        {
            "contactRestored": True,
            "showToast": {
                "message": _("toast_contact_restored"),
                "type": "success",
            },
        }
    )
    return response


@router.get("/{contact_id}")
async def get_contact_detail_page(
    request: Request,
    contact_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render the full contact detail page including communication channels and pipeline deals."""
    try:
        contact = await contact_service.get_contact(db, contact_id, include_deleted=True)
        await contact_service.verify_contact_access_scope(
            db, contact, current_user, require_write=False
        )
    except ContactNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)

    from nexuscrm.modules.interactions.service import CHANNEL_METADATA, interaction_service
    from nexuscrm.modules.pipeline.service import deal_service
    from nexuscrm.modules.tickets.schemas import TicketFilter
    from nexuscrm.modules.tickets.service import (
        PRIORITY_METADATA,
        STATUS_METADATA,
        ticket_service,
    )

    deals = await deal_service.get_contact_deals(db, contact_id)
    interactions = await interaction_service.get_timeline(db, contact_id)
    tickets, _ = await ticket_service.list_tickets(
        db, TicketFilter(contact_id=contact_id, limit=20)
    )

    return templates.TemplateResponse(
        request=request,
        name="contacts/detail.html",
        context={
            "request": request,
            "current_user": current_user,
            "contact": contact,
            "deals": deals,
            "interactions": interactions,
            "tickets": tickets,
            "channel_meta": CHANNEL_METADATA,
            "stage_meta": STAGE_METADATA,
            "status_meta": STATUS_METADATA,
            "priority_meta": PRIORITY_METADATA,
            "ticket_service": ticket_service,
        },
    )


@router.delete("/{contact_id}/permanent")
async def hard_delete_contact_submit(
    request: Request,
    contact_id: int,
    current_user: Annotated[User, Depends(require_root)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Permanently delete a contact from the trash and database."""
    _ = get_request_translator(request)
    try:
        await contact_service.hard_delete_contact(db, contact_id)
        await audit_service.log_event(
            db=db,
            action="CONTACT_PERMANENTLY_DELETED",
            entity_type="contact",
            entity_id=contact_id,
            actor=current_user,
            summary=f"تم حذف العميل #{contact_id} نهائياً وبلا رجعة من قاعدة البيانات",
            request=request,
        )
    except ContactNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)

    response = Response(status_code=status.HTTP_200_OK, content="")
    response.headers["HX-Trigger"] = json.dumps(
        {
            "contactPurged": True,
            "showToast": {
                "message": _("toast_contact_purged"),
                "type": "info",
            },
        }
    )
    return response
