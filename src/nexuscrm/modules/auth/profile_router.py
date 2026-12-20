import json
import logging
import time
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user
from nexuscrm.core.exceptions import NexusCRMException
from nexuscrm.core.i18n import get_request_translator
from nexuscrm.core.security import (
    TELEGRAM_CHAT_ID_REGEX,
    create_access_token,
    decode_refresh_token,
)
from nexuscrm.core.templates import templates
from nexuscrm.core.token_store import token_store
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.auth.service import auth_service
from nexuscrm.modules.team.router import ROLE_METADATA

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/profile", tags=["Profile & Settings"])

AVATAR_UPLOAD_DIR = Path(__file__).resolve().parent.parent.parent / "static" / "uploads" / "avatars"
AVATAR_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
MAX_AVATAR_BYTES = 2 * 1024 * 1024  # 2 MB


def _detect_image_extension(data: bytes) -> str | None:
    """Validate image file type via magic bytes to prevent spoofed uploads."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


class ProfileSelfUpdateSchema(BaseModel):
    """Strict schema preventing mass-assignment (rejects role, is_active, or quota fields)."""

    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(..., min_length=2, max_length=120)
    phone: str | None = Field(default=None, max_length=24)
    timezone: str = Field(default="Africa/Cairo", max_length=64)
    telegram_chat_id: str | None = Field(default=None, max_length=20)

    @field_validator("telegram_chat_id")
    @classmethod
    def validate_telegram_id(cls, val: str | None) -> str | None:
        if not val or not val.strip():
            return None
        clean = val.strip()
        if not TELEGRAM_CHAT_ID_REGEX.match(clean):
            raise ValueError("معرف تيليجرام يجب أن يتكون من أرقام فقط (مثال: 123456789).")
        return clean


@router.get("")
async def profile_page(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render the account settings and profile page for the current user."""
    workload = await auth_service.get_user_workload_summary(db, current_user.id)
    from nexuscrm.modules.calendar.service import generate_calendar_token

    calendar_token = generate_calendar_token(
        current_user.id,
        current_user.email,
        token_version=getattr(current_user, "token_version", 1) or 1,
    )
    return templates.TemplateResponse(
        request=request,
        name="auth/profile.html",
        context={
            "request": request,
            "current_user": current_user,
            "workload": workload,
            "role_metadata": ROLE_METADATA,
            "calendar_token": calendar_token,
        },
    )


@router.patch("/info")
@router.post("/info")
@router.patch("")
@router.post("")
async def update_profile_info(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    _ = get_request_translator(request)
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="صيغة JSON غير صالحة"
            )
    else:
        form = await request.form()
        body = {k: form[k].strip() if isinstance(form[k], str) else form[k] for k in form}

    # ملء الحقول الاختيارية غير المرسلة من القيم الحالية للمستخدم لدعم التحديث الجزئي
    if "full_name" not in body and current_user.full_name:
        body["full_name"] = current_user.full_name
    if "timezone" not in body:
        body["timezone"] = current_user.timezone or "Africa/Cairo"
    if "phone" not in body:
        body["phone"] = current_user.phone
    if "telegram_chat_id" not in body:
        body["telegram_chat_id"] = current_user.telegram_chat_id

    # التحقق عبر المخطط الصارم لمنع حقن الحقول والصلاحيات (Mass-Assignment Mitigation)
    try:
        validated_data = ProfileSelfUpdateSchema(**body)
    except ValidationError as exc:
        err_msg = "بيانات غير صالحة: " + "; ".join(
            f"{e['loc'][-1]}: {e['msg']}" for e in exc.errors()
        )
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": err_msg, "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "message": "فشل التحقق من صحة بيانات الملف الشخصي (Mass-Assignment Rejected)",
                "errors": exc.errors(),
            },
        )

    await auth_service.update_profile(
        db,
        user_id=current_user.id,
        full_name=validated_data.full_name,
        phone=validated_data.phone,
        timezone=validated_data.timezone,
        telegram_chat_id=validated_data.telegram_chat_id,
    )

    toast_msg = _("toast_profile_updated")
    if request.headers.get("HX-Request"):
        return templates.TemplateResponse(
            request=request,
            name="components/alert.html",
            context={"message": toast_msg, "type": "success"},
            headers={
                "HX-Trigger": json.dumps(
                    {
                        "showToast": {
                            "message": toast_msg,
                            "type": "success",
                        },
                        "profileUpdated": True,
                    }
                )
            },
        )

    return RedirectResponse(url="/profile", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/avatar")
async def upload_avatar(
    request: Request,
    avatar: Annotated[UploadFile, File(...)],
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Upload and update the profile avatar for the current user."""
    _ = get_request_translator(request)
    if not avatar.content_type or not avatar.content_type.startswith("image/"):
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": "نوع الملف غير مدعوم، يرجى اختيار صورة صالحة", "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="صيغة الملف غير مدعومة")

    contents = await avatar.read(MAX_AVATAR_BYTES + 1)
    if len(contents) > MAX_AVATAR_BYTES:
        size_err = "حجم الصورة يتجاوز الحد الأقصى المسموح به (2 ميجابايت)."
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": size_err, "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=size_err)

    ext = _detect_image_extension(contents)
    if ext is None:
        magic_err = "الملف المرفوع ليس صورة صالحة (PNG, JPG, WEBP فقط)."
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": magic_err, "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=magic_err)

    file_name = f"user_{current_user.id}_{int(time.time())}{ext}"
    dest_path = AVATAR_UPLOAD_DIR / file_name
    dest_path.write_bytes(contents)

    old_avatar_url = current_user.avatar_url
    avatar_url = f"/static/uploads/avatars/{file_name}"
    current_user.avatar_url = avatar_url
    await db.commit()

    if old_avatar_url and old_avatar_url.startswith("/static/uploads/avatars/"):
        try:
            old_name = Path(old_avatar_url).name
            base_dir = AVATAR_UPLOAD_DIR.resolve()
            old_path = (base_dir / old_name).resolve()
            if (
                old_path.parent == base_dir
                and old_path != dest_path.resolve()
                and old_path.exists()
            ):
                old_path.unlink()
        except Exception:
            pass

    toast_msg = _("toast_avatar_updated")
    if request.headers.get("HX-Request"):
        return templates.TemplateResponse(
            request=request,
            name="auth/partials/avatar_preview.html",
            context={"request": request, "current_user": current_user},
            headers={
                "HX-Trigger": json.dumps(
                    {
                        "showToast": {
                            "message": toast_msg,
                            "type": "success",
                        },
                        "avatarUpdated": True,
                    }
                )
            },
        )

    return RedirectResponse(url="/profile", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/password")
async def change_password(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    current_password: Annotated[str, Form()],
    new_password: Annotated[str, Form()],
    confirm_password: Annotated[str, Form()],
):
    """Change the current user's password after credential verification."""
    _ = get_request_translator(request)
    try:
        updated_user = await auth_service.change_password(
            db=db,
            user_id=current_user.id,
            current_password=current_password,
            new_password=new_password,
            confirm_password=confirm_password,
        )
    except NexusCRMException as exc:
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": str(exc), "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        raise

    # إصدار زوج توكنات جديد بالإصدار الحديث لضمان بقاء الجلسة الحالية مع إبطال باقي الجلسات
    new_access, new_refresh = await auth_service.issue_tokens(updated_user)
    is_secure = (not settings.DEBUG) and (request.url.scheme == "https")

    toast_msg = _("toast_password_changed")
    if request.headers.get("HX-Request"):
        response = templates.TemplateResponse(
            request=request,
            name="components/alert.html",
            context={"message": toast_msg, "type": "success"},
            headers={
                "HX-Trigger": json.dumps(
                    {
                        "showToast": {
                            "message": toast_msg,
                            "type": "success",
                        }
                    }
                )
            },
        )
        response.set_cookie(
            key=settings.COOKIE_NAME,
            value=new_access,
            httponly=True,
            samesite="lax",
            secure=is_secure,
            max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        )
        response.set_cookie(
            key=settings.REFRESH_COOKIE_NAME,
            value=new_refresh,
            httponly=True,
            samesite="lax",
            secure=is_secure,
            max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        )
        return response

    redirect_resp = RedirectResponse(url="/profile", status_code=status.HTTP_303_SEE_OTHER)
    redirect_resp.set_cookie(
        key=settings.COOKIE_NAME,
        value=new_access,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )
    redirect_resp.set_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        value=new_refresh,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
    )
    return redirect_resp


@router.post("/telegram/test")
async def send_telegram_test_message(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Send an immediate test message to verify Telegram chat ID linkage with timeout and digit validation."""
    chat_id = current_user.telegram_chat_id
    if not chat_id:
        form = await request.form()
        chat_id = form.get("telegram_chat_id")

    if not chat_id or not TELEGRAM_CHAT_ID_REGEX.match(str(chat_id).strip()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="معرف تيليجرام غير صالح. يجب أن يتكون من أرقام فقط (مثال: 123456789).",
        )

    if not settings.TELEGRAM_BOT_TOKEN:
        return Response(
            content="لم يتم تهيئة بوت تيليجرام في إعدادات الخادم.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    clean_chat_id = str(chat_id).strip()
    url = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": clean_chat_id,
        "text": "مرحباً بك من مُتابِع! تم التحقق من ربط حساب تيليجرام بنجاح.",
        "parse_mode": "HTML",
    }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code != 200:
                logger.warning("فشل إرسال رسالة اختبار تيليجرام (status=%s)", resp.status_code)
                return Response(
                    content="تعذر تسليم الرسالة عبر تيليجرام. يرجى التأكد من بدء المحادثة مع البوت أولاً (/start).",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
    except Exception as exc:
        logger.error("خطأ أثناء الاتصال بتيليجرام (%s)", type(exc).__name__)
        return Response(
            content="تعذر الاتصال بخوادم تيليجرام حالياً. يرجى المحاولة لاحقاً.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    return Response(content="تم إرسال رسالة الاختبار بنجاح!", status_code=status.HTTP_200_OK)


@router.post("/revoke-other-sessions")
async def revoke_other_sessions(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Sign out from all other devices while keeping the current session active."""
    _ = get_request_translator(request)
    refresh_token_cookie = request.cookies.get(settings.REFRESH_COOKIE_NAME)
    current_jti = None
    if refresh_token_cookie:
        payload = decode_refresh_token(refresh_token_cookie)
        if payload:
            current_jti = payload.get("jti")

    if current_jti:
        await token_store.revoke_other_user_tokens(current_user.id, current_jti)
    else:
        await token_store.revoke_all_user_tokens(current_user.id)

    current_user.token_version = (getattr(current_user, "token_version", 1) or 1) + 1
    await db.commit()

    fresh_access = create_access_token(
        subject=current_user.id,
        token_version=current_user.token_version,
    )
    is_secure = (not settings.DEBUG) and (request.url.scheme == "https")

    toast_msg = _("toast_sessions_revoked")
    response = Response(
        status_code=status.HTTP_204_NO_CONTENT,
        headers={
            "HX-Trigger": json.dumps(
                {
                    "showToast": {
                        "message": toast_msg,
                        "type": "success",
                    }
                }
            )
        },
    )
    response.set_cookie(
        key=settings.COOKIE_NAME,
        value=fresh_access,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )
    return response


# ==============================================================================
# 2. مسارات المصادقة الثنائية (Two-Factor Authentication / 2FA)
# ==============================================================================


@router.get("/2fa/setup")
async def two_factor_setup_modal(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Generate a 2FA secret, render its QR code, and display the activation modal."""
    try:
        data = await auth_service.initiate_2fa_setup(db, user_id=current_user.id)
    except NexusCRMException as exc:
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": str(exc), "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    return templates.TemplateResponse(
        request=request,
        name="auth/partials/two_factor_setup_modal.html",
        context={
            "request": request,
            "current_user": current_user,
            "secret": data["secret"],
            "qr_svg": data["qr_svg"],
        },
    )


@router.post("/2fa/verify")
async def two_factor_verify_and_enable(
    request: Request,
    code: Annotated[str, Form()],
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Verify the 6-digit code to enable 2FA and generate backup recovery codes."""
    try:
        backup_codes = await auth_service.confirm_2fa_setup(db, user_id=current_user.id, code=code)
    except NexusCRMException as exc:
        return templates.TemplateResponse(
            request=request,
            name="components/alert.html",
            context={"message": str(exc), "type": "error"},
            status_code=status.HTTP_400_BAD_REQUEST,
            headers={
                "HX-Retarget": "#twofa-setup-alert",
                "HX-Reswap": "innerHTML",
            },
        )

    toast_msg = "تم تفعيل المصادقة الثنائية بنجاح! يرجى حفظ أكواد الطوارئ التالية."
    return templates.TemplateResponse(
        request=request,
        name="auth/partials/two_factor_backup_codes_modal.html",
        context={
            "request": request,
            "backup_codes": backup_codes,
        },
        headers={
            "HX-Trigger": json.dumps(
                {
                    "showToast": {
                        "message": toast_msg,
                        "type": "success",
                    }
                }
            )
        },
    )


@router.post("/2fa/disable")
async def two_factor_disable(
    request: Request,
    current_password: Annotated[str, Form()],
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Disable two-factor authentication after verifying the current password."""
    try:
        await auth_service.disable_2fa(
            db, user_id=current_user.id, current_password=current_password
        )
    except NexusCRMException as exc:
        return templates.TemplateResponse(
            request=request,
            name="components/alert.html",
            context={"message": str(exc), "type": "error"},
            status_code=status.HTTP_400_BAD_REQUEST,
            headers={
                "HX-Retarget": "#disable-2fa-alert",
                "HX-Reswap": "innerHTML",
            },
        )

    toast_msg = "تم إيقاف المصادقة الثنائية لحسابك بنجاح"
    return templates.TemplateResponse(
        request=request,
        name="auth/partials/two_factor_card.html",
        context={
            "request": request,
            "current_user": current_user,
        },
        headers={
            "HX-Trigger": json.dumps(
                {
                    "showToast": {
                        "message": toast_msg,
                        "type": "warning",
                    }
                }
            )
        },
    )


@router.post("/2fa/regenerate-backup-codes")
async def two_factor_regenerate_backup_codes(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Regenerate new backup recovery codes for the account."""
    try:
        backup_codes = await auth_service.regenerate_backup_codes(db, user_id=current_user.id)
    except NexusCRMException as exc:
        return templates.TemplateResponse(
            request=request,
            name="components/alert.html",
            context={"message": str(exc), "type": "error"},
            status_code=status.HTTP_400_BAD_REQUEST,
            headers={
                "HX-Retarget": "#twofa-setup-alert",
                "HX-Reswap": "innerHTML",
            },
        )

    toast_msg = "تم إعادة توليد أكواد الطوارئ بنجاح"
    return templates.TemplateResponse(
        request=request,
        name="auth/partials/two_factor_backup_codes_modal.html",
        context={
            "request": request,
            "backup_codes": backup_codes,
        },
        headers={
            "HX-Trigger": json.dumps(
                {
                    "showToast": {
                        "message": toast_msg,
                        "type": "success",
                    }
                }
            )
        },
    )
