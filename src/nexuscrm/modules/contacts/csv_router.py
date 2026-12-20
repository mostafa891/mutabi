import logging
import os
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import FileResponse

from nexuscrm.core.dependencies import get_current_user, require_write_permission
from nexuscrm.core.limiter import limiter
from nexuscrm.core.templates import templates
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts.csv_schemas import (
    CSVImportRequest,
    DuplicatePolicy,
    ErrorHandlingStrategy,
)
from nexuscrm.modules.contacts.csv_service import csv_import_service
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.workers.queue import (
    enqueue_contact_import,
    get_arq_pool,
    get_import_job_status,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/import", tags=["Contacts CSV Import"])


async def _assert_import_resource_owner(
    redis_key: str, current_user: User, forbidden_detail: str
) -> None:
    """Verify ownership of an import job or file against Redis (admins and root are exempt)."""
    if current_user.role in (UserRole.ADMIN, UserRole.ROOT):
        return
    try:
        pool = await get_arq_pool()
        raw_owner = await pool.get(redis_key)
    except Exception:
        return
    if raw_owner is None:
        return
    owner_id = raw_owner.decode() if isinstance(raw_owner, bytes) else str(raw_owner)
    if owner_id != str(current_user.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=forbidden_detail)


@router.get("/modal")
async def get_csv_import_modal(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Render the CSV upload modal (Step 1: Upload Modal)."""
    return templates.TemplateResponse(
        request=request,
        name="contacts/partials/import_modal.html",
        context={},
    )


@router.post("/upload")
@limiter.limit("3/minute")
async def upload_csv_for_preview(
    request: Request,
    file: Annotated[UploadFile, File(...)],
    current_user: Annotated[User, Depends(require_write_permission)],
):
    """Upload and parse a CSV file to generate a preview and column mapping (Step 2: Preview & Mapping)."""
    if not file.filename or not (
        file.filename.lower().endswith(".csv")
        or "csv" in (file.content_type or "")
        or "text" in (file.content_type or "")
    ):
        return templates.TemplateResponse(
            request=request,
            name="contacts/partials/import_modal.html",
            context={"error": "صيغة الملف غير مدعومة. يرجى اختيار ملف CSV صالح."},
        )

    MAX_CSV_FILE_SIZE = 10 * 1024 * 1024  # 10 MB سقف أمان للذاكرة لمنع DoS
    try:
        content = await file.read(MAX_CSV_FILE_SIZE + 1)
        if len(content) > MAX_CSV_FILE_SIZE:
            return templates.TemplateResponse(
                request=request,
                name="contacts/partials/import_modal.html",
                context={"error": "حجم الملف يتجاوز الحد الأقصى المسموح به (10 ميجابايت)."},
            )
        preview = await csv_import_service.generate_preview(content, file.filename)
        return templates.TemplateResponse(
            request=request,
            name="contacts/partials/import_mapping.html",
            context={"preview": preview},
        )
    except ValueError as exc:
        return templates.TemplateResponse(
            request=request,
            name="contacts/partials/import_modal.html",
            context={"error": f"فشل تحليل الملف: {exc}"},
        )
    except Exception:
        logger.exception("فشل غير متوقع أثناء تحليل ملف CSV المرفوع")
        return templates.TemplateResponse(
            request=request,
            name="contacts/partials/import_modal.html",
            context={
                "error": "تعذر تحليل الملف المرفوع. يرجى التحقق من سلامة ملف CSV والمحاولة مجدداً."
            },
        )


@router.post("/confirm")
@limiter.limit("3/minute")
async def confirm_csv_import_job(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
):
    """Confirm column mappings and enqueue the import job in ARQ / Redis (Step 3: Enqueue Job)."""
    form = await request.form()
    temp_file_id = form.get("temp_file_id")
    if not temp_file_id:
        raise HTTPException(status_code=400, detail="معرف الملف المؤقت مفقود أو انتهت صلاحيته.")

    try:
        safe_temp_path = csv_import_service.resolve_safe_temp_path(str(temp_file_id))
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="معرف الملف المؤقت غير صالح أو منتهي الصلاحية.",
        )

    raw_duplicate_policy = str(form.get("duplicate_policy", "skip")).lower()
    raw_default_stage = str(form.get("default_stage", "lead")).lower()
    raw_strategy = str(form.get("error_handling_strategy", "import_and_download_errors")).lower()

    try:
        duplicate_policy = DuplicatePolicy(raw_duplicate_policy)
    except ValueError:
        duplicate_policy = DuplicatePolicy.SKIP

    try:
        default_stage = ContactStage(raw_default_stage)
    except ValueError:
        default_stage = ContactStage.LEAD

    try:
        error_strategy = ErrorHandlingStrategy(raw_strategy)
    except ValueError:
        error_strategy = ErrorHandlingStrategy.IMPORT_AND_DOWNLOAD_ERRORS

    if error_strategy == ErrorHandlingStrategy.ABORT:
        if safe_temp_path.exists():
            try:
                os.remove(safe_temp_path)
            except Exception:
                pass
        return templates.TemplateResponse(
            request=request,
            name="contacts/partials/import_result.html",
            context={
                "error": "تم إلغاء عملية الاستيراد بناءً على اختيارك لمراجعة وتعديل الملف الأصلي."
            },
        )

    column_mapping: dict[str, str] = {}
    for key, value in form.items():
        if key.startswith("mapping__"):
            header_name = key.split("mapping__", 1)[1]
            val_str = str(value).strip()
            if val_str:
                column_mapping[header_name] = val_str

    request_data = CSVImportRequest(
        temp_file_id=safe_temp_path.name,
        column_mapping=column_mapping,
        duplicate_policy=duplicate_policy,
        default_stage=default_stage,
        error_handling_strategy=error_strategy,
    )

    job_id = await enqueue_contact_import(request_data)

    try:
        pool = await get_arq_pool()
        await pool.set(f"active_import_user:{current_user.id}", job_id, ex=7200)
        await pool.set(f"import_job_owner:{job_id}", str(current_user.id), ex=7200)
        await pool.set(
            f"import_rejected_owner:rejected_{safe_temp_path.name}",
            str(current_user.id),
            ex=7200,
        )
    except Exception:
        pass

    total_rows_val = form.get("total_rows")
    total_rows = int(total_rows_val) if total_rows_val and str(total_rows_val).isdigit() else None

    return templates.TemplateResponse(
        request=request,
        name="contacts/partials/import_progress.html",
        context={
            "job_id": job_id,
            "status": "queued",
            "processed": 0,
            "total_rows": total_rows,
            "percent": 5,
        },
    )


@router.get("/status/{job_id}")
async def get_csv_import_job_status(
    request: Request,
    job_id: str,
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Poll real-time CSV import job progress for HTMX polling."""
    await _assert_import_resource_owner(
        f"import_job_owner:{job_id}",
        current_user,
        "لا تملك صلاحية متابعة مهمة استيراد خاصة بمستخدم آخر.",
    )
    job_info = await get_import_job_status(job_id)
    status_str = job_info.get("status", "pending")

    if status_str in ("completed", "failed"):
        result = job_info.get("result", {})
        try:
            pool = await get_arq_pool()
            await pool.delete(f"active_import_user:{current_user.id}")
        except Exception:
            pass

        response = templates.TemplateResponse(
            request=request,
            name="contacts/partials/import_result.html",
            context={
                "status": status_str,
                "result": result,
                "error": job_info.get("error"),
                "job_id": job_id,
            },
        )
        if status_str == "completed":
            response.headers["HX-Trigger"] = "contactSaved"
        return response

    processed = int(job_info.get("processed", 0))
    total_rows = int(job_info.get("total_rows", 0)) if job_info.get("total_rows") else None
    percent = int(job_info.get("percent", 10))

    return templates.TemplateResponse(
        request=request,
        name="contacts/partials/import_progress.html",
        context={
            "job_id": job_id,
            "status": status_str,
            "processed": processed,
            "total_rows": total_rows,
            "percent": percent,
        },
    )


@router.delete("/dismiss/{job_id}")
async def dismiss_import_job_banner(
    request: Request,
    job_id: str,
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Dismiss the active import progress banner and clear its state from Redis."""
    try:
        pool = await get_arq_pool()
        await pool.delete(f"active_import_user:{current_user.id}")
    except Exception:
        pass
    return Response(status_code=status.HTTP_200_OK)


@router.get("/rejected/{file_id}")
async def download_rejected_contacts_csv(
    file_id: str,
    current_user: Annotated[User, Depends(require_write_permission)],
):
    """Download rejected import rows as a CSV file formatted for Excel review."""
    await _assert_import_resource_owner(
        f"import_rejected_owner:{file_id}",
        current_user,
        "لا تملك صلاحية تحميل ملف أخطاء خاص بمستخدم آخر.",
    )
    file_path = csv_import_service.get_rejected_file_path(file_id)
    if not file_path or not file_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="ملف السطور المرفوضة غير موجود أو انتهت صلاحيته.",
        )

    return FileResponse(
        path=file_path,
        filename="rejected_contacts_for_review.csv",
        media_type="text/csv; charset=utf-8",
    )
