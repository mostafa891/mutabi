import json
import math
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import (
    get_current_user,
    require_admin,
    require_write_permission,
)
from nexuscrm.core.i18n import get_request_translator
from nexuscrm.core.limiter import limiter
from nexuscrm.core.templates import templates
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.auth.service import auth_service
from nexuscrm.modules.contacts.models import ContactSource, ContactStage
from nexuscrm.modules.contacts.schemas import ContactFilter
from nexuscrm.modules.contacts.service import contact_service

router = APIRouter(tags=["Contacts"])


def _parse_stage_and_source(
    stage: str | None, source: str | None
) -> tuple[ContactStage | None, ContactSource | None]:
    """Safely parse stage and source strings into enums, ignoring invalid values."""
    clean_stage: ContactStage | None = None
    if stage and stage.strip():
        try:
            clean_stage = ContactStage(stage.strip())
        except ValueError:
            clean_stage = None

    clean_source: ContactSource | None = None
    if source and source.strip():
        try:
            clean_source = ContactSource(source.strip())
        except ValueError:
            clean_source = None

    return clean_stage, clean_source


def _parse_contact_ids_from_form(raw_items: list[object]) -> list[int]:
    """Extract unique numeric contact IDs from submitted form values."""
    ids: list[int] = []
    for item in raw_items:
        if isinstance(item, str):
            for part in item.split(","):
                part = part.strip()
                if part.isdigit():
                    ids.append(int(part))
        elif isinstance(item, int):
            ids.append(item)
    return list(dict.fromkeys(ids))


async def _verify_bulk_contacts_write_scope(
    db: AsyncSession, ids: list[int], current_user: User
) -> None:
    """Verify agent write permissions across all target contacts in a bulk operation."""
    if current_user.role != UserRole.AGENT:
        return
    for cid in dict.fromkeys(ids):
        contact = await contact_service.contact_repo.get_by_id(db, cid)
        if contact is not None:
            await contact_service.verify_contact_access_scope(
                db, contact, current_user, require_write=True
            )


async def list_contacts_page(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    query: Annotated[str | None, Query(description="نص البحث الحي")] = None,
    search: Annotated[str | None, Query(description="نص البحث البديل لتوحيد المعايير")] = None,
    stage: Annotated[str | None, Query(description="فلترة المرحلة")] = None,
    source: Annotated[str | None, Query(description="فلترة المصدر")] = None,
    priority: Annotated[str | None, Query(description="فلترة الأولوية")] = None,
    health_category: Annotated[str | None, Query(description="فلترة تصنيف صحة العميل")] = None,
    owner_id: Annotated[int | None, Query(description="فلترة المسؤول")] = None,
    sort_by: Annotated[str, Query(description="حقل الترتيب")] = "created_at",
    sort_order: Annotated[str, Query(description="اتجاه الترتيب")] = "desc",
    view_type: Annotated[str, Query(description="طريقة العرض table أو grid")] = "table",
    include_deleted: Annotated[bool, Query(description="تضمين سلة المحذوفات")] = False,
    view_deleted: Annotated[bool, Query(description="عرض سلة المحذوفات فقط")] = False,
    page: Annotated[int, Query(ge=1, description="رقم الصفحة")] = 1,
    limit: Annotated[int, Query(ge=1, le=100, description="حجم الصفحة")] = 25,
    skip: Annotated[int | None, Query(ge=0)] = None,
):
    """
    Render the contacts list page:
    - Supports search, multi-facet filtering, sorting, and table or grid views.
    - Returns only the partial component when requested via HTMX.
    """
    from nexuscrm.modules.contacts import router as contacts_router_mod

    raw_search = (query or search or "").strip()
    clean_query = raw_search if raw_search else None
    clean_stage, clean_source = _parse_stage_and_source(stage, source)

    computed_skip = (page - 1) * limit if skip is None else skip
    computed_page = (computed_skip // limit) + 1 if skip is not None else page

    filter_params = ContactFilter(
        query=clean_query,
        stage=clean_stage,
        source=clean_source,
        priority=priority.strip() if priority and priority.strip() else None,
        health_category=health_category.strip()
        if health_category and health_category.strip()
        else None,
        owner_id=owner_id,
        sort_by=sort_by,
        sort_order=sort_order,
        include_deleted=include_deleted,
        only_deleted=view_deleted,
        skip=computed_skip,
        limit=limit,
    )
    contacts, total_count = await contact_service.list_contacts(db, filter_params)
    stage_counts = await contact_service.get_pipeline_stats(db)
    deleted_count = await contact_service.get_deleted_count(db)
    active_count = await contact_service.count_active(db)
    users = await auth_service.list_users(db)

    total_pages = max(1, math.ceil(total_count / limit))
    start_item = computed_skip + 1 if total_count > 0 else 0
    end_item = min(computed_skip + len(contacts), total_count)
    has_prev = computed_page > 1
    has_next = computed_page < total_pages

    window_start = max(1, computed_page - 2)
    window_end = min(total_pages, window_start + 4)
    if window_end - window_start < 4:
        window_start = max(1, window_end - 4)
    page_numbers = list(range(window_start, window_end + 1))

    active_import_info = None
    try:
        pool = await contacts_router_mod.get_arq_pool()
        active_job_id = await pool.get(f"active_import_user:{current_user.id}")
        if active_job_id:
            active_job_id_str = (
                active_job_id.decode() if isinstance(active_job_id, bytes) else str(active_job_id)
            )
            job_status = await contacts_router_mod.get_import_job_status(active_job_id_str)
            st = job_status.get("status")
            if st in ["queued", "processing", "completed"]:
                active_import_info = {
                    "job_id": active_job_id_str,
                    "status": st,
                    "processed": job_status.get("processed", 0),
                    "percent": job_status.get("percent", 5),
                    "total_rows": job_status.get("total_rows"),
                    "result": job_status.get("result"),
                }
    except Exception:
        pass

    context = {
        "request": request,
        "current_user": current_user,
        "contacts": contacts,
        "total_count": total_count,
        "active_count": active_count,
        "stage_counts": stage_counts,
        "deleted_count": deleted_count,
        "query": clean_query,
        "search": clean_query,
        "stage": clean_stage.value if clean_stage else None,
        "source": clean_source.value if clean_source else None,
        "priority": priority,
        "health_category": health_category,
        "owner_id": owner_id,
        "sort_by": sort_by,
        "sort_order": sort_order,
        "view_type": view_type,
        "include_deleted": include_deleted,
        "view_deleted": view_deleted,
        "users": users,
        "active_import": active_import_info,
        "page": computed_page,
        "limit": limit,
        "total_pages": total_pages,
        "start_item": start_item,
        "end_item": end_item,
        "has_prev": has_prev,
        "has_next": has_next,
        "page_numbers": page_numbers,
    }

    if request.headers.get("HX-Request") and not request.headers.get("HX-Boosted"):
        template_name = (
            "contacts/partials/contact_grid.html"
            if view_type == "grid"
            else "contacts/partials/contact_table.html"
        )
        return templates.TemplateResponse(
            request=request,
            name=template_name,
            context=context,
        )

    return templates.TemplateResponse(
        request=request,
        name="contacts/list.html",
        context=context,
    )


@router.get("/export")
@limiter.limit("2/minute")
async def export_contacts(
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    query: Annotated[str | None, Query()] = None,
    stage: Annotated[str | None, Query()] = None,
    source: Annotated[str | None, Query()] = None,
    priority: Annotated[str | None, Query()] = None,
    owner_id: Annotated[int | None, Query()] = None,
    include_deleted: Annotated[bool, Query()] = False,
):
    """Export filtered contacts to a UTF-8 CSV file with BOM for Excel."""
    clean_stage, clean_source = _parse_stage_and_source(stage, source)

    filter_params = ContactFilter(
        query=query,
        stage=clean_stage,
        source=clean_source,
        priority=priority,
        owner_id=owner_id,
        include_deleted=include_deleted,
    )
    filename = f"nexuscrm_contacts_{datetime.now(UTC).strftime('%Y%m%d_%H%M')}.csv"

    return StreamingResponse(
        contact_service.stream_contacts_csv(db, filter_params),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/bulk/stage")
async def bulk_update_contact_stage(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Bulk-update the pipeline stage for selected contacts."""
    _ = get_request_translator(request)
    form = await request.form()
    ids = _parse_contact_ids_from_form(form.getlist("contact_ids"))

    new_stage_str = str(form.get("stage", "")).strip()
    if not ids or not new_stage_str:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_("error_select_contact_and_stage"),
        )

    try:
        stage = ContactStage(new_stage_str)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="المرحلة المحددة غير صالحة",
        )

    await _verify_bulk_contacts_write_scope(db, ids, current_user)
    count = await contact_service.bulk_update_stage(db, ids, stage)

    await audit_service.log_event(
        db=db,
        action="CONTACTS_BULK_STAGE_UPDATED",
        entity_type="contact",
        entity_id=ids[0] if ids else None,
        actor=current_user,
        summary=f"تم تحديث مرحلة ({count}) عملاء إلى '{stage.value}' دفعة واحدة",
        changes={"contact_ids": ids, "new_stage": stage.value},
        request=request,
    )
    response = Response(status_code=status.HTTP_200_OK, content="")
    response.headers["HX-Trigger"] = json.dumps(
        {
            "contactSaved": True,
            "showToast": {
                "message": _("toast_bulk_contacts_stage_updated", count=count),
                "type": "success",
            },
        }
    )
    return response


@router.post("/bulk/delete")
async def bulk_delete_contacts(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Bulk soft-delete selected contacts by moving them to the trash."""
    _ = get_request_translator(request)
    form = await request.form()
    ids = _parse_contact_ids_from_form(form.getlist("contact_ids"))

    if not ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_("error_select_at_least_one_contact"),
        )

    await _verify_bulk_contacts_write_scope(db, ids, current_user)
    count = await contact_service.bulk_soft_delete(db, ids)

    await audit_service.log_event(
        db=db,
        action="CONTACTS_BULK_DELETED",
        entity_type="contact",
        entity_id=ids[0] if ids else None,
        actor=current_user,
        summary=f"تم نقل ({count}) عملاء لسلة المحذوفات دفعة واحدة",
        changes={"contact_ids": ids},
        request=request,
    )
    response = Response(status_code=status.HTTP_200_OK, content="")
    response.headers["HX-Trigger"] = json.dumps(
        {
            "contactDeleted": True,
            "showToast": {
                "message": _("toast_bulk_contacts_deleted", count=count),
                "type": "success",
            },
        }
    )
    return response


@router.get("/stats-ribbon")
async def get_stats_ribbon(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    view_deleted: Annotated[bool, Query(description="هل يتم عرض المحذوفات")] = False,
):
    """Return the live-updated pipeline stats ribbon and tab badges via HTMX."""
    stage_counts = await contact_service.get_pipeline_stats(db)
    deleted_count = await contact_service.get_deleted_count(db)
    active_count = await contact_service.count_active(db)

    return templates.TemplateResponse(
        request=request,
        name="contacts/partials/stats_ribbon.html",
        context={
            "request": request,
            "stage_counts": stage_counts,
            "active_count": active_count,
            "deleted_count": deleted_count,
            "view_deleted": view_deleted,
        },
    )


@router.get("/check-duplicate")
async def check_contact_duplicate(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    name: Annotated[str | None, Query()] = None,
    company: Annotated[str | None, Query()] = None,
    phone: Annotated[str | None, Query()] = None,
    email: Annotated[str | None, Query()] = None,
    exclude_id: Annotated[int | None, Query()] = None,
):
    """Perform real-time duplicate and semantic similarity checks while typing via HTMX."""
    duplicates = []
    if any([name, company, phone, email]):
        duplicates = await contact_service.find_potential_duplicates(
            db=db,
            name=name,
            company=company,
            phone=phone,
            email=email,
            exclude_id=exclude_id,
            limit=4,
        )

    return templates.TemplateResponse(
        request=request,
        name="contacts/partials/duplicate_warning_card.html",
        context={
            "request": request,
            "duplicates": duplicates,
        },
    )
