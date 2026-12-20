import json
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user, require_write_permission
from nexuscrm.core.exceptions import ContactNotFoundError
from nexuscrm.core.templates import templates
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.service import contact_service
from nexuscrm.modules.interactions.models import InteractionChannel
from nexuscrm.modules.interactions.schemas import InteractionCreate, InteractionResponse
from nexuscrm.modules.interactions.service import CHANNEL_METADATA, interaction_service

router = APIRouter(prefix="/contacts/{contact_id}/interactions", tags=["Interactions"])


@router.get("/timeline")
async def get_interaction_timeline(
    request: Request,
    contact_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render the full interaction timeline for a contact."""
    try:
        contact = await contact_service.get_contact(db, contact_id)
    except ContactNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="العميل غير موجود",
        )
    await contact_service.verify_contact_access_scope(
        db, contact, current_user, require_write=False
    )

    interactions = await interaction_service.get_timeline(db, contact_id)

    return templates.TemplateResponse(
        request=request,
        name="contacts/partials/interaction_timeline.html",
        context={
            "request": request,
            "contact": contact,
            "interactions": interactions,
            "channel_meta": CHANNEL_METADATA,
            "current_user": current_user,
        },
    )


@router.post("")
async def log_interaction(
    request: Request,
    contact_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
    channel: str = Form(default=InteractionChannel.NOTES.value),
    summary: str | None = Form(default=None),
    raw_text: str = Form(...),
):
    """
    Log a new interaction or activity for a contact.
    Supports both HTMX partial responses and JSON API responses.
    """
    try:
        contact = await contact_service.get_contact(db, contact_id)
    except ContactNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="العميل غير موجود أو تم حذفه مسبقاً",
        )
    await contact_service.verify_contact_access_scope(db, contact, current_user, require_write=True)

    clean_text = raw_text.strip()
    if not clean_text:
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"error": "يرجى كتابة تفاصيل النشاط أو الملاحظة", "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="يرجى كتابة تفاصيل النشاط",
        )

    # التحقق من نوع القناة
    try:
        channel_enum = InteractionChannel(channel)
    except ValueError:
        channel_enum = InteractionChannel.NOTES

    create_data = InteractionCreate(
        channel=channel_enum,
        summary=summary.strip() if summary else None,
        raw_text=clean_text,
    )

    interaction = await interaction_service.log_interaction(
        db=db,
        contact_id=contact_id,
        user_id=current_user.id,
        data=create_data,
    )
    await audit_service.log_event(
        db=db,
        action="INTERACTION_CREATED",
        entity_type="interaction",
        entity_id=interaction.id,
        actor=current_user,
        summary=f"تم تسجيل تفاعل ({channel_enum.value}) للعميل #{contact_id}",
        changes={"contact_id": contact_id, "channel": channel_enum.value},
        request=request,
    )
    await db.commit()

    # 1. استجابة HTMX: إرجاع كارت التفاعل الجديد ليتم إدراجه في أعلى التايم لاين
    if request.headers.get("HX-Request"):
        response = templates.TemplateResponse(
            request=request,
            name="contacts/partials/interaction_item.html",
            context={
                "request": request,
                "interaction": interaction,
                "channel_meta": CHANNEL_METADATA,
                "contact_id": contact_id,
                "current_user": current_user,
            },
            status_code=status.HTTP_201_CREATED,
        )
        response.headers["HX-Trigger"] = json.dumps({"interactionLogged": True})
        return response

    # 2. استجابة JSON
    return InteractionResponse(
        id=interaction.id,
        contact_id=interaction.contact_id,
        user_id=interaction.user_id,
        user_name=current_user.full_name or current_user.email,
        channel=interaction.channel,
        summary=interaction.summary,
        raw_text=interaction.raw_text,
        created_at=interaction.created_at,
    )


@router.delete("/{interaction_id}")
async def delete_interaction(
    request: Request,
    contact_id: int,
    interaction_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Soft-delete an interaction from the timeline."""
    try:
        contact = await contact_service.get_contact(db, contact_id)
    except ContactNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="العميل غير موجود")
    await contact_service.verify_contact_access_scope(db, contact, current_user, require_write=True)

    interaction = await interaction_service.repo.get_by_id(db, interaction_id)
    if not interaction or interaction.contact_id != contact_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="التفاعل غير موجود")
    if current_user.role == UserRole.AGENT and interaction.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="عذراً، لا تملك صلاحية حذف تفاعل سجله النظام أو مستخدم آخر.",
        )

    await interaction_service.delete_interaction(db, interaction_id)
    await audit_service.log_event(
        db=db,
        action="INTERACTION_DELETED",
        entity_type="interaction",
        entity_id=interaction_id,
        actor=current_user,
        summary=f"تم حذف التفاعل #{interaction_id} للعميل #{contact_id}",
        changes={"contact_id": contact_id},
        request=request,
    )
    await db.commit()

    if request.headers.get("HX-Request"):
        response = Response(status_code=status.HTTP_200_OK)
        response.headers["HX-Trigger"] = json.dumps({"interactionDeleted": True})
        return response

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={"status": "deleted", "id": interaction_id},
    )
