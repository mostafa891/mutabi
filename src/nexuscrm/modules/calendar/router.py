"""
Interactive iCalendar feed routes (RFC 5545 Feed Router).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user
from nexuscrm.core.templates import templates
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.calendar.service import calendar_service, generate_calendar_token

router = APIRouter(prefix="/calendar", tags=["Calendar Feed"])


@router.get("")
async def calendar_page(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render the calendar dashboard with events and external sync feed settings."""
    token = generate_calendar_token(
        current_user.id,
        current_user.email,
        token_version=getattr(current_user, "token_version", 1) or 1,
    )
    base_url = str(request.base_url).rstrip("/")
    feed_url = f"{base_url}/calendar/feed/{token}.ics"
    webcal_url = feed_url.replace("https://", "webcal://").replace("http://", "webcal://")

    deals, tickets = await calendar_service.get_calendar_events(db, current_user)

    return templates.TemplateResponse(
        request=request,
        name="calendar/index.html",
        context={
            "request": request,
            "current_user": current_user,
            "feed_url": feed_url,
            "webcal_url": webcal_url,
            "deals": deals,
            "tickets": tickets,
        },
    )


@router.get("/feed/{calendar_token}.ics")
@router.get("/{calendar_token}.ics")
async def get_calendar_ics_feed(
    calendar_token: str,
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """
    Export an iCalendar (.ics) feed linking deal follow-ups and SLA ticket deadlines
    to mobile calendars (Apple Calendar / Google Calendar / Outlook).
    """
    user = await calendar_service.get_user_by_token(db, calendar_token)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="رمز التقويم غير صالح أو تم إيقاف الحساب",
        )

    ics_content = await calendar_service.generate_ics_feed(db, user)

    return Response(
        content=ics_content,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": f'inline; filename="nexus_feed_{user.id}.ics"',
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@router.get("/feed-info")
async def get_my_calendar_feed_info(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Return the current staff member's personal calendar subscription URL for mobile use."""
    token = generate_calendar_token(
        current_user.id,
        current_user.email,
        token_version=getattr(current_user, "token_version", 1) or 1,
    )
    base_url = str(request.base_url).rstrip("/")
    feed_url = f"{base_url}/calendar/feed/{token}.ics"
    webcal_url = feed_url.replace("https://", "webcal://").replace("http://", "webcal://")

    return {
        "status": "success",
        "token": token,
        "feed_url": feed_url,
        "webcal_url": webcal_url,
    }
