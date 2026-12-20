"""
tests/integration/test_dashboard_strict_hardening.py
مجموعة الاختبارات التكاملية الصارمة للوحة القيادة والتحليلات:
1. اختبار الفصل المحاسبي لتعدد العملات (Multi-Currency Grouping).
2. اختبار معادلة التلاشي الأسّي للتوقعات الموزونة (Exponential Probability Decay).
3. اختبار عزل الصلاحيات المالية (Role-Scoped Dashboard for AGENT).
4. اختبار حساب نسبة الحسم المغلقة وحماية القسمة على الصفر (Closed Win Rate & Zero-Division).
5. اختبار حدود الشهر الزمنية وتوحيد التوقيت (Local Month Boundary Drift).
6. اختبار قمرة القيادة الصباحية وعزل تذاكر الاختبار (Morning Cockpit Zero-Inbox).
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.config import settings
from nexuscrm.core.security import create_access_token, hash_password
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.contacts import contact_service
from nexuscrm.modules.contacts.models import ContactStage
from nexuscrm.modules.contacts.schemas import ContactCreate
from nexuscrm.modules.dashboard.service import (
    ORG_TZ,
    get_scoped_dashboard_metrics,
)
from nexuscrm.modules.pipeline.models import Deal
from nexuscrm.modules.tickets.models import Ticket, TicketPriority, TicketStatus


@pytest.fixture
def auth_client(client: AsyncClient, test_user: User) -> AsyncClient:
    """تجهيز عميل HTTP مصادق يحمل كوكيز الجلسة للمستخدم."""
    token = create_access_token(subject=test_user.id)
    client.cookies.set(settings.COOKIE_NAME, token)
    return client


@pytest.fixture
async def second_agent(db_session: AsyncSession) -> User:
    """تجهيز حساب مندوب مبيعات ثانٍ لاختبار عزل الصلاحيات والـ RBAC."""
    user = User(
        email="second_agent_dashboard@example.com",
        hashed_password=hash_password("password123"),
        full_name="المندوب الثاني للداشبورد",
        role=UserRole.AGENT,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def admin_user(db_session: AsyncSession) -> User:
    """تجهيز حساب مدير نظام لاختبار الرؤية المالية الشاملة."""
    user = User(
        email="admin_dashboard@example.com",
        hashed_password=hash_password("password123"),
        full_name="مدير النظام التنفيذي",
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


# =============================================================================
# 1. Multi-Currency Separation Test (منع الجمع الأعمى للعملات)
# =============================================================================
async def test_multi_currency_strict_grouping_and_display(
    auth_client: AsyncClient,
    test_user: User,
    db_session: AsyncSession,
):
    """
    التحقق من عدم جمع العملات المختلفة كأنها عملة واحدة:
    - صفقة بـ 50,000 EGP (جنيه مصري).
    - صفقة بـ 10,000 USD (دولار أمريكي).
    - صفقة بـ 150,000 SAR (ريال سعودي).
    - يجب أن تفصل الداشبورد المبالغ لكل عملة بشكل مستقل تماماً دون خلطها.
    """
    contact = await contact_service.create_contact(
        db=db_session,
        contact_in=ContactCreate(
            name="عميل الصفقات متعددة العملات",
            phone="+966500112233",
            email="multicurrency@example.com",
            owner_id=test_user.id,
        ),
    )

    d_egp = Deal(
        title="صفقة مصرية بالجنيه",
        value=Decimal("50000.00"),
        currency="EGP",
        stage=ContactStage.QUALIFIED,
        probability=60,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    d_usd = Deal(
        title="صفقة عالمية بالدولار",
        value=Decimal("10000.00"),
        currency="USD",
        stage=ContactStage.PROPOSAL,
        probability=70,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    d_sar = Deal(
        title="صفقة سعودية بالريال",
        value=Decimal("150000.00"),
        currency="SAR",
        stage=ContactStage.LEAD,
        probability=40,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    db_session.add_all([d_egp, d_usd, d_sar])
    await db_session.commit()

    # 1. فحص خدمة الداشبورد البرمجية
    metrics = await get_scoped_dashboard_metrics(db_session, current_user=test_user)
    pipeline_by_curr = metrics["pipeline_by_currency"]

    assert "EGP" in pipeline_by_curr
    assert "USD" in pipeline_by_curr
    assert "SAR" in pipeline_by_curr

    assert pipeline_by_curr["EGP"] == Decimal("50000.00")
    assert pipeline_by_curr["USD"] == Decimal("10000.00")
    assert pipeline_by_curr["SAR"] == Decimal("150000.00")

    # 2. فحص استجابة واجهة المستخدم بـ HTMX / HTML
    resp = await auth_client.get("/dashboard")
    assert resp.status_code == 200

    # التأكد من ظهور شارات العملات المستقلة داخل <bdi dir="ltr">
    assert "50,000" in resp.text
    assert "EGP" in resp.text
    assert "10,000" in resp.text
    assert "USD" in resp.text
    assert "150,000" in resp.text
    assert "SAR" in resp.text

    # التأكد من عدم وجود جمع أعمى يخرج الرقم 210,000 ر.س
    assert "210,000" not in resp.text


# =============================================================================
# 2. Dynamic Probability Decay Test (تلاشي التوقعات للصفقات الراكدة)
# =============================================================================
async def test_dynamic_probability_exponential_decay(
    test_user: User,
    db_session: AsyncSession,
):
    """
    التحقق من معادلة التلاشي الأسّي: P_effective = P_stage * e^(-0.05 * overdue_days)
    - صفقة جديدة في مرحلة Proposal: قيمتها 100,000 ونسبتها 80%.
    - صفقة راكدة في مرحلة Proposal منذ 60 يوماً: قيمتها 100,000 ونسبتها 80%.
    - الحد الطبيعي لمرحلة Proposal هو 21 يوماً -> overdue_days = 39 يوماً.
    - التوقع المالي للصفقة الراكدة يجب أن ينخفض بشدة بسبب الركود.
    """
    contact = await contact_service.create_contact(
        db=db_session,
        contact_in=ContactCreate(
            name="عميل اختبار ركود الصفقات",
            phone="+966511335577",
            email="decay_test@example.com",
            owner_id=test_user.id,
        ),
    )

    now = datetime.now(UTC)
    old_date = now - timedelta(days=60)

    # صفقة حديثة نشطة
    fresh_deal = Deal(
        title="صفقة حديثة التحديث",
        value=Decimal("100000.00"),
        currency="SAR",
        stage=ContactStage.PROPOSAL,
        probability=80,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
        updated_at=now,
    )
    # صفقة راكدة قديمة
    stagnant_deal = Deal(
        title="صفقة راكدة متأخرة",
        value=Decimal("100000.00"),
        currency="USD",
        stage=ContactStage.PROPOSAL,
        probability=80,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
        updated_at=old_date,
    )
    db_session.add_all([fresh_deal, stagnant_deal])
    await db_session.commit()

    # تجاوز server-default لـ updated_at و stage_entered_at عبر SQL مباشرة
    # (مرجع حساب الركود في الاستعلام هو coalesce(stage_entered_at, updated_at, created_at)،
    # لذا يجب تعيين الاثنين حتى تُطبق معادلة التلاشي الأسي على الصفقة الراكدة)
    await db_session.execute(
        text("UPDATE deals SET updated_at = :dt, stage_entered_at = :dt WHERE id = :id"),
        {"dt": old_date, "id": stagnant_deal.id},
    )
    await db_session.commit()
    db_session.expire(stagnant_deal)

    metrics = await get_scoped_dashboard_metrics(db_session, current_user=test_user)
    forecast_by_curr = metrics["forecast_by_currency"]

    # التوقع للصفقة الحديثة = 100,000 * 80% = 80,000 SAR
    fresh_forecast = forecast_by_curr["SAR"]
    assert fresh_forecast >= Decimal("75000.00")

    # التوقع للصفقة الراكدة بالدولار = 80,000 * e^(-0.05 * 39) = 80,000 * 0.14227 = ~11,381 USD
    stagnant_forecast = forecast_by_curr["USD"]
    assert stagnant_forecast < Decimal("20000.00")
    assert stagnant_forecast > Decimal("5000.00")


# =============================================================================
# 3. RBAC Scoping Test (عزل الرؤية المالية والإحصائية للمندوب)
# =============================================================================
async def test_rbac_financial_scoping_for_agent_and_admin(
    test_user: User,
    second_agent: User,
    admin_user: User,
    db_session: AsyncSession,
):
    """
    التحقق من عزل الصلاحيات:
    - المندوب الأول يملك صفقة بـ 40,000 SAR.
    - المندوب الثاني يملك صفقة بـ 90,000 SAR.
    - عند دخول المندوب الأول: يرى فقط 40,000 SAR وصفقته فقط.
    - عند دخول المدير (Admin): يرى مجموع الصفقات الشاملة (130,000 SAR).
    """
    c1 = await contact_service.create_contact(
        db=db_session,
        contact_in=ContactCreate(
            name="عميل المندوب الأول",
            phone="+966522446688",
            email="agent1_client@example.com",
            owner_id=test_user.id,
        ),
    )
    c2 = await contact_service.create_contact(
        db=db_session,
        contact_in=ContactCreate(
            name="عميل المندوب الثاني",
            phone="+966533557799",
            email="agent2_client@example.com",
            owner_id=second_agent.id,
        ),
    )

    d1 = Deal(
        title="صفقة المندوب الأول الخاصة",
        value=Decimal("40000.00"),
        currency="SAR",
        stage=ContactStage.QUALIFIED,
        contact_id=c1.id,
        assigned_to_user_id=test_user.id,
    )
    d2 = Deal(
        title="صفقة المندوب الثاني الخاصة",
        value=Decimal("90000.00"),
        currency="SAR",
        stage=ContactStage.QUALIFIED,
        contact_id=c2.id,
        assigned_to_user_id=second_agent.id,
    )
    db_session.add_all([d1, d2])
    await db_session.commit()

    # 1. فحص رؤية المندوب الأول (AGENT)
    agent1_metrics = await get_scoped_dashboard_metrics(db_session, current_user=test_user)
    assert agent1_metrics["total_active_deals"] == 1
    assert agent1_metrics["pipeline_by_currency"]["SAR"] == Decimal("40000.00")
    recent_titles_1 = [d.title for d in agent1_metrics["recent_deals"]]
    assert "صفقة المندوب الأول الخاصة" in recent_titles_1
    assert "صفقة المندوب الثاني الخاصة" not in recent_titles_1

    # 2. فحص رؤية المدير التنفيذي (ADMIN)
    admin_metrics = await get_scoped_dashboard_metrics(db_session, current_user=admin_user)
    assert admin_metrics["total_active_deals"] >= 2
    assert admin_metrics["pipeline_by_currency"]["SAR"] >= Decimal("130000.00")


# =============================================================================
# 4. Closed Win Rate & Zero Division Protection Test
# =============================================================================
async def test_closed_win_rate_and_zero_division_guard(
    test_user: User,
    db_session: AsyncSession,
):
    """
    التحقق من معادلة نسبة الفوز المغلقة: WinRate = Won / (Won + Lost) * 100
    وحمايتها من القسمة على الصفر عند انعدام الصفقات المغلقة.
    """
    contact = await contact_service.create_contact(
        db=db_session,
        contact_in=ContactCreate(
            name="عميل اختبار نسبة الفوز",
            phone="+966544668800",
            email="win_rate_test@example.com",
            owner_id=test_user.id,
        ),
    )

    # 1. إنشاء صفقات مفتوحة فقط (Lead & Proposal) -> يجب أن تكون نسبة الفوز 0.0% دون كراش
    d_open1 = Deal(
        title="صفقة مفتوحة أولى",
        value=Decimal("10000.00"),
        stage=ContactStage.LEAD,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    d_open2 = Deal(
        title="صفقة مفتوحة ثانية",
        value=Decimal("20000.00"),
        stage=ContactStage.PROPOSAL,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    db_session.add_all([d_open1, d_open2])
    await db_session.commit()

    metrics_empty = await get_scoped_dashboard_metrics(db_session, current_user=test_user)
    assert metrics_empty["win_rate_pct"] == 0.0

    # 2. إضافة 3 صفقات ناجحة (WON) وصفقة واحدة خاسرة (LOST)
    d_won1 = Deal(
        title="صفقة رابحة 1",
        value=Decimal("15000.00"),
        stage=ContactStage.WON,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    d_won2 = Deal(
        title="صفقة رابحة 2",
        value=Decimal("25000.00"),
        stage=ContactStage.WON,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    d_won3 = Deal(
        title="صفقة رابحة 3",
        value=Decimal("35000.00"),
        stage=ContactStage.WON,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    d_lost = Deal(
        title="صفقة خاسرة",
        value=Decimal("12000.00"),
        stage=ContactStage.LOST,
        lost_reason="الميزانية غير كافية",
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    db_session.add_all([d_won1, d_won2, d_won3, d_lost])
    await db_session.commit()

    # نسبة الفوز المغلقة = 3 / (3 + 1) * 100 = 75.0%
    metrics_calculated = await get_scoped_dashboard_metrics(db_session, current_user=test_user)
    assert metrics_calculated["win_rate_pct"] == 75.0
    assert metrics_calculated["total_won"] == 3
    assert metrics_calculated["total_lost"] == 1


# =============================================================================
# 5. Local Month Boundary Test (توحيد حدود بداية الشهر)
# =============================================================================
async def test_local_month_boundary_won_deals_inclusion(
    test_user: User,
    db_session: AsyncSession,
):
    """
    التحقق من احتساب مبيعات الشهر الحالي بدقة وفق التوقيت المحلي لمنطقة القاهرة/الرياض
    وليس توقيت UTC الخام الذي يبتلع ساعات الصباح الباكر في اليوم الأول.
    """
    contact = await contact_service.create_contact(
        db=db_session,
        contact_in=ContactCreate(
            name="عميل اختبار مبيعات الشهر",
            phone="+966555779911",
            email="month_test@example.com",
            owner_id=test_user.id,
        ),
    )

    now_local = datetime.now(ORG_TZ)
    # تاريخ في اليوم الأول من الشهر الحالي الساعة 01:00 صباحاً بتوقيت المنظومة المحلي
    day_1_local = now_local.replace(day=1, hour=1, minute=0, second=0, microsecond=0)
    day_1_utc = day_1_local.astimezone(UTC)

    deal_month = Deal(
        title="صفقة فائزة أول الشهر الحالي",
        value=Decimal("85000.00"),
        currency="SAR",
        stage=ContactStage.WON,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
        updated_at=day_1_utc,
    )
    db_session.add(deal_month)
    await db_session.commit()

    metrics = await get_scoped_dashboard_metrics(db_session, current_user=test_user)
    assert metrics["won_month_by_currency"].get("SAR", Decimal("0.00")) >= Decimal("85000.00")


# =============================================================================
# 6. Morning Cockpit Zero-Inbox Test (قمرة الصباح والأنشطة الحرجة)
# =============================================================================
async def test_morning_cockpit_activities_and_playwright_exclusion(
    test_user: User,
    db_session: AsyncSession,
):
    """
    التحقق من عناصر قمرة القيادة الصباحية:
    1. صفقات تجاوزت موعد المتابعة (next_action_at <= now).
    2. صفقات راكدة (overdue_days > 0).
    3. تذاكر عاجلة توشك على خرق الـ SLA (أقل من ساعتين).
    4. استبعاد تذاكر الاختبار التي تحتوي على 'Playwright'.
    """
    contact = await contact_service.create_contact(
        db=db_session,
        contact_in=ContactCreate(
            name="عميل قمرة الصباح",
            phone="+966566880022",
            email="cockpit_test@example.com",
            owner_id=test_user.id,
        ),
    )

    now_utc = datetime.now(UTC)

    # 1. صفقة متأخرة المتابعة
    d_overdue = Deal(
        title="صفقة مستحقة المتابعة العاجلة",
        value=Decimal("45000.00"),
        currency="SAR",
        stage=ContactStage.QUALIFIED,
        next_action_at=(now_utc - timedelta(hours=3)).replace(tzinfo=None),
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    # 2. تذكرة طارئة توشك على الخرق
    t_urgent = Ticket(
        subject="تذكرة عاجلة توشك على خرق الـ SLA",
        status=TicketStatus.OPEN,
        priority=TicketPriority.URGENT,
        sla_deadline=now_utc + timedelta(minutes=45),
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    # 3. تذكرة اختبارية يجب استبعادها من القمرة
    t_playwright = Ticket(
        subject="Playwright E2E Automated Smoke Test Ticket",
        status=TicketStatus.OPEN,
        priority=TicketPriority.HIGH,
        sla_deadline=now_utc - timedelta(minutes=10),
        is_sla_breached=True,
        contact_id=contact.id,
        assigned_to_user_id=test_user.id,
    )
    db_session.add_all([d_overdue, t_urgent, t_playwright])
    await db_session.commit()

    metrics = await get_scoped_dashboard_metrics(db_session, current_user=test_user)

    due_titles = [d.title for d in metrics["due_followups"]]
    assert "صفقة مستحقة المتابعة العاجلة" in due_titles

    urgent_subjects = [t.subject for t in metrics["urgent_tickets"]]
    assert "تذكرة عاجلة توشك على خرق الـ SLA" in urgent_subjects
    assert "Playwright E2E Automated Smoke Test Ticket" not in urgent_subjects
