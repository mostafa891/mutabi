import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.i18n import get_translation
from nexuscrm.core.security import create_access_token, hash_password
from nexuscrm.modules.auth.models import User, UserRole


@pytest.fixture
async def auth_user(db_session: AsyncSession) -> User:
    """مستخدم مسجل لاختبار الصفحات المترجمة."""
    user = User(
        email="i18n_tester@nexuscrm.com",
        hashed_password=hash_password("Password123!"),
        full_name="مختبر اللغات",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
def auth_client(client: AsyncClient, auth_user: User) -> AsyncClient:
    """عميل HTTP مصادق يحمل كوكيز الجلسة."""
    token = create_access_token(subject=auth_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


def test_i18n_translation_unit():
    """تحقق من عمل دالة الترجمة get_translation مع اللغتين والـ Fallback."""
    assert get_translation("app_name", "ar") == "مُتابِع"
    assert get_translation("app_name", "en") == "Mutabi"
    assert get_translation("nav_dashboard", "ar") == "الرئيسية"
    assert get_translation("nav_dashboard", "en") == "Dashboard"
    assert get_translation("stage_won", "ar") == "صفقة ناجحة"
    assert get_translation("stage_won", "en") == "Closed Won"
    # Fallback to key when missing
    assert get_translation("non_existing_key_xyz", "en") == "non_existing_key_xyz"


async def test_default_locale_is_arabic_rtl(auth_client: AsyncClient):
    """تحقق من أن اللغة الافتراضية هي العربية مع dir=rtl."""
    response = await auth_client.get("/")
    assert response.status_code == 200
    assert 'lang="ar"' in response.text
    assert 'dir="rtl"' in response.text
    assert "الرئيسية" in response.text


async def test_switch_locale_to_english_ltr(auth_client: AsyncClient):
    """تحقق من أن تعيين الكوكي إلى en يحول الواجهة بالكامل إلى الإنجليزية و dir=ltr."""
    auth_client.cookies.set("nexus_locale", "en")
    response = await auth_client.get("/")
    assert response.status_code == 200
    assert 'lang="en"' in response.text
    assert 'dir="ltr"' in response.text
    assert "Dashboard" in response.text
    assert "Contacts" in response.text
    assert "Pipeline" in response.text


async def test_all_modules_render_english_when_locale_en(auth_client: AsyncClient):
    """تحقق من أن جميع موديولات النظام تدعم التحويل الكامل إلى الإنجليزية عند تعيين الكوكي nexus_locale=en."""
    auth_client.cookies.set("nexus_locale", "en")

    # 1. Contacts
    resp = await auth_client.get("/contacts")
    assert resp.status_code == 200
    assert "Contacts &amp; Clients" in resp.text or "Contacts & Clients" in resp.text
    assert "All Stages" in resp.text

    # 2. Pipeline
    resp = await auth_client.get("/pipeline")
    assert resp.status_code == 200
    assert "Deals Pipeline" in resp.text
    assert "Closed Won" in resp.text

    # 3. Tickets
    resp = await auth_client.get("/tickets")
    assert resp.status_code == 200
    assert "Support Tickets" in resp.text
    assert "Open (New)" in resp.text

    # 4. Team
    resp = await auth_client.get("/team")
    assert resp.status_code == 200
    assert "Team &amp; Users" in resp.text or "Team & Users" in resp.text
    assert "Add New Member" in resp.text

    # 5. Workflows
    resp = await auth_client.get("/workflows")
    assert resp.status_code == 200
    assert "Workflows &amp; Automations" in resp.text or "Workflows & Automations" in resp.text
    assert "Active Workflows" in resp.text


async def test_set_locale_endpoint(auth_client: AsyncClient):
    """تحقق من نقطة نهاية تبديل اللغة وتعيين الكوكي."""
    response = await auth_client.get("/set-locale?lang=en", follow_redirects=False)
    assert response.status_code == 303
    assert "nexus_locale=en" in response.headers.get("set-cookie", "")

    # فحص طلب HTMX
    response_htmx = await auth_client.post(
        "/set-locale?lang=ar",
        headers={"HX-Request": "true"},
    )
    assert response_htmx.status_code == 200
    assert response_htmx.headers.get("HX-Refresh") == "true"
    assert "nexus_locale=ar" in response_htmx.headers.get("set-cookie", "")
