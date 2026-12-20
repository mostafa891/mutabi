import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token
from nexuscrm.modules.auth.models import User
from nexuscrm.modules.contacts.models import Contact, ContactSource, ContactStage
from nexuscrm.modules.pipeline.models import Deal


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل مصادق يحمل كوكيز الجلسة لمستخدم الاختبار."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def setup_deals(db_session: AsyncSession, test_user: User) -> list[Deal]:
    """تجهيز عينة صفقات لاختبار القمع البيعي والتحليلات."""
    contact = Contact(
        name="عميل تحليلات تجريبي",
        phone="+966555123456",
        email="analytics_contact@example.com",
        stage=ContactStage.PROPOSAL,
        source=ContactSource.WEBSITE,
    )
    db_session.add(contact)
    await db_session.commit()
    await db_session.refresh(contact)

    d1 = Deal(
        title="صفقة استشارية أولى",
        value=50000.0,
        currency="SAR",
        stage=ContactStage.LEAD,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    d2 = Deal(
        title="صفقة برمجيات كبرى",
        value=150000.0,
        currency="SAR",
        stage=ContactStage.WON,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    d3 = Deal(
        title="صفقة ملغاة",
        value=30000.0,
        currency="SAR",
        stage=ContactStage.LOST,
        lost_reason="ارتفاع السعر مقارنة بالمنافسين",
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    d4 = Deal(
        title="صفقة استشارية بدون إسناد",
        value=75000.0,
        currency="SAR",
        stage=ContactStage.WON,
        contact_id=contact.id,
        assigned_to_user_id=None,
    )
    db_session.add_all([d1, d2, d3, d4])
    await db_session.commit()
    return [d1, d2, d3, d4]


async def test_get_analytics_full_page(auth_client: AsyncClient, setup_deals: list[Deal]):
    """التحقق من تحميل صفحة التحليلات التنفيذية الكاملة بنجاح مع كافة الأقسام الذكية واحتساب الصفقات الناجحة."""
    response = await auth_client.get("/analytics")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    html = response.text

    # التحقق من وجود أقسام التحليلات الحديثة
    assert "التقارير والتحليلات التنفيذية" in html
    assert "analytics-kpi-ribbon" in html
    assert "sales-funnel-card" in html
    assert "sla-gauge-card" in html
    assert "revenue-trend-card" in html
    assert "sales-leaderboard-card" in html
    assert "analytics-trend-data" in html
    assert "frappe-charts.min.js" in html
    assert "analytics.js" in html

    # التحقق من احتساب الصفقات الناجحة (المسندة وغير المسندة)
    assert "صفقات رابحة" in html
    assert "مبيعات عامة (فريق العمل)" in html
    assert "لا توجد صفقات رابحة مسجلة خلال الفترة" not in html


async def test_get_analytics_htmx_partial_with_period(
    auth_client: AsyncClient, setup_deals: list[Deal]
):
    """التحقق من عمل الفلاتر الزمنية عبر HTMX وتحديث المحتوى الجزئي."""
    headers = {"HX-Request": "true"}
    response = await auth_client.get("/analytics?period=7d", headers=headers)
    assert response.status_code == 200
    html = response.text

    assert 'id="analytics-container"' in html
    # يجب ألا يحتوي على هيكل base.html الخارجي
    assert "<!DOCTYPE html>" not in html
    assert "revenue-trend-chart" in html


async def test_get_analytics_stage_drilldown(auth_client: AsyncClient, setup_deals: list[Deal]):
    """التحقق من نقطة الحفر التفاعلي في صفقات مرحلة معينة داخل القمع."""
    response = await auth_client.get("/analytics/drilldown/won?period=all")
    assert response.status_code == 200
    html = response.text

    assert "drilldown-table-wrapper" in html
    assert "صفقة برمجيات كبرى" in html
    assert "150,000" in html
    assert "عميل تحليلات تجريبي" in html
