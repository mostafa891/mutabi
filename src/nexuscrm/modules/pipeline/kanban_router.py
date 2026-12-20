"""Kanban board, table view, and deal stage transition endpoints."""

import json
import math
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user, require_write_permission
from nexuscrm.core.exceptions import (
    ContactNotFoundError,
    DealInvariantViolationError,
    DealNotFoundError,
)
from nexuscrm.core.i18n import get_request_translator
from nexuscrm.core.pipeline_config import STAGE_METADATA
from nexuscrm.core.templates import templates
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.contacts.service import contact_service
from nexuscrm.modules.pipeline.repository import deal_repository
from nexuscrm.modules.pipeline.service import deal_service

router = APIRouter()


async def kanban_pipeline_page(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    view_type: Annotated[str, Query()] = "kanban",
    view_deleted: Annotated[bool, Query()] = False,
    rotting_only: Annotated[bool, Query(description="عرض الصفقات الراكدة فقط")] = False,
    sort_by: Annotated[
        str, Query(description="حقل الترتيب: created_at, rotting, value, probability, title")
    ] = "created_at",
    sort_order: Annotated[str, Query(description="اتجاه الترتيب: desc أو asc")] = "desc",
    search: Annotated[str | None, Query()] = None,
    query: Annotated[str | None, Query(description="نص البحث البديل لتوحيد المعايير")] = None,
    stage: Annotated[str | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=5, le=100)] = 25,
):
    """Render the sales pipeline page (Kanban board, table view, or trash bin)."""
    raw_search = (search or query or "").strip()
    clean_search = raw_search if raw_search else None

    trash_count = await deal_service.get_trash_count(db)
    financial = await deal_service.get_pipeline_financial_summary(db)
    total_active = financial["total_count"]
    total_value = financial["total_value"]

    stage_enum = None
    if stage and stage.strip():
        try:
            stage_enum = ContactStage(stage.strip())
        except ValueError:
            pass

    if view_type == "table" or view_deleted:
        table_data = await deal_service.get_deals_table_data(
            db,
            search=clean_search,
            stage=stage_enum,
            view_deleted=view_deleted,
            rotting_only=rotting_only,
            sort_by=sort_by,
            sort_order=sort_order,
            page=page,
            limit=limit,
        )
        deals = table_data["deals"]
        total_count = table_data["total_count"]
        rotting_count = table_data.get("rotting_count", 0)
        total_pages = max(1, math.ceil(total_count / limit))
        has_prev = page > 1
        has_next = page < total_pages
        start_item = ((page - 1) * limit + 1) if total_count > 0 else 0
        end_item = min(page * limit, total_count)

        window_start = max(1, page - 2)
        window_end = min(total_pages, window_start + 4)
        if window_end - window_start < 4:
            window_start = max(1, window_end - 4)
        page_numbers = list(range(window_start, window_end + 1))

        context = {
            "request": request,
            "current_user": current_user,
            "deals": deals,
            "total_count": total_count,
            "total_active": total_active,
            "total_value": total_value,
            "is_multi_currency": financial.get("is_multi_currency", False),
            "trash_count": trash_count,
            "rotting_count": rotting_count,
            "view_type": "table",
            "view_deleted": view_deleted,
            "rotting_only": rotting_only,
            "sort_by": sort_by,
            "sort_order": sort_order,
            "search": clean_search or "",
            "query": clean_search or "",
            "selected_stage": stage or "",
            "page": page,
            "limit": limit,
            "total_pages": total_pages,
            "has_prev": has_prev,
            "has_next": has_next,
            "start_item": start_item,
            "end_item": end_item,
            "page_numbers": page_numbers,
            "stages": list(ContactStage),
            "stage_meta": STAGE_METADATA,
        }

        if request.headers.get("HX-Request") and not request.headers.get("HX-Boosted"):
            return templates.TemplateResponse(
                request=request,
                name="pipeline/partials/deals_table.html",
                context=context,
            )

        return templates.TemplateResponse(
            request=request,
            name="pipeline/kanban.html",
            context=context,
        )

    board_data = await deal_service.get_kanban_board_data(
        db,
        search=clean_search,
        stage=stage_enum,
        rotting_only=rotting_only,
        sort_by=sort_by,
        sort_order=sort_order,
    )
    context = {
        "request": request,
        "current_user": current_user,
        "grouped_deals": board_data["grouped_deals"],
        "stage_stats": board_data["stage_stats"],
        "total_active": board_data["total_active"],
        "total_value": board_data["total_value"],
        "is_multi_currency": board_data.get("is_multi_currency", False),
        "trash_count": trash_count,
        "rotting_count": board_data.get("rotting_count", 0),
        "rotting_only": rotting_only,
        "sort_by": sort_by,
        "sort_order": sort_order,
        "view_type": "kanban",
        "view_deleted": False,
        "search": clean_search or "",
        "query": clean_search or "",
        "selected_stage": stage or "",
        "stages": list(ContactStage),
        "stage_meta": STAGE_METADATA,
    }

    if request.headers.get("HX-Request") and not request.headers.get("HX-Boosted"):
        return templates.TemplateResponse(
            request=request,
            name="pipeline/partials/kanban_board.html",
            context=context,
        )

    return templates.TemplateResponse(
        request=request,
        name="pipeline/kanban.html",
        context=context,
    )


@router.patch("/deals/{deal_id}/move")
async def move_deal_card(
    request: Request,
    deal_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
    from_stage: Annotated[str | None, Form()] = None,
    to_stage: Annotated[str | None, Form()] = None,
    position: Annotated[int | None, Form()] = None,
    lost_reason: Annotated[str | None, Form()] = None,
):
    """Move a deal card interactively between Kanban columns via SortableJS with OOB updates."""
    raw_from = from_stage
    raw_to = to_stage
    raw_lost_reason = lost_reason
    try:
        form = await request.form()
        raw_from = raw_from or form.get("from_stage")
        raw_to = raw_to or form.get("to_stage")
        raw_lost_reason = raw_lost_reason or form.get("lost_reason")
    except Exception:
        pass

    _ = get_request_translator(request)
    if not raw_to:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_("error_deal_target_stage_required"),
        )

    try:
        deal = await deal_service.get_deal(db, deal_id)
    except (ContactNotFoundError, DealNotFoundError) as err:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=err.message,
        )

    if current_user.role == UserRole.AGENT:
        if deal.assigned_to_user_id and deal.assigned_to_user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="لا تملك صلاحية تحريك صفقات المندوبين الآخرين في الكانبان.",
            )
    should_auto_claim = current_user.role == UserRole.AGENT and not deal.assigned_to_user_id

    try:
        target_to = ContactStage(str(raw_to).strip())
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_("error_deal_invalid_stage"),
        )

    target_from = deal.stage
    clean_lost_reason = str(raw_lost_reason).strip() if raw_lost_reason else None

    _ = get_request_translator(request)

    if target_to == ContactStage.LOST and not clean_lost_reason:
        return Response(
            content="",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            headers={
                "HX-Trigger": json.dumps(
                    {
                        "showToast": {
                            "message": "سبب الخسارة إجباري لإغلاق الصفقة الخاسرة (المنافس، السعر، عدم الجدية، أخرى).",
                            "type": "error",
                        }
                    }
                )
            },
        )

    if target_to == ContactStage.WON and (deal.value or Decimal("0.00")) <= Decimal("0.00"):
        return Response(
            content="",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            headers={
                "HX-Trigger": json.dumps(
                    {
                        "showToast": {
                            "message": _("deal_zero_value_error"),
                            "type": "error",
                        }
                    }
                )
            },
        )

    if deal.stage == target_to and target_from == target_to and not clean_lost_reason:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    try:
        deal = await deal_service.update_stage(
            db, deal_id, target_to, lost_reason=clean_lost_reason, actor=current_user
        )
    except DealInvariantViolationError as err:
        return Response(
            content=json.dumps({"detail": err.detail}),
            media_type="application/json",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            headers={
                "HX-Trigger": json.dumps(
                    {
                        "showToast": {
                            "message": err.detail,
                            "type": "error",
                        }
                    }
                )
            },
        )

    if should_auto_claim and not deal.assigned_to_user_id:
        deal.assigned_to_user_id = current_user.id
        await audit_service.log_event(
            db=db,
            action="AUTO_CLAIM",
            entity_type="deal",
            entity_id=deal.id,
            actor=current_user,
            summary=f"المندوب {current_user.full_name or current_user.email} تملك الصفقة تلقائياً (Auto-Claim) عند تحريكها في الكانبان",
            request=request,
        )
        await db.commit()

    stage_stats = await deal_service.deal_repo.get_pipeline_stats(db)
    financial_summary = await deal_service.get_pipeline_financial_summary(db)
    total_active = financial_summary["total_count"]
    total_value = financial_summary["total_value"]

    response = templates.TemplateResponse(
        request=request,
        name="pipeline/partials/kanban_move_oob.html",
        context={
            "request": request,
            "old_stage": target_from,
            "new_stage": target_to,
            "stage_stats": stage_stats,
            "total_active": total_active,
            "total_value": total_value,
            "is_multi_currency": financial_summary.get("is_multi_currency", False),
            "stage_meta": STAGE_METADATA,
        },
    )
    toast_message = _("toast_deal_stage_updated")
    if target_to == ContactStage.WON:
        tkt_summary = await deal_repository.get_handoff_ticket_summary(db, deal.id)
        if tkt_summary:
            tkt_id, assignee_raw = tkt_summary
            assignee_name = assignee_raw or "فريق التشغيل"
            toast_message = f"تم إغلاق الصفقة • أُنشئت تذكرة التشغيل #{tkt_id} تلقائيًا وأُسندت إلى {assignee_name}"

    response.headers["HX-Trigger"] = json.dumps(
        {
            "dealSaved": True,
            "stageChanged": True,
            "showToast": {
                "message": toast_message,
                "type": "success",
            },
        }
    )
    return response


@router.patch("/deals/{deal_id}/stage")
async def update_deal_stage(
    request: Request,
    deal_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
    stage: Annotated[str | None, Form()] = None,
    lost_reason: Annotated[str | None, Form()] = None,
):
    """Update a deal's stage from the Kanban board or deal detail page."""
    raw_stage = stage
    raw_lost_reason = lost_reason
    try:
        form = await request.form()
        raw_stage = raw_stage or form.get("stage")
        raw_lost_reason = raw_lost_reason or form.get("lost_reason")
    except Exception:
        pass
    if not raw_stage:
        try:
            body = await request.json()
            if isinstance(body, dict):
                raw_stage = body.get("stage")
                raw_lost_reason = raw_lost_reason or body.get("lost_reason")
        except Exception:
            pass
    if not raw_stage:
        raw_stage = request.query_params.get("stage")
        raw_lost_reason = raw_lost_reason or request.query_params.get("lost_reason")

    if not raw_stage or not str(raw_stage).strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="حقل المرحلة مطلوب.",
        )

    try:
        new_stage = ContactStage(str(raw_stage).strip())
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"المرحلة '{raw_stage}' غير صالحة.",
        )

    clean_lost_reason = str(raw_lost_reason).strip() if raw_lost_reason else None

    if new_stage == ContactStage.LOST and not clean_lost_reason:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="سبب الخسارة إجباري لإغلاق الصفقة الخاسرة (المنافس، السعر، عدم الجدية، أخرى).",
        )

    try:
        existing_deal = await deal_service.get_deal(db, deal_id)
        if current_user.role == UserRole.AGENT:
            if (
                existing_deal.assigned_to_user_id
                and existing_deal.assigned_to_user_id != current_user.id
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="لا تملك صلاحية تعديل مرحلة صفقات المندوبين الآخرين.",
                )
        should_auto_claim = (
            current_user.role == UserRole.AGENT and not existing_deal.assigned_to_user_id
        )
        updated_deal = await deal_service.update_stage(
            db, deal_id, new_stage, lost_reason=clean_lost_reason, actor=current_user
        )
        if should_auto_claim and not updated_deal.assigned_to_user_id:
            updated_deal.assigned_to_user_id = current_user.id
            await audit_service.log_event(
                db=db,
                action="AUTO_CLAIM",
                entity_type="deal",
                entity_id=updated_deal.id,
                actor=current_user,
                summary=f"المندوب {current_user.full_name or current_user.email} تملك الصفقة تلقائياً (Auto-Claim) عند تعديل مرحلتها",
                request=request,
            )
            await db.commit()
    except (ContactNotFoundError, DealNotFoundError) as err:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=err.message,
        )
    except DealInvariantViolationError as err:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=err.detail,
        )

    from_detail = (request.headers.get("HX-Target") == "deal-stage-stepper-container") or (
        request.query_params.get("from_detail") == "true"
    )
    if from_detail:
        deal = await deal_service.get_deal(db, deal_id)
        _ = get_request_translator(request)
        response = templates.TemplateResponse(
            request=request,
            name="pipeline/partials/deal_stage_stepper.html",
            context={
                "request": request,
                "current_user": current_user,
                "deal": deal,
                "stages": list(ContactStage),
                "stage_meta": STAGE_METADATA,
            },
        )
        response.headers["HX-Trigger"] = json.dumps(
            {
                "dealSaved": True,
                "showToast": {
                    "message": _("toast_deal_stage_updated"),
                    "type": "success",
                },
            }
        )
        return response

    board_data = await deal_service.get_kanban_board_data(db)
    context = {
        "request": request,
        "current_user": current_user,
        "grouped_deals": board_data["grouped_deals"],
        "stage_stats": board_data["stage_stats"],
        "total_active": board_data["total_active"],
        "total_value": board_data["total_value"],
        "stages": list(ContactStage),
        "stage_meta": STAGE_METADATA,
    }

    response = templates.TemplateResponse(
        request=request,
        name="pipeline/partials/kanban_board.html",
        context=context,
    )
    response.headers["HX-Trigger"] = '{"dealSaved": true, "stageChanged": true}'
    return response


@router.patch("/contacts/{contact_id}/stage")
async def update_contact_stage_compatibility(
    request: Request,
    contact_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
    stage: Annotated[str | None, Form()] = None,
):
    """Update a contact's stage (legacy compatibility endpoint for existing tests)."""
    form = await request.form()
    raw_stage = stage or form.get("stage") or request.query_params.get("stage")
    if not raw_stage or not str(raw_stage).strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="حقل المرحلة مطلوب.")

    try:
        new_stage = ContactStage(str(raw_stage).strip())
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"المرحلة '{raw_stage}' غير صالحة."
        )

    try:
        contact = await contact_service.get_contact(db, contact_id)
        await contact_service.verify_contact_access_scope(
            db, contact, current_user, require_write=True
        )
        await contact_service.update_stage(db, contact_id, new_stage)
    except ContactNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)

    board_data = await deal_service.get_kanban_board_data(db)
    context = {
        "request": request,
        "current_user": current_user,
        "grouped_deals": board_data["grouped_deals"],
        "stage_stats": board_data["stage_stats"],
        "total_active": board_data["total_active"],
        "total_value": board_data["total_value"],
        "stages": list(ContactStage),
        "stage_meta": STAGE_METADATA,
    }

    response = templates.TemplateResponse(
        request=request,
        name="pipeline/partials/kanban_board.html",
        context=context,
    )
    response.headers["HX-Trigger"] = '{"contactSaved": true, "stageChanged": true}'
    return response
