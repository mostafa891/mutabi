import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user, require_admin
from nexuscrm.core.templates import templates
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.service import contact_service

router = APIRouter(tags=["Contacts"])


@router.get("/{primary_id}/merge-modal/{secondary_id}")
async def get_merge_modal(
    request: Request,
    primary_id: int,
    secondary_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """Render the duplicate-contact comparison and conflict-resolution merge modal."""
    primary = await contact_service.get_contact(db, primary_id)
    secondary = await contact_service.get_contact(db, secondary_id)

    return templates.TemplateResponse(
        request=request,
        name="contacts/partials/merge_modal.html",
        context={
            "request": request,
            "current_user": current_user,
            "primary": primary,
            "secondary": secondary,
        },
    )


@router.post("/{primary_id}/merge/{secondary_id}")
async def merge_contacts_endpoint(
    request: Request,
    primary_id: int,
    secondary_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """Merge the secondary contact into the primary one, resolving field conflicts and migrating deals atomically."""
    form = await request.form()
    selected_name = form.get("selected_name")
    selected_phone = form.get("selected_phone")
    selected_email = form.get("selected_email")
    selected_company = form.get("selected_company")
    selected_job_title = form.get("selected_job_title")
    append_notes = form.get("append_notes") in ("1", "true", "on") or "append_notes" in form

    field_updates = {}
    if selected_name:
        field_updates["name"] = str(selected_name).strip()
    if selected_phone:
        field_updates["phone"] = str(selected_phone).strip()
    if selected_email:
        field_updates["email"] = str(selected_email).strip()
    if selected_company:
        field_updates["company"] = str(selected_company).strip()
    if selected_job_title:
        field_updates["job_title"] = str(selected_job_title).strip()

    try:
        result = await contact_service.merge_contacts(
            db=db,
            primary_id=primary_id,
            secondary_id=secondary_id,
            field_updates=field_updates,
            append_notes=append_notes,
            actor_user_id=current_user.id,
        )
        await audit_service.log_event(
            db=db,
            action="CONTACT_MERGED",
            entity_type="contact",
            entity_id=primary_id,
            actor=current_user,
            summary=f"تم دمج العميل #{secondary_id} داخل العميل #{primary_id}",
            changes={"primary_id": primary_id, "secondary_id": secondary_id},
            request=request,
        )
    except Exception as err:
        return templates.TemplateResponse(
            request=request,
            name="components/inline_alert.html",
            context={"request": request, "message": f"فشل الدمج: {err}", "variant": "error"},
            status_code=status.HTTP_400_BAD_REQUEST,
            headers={"HX-Retarget": "#merge-modal-alert", "HX-Reswap": "innerHTML"},
        )

    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.headers["HX-Refresh"] = "true"
    response.headers["HX-Trigger"] = json.dumps(
        {
            "closeModal": True,
            "showToast": {
                "message": f"تم دمج العميلين بنجاح! نُقلت {result['deals_migrated']} صفقات و {result['tickets_migrated']} تذاكر.",
                "type": "success",
            },
        }
    )
    return response


@router.post("/merge")
async def quick_atomic_merge_contacts(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """
    Atomic Contact Merge:
    Migrates deals, tickets, and interactions, fills missing fields on the master record,
    and archives the duplicate contact.
    """
    from nexuscrm.core.market_parity_services import atomic_merge_contacts

    form = await request.form()
    master_raw = str(form.get("master_id", "")).strip()
    duplicate_raw = str(form.get("duplicate_id", "")).strip()
    if not master_raw.isdigit() or not duplicate_raw.isdigit():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="يجب تحديد معرف السجل الأساسي والمكرر."
        )
    master_id = int(master_raw)
    duplicate_id = int(duplicate_raw)

    if not master_id or not duplicate_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="يجب تحديد معرف السجل الأساسي والمكرر."
        )

    merged_contact = await atomic_merge_contacts(
        session=db,
        actor=current_user,
        master_contact_id=master_id,
        duplicate_contact_id=duplicate_id,
    )
    await audit_service.log_event(
        db=db,
        action="CONTACT_MERGED",
        entity_type="contact",
        entity_id=merged_contact.id,
        actor=current_user,
        summary=f"تم دمج السجل #{duplicate_id} بنجاح داخل السجل الرئيسي #{merged_contact.id} ({merged_contact.name})",
        changes={"master_id": master_id, "duplicate_id": duplicate_id},
        request=request,
    )
    await db.commit()

    response = Response(status_code=status.HTTP_200_OK, content="")
    response.headers["HX-Trigger"] = json.dumps(
        {
            "contactSaved": True,
            "showToast": {
                "message": f"تم دمج السجل #{duplicate_id} بنجاح داخل السجل الرئيسي #{merged_contact.id} ({merged_contact.name}).",
                "type": "success",
            },
        }
    )
    return response
