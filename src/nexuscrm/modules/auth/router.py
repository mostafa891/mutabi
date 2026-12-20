import json
import logging
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import RedirectResponse
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.database import get_db
from nexuscrm.core.dependencies import get_current_user_optional
from nexuscrm.core.exceptions import (
    AuthenticationError,
    InactiveUserError,
    InvalidCredentialsError,
    NexusCRMException,
)
from nexuscrm.core.limiter import limiter
from nexuscrm.core.security import create_2fa_pre_auth_token, decode_2fa_pre_auth_token
from nexuscrm.core.templates import templates
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.auth.schemas import RefreshTokenRequest, TokenResponse
from nexuscrm.modules.auth.service import auth_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["Authentication"])


# ==============================================================================
# 1. مسارات واجهة الويب (Web UI Routes)
# ==============================================================================


@router.get("/login")
async def login_page(
    request: Request,
    current_user: Annotated[User | None, Depends(get_current_user_optional)],
):
    """Render the login page, or redirect authenticated users to the home page."""
    if current_user:
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)

    reset_success = request.query_params.get("reset") == "1"
    return templates.TemplateResponse(
        request=request,
        name="auth/login.html",
        context={"current_user": None, "error": None, "reset_success": reset_success},
    )


@router.get("/forgot-password")
async def forgot_password_page(
    request: Request,
    current_user: Annotated[User | None, Depends(get_current_user_optional)],
):
    """Render the forgot-password request page."""
    if current_user:
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)

    return templates.TemplateResponse(
        request=request,
        name="auth/forgot_password.html",
        context={"current_user": None, "error": None, "success": None},
    )


@router.post("/forgot-password")
@limiter.limit("3/minute")
async def forgot_password_submit(
    request: Request,
    email: Annotated[str, Form()],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Handle password reset requests and return a uniform response to prevent user enumeration."""
    try:
        await auth_service.request_password_reset(db, email=email, base_url=str(request.base_url))
    except Exception as exc:
        logger.warning("فشل إرسال أو معالجة طلب استعادة كلمة المرور: %s", exc)

    generic_msg = "إذا كان البريد الإلكتروني مسجلاً ونشطاً، فقد أرسلنا رابط استعادة كلمة المرور صالحاً لمدة 15 دقيقة."
    if request.headers.get("HX-Request"):
        return templates.TemplateResponse(
            request=request,
            name="components/alert.html",
            context={"message": generic_msg, "type": "success"},
        )
    return templates.TemplateResponse(
        request=request,
        name="auth/forgot_password.html",
        context={"current_user": None, "error": None, "success": generic_msg},
    )


@router.get("/reset-password")
async def reset_password_page(
    request: Request,
    current_user: Annotated[User | None, Depends(get_current_user_optional)],
    token: str = "",
):
    """Render the new-password form after initial reset token validation."""
    if current_user:
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)

    token_valid = (await auth_service.verify_password_reset_token(token)) is not None
    return templates.TemplateResponse(
        request=request,
        name="auth/reset_password.html",
        context={
            "current_user": None,
            "token": token,
            "token_valid": token_valid,
            "error": None,
        },
    )


@router.post("/reset-password")
@limiter.limit("5/minute")
async def reset_password_submit(
    request: Request,
    token: Annotated[str, Form()],
    new_password: Annotated[str, Form()],
    confirm_password: Annotated[str, Form()],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Complete password reset, consume the reset token, and revoke prior sessions."""
    try:
        await auth_service.complete_password_reset(
            db,
            token=token,
            new_password=new_password,
            confirm_password=confirm_password,
        )
    except NexusCRMException as err:
        error_msg = str(err)
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": error_msg, "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        token_valid = (await auth_service.verify_password_reset_token(token)) is not None
        return templates.TemplateResponse(
            request=request,
            name="auth/reset_password.html",
            context={
                "current_user": None,
                "token": token,
                "token_valid": token_valid,
                "error": error_msg,
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    if request.headers.get("HX-Request"):
        return Response(
            status_code=status.HTTP_200_OK,
            headers={"HX-Redirect": "/auth/login?reset=1"},
        )
    return RedirectResponse(url="/auth/login?reset=1", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/register")
async def register_page(
    request: Request,
    current_user: Annotated[User | None, Depends(get_current_user_optional)],
    token: Annotated[str | None, Query()] = None,
):
    """Render the invite-only enterprise registration page."""
    if current_user:
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)

    error_msg = None
    email_preset = None
    if not token:
        error_msg = "التسجيل العام مغلق؛ يتطلب الانضمام لنظام مُتابِع دعوة رسمية مسبقة من إدارة الشركة (Invite-Only)."
    else:
        from nexuscrm.core.security import decode_access_token

        payload = decode_access_token(token)
        if not payload or payload.get("scope") != "invite":
            error_msg = "رمز الدعوة غير صالح أو منتهي الصلاحية."
        else:
            email_preset = payload.get("email")

    return templates.TemplateResponse(
        request=request,
        name="auth/register.html",
        context={
            "current_user": None,
            "error": error_msg,
            "invite_token": token,
            "email": email_preset,
        },
    )


@router.post("/register")
@limiter.limit("5/minute")
async def register_submit(
    request: Request,
    email: Annotated[str, Form()],
    full_name: Annotated[str, Form()],
    password: Annotated[str, Form()],
    confirm_password: Annotated[str, Form()],
    db: Annotated[AsyncSession, Depends(get_db)],
    invite_token: Annotated[str | None, Form()] = None,
):
    """Process invite-only account registration with mandatory invite token verification."""
    # فحص الحصانة: منع التسجيل العام المفتوح للإنترنت لحماية بيانات العملاء
    valid_invite = False
    if invite_token and invite_token.strip():
        from nexuscrm.core.security import decode_access_token

        payload = decode_access_token(invite_token.strip())
        if (
            payload
            and payload.get("scope") == "invite"
            and payload.get("email") == email.strip().lower()
        ):
            valid_invite = True

    if not valid_invite:
        error_msg = "التسجيل العام مغلق؛ يتطلب الانضمام لنظام مُتابِع دعوة رسمية مسبقة من إدارة الشركة (Invite-Only Enterprise System)."
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": error_msg, "type": "error"},
                status_code=status.HTTP_403_FORBIDDEN,
            )
        return templates.TemplateResponse(
            request=request,
            name="auth/register.html",
            context={
                "current_user": None,
                "error": error_msg,
                "email": email,
                "full_name": full_name,
            },
            status_code=status.HTTP_403_FORBIDDEN,
        )

    # 1. التحقق من تطابق كلمات المرور
    if password != confirm_password:
        error_msg = "كلمتا المرور غير متطابقتين!"
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": error_msg, "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        return templates.TemplateResponse(
            request=request,
            name="auth/register.html",
            context={
                "current_user": None,
                "error": error_msg,
                "email": email,
                "full_name": full_name,
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    # 2. إنشاء المستخدم عبر AuthService
    try:
        from nexuscrm.modules.auth.models import UserRole
        from nexuscrm.modules.auth.schemas import UserCreate

        user_in = UserCreate(
            email=email.strip().lower(),
            full_name=full_name.strip(),
            password=password,
            role=UserRole.AGENT,
            is_active=True,
        )
        user = await auth_service.register_user(db, user_in)
    except (NexusCRMException, ValidationError) as err:
        if isinstance(err, ValidationError):
            error_msg = "بيانات التسجيل غير صالحة. يرجى التأكد من صحة البريد الإلكتروني وأن كلمة المرور لا تقل عن 8 أحرف."
        else:
            error_msg = str(err)
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": error_msg, "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        return templates.TemplateResponse(
            request=request,
            name="auth/register.html",
            context={
                "current_user": None,
                "error": error_msg,
                "email": email,
                "full_name": full_name,
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    # 3. تسجيل الدخول التلقائي للمستخدم الجديد
    access_token, refresh_token = await auth_service.issue_tokens(user)
    toast_msg = f"مرحباً بك {user.full_name or user.email}! تم إنشاء حسابك بنجاح."

    if request.headers.get("HX-Request"):
        response = Response(
            status_code=status.HTTP_200_OK,
            headers={
                "HX-Redirect": "/",
                "HX-Trigger": json.dumps(
                    {
                        "showToast": {
                            "message": toast_msg,
                            "type": "success",
                        }
                    }
                ),
            },
        )
    else:
        response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)

    is_secure = (not settings.DEBUG) and (request.url.scheme == "https")
    response.set_cookie(
        key=settings.COOKIE_NAME,
        value=access_token,
        httponly=True,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        samesite="lax",
        secure=is_secure,
    )
    response.set_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        samesite="lax",
        secure=is_secure,
    )
    return response


@router.post("/login")
@limiter.limit("5/minute")
async def login_submit(
    request: Request,
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Handle browser form login and set HttpOnly session cookies."""
    try:
        user = await auth_service.authenticate_user(db, email=email, password=password)
    except (InvalidCredentialsError, InactiveUserError) as err:
        error_msg = err.message

        # إذا كان الطلب قادماً عبر HTMX، نرجع مكون التنبيه الصغير فقط
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": error_msg, "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        # استجابة نموذج HTML العادي
        return templates.TemplateResponse(
            request=request,
            name="auth/login.html",
            context={
                "current_user": None,
                "error": error_msg,
                "email": email,
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    # إذا كانت المصادقة الثنائية (2FA) مفعلة لهذا الحساب، نطلب رمز التحقق أولاً
    if user.is_2fa_enabled:
        pre_auth_token = create_2fa_pre_auth_token(user.id, expires_minutes=3)
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="auth/partials/login_2fa.html",
                context={
                    "request": request,
                    "pre_auth_token": pre_auth_token,
                    "email": email,
                },
                headers={
                    "HX-Retarget": "#login-form",
                    "HX-Reswap": "outerHTML",
                },
            )
        return templates.TemplateResponse(
            request=request,
            name="auth/login.html",
            context={
                "request": request,
                "current_user": None,
                "show_2fa": True,
                "pre_auth_token": pre_auth_token,
                "email": email,
            },
        )

    # إصدار زوج التوكنات (Access + Refresh) وحفظ معرّف التجديد في Redis
    access_token, refresh_token = await auth_service.issue_tokens(user)

    if request.headers.get("HX-Request"):
        response = Response(status_code=status.HTTP_200_OK, headers={"HX-Redirect": "/"})
    else:
        response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)

    is_secure = (not settings.DEBUG) and (request.url.scheme == "https")
    response.set_cookie(
        key=settings.COOKIE_NAME,
        value=access_token,
        httponly=True,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        samesite="lax",
        secure=is_secure,
    )
    response.set_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        samesite="lax",
        secure=is_secure,
    )
    return response


@router.post("/login/2fa")
@limiter.limit("5/minute")
async def login_2fa_submit(
    request: Request,
    pre_auth_token: Annotated[str, Form()],
    code: Annotated[str, Form()],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Verify the TOTP or backup recovery code and issue final session tokens."""
    payload = decode_2fa_pre_auth_token(pre_auth_token)
    if not payload or not payload.get("sub"):
        error_msg = "انتهت صلاحية جلسة تسجيل الدخول المؤقتة، يرجى إعادة المحاولة من البداية"
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": error_msg, "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        return RedirectResponse(url="/auth/login", status_code=status.HTTP_303_SEE_OTHER)

    user_id = int(payload["sub"])
    try:
        user, is_backup_used = await auth_service.verify_2fa_login(db, user_id=user_id, code=code)
    except (InvalidCredentialsError, Exception) as err:
        error_msg = (
            str(err) if hasattr(err, "message") else "رمز التحقق غير صحيح، يرجى المحاولة مجدداً"
        )
        if request.headers.get("HX-Request"):
            return templates.TemplateResponse(
                request=request,
                name="components/alert.html",
                context={"message": error_msg, "type": "error"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        return templates.TemplateResponse(
            request=request,
            name="auth/login.html",
            context={
                "request": request,
                "current_user": None,
                "show_2fa": True,
                "pre_auth_token": pre_auth_token,
                "error": error_msg,
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    # إصدار زوج التوكنات النهائي (Access + Refresh) وحفظ التجديد في Redis
    access_token, refresh_token = await auth_service.issue_tokens(user)

    hx_headers: dict[str, str] = {"HX-Redirect": "/"}
    if is_backup_used:
        import json

        hx_headers["HX-Trigger"] = json.dumps(
            {
                "showToast": {
                    "message": "تم تسجيل الدخول بنجاح عبر كود طوارئ. تذكر إعادة توليد أكوادك من إعدادات الحساب.",
                    "type": "warning",
                }
            }
        )

    if request.headers.get("HX-Request"):
        response = Response(status_code=status.HTTP_200_OK, headers=hx_headers)
    else:
        response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)

    is_secure = (not settings.DEBUG) and (request.url.scheme == "https")
    response.set_cookie(
        key=settings.COOKIE_NAME,
        value=access_token,
        httponly=True,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        samesite="lax",
        secure=is_secure,
    )
    response.set_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        samesite="lax",
        secure=is_secure,
    )
    return response


@router.post("/refresh", response_model=TokenResponse)
async def refresh_token_endpoint(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    body: RefreshTokenRequest | None = None,
):
    """
    Rotate and refresh access tokens using a refresh token.
    Accepts the refresh token via Cookie, JSON request body, or Authorization header.
    """
    raw_token = None
    if body and body.refresh_token:
        raw_token = body.refresh_token
    if not raw_token:
        raw_token = request.cookies.get(settings.REFRESH_COOKIE_NAME)
    if not raw_token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            raw_token = auth_header[7:].strip()

    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="رمز التجديد مطلوب لإتمام العملية",
        )

    try:
        new_access, new_refresh, user = await auth_service.refresh_tokens(db, raw_token)
    except AuthenticationError as err:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=err.message,
        )

    token_data = TokenResponse(
        access_token=new_access,
        refresh_token=new_refresh,
        token_type="bearer",
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )

    response = Response(
        content=token_data.model_dump_json(),
        media_type="application/json",
        status_code=status.HTTP_200_OK,
    )
    is_secure = (not settings.DEBUG) and (request.url.scheme == "https")
    response.set_cookie(
        key=settings.COOKIE_NAME,
        value=new_access,
        httponly=True,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        samesite="lax",
        secure=is_secure,
    )
    response.set_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        value=new_refresh,
        httponly=True,
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        samesite="lax",
        secure=is_secure,
    )
    return response


@router.get("/logout")
@router.post("/logout")
async def logout(
    request: Request,
    current_user: Annotated[User | None, Depends(get_current_user_optional)] = None,
):
    """Sign out, clear auth cookies, and immediately revoke the refresh token in Redis."""
    refresh_token = request.cookies.get(settings.REFRESH_COOKIE_NAME)
    if current_user:
        await auth_service.logout_user(current_user.id, refresh_token)
    elif refresh_token:
        from nexuscrm.core.security import decode_refresh_token

        payload = decode_refresh_token(refresh_token)
        if payload and payload.get("sub"):
            await auth_service.logout_user(payload["sub"], refresh_token)

    response = RedirectResponse(url="/auth/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(
        key=settings.COOKIE_NAME,
        httponly=True,
        samesite="lax",
    )
    response.delete_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        httponly=True,
        samesite="lax",
    )
    return response


# ==============================================================================
# 2. مسارات معيار OAuth2 للـ API و Swagger UI
# ==============================================================================


@router.post("/token", response_model=TokenResponse)
@limiter.limit("5/minute")
async def login_for_access_token(
    request: Request,
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """
    OAuth2 password grant endpoint (RFC 6749).
    Accepts the user's email in the username field for OAuth2 and Swagger UI Authorize compatibility.
    Returns both access_token and refresh_token.
    """
    try:
        user = await auth_service.authenticate_user(
            db, email=form_data.username, password=form_data.password
        )
    except AuthenticationError as err:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=err.message,
            headers={"WWW-Authenticate": "Bearer"},
        )

    if user.is_2fa_enabled:
        totp_code = request.headers.get("X-TOTP-Code") or getattr(form_data, "client_secret", None)
        if not totp_code:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="المصادقة الثنائية (2FA) مفعلة لهذا الحساب. يرجى تمرير رمز التحقق عبر ترويسة X-TOTP-Code.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        try:
            user, _ = await auth_service.verify_2fa_login(db, user_id=user.id, code=totp_code)
        except InvalidCredentialsError:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="رمز التحقق الثنائي (2FA) غير صحيح.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    access_token, refresh_token = await auth_service.issue_tokens(user)
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.get("/profile")
async def auth_profile_redirect():
    """Redirect /auth/profile to /profile for route compatibility."""
    return RedirectResponse(url="/profile", status_code=status.HTTP_302_FOUND)
