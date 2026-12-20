"""Contract tests for global UX invariants, error handlers, pure SVG icons, and double-submit safety."""

import os
import re
import uuid
from unittest.mock import MagicMock

import jinja2
import pytest
from fastapi.exceptions import RequestValidationError
from httpx import AsyncClient
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.database import import_all_models
from nexuscrm.core.limiter import RateLimitExceeded
from nexuscrm.core.market_parity_services import summarize_ticket_thread
from nexuscrm.core.security import create_access_token
from nexuscrm.core.templates import templates
from nexuscrm.main import (
    custom_rate_limit_handler,
    custom_validation_exception_handler,
    global_unhandled_exception_handler,
)
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus

# ضمان تسجيل كافة الموديلات قبل أي تهيئة
import_all_models()

# =============================================================================
# FIXTURES
# =============================================================================


@pytest.fixture
async def ux_admin_user(db_session: AsyncSession) -> User:
    user = User(
        email=f"ux_admin_{uuid.uuid4().hex[:8]}@nexuscrm.com",
        hashed_password="hashed_pw_test",
        full_name="مدير تجربة المستخدم",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def ux_agent_user(db_session: AsyncSession) -> User:
    user = User(
        email=f"ux_agent_{uuid.uuid4().hex[:8]}@nexuscrm.com",
        hashed_password="hashed_pw_test",
        full_name="مندوب تجربة المستخدم",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
def ux_admin_client(client: AsyncClient, ux_admin_user: User) -> AsyncClient:
    token = create_access_token(subject=ux_admin_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


# =============================================================================
# TIER 1: STRICT JINJA2 TEMPLATE RENDERING
# =============================================================================


def test_tier1_strict_jinja2_rendering_base_and_error_templates(
    ux_admin_user: User,
    ux_agent_user: User,
):
    """التحقق من خلو قوالب الأساس والأخطاء والمكونات من أي أخطاء أو متغيرات مفقودة تحت StrictUndefined."""
    strict_env = jinja2.Environment(
        loader=templates.env.loader,
        undefined=jinja2.StrictUndefined,
        autoescape=True,
    )
    for name, func in templates.env.globals.items():
        strict_env.globals[name] = func
    for name, func in templates.env.filters.items():
        strict_env.filters[name] = func

    mock_request = MagicMock()
    mock_request.url.path = "/test-route"
    mock_request.query_params = {}
    mock_request.headers = {}
    mock_request.state = MagicMock()

    # 1. errors/error.html بدون مستخدم مسجل (زائر غير مسجل)
    tmpl_error = strict_env.get_template("errors/error.html")
    html_err_404 = tmpl_error.render(
        request=mock_request,
        current_user=None,
        status_code=404,
        title="الصفحة غير موجودة",
        message="عذراً، الرابط المطلوب غير متوفر.",
    )
    assert "404" in html_err_404
    assert "الصفحة غير موجودة" in html_err_404
    assert "الرئيسية" in html_err_404

    # 2. errors/error.html مع مستخدم إداري مسجل
    html_err_admin = tmpl_error.render(
        request=mock_request,
        current_user=ux_admin_user,
        status_code=403,
        title="غير مصرح",
        message="لا تملك صلاحية الوصول لهذا القسم.",
    )
    assert "403" in html_err_admin
    assert "غير مصرح" in html_err_admin
    assert ux_admin_user.full_name in html_err_admin
    assert "crm-sidebar" in html_err_admin

    # 3. errors/error.html مع مندوب مبيعات (AGENT)
    html_err_agent = tmpl_error.render(
        request=mock_request,
        current_user=ux_agent_user,
        status_code=500,
        title="خطأ داخلي",
        message="حدث خطأ غير متوقع.",
    )
    assert "500" in html_err_agent
    assert "خطأ داخلي" in html_err_agent
    assert ux_agent_user.full_name in html_err_agent

    # 4. components/alert.html بكافة ألوانه وحالاته
    tmpl_alert = strict_env.get_template("components/alert.html")
    for variant in ["success", "warning", "error", "info"]:
        html_alert = tmpl_alert.render(
            message=f"رسالة تنبيه تجريبية بنمط {variant}",
            type=variant,
        )
        assert f"alert-{variant}" in html_alert
        assert f"رسالة تنبيه تجريبية بنمط {variant}" in html_alert


# =============================================================================
# TIER 2: BACKEND ERROR CONSTITUTION & INVARIANTS (RULES 28-29)
# =============================================================================


@pytest.mark.asyncio
async def test_tier2_http_404_handler_multimodal_responses(client: AsyncClient):
    """التحقق من استجابة معالج 404 للمتصفح بصفحة عربية أنيقة ولـ HTMX بجزئية ولـ API بكائن JSON."""
    # 1. طلب متصفح عادي (Accept: text/html)
    resp_browser = await client.get("/non-existent-page-xyz", headers={"Accept": "text/html"})
    assert resp_browser.status_code == 404
    assert "الصفحة غير موجودة" in resp_browser.text
    assert "<!DOCTYPE html>" in resp_browser.text or "404" in resp_browser.text

    # 2. طلب HTMX (HX-Request: true)
    resp_htmx = await client.get("/non-existent-page-xyz", headers={"HX-Request": "true"})
    assert resp_htmx.status_code == 404
    assert "alert-error" in resp_htmx.text

    # 3. طلب API JSON (Accept: application/json)
    resp_api = await client.get("/non-existent-page-xyz", headers={"Accept": "application/json"})
    assert resp_api.status_code == 404
    data = resp_api.json()
    assert data["ok"] is False
    assert "user_message" in data


@pytest.mark.asyncio
async def test_tier2_validation_error_handler_friendly_arabic_messages():
    """التحقق من ترجمة أخطاء Pydantic 422 إلى رسائل عربية توجيهية خالية من الرطانة التقنية (Rule 28)."""

    class SampleModel(BaseModel):
        email: str = Field(..., description="البريد")
        value: int = Field(..., gt=0, description="القيمة")

    try:
        SampleModel(email="invalid_email", value=-10)
    except RequestValidationError as exc:
        val_exc = exc
    except Exception:
        # محاكاة خطأ التحقق
        from pydantic_core import ValidationError as PydanticCoreValError

        try:
            SampleModel.model_validate({"email": "not-an-email", "value": -5})
        except PydanticCoreValError as pcore_exc:
            val_exc = RequestValidationError(pcore_exc.errors())

    # استدعاء المعالج مباشرة مع طلب عادي
    mock_req_browser = MagicMock()
    mock_req_browser.headers = {"accept": "text/html"}
    mock_req_browser.url.path = "/contacts/new"

    resp = await custom_validation_exception_handler(mock_req_browser, val_exc)
    assert resp.status_code == 422

    # استدعاء المعالج مع طلب HTMX
    mock_req_htmx = MagicMock()
    mock_req_htmx.headers = {"HX-Request": "true"}
    mock_req_htmx.url.path = "/contacts/new"

    resp_htmx = await custom_validation_exception_handler(mock_req_htmx, val_exc)
    assert resp_htmx.status_code == 422
    assert "HX-Trigger" in resp_htmx.headers
    assert "fieldErrors" in resp_htmx.headers["HX-Trigger"]


@pytest.mark.asyncio
async def test_tier2_rate_limit_exceeded_handler_headers_and_toast():
    """التحقق من إرجاع ترويسة Retry-After وتوست التنبيه عند تجاوز معدل الطلبات 429."""
    exc = RateLimitExceeded(detail="تم تجاوز عدد المحاولات المسموح بها.")
    exc.retry_after = 45

    mock_req = MagicMock()
    mock_req.headers = {"HX-Request": "true"}

    resp = await custom_rate_limit_handler(mock_req, exc)
    assert resp.status_code == 429
    assert resp.headers.get("Retry-After") == "45"
    assert "HX-Trigger" in resp.headers
    assert "showToast" in resp.headers["HX-Trigger"]


@pytest.mark.asyncio
async def test_tier2_global_unhandled_exception_handler_zero_leakage():
    """التحقق من عزل الأخطاء غير المتوقعة (500) ومنع تسريب تفاصيل الكود أو Traceback للمستخدم."""
    exc = RuntimeError("Database connection string password leaked or internal bug")
    mock_req = MagicMock()
    mock_req.headers = {"Accept": "application/json"}

    resp = await global_unhandled_exception_handler(mock_req, exc)
    assert resp.status_code == 500
    # التحقق من عدم تسريب نص الاستثناء الداخلي
    assert "password leaked" not in str(resp.body)
    assert "حدث خطأ غير متوقع" in str(resp.body.decode("utf-8"))


# =============================================================================
# TIER 3: STRICT DOMAIN HARDENING (RULES 30-33)
# =============================================================================


def test_tier3_rule30_xss_safe_toast_architecture():
    """التحقق من أن نظام إشعارات التوست في app.js يعتمد textContent لمنع ثغرات DOM XSS (Rule 30)."""
    app_js_path = "src/nexuscrm/static/js/app.js"
    with open(app_js_path, encoding="utf-8") as f:
        content = f.read()

    assert "document.addEventListener('showToast'" in content
    assert "msgSpan.textContent" in content
    assert "toast-container" in content


def test_tier3_rule31_global_confirm_modal_contract():
    """التحقق من توفر نافذة التأكيد السيادية الموحدة global_confirm_modal بديلاً لـ window.confirm (Rule 31)."""
    base_html_path = "src/nexuscrm/templates/base.html"
    with open(base_html_path, encoding="utf-8") as f:
        content = f.read()

    assert 'id="global_confirm_modal"' in content
    assert 'id="global-confirm-msg"' in content
    assert 'id="global-confirm-ok-btn"' in content

    app_js_path = "src/nexuscrm/static/js/app.js"
    with open(app_js_path, encoding="utf-8") as f:
        js_content = f.read()

    assert "window.showConfirmDialog" in js_content
    assert "htmx:confirm" in js_content


def test_tier3_rule32_draft_loss_protection():
    """التحقق من آلية حفظ واسترجاع المسودات لحماية إدخالات المستخدم من الضياع (Rule 32)."""
    app_js_path = "src/nexuscrm/static/js/app.js"
    with open(app_js_path, encoding="utf-8") as f:
        content = f.read()

    assert "initFormDraftProtection" in content
    assert "sessionStorage" in content
    assert "restoreDraft" in content
    assert "modal-backdrop" in content


def test_tier3_rule33_mobile_responsive_and_theme_controller():
    """التحقق من شريط التنقل السفلي للموبايل ومحرك تبديل الوضع النهاري والليلي (Rule 33)."""
    base_html_path = "src/nexuscrm/templates/base.html"
    with open(base_html_path, encoding="utf-8") as f:
        content = f.read()

    assert 'class="md:hidden fixed bottom-0 left-0 right-0' in content

    navbar_html_path = "src/nexuscrm/templates/components/navbar.html"
    with open(navbar_html_path, encoding="utf-8") as f:
        navbar_content = f.read()
    assert "theme-toggle-btn" in navbar_content

    app_js_path = "src/nexuscrm/static/js/app.js"
    with open(app_js_path, encoding="utf-8") as f:
        js_content = f.read()

    assert "initTheme" in js_content
    assert "applyTheme" in js_content
    assert "toggleTheme" in js_content


@pytest.mark.asyncio
async def test_tier3_market_parity_ticket_indicators_clean_text():
    """التحقق من خلو ملخص تذاكر الدعم الفني من أي إيموجي نصي بعد الإصلاح الجراحي."""
    ticket = Ticket(
        id=55,
        subject="عطل في بوابة المدفوعات",
        description="العميل يواجه عطل أثناء السداد.",
        status=TicketStatus.OPEN,
        priority=TicketPriority.URGENT,
        is_sla_breached=True,
    )
    summary = await summarize_ticket_thread(ticket, comments=[])
    next_action = summary["next_step"]

    assert "التذكرة مخترقة للـ SLA" in next_action
    # التحقق الصارم من خلو النص من إيموجي التحذير
    assert "⚠️" not in next_action


# =============================================================================
# TIER 4: UX CONTRACT, PURE SVG & DOUBLE-SUBMIT PROTECTION
# =============================================================================


def test_tier4_pure_svg_and_zero_emojis_in_core_and_scripts():
    """التحقق من خلو ملفات الأساس والنصوص الجافاسكربت من أي Emoji نصي خام واعتماد Pure SVG."""
    emoji_regex = re.compile(r"[\U00010000-\U0010ffff]|[\u2600-\u27bf]")
    inspected_files = [
        "src/nexuscrm/templates/base.html",
        "src/nexuscrm/templates/errors/error.html",
        "src/nexuscrm/templates/components/navbar.html",
        "src/nexuscrm/templates/components/sidebar.html",
        "src/nexuscrm/templates/components/alert.html",
        "src/nexuscrm/static/js/app.js",
        "src/nexuscrm/static/js/workflow_live_runner.js",
        "src/nexuscrm/core/market_parity_services.py",
    ]

    for p in inspected_files:
        assert os.path.exists(p), f"الملف {p} غير موجود"
        with open(p, encoding="utf-8", errors="ignore") as fp:
            content = fp.read()
            matches = emoji_regex.findall(content)
            assert not matches, f"تم اكتشاف إيموجي نصي في {p}: {matches}"


def test_tier4_global_double_submit_protection():
    """التحقق من تفعيل حماية النقر المزدوج الشاملة في app.js عبر أحداث HTMX."""
    app_js_path = "src/nexuscrm/static/js/app.js"
    with open(app_js_path, encoding="utf-8") as f:
        content = f.read()

    assert "htmx:beforeRequest" in content
    assert "btn.disabled = true" in content or "target.disabled = true" in content
    assert "pointer-events-none" in content
    assert "htmx:afterRequest" in content
