"""Sales workqueue 3-panel views."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user
from nexuscrm.core.pipeline_config import STAGE_METADATA
from nexuscrm.core.templates import templates
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.pipeline.deals_router import _assert_deal_access
from nexuscrm.modules.pipeline.repository import deal_repository

router = APIRouter()


@router.get("/workqueue")
async def sales_workqueue_page(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    selected_id: Annotated[int | None, Query()] = None,
):
    """Render the guided 3-panel sales workqueue page."""
    scoped_user_id = (
        None if current_user.role in (UserRole.ADMIN, UserRole.ROOT) else current_user.id
    )
    deals_queue = await deal_repository.get_workqueue_deals(db, user_id=scoped_user_id, limit=30)

    selected_deal = None
    if selected_id:
        selected_deal = next((d for d in deals_queue if d.id == selected_id), None)
    if not selected_deal and deals_queue:
        selected_deal = deals_queue[0]

    interactions = []
    if selected_deal and selected_deal.contact_id:
        interactions = await deal_repository.get_contact_recent_interactions(
            db, selected_deal.contact_id, limit=10
        )

    return templates.TemplateResponse(
        request=request,
        name="pipeline/workqueue.html",
        context={
            "request": request,
            "current_user": current_user,
            "deals_queue": deals_queue,
            "selected_deal": selected_deal,
            "interactions": interactions,
            "stage_meta": STAGE_METADATA,
        },
    )


@router.get("/workqueue/workspace/{deal_id:int}")
async def sales_workqueue_workspace_partial(
    request: Request,
    deal_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render the center and right workspace partial when selecting a deal from the queue."""
    deal = await deal_repository.get_by_id(db, deal_id)
    if not deal:
        raise HTTPException(status_code=404, detail="الصفقة غير موجودة")
    _assert_deal_access(deal, current_user)

    interactions = []
    if deal.contact_id:
        interactions = await deal_repository.get_contact_recent_interactions(
            db, deal.contact_id, limit=10
        )

    return templates.TemplateResponse(
        request=request,
        name="pipeline/partials/workqueue_workspace.html",
        context={
            "request": request,
            "current_user": current_user,
            "selected_deal": deal,
            "interactions": interactions,
            "stage_meta": STAGE_METADATA,
        },
    )
