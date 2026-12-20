from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user
from nexuscrm.core.templates import templates
from nexuscrm.modules.analytics.service import analytics_service
from nexuscrm.modules.auth.models import User

router = APIRouter(prefix="/analytics", tags=["Analytics & Reporting"])


@router.get("")
async def analytics_dashboard(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    period: str = Query("month", pattern="^(today|7d|month|quarter|year|all)$"),
):
    """Render the executive analytics dashboard (sales funnel, SLA metrics, and leaderboards)."""
    analytics_data = await analytics_service.get_executive_analytics(
        db, period=period, current_user=current_user
    )

    context = {
        "request": request,
        "current_user": current_user,
        "analytics": analytics_data,
        "period": period,
    }

    template_name = (
        "analytics/partials/content.html"
        if request.headers.get("HX-Request") and not request.headers.get("HX-Boosted")
        else "analytics/index.html"
    )

    return templates.TemplateResponse(
        request,
        template_name,
        context,
    )


@router.get("/drilldown/{stage}")
async def analytics_stage_drilldown(
    request: Request,
    stage: str,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    period: str = Query("month", pattern="^(today|7d|month|quarter|year|all)$"),
):
    """Fetch live deals for a specific sales funnel stage when clicked for drill-down."""
    deals = await analytics_service.get_stage_drilldown_deals(
        db, stage, period=period, current_user=current_user
    )

    context = {
        "request": request,
        "current_user": current_user,
        "stage": stage,
        "period": period,
        "deals": deals,
    }

    return templates.TemplateResponse(
        request,
        "analytics/partials/drilldown_table.html",
        context,
    )
