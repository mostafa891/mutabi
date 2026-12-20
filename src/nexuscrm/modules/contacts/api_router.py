import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user, require_admin
from nexuscrm.core.exceptions import ContactNotFoundError
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.contacts.schemas import (
    ContactFilter,
    ContactMergeRequest,
    ContactResponse,
)
from nexuscrm.modules.contacts.service import contact_service

router = APIRouter(tags=["Contacts API"])


@router.get("/api/all", response_model=list[ContactResponse])
async def api_list_contacts(
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    query: str | None = None,
    stage: ContactStage | None = None,
    skip: int = 0,
    limit: int = 50,
):
    """Return the contacts list as JSON for Swagger UI and API clients."""
    filter_params = ContactFilter(query=query, stage=stage, skip=skip, limit=limit)
    contacts, _ = await contact_service.list_contacts(db, filter_params)
    if current_user.role == UserRole.AGENT:
        scoped_contacts = []
        for contact in contacts:
            if contact.owner_id is None or contact.owner_id == current_user.id:
                scoped_contacts.append(contact)
                continue
            try:
                await contact_service.verify_contact_access_scope(
                    db, contact, current_user, require_write=False
                )
                scoped_contacts.append(contact)
            except HTTPException:
                continue
        return scoped_contacts
    return contacts


@router.post("/api/merge")
async def api_merge_contacts(
    request: Request,
    payload: ContactMergeRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """API endpoint to merge two duplicate contacts programmatically."""
    field_updates = {}
    if payload.selected_name:
        field_updates["name"] = payload.selected_name
    if payload.selected_phone:
        field_updates["phone"] = payload.selected_phone
    if payload.selected_email:
        field_updates["email"] = payload.selected_email
    if payload.selected_company:
        field_updates["company"] = payload.selected_company
    if payload.selected_job_title:
        field_updates["job_title"] = payload.selected_job_title

    try:
        result = await contact_service.merge_contacts(
            db=db,
            primary_id=payload.primary_id,
            secondary_id=payload.secondary_id,
            field_updates=field_updates,
            append_notes=payload.append_notes,
            actor_user_id=current_user.id,
        )
        await audit_service.log_event(
            db=db,
            action="CONTACT_MERGED",
            entity_type="contact",
            entity_id=payload.primary_id,
            actor=current_user,
            summary=f"تم دمج العميل #{payload.secondary_id} داخل العميل #{payload.primary_id} عبر API",
            changes={
                "primary_id": payload.primary_id,
                "secondary_id": payload.secondary_id,
            },
            request=request,
        )
        await db.commit()
        return result
    except ValueError as err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(err))


@router.get("/api/{contact_id}", response_model=ContactResponse)
async def api_get_contact(
    contact_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Return a single contact's details by ID as JSON."""
    try:
        contact = await contact_service.get_contact(db, contact_id)
    except ContactNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)
    await contact_service.verify_contact_access_scope(
        db, contact, current_user, require_write=False
    )
    return contact


__all__ = ["api_get_contact", "api_list_contacts", "api_merge_contacts", "json", "router"]
