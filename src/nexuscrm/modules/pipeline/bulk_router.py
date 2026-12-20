"""Bulk actions and CSV export for sales pipeline deals."""

import csv
import io
import json
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import require_admin, require_write_permission
from nexuscrm.core.i18n import get_request_translator
from nexuscrm.core.pipeline_config import STAGE_METADATA
from nexuscrm.core.security import sanitize_csv_cell
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.pipeline.deals_router import _assert_deal_access
from nexuscrm.modules.pipeline.repository import deal_repository
from nexuscrm.modules.pipeline.service import deal_service

router = APIRouter()


def _parse_deal_ids_from_form(form: Any) -> list[int]:
    """Parse integer deal IDs from comma-separated or repeated form values."""
    ids: list[int] = []
    for item in form.getlist("deal_ids"):
        if isinstance(item, str):
            for part in item.split(","):
                part = part.strip()
                if part.isdigit():
                    ids.append(int(part))
        elif isinstance(item, int):
            ids.append(item)
    return ids


@router.get("/export/csv")
async def export_deals_csv(
    request: Request,
    current_user: Annotated[User, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    stage: Annotated[str | None, Query()] = None,
    view_deleted: Annotated[bool, Query()] = False,
):
    """Export the deals list to an Excel-compatible UTF-8 BOM CSV file."""
    stage_enum = None
    if stage:
        try:
            stage_enum = ContactStage(stage)
        except ValueError:
            pass
    table_data = await deal_service.get_deals_table_data(
        db, stage=stage_enum, view_deleted=view_deleted, limit=5000
    )
    deals = table_data["deals"]

    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output)
    writer.writerow(
        [
            "معرف الصفقة",
            "عنوان الصفقة",
            "العميل المرتبط",
            "المرحلة",
            "القيمة المالية",
            "العملة",
            "الاحتمالية (%)",
            "تاريخ الإغلاق المتوقع",
            "تاريخ الإنشاء",
        ]
    )

    for deal in deals:
        contact_name = deal.contact.name if deal.contact else ""
        stage_title = STAGE_METADATA.get(deal.stage, {}).get(
            "title", deal.stage.value if deal.stage else ""
        )
        writer.writerow(
            [
                sanitize_csv_cell(deal.id),
                sanitize_csv_cell(deal.title),
                sanitize_csv_cell(contact_name),
                sanitize_csv_cell(stage_title),
                sanitize_csv_cell(deal.value),
                sanitize_csv_cell(deal.currency),
                sanitize_csv_cell(deal.probability),
                sanitize_csv_cell(
                    deal.expected_close_date.strftime("%Y-%m-%d")
                    if deal.expected_close_date
                    else ""
                ),
                sanitize_csv_cell(
                    deal.created_at.strftime("%Y-%m-%d %H:%M") if deal.created_at else ""
                ),
            ]
        )

    filename = f"deals_export_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}.csv"
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/bulk/stage")
async def bulk_update_deal_stage(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Update the stage of multiple selected deals in a single bulk operation."""
    form = await request.form()
    ids = _parse_deal_ids_from_form(form)

    new_stage_str = str(form.get("stage", "")).strip()
    if not ids or not new_stage_str:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="يجب تحديد صفقة واحدة على الأقل وتحديد مرحلة صالحة",
        )

    try:
        stage = ContactStage(new_stage_str)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="المرحلة المحددة غير صالحة",
        )

    if current_user.role == UserRole.AGENT:
        for did in dict.fromkeys(ids):
            deal = await deal_repository.get_by_id(db, did)
            if deal is not None:
                _assert_deal_access(deal, current_user)

    _ = get_request_translator(request)
    count = await deal_service.bulk_update_stage(db, ids, stage)
    await audit_service.log_event(
        db=db,
        action="DEALS_BULK_STAGE_UPDATED",
        entity_type="deal",
        entity_id=ids[0] if ids else None,
        actor=current_user,
        summary=f"تم تحديث مرحلة ({count}) صفقات إلى '{stage.value}' دفعة واحدة",
        changes={"deal_ids": ids, "new_stage": stage.value},
        request=request,
    )
    await db.commit()
    response = Response(status_code=status.HTTP_200_OK, content="")
    response.headers["HX-Trigger"] = json.dumps(
        {
            "dealSaved": True,
            "showToast": {
                "message": _("toast_bulk_deals_stage_updated", count=count),
                "type": "success",
            },
        }
    )
    return response


@router.post("/bulk/delete")
async def bulk_delete_deals(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Soft-delete multiple selected deals to the trash bin in bulk."""
    _ = get_request_translator(request)
    form = await request.form()
    ids = _parse_deal_ids_from_form(form)

    if not ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_("toast_bulk_deals_deleted", count=0),
        )

    if current_user.role == UserRole.AGENT:
        for did in dict.fromkeys(ids):
            deal = await deal_repository.get_by_id(db, did)
            if deal is not None:
                _assert_deal_access(deal, current_user, require_owner_for_unassigned=True)

    count = await deal_service.bulk_soft_delete(db, ids)
    await audit_service.log_event(
        db=db,
        action="DEALS_BULK_DELETED",
        entity_type="deal",
        entity_id=ids[0] if ids else None,
        actor=current_user,
        summary=f"تم نقل ({count}) صفقات لسلة المحذوفات دفعة واحدة",
        changes={"deal_ids": ids},
        request=request,
    )
    await db.commit()
    response = Response(status_code=status.HTTP_200_OK, content="")
    response.headers["HX-Trigger"] = json.dumps(
        {
            "dealDeleted": True,
            "showToast": {
                "message": _("toast_bulk_deals_deleted", count=count),
                "type": "success",
            },
        }
    )
    return response
