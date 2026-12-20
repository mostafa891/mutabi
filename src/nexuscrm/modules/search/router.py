"""
Semantic and hybrid search routers.
Provides an interactive HTMX UI and a JSON REST API endpoint.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user
from nexuscrm.core.limiter import limiter
from nexuscrm.core.templates import templates
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.search.schemas import SearchResponse, SearchTargetType
from nexuscrm.modules.search.service import search_service

router = APIRouter(prefix="/search", tags=["Semantic Search"])


@router.get("")
@limiter.limit("25/minute")
async def search_page(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    q: Annotated[str | None, Query(description="نص البحث الدلالي")] = None,
    target_type: Annotated[SearchTargetType, Query(alias="type")] = SearchTargetType.ALL,
    min_score: Annotated[float, Query(ge=0.0, le=1.0, description="حد التطابق الأدنى")] = 0.50,
):
    """
    Semantic search page route:
    - Standard browser requests return the full search page.
    - Non-boosted HTMX requests return only the results partial.
    """
    clean_q = q.strip() if q and q.strip() else ""
    search_result: SearchResponse | None = None

    if clean_q:
        search_result = await search_service.search(
            db=db,
            query=clean_q,
            actor=current_user,
            target_type=target_type,
            min_similarity=min_score,
        )

    context = {
        "request": request,
        "current_user": current_user,
        "query": clean_q,
        "target_type": target_type.value,
        "min_score": min_score,
        "result": search_result,
    }

    # إذا كان الطلب قادماً عبر HTMX نرجع قسم النتائج فقط (مع استبعاد الطلبات المعززة بالصفحات)
    if request.headers.get("HX-Request") and not request.headers.get("HX-Boosted"):
        return templates.TemplateResponse(
            request=request,
            name="search/partials/results.html",
            context=context,
        )

    # الصفحة الكاملة
    return templates.TemplateResponse(
        request=request,
        name="search/index.html",
        context=context,
    )


@router.get("/api", response_model=SearchResponse, summary="البحث الدلالي عبر API كـ JSON")
@limiter.limit("25/minute")
async def api_search(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    q: str = Query(..., description="نص البحث الدلالي"),
    type: SearchTargetType = Query(default=SearchTargetType.ALL),
    min_score: float = Query(default=0.45, ge=0.0, le=1.0),
    limit: int = Query(default=30, ge=1, le=100),
    text_only: bool = Query(default=False, description="بحث نصي فوري دون تحميل نموذج التضمين"),
):
    """JSON search API supporting instant text-only mode (for Omnibar) or semantic search."""
    return await search_service.search(
        db=db,
        query=q,
        actor=current_user,
        target_type=type,
        min_similarity=min_score,
        limit=limit,
        text_only=text_only,
    )
