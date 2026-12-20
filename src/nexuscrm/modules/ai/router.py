"""AI and multimodal extraction routes."""

import json
import logging
import os
import secrets
from decimal import Decimal
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user, require_write_permission
from nexuscrm.core.limiter import limiter
from nexuscrm.core.templates import templates
from nexuscrm.modules.ai.copilot_service import SENSITIVE_ACTIONS_TRIGGERS, copilot_service
from nexuscrm.modules.ai.schemas import AIReviewCommitRequest
from nexuscrm.modules.ai.service import ai_service
from nexuscrm.modules.audit.service import audit_service
from nexuscrm.modules.auth.models import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ai", tags=["AI & Multimodal Extraction"])


@router.get("")
@router.get("/")
async def get_ai_workbench_page(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Render the main AI assistant and multimodal extraction workbench page."""
    return templates.TemplateResponse(
        request=request,
        name="ai/index.html",
        context={
            "request": request,
            "current_user": current_user,
        },
    )


@router.get("/extract/modal")
async def get_extract_modal(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Render the text or audio input modal for AI extraction (Step 1 modal)."""
    return templates.TemplateResponse(
        request=request,
        name="ai/partials/extract_modal.html",
        context={"request": request},
    )


@router.post("/extract")
@limiter.limit("10/minute")
async def extract_crm_data(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
    text_content: Annotated[str | None, Form()] = None,
    audio_file: Annotated[UploadFile | None, File()] = None,
):
    """
    Analyze and extract CRM entities from text or audio via AI.
    Returns the human-in-the-loop (HITL) review modal ready for editing and approval.
    """
    max_audio_bytes = 5 * 1024 * 1024
    allowed_audio_exts = {".mp3", ".wav", ".m4a", ".ogg", ".webm", ".flac", ".aac", ".opus"}
    audio_bytes = None
    audio_mime = "audio/mp3"

    if audio_file and audio_file.filename:
        ext = os.path.splitext(audio_file.filename.strip().lower())[1]
        ctype = (audio_file.content_type or "").split(";")[0].strip().lower()
        if ctype and not ctype.startswith("audio/") and ctype != "application/octet-stream":
            return templates.TemplateResponse(
                request=request,
                name="ai/partials/extract_modal.html",
                context={
                    "request": request,
                    "text_content": text_content or "",
                    "error": "نوع الملف غير مدعوم. يرجى رفع ملف صوتي صالح (MP3, WAV, M4A, OGG).",
                },
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if ext and ext not in allowed_audio_exts and not ctype.startswith("audio/"):
            return templates.TemplateResponse(
                request=request,
                name="ai/partials/extract_modal.html",
                context={
                    "request": request,
                    "text_content": text_content or "",
                    "error": "امتداد الملف غير مدعوم للتحليل الصوتي.",
                },
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        chunks: list[bytes] = []
        total_read = 0
        while True:
            chunk = await audio_file.read(1024 * 1024)
            if not chunk:
                break
            total_read += len(chunk)
            if total_read > max_audio_bytes:
                return templates.TemplateResponse(
                    request=request,
                    name="ai/partials/extract_modal.html",
                    context={
                        "request": request,
                        "text_content": text_content or "",
                        "error": "حجم الملف يتجاوز الحد الأقصى المسموح به (5 ميجابايت).",
                    },
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            chunks.append(chunk)
        audio_bytes = b"".join(chunks) or None
        audio_mime = ctype or "audio/mp3"

    if not (text_content and text_content.strip()) and not audio_bytes:
        return templates.TemplateResponse(
            request=request,
            name="ai/partials/extract_modal.html",
            context={
                "request": request,
                "text_content": text_content or "",
                "error": "يرجى كتابة نص المحادثة أو إرفاق ملف صوتي للتحليل.",
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    try:
        extracted = await ai_service.extract_crm_data_multimodal(
            text_content=text_content,
            audio_bytes=audio_bytes,
            audio_mime=audio_mime,
        )

        return templates.TemplateResponse(
            request=request,
            name="ai/partials/human_review_modal.html",
            context={
                "request": request,
                "data": extracted,
            },
        )
    except Exception:
        logger.exception("فشل استخراج بيانات الذكاء الاصطناعي")
        return templates.TemplateResponse(
            request=request,
            name="ai/partials/extract_modal.html",
            context={
                "request": request,
                "error": "تعذر تحليل البيانات بالذكاء الاصطناعي حالياً. يرجى المحاولة مرة أخرى.",
            },
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@router.post("/review/commit")
@limiter.limit("15/minute")
async def commit_reviewed_crm_data(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """
    Commit AI-extracted data after human review approval, close the modal, and refresh the UI via HTMX.
    """
    form = await request.form()
    contact_name = str(form.get("contact_name", "")).strip()

    if not contact_name:
        return templates.TemplateResponse(
            request=request,
            name="ai/partials/review_error_alert.html",
            context={
                "request": request,
                "error": "اسم العميل حقل إلزامي لاعتماد وحفظ السجل.",
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    deal_value_raw = str(form.get("deal_value", "0")).replace(",", "").strip()
    try:
        deal_value = Decimal(deal_value_raw)
        if not deal_value.is_finite() or deal_value < 0:
            raise ValueError("invalid_decimal")
    except Exception:
        return templates.TemplateResponse(
            request=request,
            name="ai/partials/review_error_alert.html",
            context={
                "request": request,
                "error": "قيمة الصفقة غير صالحة (يجب أن تكون رقماً موجباً).",
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    commit_data = AIReviewCommitRequest(
        contact_name=contact_name,
        contact_phone=str(form.get("contact_phone", "")).strip() or None,
        contact_email=str(form.get("contact_email", "")).strip() or None,
        company_name=str(form.get("company_name", "")).strip() or None,
        job_title=str(form.get("job_title", "")).strip() or None,
        deal_title=str(form.get("deal_title", "")).strip() or None,
        deal_value=deal_value,
        deal_currency=str(form.get("deal_currency", "SAR")).strip() or "SAR",
        stage=str(form.get("stage", "lead")).strip() or "lead",
        customer_sentiment=str(form.get("customer_sentiment", "neutral")).strip(),
        key_objections=[],
        interaction_summary=str(form.get("interaction_summary", "")).strip(),
        raw_text=str(form.get("raw_text", "")).strip() or None,
        channel=str(form.get("channel", "whatsapp")).strip(),
    )

    try:
        result = await ai_service.commit_reviewed_data(
            db=db,
            data=commit_data,
            current_user_id=current_user.id,
        )
    except HTTPException as exc:
        return templates.TemplateResponse(
            request=request,
            name="ai/partials/review_error_alert.html",
            context={
                "request": request,
                "error": exc.detail,
            },
            status_code=exc.status_code,
        )
    except Exception:
        logger.exception("فشل حفظ بيانات المراجعة البشرية")
        return templates.TemplateResponse(
            request=request,
            name="ai/partials/review_error_alert.html",
            context={
                "request": request,
                "error": "تعذر حفظ البيانات المعتمدة. يرجى مراجعة المدخلات والمحاولة مرة أخرى.",
            },
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    # إرجاع 204 No Content مع ترويسات HTMX لإغلاق المودال وتحديث الواجهة وإظهار التوست
    hx_trigger = {
        "showToast": {
            "message": f"تم استخراج وحفظ بيانات العميل ({result['contact_name']}) بنجاح!",
            "type": "success",
        },
        "closeAiModal": True,
        "contactUpdated": True,
    }

    return Response(
        status_code=status.HTTP_204_NO_CONTENT,
        headers={
            "HX-Trigger": json.dumps(hx_trigger),
            "HX-Refresh": "true" if request.headers.get("HX-Target") == "main-content" else "false",
        },
    )


@router.get("/copilot/drawer")
async def get_copilot_drawer(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    contact_id: Annotated[int | None, Query()] = None,
    ticket_id: Annotated[int | None, Query()] = None,
):
    """Render the embedded Nexus Copilot side drawer."""
    context = await copilot_service.assemble_context(
        db=db,
        current_user=current_user,
        contact_id=contact_id,
        ticket_id=ticket_id,
    )
    return templates.TemplateResponse(
        request=request,
        name="ai/partials/copilot_drawer.html",
        context={
            "request": request,
            "current_user": current_user,
            "copilot_context": context,
            "contact_id": contact_id,
            "ticket_id": ticket_id,
        },
    )


@router.post("/copilot/chat")
@limiter.limit("30/minute")
async def copilot_chat_message(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    message: Annotated[str, Form()],
    contact_id: Annotated[int | None, Form()] = None,
    ticket_id: Annotated[int | None, Form()] = None,
):
    """Receive a user query, retrieve similar context via pgvector, and return DaisyUI chat bubbles."""
    clean_msg = message.strip()
    if not clean_msg:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="لا يمكن إرسال رسالة فارغة"
        )

    payload = await copilot_service.ask_copilot(
        query=clean_msg,
        current_user=current_user,
        session=db,
        session_key=f"copilot:{current_user.id}:{contact_id or 0}:{ticket_id or 0}",
        contact_id=contact_id,
        ticket_id=ticket_id,
    )

    similar_tickets = [
        {
            "id": t.id,
            "title": t.title,
            "snippet": t.description,
            "similarity_percent": t.similarity_pct,
            "resolution_action": t.verified_resolution,
        }
        for t in payload.tickets
    ]
    similar_deals = [
        {
            "id": d.id,
            "title": d.title,
            "snippet": f"المرحلة: {d.stage}",
            "similarity_percent": d.similarity_pct,
            "value": d.value,
            "currency": d.currency,
        }
        for d in payload.deals
    ]

    return templates.TemplateResponse(
        request=request,
        name="ai/partials/copilot_message.html",
        context={
            "request": request,
            "user_message": clean_msg,
            "bot_reply": payload.answer_markdown,
            "payload": payload,
            "similar_tickets": similar_tickets,
            "similar_deals": similar_deals,
            "is_confirmation_required": payload.is_confirmation_required,
            "pending_action": payload.pending_action,
            "hitl_uid": secrets.token_hex(4),
        },
    )


@router.post("/confirm-action")
async def confirm_copilot_action(
    request: Request,
    current_user: Annotated[User, Depends(require_write_permission)],
    db: Annotated[AsyncSession, Depends(get_db)],
    action_name: Annotated[str, Form()],
    confirmed: Annotated[str, Form()] = "true",
):
    """
    Approve or reject sensitive actions proposed by the AI assistant
    under the mandatory human-in-the-loop confirmation gate (Rule 37).
    """
    clean_action = action_name.strip()
    allowed_actions = set(SENSITIVE_ACTIONS_TRIGGERS.keys()) | {"custom_action"}
    if clean_action not in allowed_actions:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="نوع الإجراء المطلوب غير مدرج ضمن صلاحيات التأكيد البشري المعتمدة.",
        )

    is_confirmed = str(confirmed).strip().lower() in ("true", "1", "yes")

    if is_confirmed:
        await audit_service.log_event(
            db=db,
            action="AI_HITL_CONFIRMED",
            entity_type="ai_agent",
            entity_id=None,
            actor=current_user,
            summary=f"تم تسجيل الاعتماد البشري (HITL) للإجراء '{action_name}' عبر المساعد الذكي — يتطلب تنفيذاً مباشراً من الشاشة المختصة",
            changes={"action_name": action_name, "status": "approved"},
            request=request,
        )
        await db.commit()
    else:
        await audit_service.log_event(
            db=db,
            action="AI_HITL_REJECTED",
            entity_type="ai_agent",
            entity_id=None,
            actor=current_user,
            summary=f"إلغاء بشري للإجراء الحساس '{action_name}' المقترح من المساعد الذكي",
            changes={"action_name": action_name, "status": "rejected"},
            request=request,
        )
        await db.commit()

    return templates.TemplateResponse(
        request=request,
        name="ai/partials/hitl_action_result.html",
        context={
            "request": request,
            "action_name": action_name,
            "confirmed": is_confirmed,
        },
    )
