"""Deal CRUD, quote printing, quick follow-up, restore, and purge endpoints."""

import json
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any

import segno
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import (
    get_current_user,
    require_root,
    require_write_permission,
)
from nexuscrm.core.exceptions import DealNotFoundError
from nexuscrm.core.form_helpers import parse_custom_fields_from_form
from nexuscrm.core.i18n import get_request_translator
from nexuscrm.core.pipeline_config import (
    DEFAULT_CURRENCY,
    POPULAR_CURRENCIES,
    STAGE_METADATA,
)
from nexuscrm.core.rbac_policy import assert_can_assign_work_to
from nexuscrm.core.templates import templates
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.contacts.service import contact_service
from nexuscrm.modules.pipeline.repository import deal_repository
from nexuscrm.modules.pipeline.schemas import DealCreate, DealUpdate
from nexuscrm.modules.pipeline.service import deal_service

router = APIRouter()


def _assert_deal_access(
    deal,
    current_user: User,
    *,
    require_owner_for_unassigned: bool = False,
) -> None:
    """Verify that an AGENT user has access to view or modify the given deal."""
    if current_user.role != UserRole.AGENT:
        return
    if require_owner_for_unassigned and deal.assigned_to_user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="عذراً، هذا الإجراء على الصفقات العامة غير المسندة مقتصر على المشرفين والمديرين فقط.",
        )
    if deal.assigned_to_user_id is not None and deal.assigned_to_user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="عذراً، ليس لديك صلاحية الوصول أو تعديل صفقة مسندة لموظف آخر.",
        )


@router.get("/deals/new")
async def get_create_deal_modal(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    contact_id: int | None = None,
):
    """Render the modal form for creating a new deal."""
    contacts = await contact_service.list_all(db, limit=100)

    selected_contact_id = contact_id
    if selected_contact_id is None and request.query_params.get("contact_id"):
        try:
            selected_contact_id = int(request.query_params.get("contact_id"))
        except (ValueError, TypeError):
            selected_contact_id = None

    return templates.TemplateResponse(
        request=request,
        name="pipeline/partials/deal_form_modal.html",
        context={
            "request": request,
            "contacts": contacts,
            "selected_contact_id": selected_contact_id,
            "stages": list(ContactStage),
            "stage_meta": STAGE_METADATA,
            "popular_currencies": POPULAR_CURRENCIES,
            "default_currency": DEFAULT_CURRENCY,
            "error": None,
        },
    )


def _parse_deal_date(val: Any) -> datetime | None:
    """Safely parse a date or datetime string from form input."""
    if not val or not str(val).strip():
        return None
    raw = str(val).strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            pass
    return None


async def _resolve_deal_assigned_user_id(
    form: Any, current_user: User, db: AsyncSession
) -> int | None:
    """Resolve and validate the deal assignee user ID against RBAC policy."""
    raw_assigned = form.get("assigned_to_user_id")
    target_id = (
        int(str(raw_assigned).strip())
        if raw_assigned and str(raw_assigned).strip().isdigit()
        else None
    )

    if current_user.role == UserRole.AGENT:
        return current_user.id

    if target_id:
        from nexuscrm.modules.auth.repository import user_repository

        target_u = await user_repository.get_by_id(db, target_id)
        if target_u:
            assert_can_assign_work_to(current_user, target_u, entity_type="deal")

    return target_id


@router.post("/deals")
async def create_deal_submit(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Handle creation of a new deal in the sales pipeline."""
    _ = get_request_translator(request)
    form = await request.form()
    contact_id = None
    try:
        raw_title = str(form.get("title", "")).strip()
        if not raw_title:
            raise ValueError(_("error_deal_title_required"))

        raw_val = str(form.get("value", "0")).strip()
        val = Decimal(raw_val) if raw_val else Decimal("0.00")

        raw_contact_id = form.get("contact_id")
        if not raw_contact_id:
            raise ValueError(_("error_deal_contact_required"))
        contact_id = int(str(raw_contact_id).strip())

        raw_stage = form.get("stage") or ContactStage.LEAD.value
        stage = ContactStage(raw_stage)

        raw_currency = str(form.get("currency", DEFAULT_CURRENCY)).strip().upper()[:3]
        currency = raw_currency if len(raw_currency) == 3 else DEFAULT_CURRENCY

        raw_prob = form.get("probability")
        probability = int(raw_prob) if raw_prob and str(raw_prob).strip().isdigit() else None

        deal_kwargs = {
            "title": raw_title,
            "value": val,
            "currency": currency,
            "stage": stage,
            "contact_id": contact_id,
            "expected_close_date": _parse_deal_date(form.get("expected_close_date")),
            "next_action_at": _parse_deal_date(form.get("next_action_at")),
            "notes": str(form.get("notes", "")).strip() or None,
            "assigned_to_user_id": await _resolve_deal_assigned_user_id(form, current_user, db),
        }
        if probability is not None:
            deal_kwargs["probability"] = probability
        if "cf_key" in form or "custom_fields" in form:
            deal_kwargs["custom_fields"] = parse_custom_fields_from_form(form)

        deal_in = DealCreate(**deal_kwargs)
        await deal_service.create_deal(db, deal_in)
    except Exception as err:
        contacts = await contact_service.list_all(db, limit=100)
        selected_contact_id = None
        raw_c = form.get("contact_id")
        if raw_c:
            try:
                selected_contact_id = int(str(raw_c).strip())
            except (ValueError, TypeError):
                pass

        response = templates.TemplateResponse(
            request=request,
            name="pipeline/partials/deal_form_modal.html",
            context={
                "request": request,
                "contacts": contacts,
                "selected_contact_id": selected_contact_id,
                "stages": list(ContactStage),
                "stage_meta": STAGE_METADATA,
                "popular_currencies": POPULAR_CURRENCIES,
                "default_currency": DEFAULT_CURRENCY,
                "error": str(err),
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )
        response.headers["HX-Retarget"] = "#deal-modal-body"
        response.headers["HX-Reswap"] = "innerHTML"
        return response

    _ = get_request_translator(request)
    hx_current_url = request.headers.get("HX-Current-URL", "")
    if contact_id and f"/contacts/{contact_id}" in hx_current_url:
        response = Response(status_code=status.HTTP_204_NO_CONTENT)
        response.headers["HX-Trigger"] = json.dumps(
            {
                "dealSaved": True,
                "showToast": {
                    "message": _("toast_deal_created"),
                    "type": "success",
                },
            }
        )
        response.headers["HX-Refresh"] = "true"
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
        status_code=status.HTTP_201_CREATED,
    )
    response.headers["HX-Trigger"] = json.dumps(
        {
            "dealSaved": True,
            "showToast": {
                "message": _("toast_deal_created"),
                "type": "success",
            },
        }
    )
    return response


@router.get("/deals/{deal_id}")
async def get_deal_detail_page(
    request: Request,
    deal_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render the full deal detail page with its linked contact and stage stepper."""
    try:
        deal = await deal_service.get_deal(db, deal_id)
    except DealNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)
    _assert_deal_access(deal, current_user)

    return templates.TemplateResponse(
        request=request,
        name="pipeline/deal_detail.html",
        context={
            "request": request,
            "current_user": current_user,
            "deal": deal,
            "stages": list(ContactStage),
            "stage_meta": STAGE_METADATA,
            "popular_currencies": POPULAR_CURRENCIES,
        },
    )


@router.get("/deals/{deal_id}/quote")
async def get_deal_quote_print_page(
    request: Request,
    deal_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render the printable official quotation page for a deal."""
    try:
        deal = await deal_service.get_deal(db, deal_id)
    except DealNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)
    _assert_deal_access(deal, current_user)

    now = datetime.now(UTC)
    cf = deal.custom_fields if isinstance(deal.custom_fields, dict) else {}

    try:
        vat_rate = Decimal(str(cf.get("vat_rate", settings.DEFAULT_VAT_RATE)))
    except Exception:
        vat_rate = Decimal(str(settings.DEFAULT_VAT_RATE))
    if vat_rate < Decimal("0"):
        vat_rate = Decimal("0")

    total_val = (Decimal(str(deal.value)) if deal.value is not None else Decimal("0.00")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    divisor = Decimal("1") + (vat_rate / Decimal("100"))
    subtotal = (
        (total_val / divisor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if total_val and divisor > Decimal("0")
        else Decimal("0.00")
    )
    vat = (total_val - subtotal).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    custom_items = cf.get("quote_items") if isinstance(cf.get("quote_items"), list) else None
    if custom_items:
        quote_items = []
        for idx, raw_item in enumerate(custom_items, start=1):
            if not isinstance(raw_item, dict):
                continue
            qty = int(raw_item.get("qty", 1) or 1)
            unit_p = Decimal(str(raw_item.get("unit_price", 0) or 0)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            line_t = (
                Decimal(str(raw_item.get("total"))).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                if raw_item.get("total") is not None
                else (unit_p * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            )
            quote_items.append(
                {
                    "index": idx,
                    "title": str(raw_item.get("title") or f"البند #{idx}"),
                    "description": str(raw_item.get("description") or ""),
                    "qty": qty,
                    "unit_price": unit_p,
                    "total": line_t,
                }
            )
    else:
        item1_val = (subtotal * Decimal("0.60")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        item2_val = (subtotal * Decimal("0.25")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        item3_val = (subtotal - item1_val - item2_val).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        quote_items = [
            {
                "index": 1,
                "title": deal.title or "النطاق الأساسي للخدمة / المنتج",
                "description": "التنفيذ الأساسي والتسليمات المتفق عليها وفق العرض الفني",
                "qty": 1,
                "unit_price": item1_val,
                "total": item1_val,
            },
            {
                "index": 2,
                "title": "خدمات التهيئة والتكامل التشغيلي",
                "description": "الإعداد والربط والتهيئة مع بيئة العمل الحالية",
                "qty": 1,
                "unit_price": item2_val,
                "total": item2_val,
            },
            {
                "index": 3,
                "title": "التدريب ونقل المعرفة والدعم الفني",
                "description": "جلسات تأهيل الفريق ودعم ما بعد الإطلاق",
                "qty": 1,
                "unit_price": item3_val,
                "total": item3_val,
            },
        ]

    quote_company_name = str(cf.get("quote_company_name") or settings.COMPANY_NAME)
    quote_company_subtitle = str(cf.get("quote_company_subtitle") or settings.COMPANY_SUBTITLE)
    company_cr = str(cf.get("company_cr") or settings.COMPANY_REGISTRATION_NUMBER or "").strip()
    company_tax_id = str(cf.get("company_tax_id") or settings.COMPANY_TAX_ID or "").strip()

    try:
        quote_qr_svg = segno.make(str(request.url), micro=False).svg_inline(
            scale=2, dark="#334155", omitsize=True
        )
    except Exception:
        quote_qr_svg = ""

    return templates.TemplateResponse(
        request=request,
        name="pipeline/quote_print.html",
        context={
            "request": request,
            "current_user": current_user,
            "deal": deal,
            "total_val": total_val,
            "subtotal": subtotal,
            "vat": vat,
            "vat_rate": vat_rate.normalize(),
            "quote_items": quote_items,
            "quote_company_name": quote_company_name,
            "quote_company_subtitle": quote_company_subtitle,
            "company_cr": company_cr,
            "company_tax_id": company_tax_id,
            "quote_qr_svg": quote_qr_svg,
            "current_date": now,
            "valid_until": now + timedelta(days=30),
        },
    )


def _parse_deal_update_form(form) -> dict:
    """Safely extract deal update fields from form data."""
    update_data = {}
    if "title" in form and str(form["title"]).strip():
        update_data["title"] = str(form["title"]).strip()
    if "value" in form and str(form["value"]).strip():
        update_data["value"] = Decimal(str(form["value"]).strip())
    if "currency" in form and str(form["currency"]).strip():
        curr = str(form["currency"]).strip().upper()[:3]
        if len(curr) == 3:
            update_data["currency"] = curr
    if "probability" in form and str(form["probability"]).strip():
        update_data["probability"] = int(str(form["probability"]).strip())
    if "notes" in form:
        update_data["notes"] = str(form["notes"]).strip() or None
    if "expected_close_date" in form:
        raw_date = str(form["expected_close_date"]).strip()
        update_data["expected_close_date"] = None
        if raw_date:
            try:
                update_data["expected_close_date"] = datetime.strptime(raw_date, "%Y-%m-%d")
            except ValueError:
                pass
    if "next_action_at" in form:
        raw_na = str(form["next_action_at"]).strip()
        update_data["next_action_at"] = None
        if raw_na:
            for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                try:
                    update_data["next_action_at"] = datetime.strptime(raw_na, fmt)
                    break
                except ValueError:
                    pass
    if "cf_key" in form or "custom_fields" in form:
        update_data["custom_fields"] = parse_custom_fields_from_form(form)
    return update_data


@router.patch("/deals/{deal_id}")
async def update_deal_submit(
    request: Request,
    deal_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Update deal fields (title, value, notes, dates) from the detail page."""
    existing_deal = await deal_service.deal_repo.get_by_id_for_update(
        db, deal_id, skip_locked=False
    )
    if not existing_deal:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="الصفقة غير موجودة")
    if (
        current_user.role == UserRole.AGENT
        and existing_deal.assigned_to_user_id is not None
        and existing_deal.assigned_to_user_id != current_user.id
    ):
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="عذراً، ليس لديك صلاحية تعديل صفقة مسندة لموظف آخر.",
        )

    form = await request.form()
    client_version_raw = form.get("version_id")
    if client_version_raw is not None and str(client_version_raw).strip():
        try:
            client_version = int(str(client_version_raw).strip())
            if hasattr(existing_deal, "version_id") and existing_deal.version_id != client_version:
                await db.rollback()
                conflict_msg = "تم تعديل هذه الصفقة بواسطة مستخدم آخر للتو، يرجى تحديث الصفحة لعرض البيانات الأحدث."
                if request.headers.get("HX-Request"):
                    return Response(
                        status_code=status.HTTP_409_CONFLICT,
                        content=json.dumps({"detail": conflict_msg}),
                        media_type="application/json",
                        headers={
                            "HX-Trigger": json.dumps(
                                {"showToast": {"message": conflict_msg, "type": "error"}}
                            )
                        },
                    )
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=conflict_msg)
        except ValueError:
            pass

    old_state = {
        "title": existing_deal.title,
        "value": float(existing_deal.value or 0),
        "stage": existing_deal.stage.value
        if hasattr(existing_deal.stage, "value")
        else str(existing_deal.stage),
        "currency": existing_deal.currency,
        "next_action_at": existing_deal.next_action_at.isoformat()
        if existing_deal.next_action_at
        else None,
        "notes": existing_deal.notes,
    }
    try:
        update_data = _parse_deal_update_form(form)
        deal_in = DealUpdate(**update_data)
        if hasattr(existing_deal, "version_id"):
            existing_deal.version_id = (existing_deal.version_id or 1) + 1
        await deal_service.update_deal(db, deal_id, deal_in, actor=current_user)
    except Exception as err:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(err))

    deal = await deal_service.get_deal(db, deal_id)
    new_state = {
        "title": deal.title,
        "value": float(deal.value or 0),
        "stage": deal.stage.value if hasattr(deal.stage, "value") else str(deal.stage),
        "currency": deal.currency,
        "next_action_at": deal.next_action_at.isoformat() if deal.next_action_at else None,
        "notes": deal.notes,
    }
    await audit_service.log_event(
        db=db,
        action="DEAL_UPDATED",
        entity_type="deal",
        entity_id=deal.id,
        actor=current_user,
        summary=f"تعديل بيانات الصفقة '{deal.title}' بقيمة {deal.value} {deal.currency}",
        changes={"before": old_state, "after": new_state},
        request=request,
    )
    response = templates.TemplateResponse(
        request=request,
        name="pipeline/deal_detail.html",
        context={
            "request": request,
            "current_user": current_user,
            "deal": deal,
            "stages": list(ContactStage),
            "stage_meta": STAGE_METADATA,
            "popular_currencies": POPULAR_CURRENCIES,
        },
    )
    response.headers["HX-Trigger"] = '{"dealSaved": true}'
    return response


@router.delete("/deals/{deal_id}")
async def delete_deal_submit(
    request: Request,
    deal_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Soft-delete a deal and record the deletion audit event."""
    existing_deal = await deal_service.get_deal(db, deal_id)
    if not existing_deal:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="الصفقة غير موجودة")
    if current_user.role == UserRole.AGENT:
        if existing_deal.assigned_to_user_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="عذراً، حذف الصفقات العامة غير المسندة مقتصر على المشرفين والمديرين فقط.",
            )
        elif existing_deal.assigned_to_user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="عذراً، ليس لديك صلاحية حذف صفقة مسندة لموظف آخر.",
            )

    try:
        await audit_service.log_event(
            db=db,
            action="DEAL_DELETED",
            entity_type="deal",
            entity_id=existing_deal.id,
            actor=current_user,
            summary=f"حذف ناعم للصفقة '{existing_deal.title}' بقيمة {existing_deal.value} {existing_deal.currency} (العميل #{existing_deal.contact_id})",
            changes={
                "title": existing_deal.title,
                "value": float(existing_deal.value or 0),
                "currency": existing_deal.currency,
                "contact_id": existing_deal.contact_id,
                "stage": existing_deal.stage.value
                if hasattr(existing_deal.stage, "value")
                else str(existing_deal.stage),
            },
            request=request,
        )
        await deal_service.soft_delete_deal(db, deal_id)
    except DealNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)

    if request.headers.get("HX-Target") == "kanban-board-container":
        board_data = await deal_service.get_kanban_board_data(db)
        _ = get_request_translator(request)
        trash_count = await deal_service.get_trash_count(db)
        context = {
            "request": request,
            "current_user": current_user,
            "grouped_deals": board_data["grouped_deals"],
            "stage_stats": board_data["stage_stats"],
            "total_active": board_data["total_active"],
            "total_value": board_data["total_value"],
            "trash_count": trash_count,
            "stages": list(ContactStage),
            "stage_meta": STAGE_METADATA,
        }
        response = templates.TemplateResponse(
            request=request,
            name="pipeline/partials/kanban_board.html",
            context=context,
        )
        response.headers["HX-Trigger"] = json.dumps(
            {
                "dealSaved": True,
                "dealDeleted": {"id": deal_id},
                "showToast": {
                    "message": _("toast_deal_deleted"),
                    "type": "success",
                },
            }
        )
        return response

    _ = get_request_translator(request)
    response = Response(status_code=status.HTTP_200_OK, content="")
    response.headers["HX-Trigger"] = json.dumps(
        {
            "dealSaved": True,
            "dealDeleted": {"id": deal_id},
            "showToast": {
                "message": _("toast_deal_deleted"),
                "type": "success",
            },
        }
    )
    return response


@router.get("/deals/{deal_id}/quick-followup")
async def get_quick_followup_modal(
    request: Request,
    deal_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render the lightweight quick follow-up modal without leaving the Kanban board."""
    deal = await deal_service.get_deal(db, deal_id)
    if not deal:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="الصفقة غير موجودة")
    if (
        current_user.role == UserRole.AGENT
        and deal.assigned_to_user_id is not None
        and deal.assigned_to_user_id != current_user.id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="عذراً، ليس لديك صلاحية متابعة صفقة مسندة لموظف آخر.",
        )
    return templates.TemplateResponse(
        request=request,
        name="pipeline/partials/quick_followup_modal.html",
        context={
            "request": request,
            "current_user": current_user,
            "deal": deal,
        },
    )


@router.post("/deals/{deal_id}/quick-followup")
async def submit_quick_followup(
    request: Request,
    deal_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Save the quick follow-up date and note, returning updated Kanban OOB fragments."""
    deal = await deal_service.get_deal(db, deal_id)
    if not deal:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="الصفقة غير موجودة")
    if (
        current_user.role == UserRole.AGENT
        and deal.assigned_to_user_id is not None
        and deal.assigned_to_user_id != current_user.id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="عذراً، ليس لديك صلاحية متابعة صفقة مسندة لموظف آخر.",
        )

    form = await request.form()
    raw_na = form.get("next_action_at")
    raw_note = form.get("notes")

    next_action_dt = _parse_deal_date(raw_na)
    old_notes = deal.notes or ""
    new_note_text = str(raw_note).strip() if raw_note else ""
    if new_note_text:
        time_tag = datetime.now(UTC).strftime("%Y-%m-%d %H:%M")
        appended_notes = (
            f"{old_notes}\n[{time_tag}] {new_note_text}".strip()
            if old_notes
            else f"[{time_tag}] {new_note_text}"
        )
    else:
        appended_notes = old_notes

    update_kwargs: dict[str, Any] = {"next_action_at": next_action_dt}
    if new_note_text:
        update_kwargs["notes"] = appended_notes
    update_payload = DealUpdate(**update_kwargs)
    await deal_service.update_deal(db, deal_id, update_payload, actor=current_user)

    updated_deal = await deal_service.get_deal(db, deal_id)

    await audit_service.log_event(
        db=db,
        action="DEAL_QUICK_FOLLOWUP",
        entity_type="deal",
        entity_id=updated_deal.id,
        actor=current_user,
        summary=f"تسجيل متابعة سريعة للصفقة '{updated_deal.title}' (موعد: {raw_na or 'غير محدد'})",
        changes={
            "next_action_at": updated_deal.next_action_at.isoformat()
            if updated_deal.next_action_at
            else None,
            "new_note": new_note_text,
        },
        request=request,
    )

    response = templates.TemplateResponse(
        request=request,
        name="pipeline/partials/quick_followup_response.html",
        context={
            "request": request,
            "current_user": current_user,
            "deal": updated_deal,
            "stages": list(ContactStage),
            "stage_meta": STAGE_METADATA,
        },
    )
    response.headers["HX-Trigger"] = json.dumps(
        {
            "dealSaved": True,
            "workqueueTaskCompleted": {"dealId": updated_deal.id},
            "showToast": {
                "message": f"تم تحديث موعد المتابعة وحفظ الملاحظة للصفقة #{updated_deal.id} بنجاح!",
                "type": "success",
            },
        }
    )
    return response


@router.post("/deals/{deal_id}/restore")
async def restore_deal_submit(
    request: Request,
    deal_id: int,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Restore a soft-deleted deal from the trash bin to the active pipeline."""
    _ = get_request_translator(request)
    existing_deal = await deal_repository.get_by_id(db, deal_id, include_deleted=True)
    if not existing_deal:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="الصفقة غير موجودة")
    _assert_deal_access(existing_deal, current_user)

    try:
        await deal_service.restore_deal(db, deal_id)
        await audit_service.log_event(
            db=db,
            action="DEAL_RESTORED",
            entity_type="deal",
            entity_id=deal_id,
            actor=current_user,
            summary=f"تم استرجاع الصفقة #{deal_id} من سلة المحذوفات",
            request=request,
        )
        await db.commit()
    except DealNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)

    response = Response(status_code=status.HTTP_200_OK, content="")
    response.headers["HX-Trigger"] = json.dumps(
        {
            "dealSaved": True,
            "dealRestored": {"id": deal_id},
            "showToast": {
                "message": _("toast_deal_restored"),
                "type": "success",
            },
        }
    )
    return response


@router.delete("/deals/{deal_id}/purge")
async def purge_deal_submit(
    request: Request,
    deal_id: int,
    current_user: Annotated[User, Depends(require_root)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Permanently delete a deal from the database."""
    _ = get_request_translator(request)
    try:
        await deal_service.purge_deal(db, deal_id)
        await audit_service.log_event(
            db=db,
            action="DEAL_PURGED",
            entity_type="deal",
            entity_id=deal_id,
            actor=current_user,
            summary=f"تم حذف الصفقة #{deal_id} نهائياً وبلا رجعة",
            request=request,
        )
        await db.commit()
    except DealNotFoundError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err.message)

    response = Response(status_code=status.HTTP_200_OK, content="")
    response.headers["HX-Trigger"] = json.dumps(
        {
            "dealSaved": True,
            "dealPurged": {"id": deal_id},
            "showToast": {
                "message": _("toast_deal_purged"),
                "type": "success",
            },
        }
    )
    return response
