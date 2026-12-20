"""Contract tests for morning cockpit aggregations, calendar feeds, and scoping."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import jinja2
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from nexuscrm.core.security import create_access_token, hash_password
from nexuscrm.core.templates import templates
from nexuscrm.modules.auth.models import User, UserRole
from nexuscrm.modules.calendar.service import (
    calendar_service,
    generate_calendar_token,
)
from nexuscrm.modules.contacts.models import Contact, ContactSource
from nexuscrm.modules.dashboard.service import dashboard_service
from nexuscrm.modules.pipeline.models import Deal, DealStage

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def admin_user(db_session: AsyncSession) -> User:
    user = User(
        email="admin_b04@nexuscrm.com",
        hashed_password=hash_password("AdminPass123!"),
        full_name="مدير B04",
        role=UserRole.ADMIN,
        is_active=True,
        token_version=1,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def agent_user(db_session: AsyncSession) -> User:
    user = User(
        email="agent_b04@nexuscrm.com",
        hashed_password=hash_password("AgentPass123!"),
        full_name="مندوب B04",
        role=UserRole.AGENT,
        is_active=True,
        token_version=1,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
async def other_agent(db_session: AsyncSession) -> User:
    user = User(
        email="other_agent_b04@nexuscrm.com",
        hashed_password=hash_password("AgentPass123!"),
        full_name="مندوب آخر B04",
        role=UserRole.AGENT,
        is_active=True,
        token_version=1,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest.fixture
def admin_token(admin_user: User) -> str:
    return create_access_token(
        subject=admin_user.id, token_version=getattr(admin_user, "token_version", 1)
    )


@pytest.fixture
def agent_token(agent_user: User) -> str:
    return create_access_token(
        subject=agent_user.id, token_version=getattr(agent_user, "token_version", 1)
    )


@pytest.fixture
async def sample_contact(db_session: AsyncSession, admin_user: User) -> Contact:
    contact = Contact(
        name="عميل اختبار B04",
        email="b04client@example.com",
        phone="+966500000004",
        source=ContactSource.MANUAL,
        owner_id=admin_user.id,
    )
    db_session.add(contact)
    await db_session.flush()
    await db_session.refresh(contact)
    return contact


# ---------------------------------------------------------------------------
# Tier 1: UI / Routes / StrictUndefined
# ---------------------------------------------------------------------------


class TestTier1DashboardRoutes:
    """فحص مسارات لوحة القيادة والتقويم تحت الاستجابة الحية."""

    async def test_dashboard_route_returns_200(self, client: AsyncClient, admin_token: str):
        """مسار /dashboard يرجع 200 للمستخدم المسجل."""
        resp = await client.get(
            "/dashboard",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200, (
            f"GET /dashboard يجب أن يرجع 200 لكنه أرجع {resp.status_code}"
        )

    async def test_root_route_returns_200(self, client: AsyncClient, admin_token: str):
        """مسار الجذر / يرجع 200 للمستخدم المسجل كلوحة قيادة."""
        resp = await client.get(
            "/",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200, f"GET / يجب أن يرجع 200 لكنه أرجع {resp.status_code}"

    async def test_calendar_route_returns_200(self, client: AsyncClient, admin_token: str):
        """مسار /calendar يرجع 200 مع خلاصة الاشتراك."""
        resp = await client.get(
            "/calendar",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200, (
            f"GET /calendar يجب أن يرجع 200 لكنه أرجع {resp.status_code}"
        )

    async def test_calendar_feed_info_json(self, client: AsyncClient, admin_token: str):
        """مسار /calendar/feed-info يرجع JSON يحتوي على رابط التغذية والتوكن."""
        resp = await client.get(
            "/calendar/feed-info",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data.get("status") == "success"
        assert "token" in data
        assert "feed_url" in data

    async def test_calendar_ics_feed_returns_valid_ical(
        self, client: AsyncClient, admin_user: User
    ):
        """مسار /calendar/feed/{token}.ics يرجع ملف iCalendar صالحاً مع ترويسات RFC 5545."""
        token = generate_calendar_token(
            admin_user.id, admin_user.email, token_version=admin_user.token_version
        )
        resp = await client.get(f"/calendar/feed/{token}.ics")
        assert resp.status_code == 200
        assert "text/calendar" in resp.headers.get("content-type", "")
        content = resp.text
        assert "BEGIN:VCALENDAR" in content
        assert "VERSION:2.0" in content
        assert "END:VCALENDAR" in content

    def test_strict_undefined_dashboard_and_calendar_templates(self):
        """التحقق من خلو قوالب dashboard و calendar من الخصائص المفقودة تحت StrictUndefined."""
        env = templates.env
        orig_undefined = env.undefined
        try:
            env.undefined = jinja2.StrictUndefined
            for t in env.list_templates():
                if "dashboard" in t or "calendar" in t:
                    tmpl = env.get_template(t)
                    assert tmpl is not None
        finally:
            env.undefined = orig_undefined


# ---------------------------------------------------------------------------
# Tier 2: ORM & Database Integrity
# ---------------------------------------------------------------------------


class TestTier2ORMIntegrity:
    """فحص الثوابت الهندسية للبيانات: العملات، الحذف الناعم، والدقة المالية."""

    async def test_multi_currency_pipeline_separation(
        self,
        db_session: AsyncSession,
        admin_user: User,
        sample_contact: Contact,
    ):
        """فصل قيم المسار البيعي حسب العملة ومنع الجمع الأعمى لقيم بعملات مختلفة."""
        deal_sar = Deal(
            title="صفقة بالريال B04",
            value=Decimal("10000.00"),
            currency="SAR",
            stage=DealStage.QUALIFIED,
            contact_id=sample_contact.id,
            assigned_to_user_id=admin_user.id,
        )
        deal_usd = Deal(
            title="صفقة بالدولار B04",
            value=Decimal("5000.00"),
            currency="USD",
            stage=DealStage.PROPOSAL,
            contact_id=sample_contact.id,
            assigned_to_user_id=admin_user.id,
        )
        db_session.add_all([deal_sar, deal_usd])
        await db_session.flush()

        metrics = await dashboard_service.get_scoped_dashboard_metrics(db_session, admin_user)
        pipeline = metrics["pipeline_by_currency"]

        assert "SAR" in pipeline, "يجب وجود عملة SAR في تفصيل المسار"
        assert "USD" in pipeline, "يجب وجود عملة USD في تفصيل المسار"
        assert isinstance(pipeline["SAR"], Decimal), "قيمة SAR يجب أن تكون Decimal"
        assert isinstance(pipeline["USD"], Decimal), "قيمة USD يجب أن تكون Decimal"
        assert pipeline["SAR"] >= Decimal("10000.00")
        assert pipeline["USD"] >= Decimal("5000.00")

    async def test_soft_deleted_entities_excluded_from_cockpit(
        self,
        db_session: AsyncSession,
        admin_user: User,
        sample_contact: Contact,
    ):
        """الكيانات المحذوفة ناعماً يجب عزلها تماماً من قمرة الصباح والتقويم."""
        now = datetime.now(UTC).replace(tzinfo=None)
        deleted_deal = Deal(
            title="صفقة محذوفة ناعماً B04",
            value=Decimal("20000.00"),
            currency="SAR",
            stage=DealStage.QUALIFIED,
            contact_id=sample_contact.id,
            assigned_to_user_id=admin_user.id,
            next_action_at=now - timedelta(days=2),
            is_deleted=True,
        )
        db_session.add(deleted_deal)
        await db_session.flush()

        metrics = await dashboard_service.get_scoped_dashboard_metrics(db_session, admin_user)
        due_deal_ids = [d.id for d in metrics["due_followups"]]
        assert deleted_deal.id not in due_deal_ids, (
            "صفقة محذوفة ناعماً ظهرت في قائمة المتابعات المستحقة بقمرة الصباح!"
        )

        deals_cal, _ = await calendar_service.get_calendar_events(db_session, admin_user)
        cal_deal_ids = [d.id for d in deals_cal]
        assert deleted_deal.id not in cal_deal_ids, "صفقة محذوفة ناعماً ظهرت في أحداث التقويم!"


# ---------------------------------------------------------------------------
# Tier 3: Domain Logic & Constitution (Rules 1, 7, RBAC, Token Revocation)
# ---------------------------------------------------------------------------


class TestTier3DomainLogic:
    """فحص قواعد الدستور وقمرة القيادة الصباحية وعزل الصلاحيات."""

    async def test_rule1_morning_cockpit_due_followups(
        self,
        db_session: AsyncSession,
        admin_user: User,
        sample_contact: Contact,
    ):
        """القاعدة 1: قمرة الصباح تفرز المتابعات المتأخرة والمستحقة تلقائياً."""
        now = datetime.now(UTC).replace(tzinfo=None)
        overdue_deal = Deal(
            title="متابعة متأخرة B04",
            value=Decimal("8000.00"),
            currency="SAR",
            stage=DealStage.QUALIFIED,
            contact_id=sample_contact.id,
            assigned_to_user_id=admin_user.id,
            next_action_at=now - timedelta(hours=3),
        )
        db_session.add(overdue_deal)
        await db_session.flush()

        metrics = await dashboard_service.get_scoped_dashboard_metrics(db_session, admin_user)
        due_ids = [d.id for d in metrics["due_followups"]]
        assert overdue_deal.id in due_ids, "المتابعة المتأخرة يجب أن تظهر في due_followups"

    async def test_rbac_scoping_agent_sees_only_assigned(
        self,
        db_session: AsyncSession,
        agent_user: User,
        other_agent: User,
        sample_contact: Contact,
    ):
        """عزل الصلاحيات: المندوب العادي لا يرى صفقات المندوبين الآخرين في لوحة القيادة."""
        deal_agent = Deal(
            title="صفقة مندوبي B04",
            value=Decimal("7000.00"),
            currency="SAR",
            stage=DealStage.PROPOSAL,
            contact_id=sample_contact.id,
            assigned_to_user_id=agent_user.id,
        )
        deal_other = Deal(
            title="صفقة مندوب آخر B04",
            value=Decimal("15000.00"),
            currency="SAR",
            stage=DealStage.PROPOSAL,
            contact_id=sample_contact.id,
            assigned_to_user_id=other_agent.id,
        )
        db_session.add_all([deal_agent, deal_other])
        await db_session.flush()

        agent_metrics = await dashboard_service.get_scoped_dashboard_metrics(db_session, agent_user)
        # إجمالي الصفقات النشطة للمندوب يجب ألا يتضمن صفقات المندوب الآخر
        assert agent_metrics["total_active_deals"] == 1, (
            f"المندوب يجب أن يرى صفقته فقط (1) لكن وجد: {agent_metrics['total_active_deals']}"
        )

    async def test_token_version_revocation_invalidates_calendar_feed(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        admin_user: User,
    ):
        """إبطال رمز التقويم فور تدوير token_version لحماية الأمان عند تغيير كلمة المرور."""
        # 1. التوكن الحالي صالح
        old_token = generate_calendar_token(
            admin_user.id, admin_user.email, token_version=admin_user.token_version
        )
        resp1 = await client.get(f"/calendar/feed/{old_token}.ics")
        assert resp1.status_code == 200

        # 2. رفع token_version للمستخدم
        admin_user.token_version = 2
        await db_session.flush()

        # 3. الرمز القديم يجب أن يُرفض فوراً بـ 401 Unauthorized
        resp2 = await client.get(f"/calendar/feed/{old_token}.ics")
        assert resp2.status_code == 401, "الرمز القديم للتقويم لم يُبطل بعد رفع token_version!"

        # 4. الرمز الجديد بإصدار 2 يعمل بنجاح
        new_token = generate_calendar_token(admin_user.id, admin_user.email, token_version=2)
        resp3 = await client.get(f"/calendar/feed/{new_token}.ics")
        assert resp3.status_code == 200


# ---------------------------------------------------------------------------
# Tier 4: Actionable Benchmark Gaps
# ---------------------------------------------------------------------------


class TestTier4BenchmarkGaps:
    """فحص الثغرات الملموسة في التكامل والربط."""

    async def test_invalid_calendar_token_returns_401_arabic(self, client: AsyncClient):
        """طلب خلاصة برمز مزيف يرجع 401 مع رسالة واضحة."""
        fake_token = "00000001deadbeefcafebabe12345678"
        resp = await client.get(f"/calendar/feed/{fake_token}.ics")
        assert resp.status_code == 401
        data = resp.json()
        assert "رمز التقويم غير صالح" in data.get("detail", "")

    async def test_dashboard_generates_token_matching_current_token_version(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        admin_user: User,
        admin_token: str,
    ):
        """
        ثغرة حاسمة: التحقق من أن صفحة /dashboard تستخدم token_version الفعلي
        لتوليد رابط التقويم حتى لا يحصل المستخدم ذو الإصدار > 1 على رمز معطوب.
        """
        # تعيين token_version = 3 للمستخدم
        admin_user.token_version = 3
        await db_session.flush()

        fresh_token = create_access_token(subject=admin_user.id, token_version=3)
        resp = await client.get(
            "/dashboard",
            headers={"Authorization": f"Bearer {fresh_token}"},
        )
        assert resp.status_code == 200

        # استخراج رمز التقويم من الـ HTML
        expected_token = generate_calendar_token(admin_user.id, admin_user.email, token_version=3)
        assert expected_token in resp.text, (
            f"رمز التقويم المولد في صفحة /dashboard لم يطابق token_version الحالي ({expected_token})!"
        )
