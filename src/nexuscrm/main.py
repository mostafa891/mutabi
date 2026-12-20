import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from nexuscrm.core.config import settings
from nexuscrm.core.database import get_db, import_all_models
from nexuscrm.core.dependencies import get_current_user
from nexuscrm.core.limiter import RateLimitExceeded, limiter
from nexuscrm.core.subscribers import register_core_subscribers
from nexuscrm.core.templates import templates
from nexuscrm.modules.ai.router import router as ai_router
from nexuscrm.modules.analytics.router import router as analytics_router
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.auth.profile_router import router as profile_router
from nexuscrm.modules.auth.router import router as auth_router
from nexuscrm.modules.calendar.router import router as calendar_router
from nexuscrm.modules.contacts.router import router as contacts_router
from nexuscrm.modules.interactions.router import router as interactions_router
from nexuscrm.modules.pipeline.router import router as pipeline_router
from nexuscrm.modules.search.router import router as search_router
from nexuscrm.modules.team.router import router as team_router
from nexuscrm.modules.tickets.router import router as tickets_router
from nexuscrm.modules.workflows.router import router as workflows_router

# تسجيل كافة الموديلات الموديلية على Base.metadata لضمان التعرف على العلاقات
import_all_models()

# تسجيل المشتركين الأساسيين في الناقل الحدثي المركزي (NexusEventBus)
register_core_subscribers()

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # التوليد التلقائي لمدير النظام الأولي عند أول إقلاع إن كان محدداً في .env
    if settings.INITIAL_ADMIN_EMAIL and settings.INITIAL_ADMIN_PASSWORD:
        try:
            from nexuscrm.core.database import async_session_factory
            from nexuscrm.core.security import hash_password
            from nexuscrm.modules.auth.models import User, UserRole
            from nexuscrm.modules.auth.repository import user_repository

            async with async_session_factory() as session:
                existing = await user_repository.get_by_email(session, settings.INITIAL_ADMIN_EMAIL)
                if not existing:
                    admin_user = User(
                        email=settings.INITIAL_ADMIN_EMAIL.strip().lower(),
                        hashed_password=hash_password(settings.INITIAL_ADMIN_PASSWORD),
                        full_name=settings.INITIAL_ADMIN_NAME,
                        role=UserRole.ADMIN,
                        is_active=True,
                    )
                    session.add(admin_user)
                    await session.commit()
                    logger.info(
                        "🚀 تم إنشاء حساب مدير النظام الأولي تلقائياً: %s",
                        settings.INITIAL_ADMIN_EMAIL,
                    )
        except Exception as e:
            logger.warning("تعذر إنشاء حساب المدير الأولي تلقائياً أثناء الإقلاع: %s", e)

    # تسخين أوزان موديل التضمين اللغوي في مهمة خلفية غير حاجبة لمنع تعليق إقلاع الخادم
    async def _warmup_embeddings() -> None:
        try:
            from nexuscrm.core.embedding_service import EmbeddingService

            logger.info("⚡ جاري تسخين موديل التضمين اللغوي FastEmbed في الخلفية...")
            await EmbeddingService.embed_query("warmup")
            logger.info("✅ تم تسخين موديل التضمين اللغوي بنجاح!")
        except asyncio.CancelledError:
            logger.debug("تم إلغاء مهمة تسخين موديل التضمين اللغوي عند إيقاف الخادم.")
            raise
        except Exception as err:
            logger.warning("تعذر تسخين موديل التضمين اللغوي في الخلفية: %s", err)

    warmup_task = asyncio.create_task(_warmup_embeddings())
    app.state._warmup_task = warmup_task

    yield

    # إلغاء مهمة التسخين إن كانت لا تزال قيد التشغيل
    if not warmup_task.done():
        warmup_task.cancel()
        try:
            await warmup_task
        except asyncio.CancelledError:
            pass

    # إغلاق عميل HTTP المشترك لتنفيذ الويب هوك وإجراءات المسارات
    try:
        from nexuscrm.modules.workflows.actions_executor import close_workflow_http_client

        await close_workflow_http_client()
    except Exception as e:
        logger.warning("خطأ أثناء إغلاق عميل HTTP الخاص بالمسارات: %s", e)

    # تنظيف مجمعات اتصالات قاعدة البيانات عند إيقاف تشغيل الخادم لمنع تسريب الموارد
    try:
        from nexuscrm.core.database import engine

        await engine.dispose()
        logger.info("🔌 تم إغلاق مجمع اتصالات قاعدة البيانات PostgreSQL بنجاح.")
    except Exception as e:
        logger.warning("خطأ أثناء إغلاق مجمع اتصالات قاعدة البيانات: %s", e)


BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    debug=settings.DEBUG,
    lifespan=lifespan,
)


# خدمة الملفات الثابتة (Static Assets)
class CacheControlledStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if settings.DEBUG:
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response


static_dir = BASE_DIR / "static"
static_dir.mkdir(parents=True, exist_ok=True)
app.mount("/static", CacheControlledStaticFiles(directory=str(static_dir)), name="static")

if settings.ENVIRONMENT != "production":
    docs_images = BASE_DIR.parent.parent / "docs" / "images"
    if docs_images.exists():
        app.mount("/images", StaticFiles(directory=str(docs_images)), name="docs_images")

    docs_videos = BASE_DIR.parent.parent / "docs" / "videos"
    if docs_videos.exists():
        app.mount("/videos", StaticFiles(directory=str(docs_videos)), name="docs_videos")

# 1. وسيط ضغط البيانات GZip (يوفر حتى 90% من حجم صفحات وجداول HTMX و Drawflow)
app.add_middleware(GZipMiddleware, minimum_size=1000)

# 2. وسيط مشاركة الموارد عبر النطاقات المختلفة (CORS) مع التحقق الأمني من منع النطاق العام مع الجلسات
safe_cors_origins = [origin for origin in settings.CORS_ORIGINS if origin != "*"]
if not safe_cors_origins:
    safe_cors_origins = ["http://localhost:8000", "http://127.0.0.1:8000", "http://localhost:3000"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=safe_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "X-Process-Time",
        "Server-Timing",
        "HX-Trigger",
        "HX-Redirect",
        "X-RateLimit-Limit",
        "X-RateLimit-Remaining",
        "Retry-After",
    ],
)

# 3. يضمن قراءة X-Forwarded-Proto و X-Real-IP القادمة من Caddy أو البروكسي العكسي الموثوق فقط
_raw_trusted_proxies = os.getenv(
    "TRUSTED_PROXY_HOSTS",
    "127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16",
)
_trusted_proxy_hosts = [h.strip() for h in _raw_trusted_proxies.split(",") if h.strip()]
app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=_trusted_proxy_hosts)

# تسجيل مدير الـ Rate Limiter في حالة التطبيق
app.state.limiter = limiter


@app.middleware("http")
async def server_timing_and_profiling_middleware(request: Request, call_next):
    """
    Measure request processing duration and attach `X-Process-Time` and `Server-Timing` headers
    for DevTools latency inspection.
    """
    import time

    start_time = time.perf_counter()
    response = await call_next(request)
    duration_ms = (time.perf_counter() - start_time) * 1000.0
    response.headers["X-Process-Time"] = f"{duration_ms:.2f}ms"
    response.headers["Server-Timing"] = f'total;dur={duration_ms:.2f};desc="Total Server Time"'
    return response


@app.middleware("http")
async def locale_middleware(request: Request, call_next):
    """Detect the request locale and store it on `request.state.locale` and the i18n `ContextVar`."""
    from nexuscrm.core.i18n import detect_locale, set_current_locale

    loc = detect_locale(request)
    request.state.locale = loc
    set_current_locale(loc)
    response = await call_next(request)
    return response


@app.middleware("http")
async def silent_token_refresh_middleware(request: Request, call_next):
    """Attach refreshed access/refresh cookies generated by silent token refresh to the response."""
    response = await call_next(request)
    new_tokens = getattr(request.state, "new_tokens", None)
    if new_tokens:
        access_token, refresh_token = new_tokens
        is_secure = (not settings.DEBUG) and (request.url.scheme == "https")
        response.set_cookie(
            key=settings.COOKIE_NAME,
            value=access_token,
            httponly=True,
            max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            samesite="lax",
            secure=is_secure,
        )
        if refresh_token:
            response.set_cookie(
                key=settings.REFRESH_COOKIE_NAME,
                value=refresh_token,
                httponly=True,
                max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
                samesite="lax",
                secure=is_secure,
            )
    return response


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """
    Attach security response headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`,
    `Permissions-Policy`, `Content-Security-Policy`, and `Strict-Transport-Security` when not in debug mode).
    """
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "geolocation=(), camera=(), microphone=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-eval' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data: https:; "
        "connect-src 'self'; "
        "frame-ancestors 'self'; "
        "object-src 'none'; "
        "base-uri 'self';"
    )
    if not settings.DEBUG:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.exception_handler(RateLimitExceeded)
async def custom_rate_limit_handler(request: Request, exc: RateLimitExceeded):
    """Handle rate-limit errors (`429`) with `Retry-After` and `HX-Trigger` toast headers for HTMX, HTML, or JSON."""
    warning_message = getattr(
        exc,
        "detail",
        "تم تجاوز عدد المحاولات المسموح بها (5 محاولات في الدقيقة). يرجى الانتظار دقيقة.",
    )
    retry_after = getattr(exc, "retry_after", 60)
    rate_headers = {"Retry-After": str(retry_after)}

    # إضافة إشعار التوست عبر ترويسة HX-Trigger لضمان ظهوره دائماً للمستخدم
    import json

    rate_headers["HX-Trigger"] = json.dumps(
        {
            "showToast": {
                "message": warning_message,
                "type": "warning",
            }
        }
    )

    # 1. إذا كان طلب HTMX
    if request.headers.get("HX-Request"):
        return templates.TemplateResponse(
            request=request,
            name="components/alert.html",
            context={"message": warning_message, "type": "warning"},
            status_code=429,
            headers=rate_headers,
        )

    # 2. إذا كان طلب صفحة ويب عادية
    accept_header = request.headers.get("accept", "")
    if "text/html" in accept_header:
        return templates.TemplateResponse(
            request=request,
            name="auth/login.html",
            context={"current_user": None, "error": warning_message},
            status_code=429,
            headers=rate_headers,
        )

    # 3. إذا كان طلب API
    return JSONResponse(
        status_code=429,
        content={"detail": warning_message, "retry_after": retry_after},
        headers=rate_headers,
    )


@app.exception_handler(RequestValidationError)
async def custom_validation_exception_handler(request: Request, exc: RequestValidationError):
    """
    Handle Pydantic/FastAPI request validation errors (`422`) and map field names and error types
    to user-friendly Arabic validation messages for HTMX, HTML, and JSON responses.
    """
    field_labels = {
        "email": "البريد الإلكتروني",
        "phone": "رقم الهاتف",
        "name": "الاسم",
        "title": "العنوان",
        "value": "القيمة المالية",
        "currency": "العملة",
        "stage": "المرحلة",
        "priority": "الأولوية",
        "status": "الحالة",
        "subject": "الموضوع",
        "description": "الوصف",
        "content": "المحتوى",
        "password": "كلمة المرور",
        "lost_reason": "سبب الخسارة",
        "next_action_at": "موعد المتابعة القادم",
    }

    field_errors = {}
    error_messages = []
    for err in exc.errors():
        loc = err.get("loc", [])
        field_raw = str(loc[-1]) if loc else "general"
        ar_label = field_labels.get(field_raw, field_raw)
        msg_type = err.get("type", "")
        raw_msg = str(err.get("msg", ""))

        if "missing" in msg_type:
            msg = f"حقل '{ar_label}' مطلوب ويجب تعبئته."
        elif "value_error" in msg_type or "greater_than" in msg_type:
            if "positive" in raw_msg.lower() or "greater" in raw_msg.lower():
                msg = f"يجب أن تكون قيمة '{ar_label}' رقماً موجباً أكبر من الصفر."
            else:
                msg = f"القيمة المدخلة في '{ar_label}' غير صالحة."
        elif "email" in msg_type or "email" in field_raw:
            msg = "صيغة البريد الإلكتروني غير صحيحة، يرجى كتابة بريد صالح (مثال: user@example.com)."
        elif "string_too_short" in msg_type:
            msg = f"النص المدخل في '{ar_label}' قصير جداً."
        elif "string_too_long" in msg_type:
            msg = f"النص المدخل في '{ar_label}' تجاوز الحد الأقصى المسموح به."
        else:
            msg = f"بيانات غير صحيحة في '{ar_label}'."

        field_errors[field_raw] = msg
        error_messages.append(msg)

    friendly_text = (
        " • ".join(error_messages)
        if error_messages
        else "تعذر حفظ البيانات؛ يرجى مراجعة الحقول المظللة."
    )

    if request.headers.get("HX-Request"):
        import json

        response = templates.TemplateResponse(
            request=request,
            name="components/alert.html",
            context={"message": friendly_text, "type": "error", "error": friendly_text},
            status_code=422,
        )
        response.headers["HX-Trigger"] = json.dumps(
            {
                "showToast": {
                    "message": friendly_text,
                    "type": "warning",
                },
                "fieldErrors": field_errors,
            }
        )
        return response

    accept_header = request.headers.get("accept", "")
    if "text/html" in accept_header and not request.url.path.startswith("/api"):
        return templates.TemplateResponse(
            request=request,
            name="errors/error.html",
            context={
                "request": request,
                "current_user": None,
                "status_code": 422,
                "title": "بيانات غير صالحة",
                "message": friendly_text,
            },
            status_code=422,
        )

    return JSONResponse(
        status_code=422,
        content={
            "ok": False,
            "user_message": friendly_text,
            "detail": friendly_text,
            "field_errors": field_errors,
            "errors": exc.errors(),
        },
    )


@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    """Handle `StarletteHTTPException` by rendering redirects, HTML error pages, HTMX alerts, or JSON responses."""
    accept_header = request.headers.get("accept", "")
    is_html_request = "text/html" in accept_header

    # 0. إذا كان الاستثناء يحمل Location أو HX-Redirect (عمليات إعادة التوجيه الصادرة من التبعيات)
    headers = getattr(exc, "headers", None) or {}
    if "Location" in headers or exc.status_code in (301, 302, 303, 307, 308):
        loc = headers.get("Location", "/auth/login")
        return RedirectResponse(url=loc, status_code=exc.status_code, headers=headers)

    if "HX-Redirect" in headers:
        return Response(
            status_code=exc.status_code, headers={"HX-Redirect": headers["HX-Redirect"]}
        )

    # 1. إذا كان طلب صفحة ويب عادية في المتصفح وليست طلب API أو HTMX
    if (
        is_html_request
        and not request.headers.get("HX-Request")
        and not request.url.path.startswith("/api")
        and not request.url.path.startswith("/contacts/api")
    ):
        title = "الصفحة غير موجودة" if exc.status_code == 404 else f"خطأ {exc.status_code}"
        message = (
            "عذراً، الرابط الذي تحاول الوصول إليه غير موجود أو تم نقله."
            if exc.status_code == 404
            else str(exc.detail)
        )
        return templates.TemplateResponse(
            request=request,
            name="errors/error.html",
            context={
                "request": request,
                "current_user": None,
                "status_code": exc.status_code,
                "title": title,
                "message": message,
            },
            status_code=exc.status_code,
        )

    # 2. إذا كان طلب HTMX
    if request.headers.get("HX-Request"):
        return templates.TemplateResponse(
            request=request,
            name="components/alert.html",
            context={"message": str(exc.detail), "type": "error"},
            status_code=exc.status_code,
        )

    # 3. استجابة JSON الافتراضية
    user_msg = exc.detail if isinstance(exc.detail, str) else "تعذر إتمام العملية المطلوبة."
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "ok": False,
            "user_message": user_msg,
            "detail": exc.detail,
            "field_errors": exc.detail if isinstance(exc.detail, dict) else {},
        },
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(Exception)
async def global_unhandled_exception_handler(request: Request, exc: Exception):
    """Catch unhandled server exceptions and return a sanitized error response without leaking internals."""
    logger.exception("خطأ غير متوقع في معالجة الطلب: %s", exc)

    error_message = "حدث خطأ غير متوقع أثناء معالجة طلبك. يرجى المحاولة لاحقاً."

    # 1. إذا كان طلب HTMX
    if request.headers.get("HX-Request"):
        import json

        return templates.TemplateResponse(
            request=request,
            name="components/alert.html",
            context={"message": error_message, "type": "error"},
            status_code=500,
            headers={
                "HX-Trigger": json.dumps(
                    {
                        "showToast": {
                            "message": error_message,
                            "type": "error",
                        }
                    }
                )
            },
        )

    # 2. إذا كان طلب صفحة ويب عادية
    accept_header = request.headers.get("accept", "")
    if "text/html" in accept_header:
        return templates.TemplateResponse(
            request=request,
            name="errors/error.html",
            context={
                "request": request,
                "current_user": None,
                "status_code": 500,
                "title": "خطأ داخلي غير متوقع",
                "message": error_message,
            },
            status_code=500,
        )

    # 3. استجابة JSON للـ API
    return JSONResponse(
        status_code=500,
        content={"detail": error_message},
    )


# تسجيل الـ Routers المعيارية (Modular Routers)
app.include_router(auth_router)
app.include_router(contacts_router)
app.include_router(pipeline_router)
app.include_router(interactions_router)
app.include_router(tickets_router)
app.include_router(search_router)
app.include_router(workflows_router)
app.include_router(team_router)
app.include_router(profile_router)
app.include_router(analytics_router)
app.include_router(ai_router)
app.include_router(calendar_router)


@app.api_route("/", methods=["GET", "HEAD"])
@app.api_route("/dashboard", methods=["GET", "HEAD"])
async def dashboard_page(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Render the authenticated main dashboard with role-scoped, multi-currency live metrics."""
    from decimal import Decimal

    from nexuscrm.core.pipeline_config import STAGE_METADATA
    from nexuscrm.modules.contacts import contact_service
    from nexuscrm.modules.dashboard import get_scoped_dashboard_metrics

    # جلب المقاييس المجمعة بدقة رياضية وفصل العملات وتطبيق معادلة التلاشي
    metrics = await get_scoped_dashboard_metrics(db, current_user)

    contact_agent_id = current_user.id if current_user.role == UserRole.AGENT else None
    if contact_agent_id:
        contacts_tuple = await contact_service.contact_repo.search(
            db, owner_id=contact_agent_id, limit=5
        )
        recent_contacts = contacts_tuple[0]
    else:
        recent_contacts = await contact_service.contact_repo.list_all(db, skip=0, limit=5)

    from nexuscrm.modules.calendar.service import generate_calendar_token

    calendar_token = generate_calendar_token(
        current_user.id,
        current_user.email,
        token_version=getattr(current_user, "token_version", 1) or 1,
    )

    # حساب إجمالي قيمة المسار (للتوافقية العكسية إذا طُلبت كقيمة واحدة للريال، مع أسبقية العملات المفصولة)
    sar_pipeline_val = metrics["pipeline_by_currency"].get("SAR", Decimal("0.00"))
    primary_pipeline_val = (
        sar_pipeline_val
        if sar_pipeline_val > 0
        else next(iter(metrics["pipeline_by_currency"].values()), Decimal("0.00"))
    )

    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "request": request,
            "current_user": current_user,
            "contacts_count": metrics["contacts_count"],
            "deals_count": metrics["total_active_deals"],
            "total_value": primary_pipeline_val,
            "pipeline_by_currency": metrics["pipeline_by_currency"],
            "forecast_by_currency": metrics["forecast_by_currency"],
            "won_month_by_currency": metrics["won_month_by_currency"],
            "active_deals_by_currency": metrics["active_deals_by_currency"],
            "win_rate": metrics["win_rate_pct"],
            "win_rate_pct": metrics["win_rate_pct"],
            "tickets_count": metrics["open_tickets"],
            "overdue_tickets_count": metrics["breached_tickets"],
            "breached_tickets": metrics["breached_tickets"],
            "near_breach_tickets": metrics["near_breach_tickets"],
            "sla_compliance_pct": metrics["sla_compliance_pct"],
            "pipeline_stats": metrics["pipeline_funnel_stats"],
            "pipeline_funnel_stats": metrics["pipeline_funnel_stats"],
            "stage_meta": STAGE_METADATA,
            "recent_contacts": recent_contacts,
            "recent_deals": metrics["recent_deals"],
            "recent_tickets": metrics["urgent_tickets"],
            "due_followups": metrics["due_followups"],
            "rotting_deals": metrics["rotting_deals"],
            "calendar_token": calendar_token,
        },
    )


def _safe_relative_redirect(target: str | None, request: Request) -> str:
    """Validate that a redirect target is a safe relative path or same-host URL to prevent open redirects."""
    if not target:
        return "/"
    candidate = target.strip()
    if not candidate or "\\" in candidate or "\r" in candidate or "\n" in candidate:
        return "/"
    parsed = urlparse(candidate)
    if not parsed.scheme and not parsed.netloc:
        if candidate.startswith("/") and not candidate.startswith("//"):
            return candidate
        return "/"
    if parsed.scheme in ("http", "https") and parsed.netloc and parsed.netloc == request.url.netloc:
        path = parsed.path or "/"
        if path.startswith("/") and not path.startswith("//"):
            return f"{path}?{parsed.query}" if parsed.query else path
    return "/"


@app.api_route("/set-locale", methods=["GET", "POST"])
async def set_locale(request: Request, lang: str = "ar", next: str | None = None):
    """Switch the UI locale, persist the locale cookie, and redirect or trigger an HTMX refresh."""
    from nexuscrm.core.i18n import SUPPORTED_LOCALES, set_locale_cookie

    target_lang = lang if lang in SUPPORTED_LOCALES else "ar"
    raw_target = next if next is not None else request.headers.get("referer")
    redirect_target = _safe_relative_redirect(raw_target, request)

    if request.headers.get("HX-Request"):
        resp = Response(status_code=200, headers={"HX-Refresh": "true"})
    else:
        resp = RedirectResponse(url=redirect_target, status_code=303)

    set_locale_cookie(resp, target_lang)
    return resp


@app.get("/health")
@app.get("/healthz")
async def health_check(db: Annotated[AsyncSession, Depends(get_db)]):
    """Live readiness probe verifying PostgreSQL and Redis connectivity."""
    checks = {
        "postgres": "unknown",
        "redis": "unknown",
    }
    all_ok = True

    # 1. PostgreSQL check using injected request session (respects test overrides)
    try:
        from sqlalchemy import text

        await db.execute(text("SELECT 1"))
        checks["postgres"] = "healthy"
    except Exception as exc:
        logger.warning("PostgreSQL readiness check failed: %s", exc)
        checks["postgres"] = "unhealthy"
        all_ok = False

    # 2. فحص اتصال Redis
    try:
        from nexuscrm.core.token_store import get_redis_client

        r = get_redis_client()
        await r.ping()
        checks["redis"] = "healthy"
    except Exception as exc:
        logger.warning("فشل فحص جاهزية Redis: %s", exc)
        checks["redis"] = "unhealthy"
        all_ok = False

    from fastapi import status
    from fastapi.responses import JSONResponse

    return JSONResponse(
        status_code=status.HTTP_200_OK if all_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "status": "healthy" if all_ok else "unhealthy",
            "project": settings.PROJECT_NAME,
            "version": settings.VERSION,
            "checks": checks,
        },
    )


@app.get("/showcase")
def showcase_page():
    """Serve the interactive product showcase HTML page in non-production environments."""
    from fastapi.responses import FileResponse

    if settings.ENVIRONMENT == "production":
        raise HTTPException(status_code=404, detail="Not Found")

    showcase_file = BASE_DIR.parent.parent / "docs" / "NEXUSCRM_SHOWCASE.html"
    if not showcase_file.exists():
        raise HTTPException(status_code=404, detail="Not Found")
    return FileResponse(showcase_file)
